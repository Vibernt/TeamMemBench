"""Facility: how much of the machine a matrix run may use, and how it is split across processes and threads.

    python -m teammembench.v2 matrix ... --facility auto                 # detect CPUs and memory, keep a reserve
    python -m teammembench.v2 matrix ... --facility v2/facility.toml     # a file (see v2/facility.example.toml)
    python -m teammembench.v2 matrix ... --facility auto --cpus 12 --memory-gb 64 --processes 6
    python -m teammembench.v2 facility [--facility ...]                  # print what would be used, run nothing

Three limits work together:

1. Processes. With `processes > 1` the matrix runs as that many worker processes. Each worker owns whole cells (a
   memory system, or a baseline arm): every run, snapshot and server of a system lives in one process, so libraries
   with process-wide state (embedding model caches, client singletons, environment variables) never meet another
   system's. Cells are packed into workers by estimated cost, deterministically.
2. Threads. Inside a worker, one thread pool per agent model. `--concurrency MODEL=N` is the total for that model
   across all workers (the provider's rate limit is per account, not per process); each worker gets its share.
3. Resources. Each run holds a CPU and memory weight for its whole life (the system's `cpu` and `memory_gb`, times
   the number of agents); a worker admits a run only while its share of the machine has room. Heavy local systems
   (embedding or reranking models in-process) therefore run fewer at a time than light ones, without hand tuning.

Library thread pools (OpenMP, BLAS, ONNX Runtime, tokenizers) are capped per worker so that many runs in parallel
do not each start one thread per core.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import os
from pathlib import Path
import platform
import subprocess
import threading
from typing import Any, Iterable

# CPU cores and GB of memory one concurrent run holds, by cell. Light: the agent loop, git and grading only.
# Local-model systems hold more. Measured numbers should replace these after the first smoke runs (see RUNNING.md).
LIGHT = {"cpu": 0.25, "memory_gb": 0.3}
DEFAULT_WEIGHTS: dict[str, dict[str, float]] = {
    "oracle": LIGHT, "no_memory": LIGHT, "shared_artifacts_only": LIGHT, "lock_control": LIGHT, "test-store": LIGHT,
    "flat_md_rg": {"cpu": 0.3, "memory_gb": 0.3},
    "harness_auto_md": {"cpu": 0.3, "memory_gb": 0.3},
    "plain_bm25": {"cpu": 0.3, "memory_gb": 0.3},
    "plain_bm25_flat": {"cpu": 0.3, "memory_gb": 0.3},
    "chroma": {"cpu": 1.0, "memory_gb": 1.0},  # local embedding model in-process
    "qmd": {"cpu": 2.0, "memory_gb": 3.0},  # local embedding + reranking models
    "claude_mem": {"cpu": 0.5, "memory_gb": 1.0},
    "langmem": {"cpu": 0.25, "memory_gb": 0.5},  # measured: 0.15 GB client side; Postgres (S2) is a service
    "mem0": {"cpu": 0.5, "memory_gb": 1.0},
    "graphrag": {"cpu": 0.5, "memory_gb": 1.0},  # measured: about 0.4 cores, 1.3 GB peak for 4 runs
    "lightrag": {"cpu": 0.5, "memory_gb": 0.75},  # measured: about 0.4 cores, 0.8 GB peak incl. the test embedder
    "cognee": {"cpu": 1.0, "memory_gb": 2.5},  # measured: one worker process per store, 0.6-0.7 GB each
    "graphiti": {"cpu": 0.5, "memory_gb": 0.75},  # embedded Relate; a Neo4j/FalkorDB server is a service
    "hindsight": {"cpu": 0.75, "memory_gb": 1.5},
    "openviking": {"cpu": 1.0, "memory_gb": 1.5},  # measured ~1 core peak, ~0.55 GB RSS per server
    "graphify": {"cpu": 0.75, "memory_gb": 1.5},
}
UNKNOWN = {"cpu": 1.0, "memory_gb": 1.5}
# Memory a system's own server or database holds once per worker (e.g. a graph database), on top of per-run weights.
DEFAULT_SERVICE_GB: dict[str, float] = {"graphiti": 2.0, "cognee": 1.0, "hindsight": 1.0, "openviking": 1.0}
THREAD_VARS = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS",
               "NUMEXPR_NUM_THREADS", "ORT_NUM_THREADS", "RAYON_NUM_THREADS")


# ---------------------------------------------------------------------------------------------------- detection

def _read(path: str) -> str | None:
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def detect_cpus() -> int:
    n = os.cpu_count() or 1
    if hasattr(os, "sched_getaffinity"):
        n = min(n, len(os.sched_getaffinity(0)))
    q = _read("/sys/fs/cgroup/cpu.max")  # cgroup v2 quota, e.g. "400000 100000"
    if q and not q.startswith("max"):
        quota, period = (int(x) for x in q.split()[:2])
        n = min(n, max(1, math.floor(quota / period)))
    return max(1, n)


def detect_memory_gb() -> float:
    total = None
    if platform.system() == "Darwin":
        try:
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                       timeout=5).stdout.strip()) / 2**30
        except (OSError, ValueError, subprocess.SubprocessError):
            total = None
    else:
        mi = _read("/proc/meminfo")
        if mi:
            for line in mi.splitlines():
                if line.startswith("MemTotal:"):
                    total = int(line.split()[1]) / 2**20
        lim = _read("/sys/fs/cgroup/memory.max")
        if lim and lim.isdigit():
            total = min(total or float("inf"), int(lim) / 2**30)
    return round(total, 1) if total else 8.0


# ---------------------------------------------------------------------------------------------------- the facility

@dataclass
class Facility:
    cpus: int
    memory_gb: float
    reserve_cpus: float = 1.0
    reserve_memory_gb: float = 4.0
    processes: int = 1
    threads_per_run: int = 1  # library thread pools per worker process (OpenMP, BLAS, ONNX Runtime ...)
    default_model_concurrency: int = 8  # total concurrent runs per agent model across workers
    model_concurrency: dict[str, int] = field(default_factory=dict)
    weights: dict[str, dict[str, float]] = field(default_factory=dict)  # overrides DEFAULT_WEIGHTS
    cell_python: dict[str, str] = field(default_factory=dict)  # cell -> interpreter of its own environment
    service_memory_gb: dict[str, float] = field(default_factory=dict)  # overrides DEFAULT_SERVICE_GB
    source: str = "auto"

    @property
    def usable_cpus(self) -> float:
        return max(1.0, self.cpus - self.reserve_cpus)

    @property
    def usable_memory_gb(self) -> float:
        return max(1.0, self.memory_gb - self.reserve_memory_gb)

    def weight(self, cell: str) -> dict[str, float]:
        return {**DEFAULT_WEIGHTS.get(cell, UNKNOWN), **self.weights.get(cell, {})}

    def service_gb(self, cell: str) -> float:
        return self.service_memory_gb.get(cell, DEFAULT_SERVICE_GB.get(cell, 0.0))

    def model_total(self, model: str) -> int:
        return int(self.model_concurrency.get(model, self.default_model_concurrency))

    def per_worker_model_concurrency(self, model: str, workers: int) -> int:
        return max(1, math.ceil(self.model_total(model) / max(1, workers)))

    def worker_budget(self, workers: int, cells: Iterable[str] = ()) -> tuple[float, float]:
        """(cpu, memory_gb) one worker may hold for runs, after its cells' services."""
        cpu = self.usable_cpus / max(1, workers)
        mem = self.usable_memory_gb / max(1, workers) - sum(self.service_gb(c) for c in cells)
        return cpu, max(0.5, mem)

    def thread_env(self) -> dict[str, str]:
        env = {k: str(self.threads_per_run) for k in THREAD_VARS}
        env["TOKENIZERS_PARALLELISM"] = "false"
        return env

    def describe(self) -> dict[str, Any]:
        d = asdict(self)
        d.update(usable_cpus=self.usable_cpus, usable_memory_gb=self.usable_memory_gb)
        return d


def auto_processes(usable_cpus: float, n_cells: int) -> int:
    """About one worker per two usable cores, never more than there are cells."""
    return max(1, min(n_cells or 1, int(usable_cpus // 2) or 1))


def load(spec: str | None = "auto", *, cpus: int | None = None, memory_gb: float | None = None,
         processes: int | None = None, threads_per_run: int | None = None) -> Facility:
    """`auto`, or a TOML file. Explicit arguments override both."""
    data: dict[str, Any] = {}
    source = "auto"
    if spec and spec != "auto":
        import tomllib

        with open(spec, "rb") as fh:
            data = tomllib.load(fh)
        source = str(spec)
    m, par = data.get("machine", {}), data.get("parallel", {})

    def pick(v: Any, detect: Any) -> Any:
        return detect() if v in (None, "auto") else v

    f = Facility(
        cpus=int(cpus or pick(m.get("cpus"), detect_cpus)),
        memory_gb=float(memory_gb or pick(m.get("memory_gb"), detect_memory_gb)),
        reserve_cpus=float(m.get("reserve_cpus", 1.0)),
        reserve_memory_gb=float(m.get("reserve_memory_gb", 4.0)),
        threads_per_run=int(threads_per_run or par.get("threads_per_run", 1)),
        default_model_concurrency=int(par.get("model_concurrency", 8)),
        model_concurrency={k: int(v) for k, v in data.get("models", {}).items()},
        weights={k: {kk: float(vv) for kk, vv in v.items() if kk in ("cpu", "memory_gb")}
                 for k, v in data.get("systems", {}).items()},
        service_memory_gb={k: float(v["service_memory_gb"]) for k, v in data.get("systems", {}).items()
                           if "service_memory_gb" in v},
        cell_python={k: str(v["python"]) for k, v in data.get("systems", {}).items() if "python" in v},
        source=source,
    )
    p = processes if processes is not None else par.get("processes", "auto")
    f.processes = 0 if p in (None, "auto") else int(p)  # 0: decided per run from the number of cells
    return f


# ---------------------------------------------------------------------------------------------------- admission

class ResourceGate:
    """A two-resource counting semaphore: a run waits until its CPU and memory weight fit in the budget.

    A run larger than the whole budget still runs, alone, so nothing can wait forever."""

    def __init__(self, cpu: float, memory_gb: float) -> None:
        self.cpu, self.mem = cpu, memory_gb
        self.used_cpu = self.used_mem = 0.0
        self.active = 0
        self.peak_active = 0
        self._cv = threading.Condition()

    def acquire(self, cpu: float, mem: float) -> None:
        with self._cv:
            while self.active and (self.used_cpu + cpu > self.cpu + 1e-9 or self.used_mem + mem > self.mem + 1e-9):
                self._cv.wait()
            self.used_cpu += cpu
            self.used_mem += mem
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)

    def release(self, cpu: float, mem: float) -> None:
        with self._cv:
            self.used_cpu -= cpu
            self.used_mem -= mem
            self.active -= 1
            self._cv.notify_all()


# ---------------------------------------------------------------------------------------------------- sharding

def assign_shards(cells_cost: dict[str, float], n: int) -> dict[str, int]:
    """Cells to workers, largest first onto the least-loaded worker. Deterministic for the same input."""
    load_ = [0.0] * max(1, n)
    out: dict[str, int] = {}
    for cell, cost in sorted(cells_cost.items(), key=lambda kv: (-kv[1], kv[0])):
        i = min(range(len(load_)), key=lambda k: (load_[k], k))
        out[cell] = i
        load_[i] += cost
    return out


def assign_shards_python(cells_cost: dict[str, float], n: int,
                         cell_python: dict[str, str] | None) -> tuple[dict[str, int], dict[int, str]]:
    """Like `assign_shards`, but cells with their own interpreter (a system whose pinned dependencies cannot share
    the main environment, e.g. graphrag) get dedicated workers, one per interpreter, after the normal ones.
    Returns (cell -> worker, worker -> interpreter for the dedicated workers). Deterministic for the same input."""
    cell_python = {c: py for c, py in (cell_python or {}).items() if c in cells_cost}
    normal = {c: v for c, v in cells_cost.items() if c not in cell_python}
    n_normal = max(1, n - len(set(cell_python.values()))) if normal else 0
    out = assign_shards(normal, n_normal) if normal else {}
    pythons: dict[int, str] = {}
    for py in sorted(set(cell_python.values())):
        i = n_normal + len(pythons)
        pythons[i] = py
        for c in sorted(c for c, v in cell_python.items() if v == py):
            out[c] = i
    return out, pythons


def cell_costs(runs: Iterable[Any], fac: Facility) -> dict[str, float]:
    """Estimated cost of each cell: runs x agents x the cell's CPU weight (a stand-in for time on the machine)."""
    costs: dict[str, float] = {}
    for r in runs:
        w = fac.weight(r.cell)
        costs[r.cell] = costs.get(r.cell, 0.0) + r.agents * max(w["cpu"], 0.25)
    return costs
