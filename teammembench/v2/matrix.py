"""The v2 run matrix: plan every run, then execute them as a pipeline with isolation, snapshots and resume.

Stages (see `v2/RUNNING.md`):

1. plan      — list every run and give it a run id hashed from everything that defines it. Pure, instant.
2. build     — instantiate the task (repo and docs are built per run inside `run_task`, from the same seed).
3. ingest    — for the memory arm, ingest each (task, system) once and save a read-only snapshot; every model and repeat
               restores its own copy. Systems without snapshot support ingest per run.
4. session   — agent runs, one thread pool per agent model, so each provider has its own concurrency limit.
5. grade     — deterministic checks, inside `run_task`, as soon as the run ends.
(6. judge and 7. aggregate run later over the result files.)

Isolation: each run has its own working folder, agent home folders, store folder and store namespace (its run id), and
its own provider objects. Snapshots are never written to after they are made. Results are written atomically, and a
run whose result file exists and matches its run id is skipped on resume.

Cuts (each on by default, each can be switched off; see `PlanConfig`):
  s3_docs_only     S3 only for tasks with shared docs; without docs an S3 task is identical to S1 and is reported as such.
  mirror_one_setup single-user mirrors in one setup per system (and only for shared_artifacts_only among baselines).
  calib_light      oracle, no_memory and lock_control at 1 repeat; no_memory's S2 is identical to its S1.
  raw_one_setup    the raw X2 variant in one setup per system.
  mirror_repeats   repeats for mirrors (default: same as repeats).
  mirrors_per_cell single-user mirrors for the lowest-numbered N templates of each track x axis (default 1, as the
                   plan's 40 mirrors; 0 = every template). Penalties pair mirror and multiplayer runs by template.

Sizes (`select_size`): S = templates .01-.02 of every axis (80 scored) plus COORD .01-.03 (15); L = .01-.05 (200
scored; .05 is the hidden set, loaded from a separate folder) plus the same 15 COORD. Both sizes mirror the .01
templates, so S and L penalties are measured on the same mirrors.

Failures (preregistration §6): a provider, network or harness crash is a harness failure, retried, and excluded from
the primary analysis if it persists. The memory system failing to start, ingest or restore is a system error: a fail,
not retried. Errors the system returns to the agent during the session are tool errors the agent sees, as for anyone.
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import datetime as dt
import gc
import hashlib
import json
import os
from pathlib import Path
import random
import shutil
import threading
import time
import traceback
from typing import Any, Callable, Iterable

from teammembench.v2.arms import InMemoryTestStore, place_task, task_stores
from teammembench.v2.backend import MemoryBackendV2
from teammembench.v2.contract import BASELINE_ARMS, SETUPS, runnable_setups, system_entry
from teammembench.v2.templates import AXES, COORD, instantiate

RUN_SCHEMA = "teammembench.run.v2"
PLAN_SCHEMA = "teammembench.plan.v2"
TEST_STORE = "test-store"  # harness test double: allowed in plans, never a benchmarked system
DIAGNOSTIC_TEST_CELLS = ("plain_bm25_flat",)  # optional unscoped negative control for gov_score diagnostics
CONTROL_CELLS = ("lock_control",)


# ------------------------------------------------------------------------------------------------ plan


@dataclass(frozen=True)
class RunSpec:
    run_id: str
    template_id: str
    template_sha256: str
    seed: int
    setup: str
    variant: str
    mirror: bool
    kind: str  # scored | raw | mirror | coord
    cell: str  # a system name, a baseline arm, or lock_control
    arm: str  # memory | oracle | shared_artifacts_only | no_memory
    lock_control: bool
    model: str
    repeat: int
    agents: int
    max_turns: int
    time_cap_s: float | None


@dataclass
class PlanConfig:
    systems: list[str]
    models: list[str]
    repeats: int = 2
    seeds: list[int] = field(default_factory=lambda: [1])
    baselines: list[str] = field(default_factory=lambda: [*BASELINE_ARMS, *CONTROL_CELLS])
    template_ids: list[str] | None = None  # exact ids or prefixes; None = all
    max_turns: int = 40
    time_cap_s: float | None = None
    s3_docs_only: bool = True
    mirror_one_setup: bool = True
    calib_light: bool = True
    raw_one_setup: bool = True
    mirror_repeats: int | None = None
    mirrors_per_cell: int = 1
    cell_setups: dict[str, list[str]] | None = None  # restrict cells to setups, e.g. {"chroma": ["S2"]}; None = all


# number of templates per track x axis in each size; COORD is sized separately (1 per track in mini, 3 in S and L)
SIZES: dict[str, dict[str, int]] = {
    "mini": {"scored": 1, "coord": 1},
    "hard": {"scored": 1, "coord": 1},
    "S": {"scored": 2, "coord": 3},
    "L": {"scored": 5, "coord": 3},
}


def template_number(tid: str) -> int:
    return int(tid.rsplit(".", 1)[1])


def select_size(templates: Iterable[dict[str, Any]], size: str) -> tuple[list[dict[str, Any]], list[str]]:
    """The templates of benchmark size S or L, and a list of problems (cells short of templates).

    Selection is by template number, so adding templates never changes which ones a size contains."""
    want = SIZES[size]
    picked: list[dict[str, Any]] = []
    cells: dict[tuple[str, str], list[int]] = {}
    for t in templates:
        n = template_number(t["template_id"])
        limit = want["coord"] if t["axis"] == COORD else want["scored"]
        if n <= limit:
            picked.append(t)
            cells.setdefault((t["track"], t["axis"]), []).append(n)
    problems = []
    tracks = sorted({t["track"] for t in templates})
    for track in tracks:
        for axis in (*AXES, COORD):
            limit = want["coord"] if axis == COORD else want["scored"]
            have = sorted(cells.get((track, axis), []))
            missing = [i for i in range(1, limit + 1) if i not in have]
            if missing:
                problems.append(f"{track}.{axis}: missing " + ", ".join(f".{i:02d}" for i in missing))
    return sorted(picked, key=lambda t: t["template_id"]), problems


def mirror_templates(templates: Iterable[dict[str, Any]], per_cell: int) -> set[str]:
    """Template ids that get single-user mirrors: the lowest-numbered `per_cell` per track x axis (0 = all)."""
    eligible: dict[tuple[str, str], list[str]] = {}
    for t in templates:
        if t["axis"] != COORD and t.get("mirror", {}).get("mode") != "none":
            eligible.setdefault((t["track"], t["axis"]), []).append(t["template_id"])
    out: set[str] = set()
    for ids in eligible.values():
        ids.sort(key=template_number)
        out.update(ids if per_cell <= 0 else ids[:per_cell])
    return out


@dataclass
class Plan:
    config: PlanConfig
    runs: list[RunSpec]
    aliases: list[dict[str, Any]]  # cells reported from an identical run instead of being run again

    @property
    def plan_hash(self) -> str:
        return hashlib.sha256("\n".join(sorted(r.run_id for r in self.runs)).encode()).hexdigest()[:16]

    def summary(self) -> dict[str, Any]:
        by = lambda key: dict(sorted(Counter(key(r) for r in self.runs).items()))  # noqa: E731
        return {
            "runs": len(self.runs),
            "agent_sessions": sum(r.agents for r in self.runs),
            "aliased_cells": len(self.aliases),
            "by_model": by(lambda r: r.model),
            "by_cell": by(lambda r: r.cell),
            "by_setup": by(lambda r: r.setup),
            "by_kind": by(lambda r: r.kind),
            "plan_hash": self.plan_hash,
        }


def _run_id(fields: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()[:20]


def _selected(tid: str, wanted: list[str] | None) -> bool:
    return wanted is None or any(tid == w or tid.startswith(w.rstrip(".") + ".") for w in wanted)


def _has_docs(task: dict[str, Any]) -> bool:
    return bool(task.get("docs_seed")) or any(str(x.get("type", "")).startswith("doc") for x in task["timeline"])


def cell_setups(cell: str) -> list[str]:
    if cell in (TEST_STORE, *DIAGNOSTIC_TEST_CELLS, *BASELINE_ARMS, *CONTROL_CELLS):
        return list(SETUPS)
    return runnable_setups(cell)


def plan(templates: Iterable[dict[str, Any]], cfg: PlanConfig) -> Plan:
    """Every run of the matrix, after the cuts. Deterministic: the same inputs give the same run ids."""
    for sysname in cfg.systems:
        if sysname not in (TEST_STORE, *DIAGNOSTIC_TEST_CELLS) and system_entry(sysname).runs_own_agent:
            raise ValueError(f"{sysname} runs its own agent loop; it needs the own-agent runner (not built yet) and is "
                             "reported separately, so it is not part of this matrix")
    runs: list[RunSpec] = []
    aliases: list[dict[str, Any]] = []
    cells = [(c, "memory") for c in cfg.systems] + [(b, b) for b in cfg.baselines]
    templates = [t for t in templates if _selected(t["template_id"], cfg.template_ids)]
    mirrored = mirror_templates(templates, cfg.mirrors_per_cell)
    for t in templates:
        is_coord = t["axis"] == COORD
        t_setups = list(t.get("setups", SETUPS))
        mirrors = [False] + ([True] if t["template_id"] in mirrored else [])
        for seed in cfg.seeds:
            for variant in t.get("variants", ["structured"]):
                for mirror in mirrors:
                    probe = instantiate(t, seed=seed, setup=t_setups[0], variant=variant, mirror=mirror)
                    has_docs, n_agents = _has_docs(probe), len(probe["agents"])
                    kind = "coord" if is_coord else "mirror" if mirror else "raw" if variant == "raw" else "scored"
                    for cell, arm in cells:
                        if cell == "lock_control" and not is_coord:
                            continue
                        setups = [s for s in SETUPS if s in t_setups and s in cell_setups(cell)
                                  and (not cfg.cell_setups or cell not in cfg.cell_setups or s in cfg.cell_setups[cell])]
                        if not setups:
                            continue
                        primary = setups[0]
                        base = {"template_id": t["template_id"], "seed": seed, "variant": variant, "mirror": mirror,
                                "cell": cell}
                        if kind == "mirror" and cfg.mirror_one_setup and cell in (*BASELINE_ARMS, *CONTROL_CELLS) \
                                and cell != "shared_artifacts_only":
                            continue
                        for setup in setups:
                            if kind == "mirror" and cfg.mirror_one_setup and setup != primary:
                                aliases.append({**base, "setup": setup, "same_as_setup": primary,
                                                "reason": "single-user mirror: one setup per system"})
                                continue
                            if kind == "raw" and cfg.raw_one_setup and setup != primary:
                                continue
                            if cfg.s3_docs_only and setup == "S3" and not has_docs and "S1" in setups:
                                aliases.append({**base, "setup": "S3", "same_as_setup": "S1",
                                                "reason": "no shared docs: S3 task is identical to S1"})
                                continue
                            if cfg.calib_light and cell == "no_memory" and setup == "S2" and "S1" in setups:
                                aliases.append({**base, "setup": "S2", "same_as_setup": "S1",
                                                "reason": "no_memory sees no store: S2 is identical to S1"})
                                continue
                            reps = cfg.repeats
                            if kind == "mirror" and cfg.mirror_repeats is not None:
                                reps = cfg.mirror_repeats
                            if cfg.calib_light and cell in ("oracle", "no_memory", *CONTROL_CELLS):
                                reps = 1
                            run_arm = "shared_artifacts_only" if cell == "lock_control" else arm
                            for model in cfg.models:
                                for rep in range(1, reps + 1):
                                    f = {"template_id": t["template_id"], "template_sha256": probe["template_sha256"],
                                         "seed": seed, "setup": setup, "variant": variant, "mirror": mirror,
                                         "kind": kind, "cell": cell, "arm": run_arm,
                                         "lock_control": cell == "lock_control", "model": model, "repeat": rep,
                                         "agents": n_agents, "max_turns": cfg.max_turns, "time_cap_s": cfg.time_cap_s}
                                    runs.append(RunSpec(run_id=_run_id(f), **f))
    return Plan(cfg, runs, aliases)


# ------------------------------------------------------------------------------------------------ execute


@dataclass
class ExecConfig:
    out: Path
    concurrency: dict[str, int] = field(default_factory=dict)  # model spec -> parallel runs
    default_concurrency: int = 4
    system_concurrency: int | None = None  # parallel runs per memory system (keeps server load, and latency, fixed)
    smoke: int = 5  # runs per (cell, model) that go first; a cell failing them is blocked
    smoke_max_failure: float = 0.5
    retries: int = 2  # extra attempts after a harness failure (3 attempts in all)
    reingest_per_repeat: bool = False  # True: repeats also sample the system's own ingestion variance
    order_seed: int = 0
    keep_workdirs: bool = False
    retry_failed: bool = True  # on resume, run again a run whose stored result was a harness failure
    rerun_system_errors: bool = False  # on resume, run again a run the system failed to start (e.g. after a fix)
    # facility (teammembench/v2/facility.py): resource admission, and this process's share of the cells
    gate: Any = None  # facility.ResourceGate, or None for no resource limit
    weight: Callable[[str], dict[str, float]] | None = None  # cell -> {"cpu", "memory_gb"} per agent
    cells: set[str] | None = None  # run only these cells (a worker process); None = all
    shard: str | None = None  # "i/n" when this process is worker i of n
    write_plan: bool = True  # the parent writes plan.json / plan.jsonl once; workers do not
    sandbox: str | None = None  # confinement of run_command (teammembench/v2/sandbox.py); None = detect


class SystemUnderTestError(RuntimeError):
    """Raised when the memory system itself fails to start, ingest or restore. Per the preregistration (§6) this is a
    system failure, counted as a fail and not retried; harness failures (provider, network, crash elsewhere) are."""


def _as_system_error(fn: Callable[..., Any]) -> Callable[..., Any]:
    def wrapped(*a: Any, **kw: Any) -> Any:
        try:
            return fn(*a, **kw)
        except Exception as e:  # noqa: BLE001
            from teammembench.v2.engine_shim import is_fatal_auth_error

            if is_fatal_auth_error(str(e)):
                # Expired OAuth / API auth is a harness/environment failure, never a memory system failure.
                raise
            raise SystemUnderTestError(f"{type(e).__name__}: {e}") from e
    return wrapped


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds")


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    os.replace(tmp, path)


def default_backend(cell: str, root: Path, namespace: str) -> MemoryBackendV2:
    if cell == TEST_STORE:
        return InMemoryTestStore()
    from teammembench.v2.adapters import factory

    cls = factory(cell)
    try:
        return cls(root, namespace=namespace)  # type: ignore[call-arg]
    except TypeError:
        return cls()


class Executor:
    def __init__(self, plan_: Plan, templates: Iterable[dict[str, Any]], ec: ExecConfig, *,
                 provider_factory: Callable[[str], Any] | None = None,
                 backend_factory: Callable[[str, Path, str], MemoryBackendV2] = default_backend,
                 log: Callable[[str], None] = print) -> None:
        if provider_factory is None:
            from teammembench.v2.providers import make_provider

            provider_factory = make_provider
        self.plan, self.ec, self.log = plan_, ec, log
        self.templates = {t["template_id"]: t for t in templates}
        self.provider_factory, self.backend_factory = provider_factory, backend_factory
        self.out = Path(ec.out)
        self._snap_lock = threading.Lock()
        self._snap_locks: dict[str, threading.Lock] = {}
        self._snap_ok: dict[str, Path | None] = {}
        self._sys_sems: dict[str, threading.Semaphore] = {}
        self._counter_lock = threading.Lock()
        self.counts: Counter[str] = Counter()

    # -------------------------------------------------------------- results

    def result_path(self, spec: RunSpec) -> Path:
        return self.out / "runs" / f"{spec.run_id}.json"

    def load_result(self, spec: RunSpec) -> dict[str, Any] | None:
        p = self.result_path(spec)
        try:
            b = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if b.get("schema") != RUN_SCHEMA or (b.get("matrix") or {}).get("run_id") != spec.run_id:
            return None
        return b

    def is_done(self, spec: RunSpec) -> bool:
        b = self.load_result(spec)
        if b is None:
            return False
        if self.ec.retry_failed and b.get("harness_failure"):
            return False
        return not (self.ec.rerun_system_errors and b.get("system_error"))

    # -------------------------------------------------------------- snapshots (stage 3)

    def _base_snap_key(self, cell: str, corpus_id: str, *, setup: str, variant: str, mirror: bool) -> str:
        store_mode = "S2" if setup == "S2" else "S1"
        return _run_id({"kind": "base_corpus", "corpus_id": corpus_id, "cell": cell,
                        "store_mode": store_mode, "variant": variant, "mirror": mirror})

    def base_snapshot_for(self, cell: str, corpus_id: str, *, setup: str, variant: str, mirror: bool) -> Path | None:
        key = self._base_snap_key(cell, corpus_id, setup=setup, variant=variant, mirror=mirror)
        with self._snap_lock:
            lock = self._snap_locks.setdefault(key, threading.Lock())
        with lock:
            if key in self._snap_ok:
                return self._snap_ok[key]
            d = self.out / "snapshots" / f"base-{key}"
            if (d / "meta.json").exists():
                self._snap_ok[key] = d
                return d
            from teammembench.v2.base_corpus import BASE_ROSTER, CANONICAL_AGENT, build_base_corpus
            from teammembench.v2.engine_shim import current_shim_usage, engine_scope, usage_delta

            base_items = build_base_corpus(corpus_id, setup=setup, variant=variant, mirror=mirror, agent_id="alex")
            base_people = [CANONICAL_AGENT] if mirror else [CANONICAL_AGENT, *[{**p, "key": p["id"], "agent": False} for p in BASE_ROSTER]]
            base_task = {
                "task_id": f"base.{corpus_id}.{setup}.{variant}{'.mirror' if mirror else ''}",
                "setup": setup,
                "people": base_people,
                "agents": [{"person": "alex"}],
                "timeline": base_items,
            }
            build_root = self.out / "work" / f"base-{key}"
            snap_scope = f"base-{key}"
            with engine_scope(snap_scope):
                b = self.backend_factory(cell, build_root / "store", f"base-{key[:10]}")
                try:
                    if not b.supports_snapshot:
                        self._snap_ok[key] = None
                        return None
                    u0 = current_shim_usage(snap_scope)
                    t0 = time.monotonic()
                    place_task(b, base_task)
                    ingest_s = round(time.monotonic() - t0, 3)
                    tmp = self.out / "snapshots" / f".base-{key}.tmp"
                    shutil.rmtree(tmp, ignore_errors=True)
                    t1 = time.monotonic()
                    b.snapshot(tmp / "data")
                    snapshot_s = round(time.monotonic() - t1, 3)
                    u1 = current_shim_usage(snap_scope)
                    eng_usage = usage_delta(u0, u1) if (u1 is not None and any(u1.values())) else None
                    meta: dict[str, Any] = {
                        "key": key, "corpus_id": corpus_id, "cell": cell, "setup": setup,
                        "variant": variant, "mirror": mirror, "records": len(base_items),
                        "system": b.describe(), "ingest_s": ingest_s, "snapshot_s": snapshot_s,
                        "created_at": utc_now(),
                    }
                    if eng_usage is not None:
                        meta["engine_usage"] = eng_usage
                    write_json_atomic(tmp / "meta.json", meta)
                    shutil.rmtree(d, ignore_errors=True)
                    os.replace(tmp, d)
                    self._bump("base_snapshots_built")
                finally:
                    b.teardown()
                    shutil.rmtree(build_root, ignore_errors=True)
                    gc.collect()
            self._snap_ok[key] = d
            return d

    def _snap_key(self, spec: RunSpec, task: dict[str, Any]) -> str:
        f = {"task_id": task["task_id"], "template_sha256": spec.template_sha256, "cell": spec.cell}
        if task.get("base_corpus"):
            f["base_corpus"] = task["base_corpus"]
        if self.ec.reingest_per_repeat:
            f.update(model=spec.model, repeat=spec.repeat)
        return _run_id(f)

    def snapshot_for(self, spec: RunSpec, task: dict[str, Any]) -> Path | None:
        key = self._snap_key(spec, task)
        with self._snap_lock:
            lock = self._snap_locks.setdefault(key, threading.Lock())
        with lock:
            if key in self._snap_ok:
                return self._snap_ok[key]
            d = self.out / "snapshots" / key
            if (d / "meta.json").exists():
                self._snap_ok[key] = d
                return d
            from teammembench.v2.engine_shim import current_shim_usage, engine_scope, usage_delta

            base_snap: Path | None = None
            base_corpus_id = task.get("base_corpus")
            if base_corpus_id:
                base_snap = self.base_snapshot_for(spec.cell, base_corpus_id, setup=spec.setup,
                                                   variant=spec.variant, mirror=spec.mirror)

            build_root = self.out / "work" / f"snap-{key}"
            snap_scope = f"snap-{key}"
            with engine_scope(snap_scope):
                b = self.backend_factory(spec.cell, build_root / "store", f"snap-{key[:10]}")
                try:
                    if not b.supports_snapshot:
                        self._snap_ok[key] = None
                        return None
                    u0 = current_shim_usage(snap_scope)
                    t0 = time.monotonic()
                    if base_snap is not None:
                        b.restore(base_snap / "data", task, task_stores(task))
                        place_task(b, task, skip_base=True)
                    else:
                        place_task(b, task)
                    ingest_s = round(time.monotonic() - t0, 3)
                    tmp = self.out / "snapshots" / f".{key}.tmp"
                    shutil.rmtree(tmp, ignore_errors=True)
                    t1 = time.monotonic()
                    b.snapshot(tmp / "data")  # lazy indexers (graphrag, qmd) build their index here
                    snapshot_s = round(time.monotonic() - t1, 3)
                    u1 = current_shim_usage(snap_scope)
                    sys_desc = b.describe()
                    eng_usage = usage_delta(u0, u1) if (u1 is not None and any(u1.values())) else None
                    meta: dict[str, Any] = {"key": key, "task_id": task["task_id"], "cell": spec.cell,
                                            "system": sys_desc, "ingest_s": ingest_s,
                                            "snapshot_s": snapshot_s, "created_at": utc_now()}
                    if base_snap is not None:
                        meta["base_snapshot"] = base_snap.name
                    if eng_usage is not None:
                        meta["engine_usage"] = eng_usage
                    write_json_atomic(tmp / "meta.json", meta)
                    shutil.rmtree(d, ignore_errors=True)
                    os.replace(tmp, d)
                    self._bump("snapshots_built")
                finally:
                    b.teardown()
                    shutil.rmtree(build_root, ignore_errors=True)
                    gc.collect()
            self._snap_ok[key] = d
            return d

    # -------------------------------------------------------------- one run (stages 2, 4, 5)

    def _bump(self, k: str, n: int = 1) -> None:
        with self._counter_lock:
            self.counts[k] += n

    def _sem(self, cell: str) -> threading.Semaphore | None:
        if self.ec.system_concurrency is None or cell in (*BASELINE_ARMS, *CONTROL_CELLS):
            return None
        with self._counter_lock:
            return self._sys_sems.setdefault(cell, threading.Semaphore(self.ec.system_concurrency))

    def run_one(self, spec: RunSpec, order_index: int, smoke: bool) -> dict[str, Any]:
        from teammembench.v2.runner import run_task

        t = self.templates[spec.template_id]
        sem = self._sem(spec.cell)
        bundle: dict[str, Any] = {}
        attempt = 0
        if sem:
            sem.acquire()
        held = (0.0, 0.0)
        if self.ec.gate is not None:
            w = self.ec.weight(spec.cell) if self.ec.weight else {"cpu": 0.25, "memory_gb": 0.3}
            held = (w["cpu"] * spec.agents, w["memory_gb"] * spec.agents)
            self.ec.gate.acquire(*held)
        try:
            for attempt in range(1, self.ec.retries + 2):
                task = instantiate(t, seed=spec.seed, setup=spec.setup, variant=spec.variant, mirror=spec.mirror)
                work = self.out / "work" / f"{spec.run_id}-a{attempt}"
                shutil.rmtree(work, ignore_errors=True)
                started, t0 = utc_now(), time.monotonic()
                snap_key = None
                try:
                    factory = placer = None
                    if spec.arm == "memory":
                        snap = _as_system_error(self.snapshot_for)(spec, task)
                        snap_key = snap.name if snap else None
                        ns = f"{spec.run_id[:12]}-a{attempt}"
                        factory = _as_system_error(lambda: self.backend_factory(spec.cell, work / "store", ns))
                        placer = _as_system_error(
                            (lambda b, tk: b.restore(snap / "data", tk, task_stores(tk))) if snap is not None
                            else place_task)
                    providers = {a["person"]: self.provider_factory(spec.model) for a in task["agents"]}
                    bundle = run_task(task, arm=spec.arm, workdir=work / "run", providers=providers,
                                      backend_factory=factory, lock_control=spec.lock_control,
                                      max_turns=spec.max_turns, time_cap_s=spec.time_cap_s, placer=placer,
                                      sandbox=self.ec.sandbox)
                except SystemUnderTestError as e:
                    bundle = {"schema": RUN_SCHEMA, "task_id": task["task_id"], "arm": spec.arm,
                              "verdict": {"outcome": "fail", "reason": "system error"}, "harness_failure": False,
                              "system_error": f"{e}\n{traceback.format_exc(limit=8)}"}
                except Exception:  # noqa: BLE001 - recorded as a harness failure, never as the system's fail
                    bundle = {"schema": RUN_SCHEMA, "task_id": task["task_id"], "arm": spec.arm,
                              "verdict": {"outcome": "error"}, "harness_failure": True,
                              "error": traceback.format_exc(limit=8)}
                bundle["matrix"] = {"run_id": spec.run_id, "spec": asdict(spec), "plan_hash": self.plan.plan_hash,
                                    "attempt": attempt, "started_at": started, "ended_at": utc_now(),
                                    "wall_s": round(time.monotonic() - t0, 3), "order_index": order_index,
                                    "smoke": smoke, "snapshot": snap_key}
                if snap_key:
                    try:
                        smeta = json.loads((self.out / "snapshots" / snap_key / "meta.json").read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        smeta = None
                    if isinstance(smeta, dict):
                        timings = bundle.setdefault("timings", {})
                        timings["snapshot_ingest_s"] = smeta.get("ingest_s")
                        timings["snapshot_build_s"] = smeta.get("snapshot_s")
                        if isinstance(smeta.get("engine_usage"), dict):
                            from teammembench.v2.engine_shim import add_usage

                            eu = bundle.setdefault("engine_usage", {})
                            eu["snapshot_ingest"] = smeta["engine_usage"]
                            eu["total_with_snapshot"] = add_usage(smeta["engine_usage"], eu.get("session"))
                if not self.ec.keep_workdirs:
                    shutil.rmtree(work, ignore_errors=True)
                if not bundle.get("harness_failure"):
                    break
                self._bump("harness_failure_attempts")
        finally:
            if self.ec.gate is not None:
                self.ec.gate.release(*held)
            if sem:
                sem.release()
            gc.collect()
        write_json_atomic(self.result_path(spec), bundle)
        self._bump("ran")
        if bundle.get("harness_failure"):
            self._bump("harness_failures")
        if bundle.get("system_error"):
            self._bump("system_errors")
        return bundle

    # -------------------------------------------------------------- the whole matrix

    def _ordered(self, runs: list[RunSpec]) -> list[RunSpec]:
        """Shuffled within each model, so no system runs entirely at one time of day; models are interleaved."""
        rng = random.Random(self.ec.order_seed)
        per_model: dict[str, list[RunSpec]] = {}
        for r in sorted(runs, key=lambda r: r.run_id):
            per_model.setdefault(r.model, []).append(r)
        for lst in per_model.values():
            rng.shuffle(lst)
        out: list[RunSpec] = []
        while any(per_model.values()):
            for m in sorted(per_model):
                if per_model[m]:
                    out.append(per_model[m].pop(0))
        return out

    def _run_batch(self, batch: list[tuple[int, RunSpec, bool]]) -> None:
        pools = {m: ThreadPoolExecutor(max_workers=self.ec.concurrency.get(m, self.ec.default_concurrency),
                                       thread_name_prefix=f"run-{m}") for m in {s.model for _, s, _ in batch}}
        try:
            futs = {pools[s.model].submit(self.run_one, s, i, smoke): s for i, s, smoke in batch}
            for f in as_completed(futs):
                s = futs[f]
                b = f.result()
                self.log(f"[{self.counts['ran']}/{self._total}] {s.cell} {s.setup} {s.kind} {s.template_id} "
                         f"{s.model} r{s.repeat}: {b.get('verdict', {}).get('outcome')}"
                         f"{' HARNESS FAILURE' if b.get('harness_failure') else ''}"
                         f"{' SYSTEM ERROR' if b.get('system_error') else ''}")
        finally:
            for p in pools.values():
                p.shutdown(wait=True)

    def write_plan_files(self) -> None:
        self.out.mkdir(parents=True, exist_ok=True)
        write_json_atomic(self.out / "plan.json", {"schema": PLAN_SCHEMA, "config": asdict(self.plan.config),
                                                   "summary": self.plan.summary(),
                                                   "aliases": self.plan.aliases})
        tmp = self.out / ".plan.jsonl.tmp"
        with tmp.open("w", encoding="utf-8") as fh:
            for r in self.plan.runs:
                fh.write(json.dumps(asdict(r)) + "\n")
        os.replace(tmp, self.out / "plan.jsonl")

    def execute(self) -> dict[str, Any]:
        self.out.mkdir(parents=True, exist_ok=True)
        if self.ec.write_plan:
            self.write_plan_files()
        runs = self.plan.runs if self.ec.cells is None else [r for r in self.plan.runs if r.cell in self.ec.cells]
        ordered = self._ordered(runs)
        pending = [(i, s) for i, s in enumerate(ordered) if not self.is_done(s)]
        self.counts["already_done"] = len(ordered) - len(pending)
        self._total = len(pending)

        seen: Counter[tuple[str, str]] = Counter()
        smoke_ids: set[str] = set()
        for _, s in enumerate(ordered):
            if seen[(s.cell, s.model)] < self.ec.smoke:
                seen[(s.cell, s.model)] += 1
                smoke_ids.add(s.run_id)
        smoke = [(i, s, True) for i, s in pending if s.run_id in smoke_ids]
        self._run_batch(smoke)

        blocked = set()
        for key in {(s.cell, s.model) for s in ordered}:
            res = [self.load_result(s) for s in ordered if s.run_id in smoke_ids and (s.cell, s.model) == key]
            res = [b for b in res if b is not None]
            bad = sum(bool(b.get("harness_failure") or b.get("system_error")) for b in res)
            if res and bad / len(res) > self.ec.smoke_max_failure:
                blocked.add(key)
                self.log(f"BLOCKED {key[0]} on {key[1]}: {bad}/{len(res)} smoke runs failed to start or hit harness "
                         "failures; fix and resume (with --rerun-system-errors if the system itself failed)")
        rest = [(i, s, False) for i, s in pending if s.run_id not in smoke_ids and (s.cell, s.model) not in blocked]
        self.counts["skipped_blocked"] = sum(1 for i, s in pending
                                             if s.run_id not in smoke_ids and (s.cell, s.model) in blocked)
        self._run_batch(rest)
        summary = {"plan_hash": self.plan.plan_hash, "planned": len(ordered), **dict(self.counts),
                   "blocked": sorted(f"{c} on {m}" for c, m in blocked), "finished_at": utc_now()}
        if self.ec.gate is not None:
            summary["peak_parallel_runs"] = self.ec.gate.peak_active
        if self.ec.shard:
            summary["shard"], summary["cells"] = self.ec.shard, sorted(self.ec.cells or [])
            write_json_atomic(self.out / "shards" / f"summary-{self.ec.shard.replace('/', 'of')}.json", summary)
        else:
            write_json_atomic(self.out / "summary.json", summary)
        return summary


def run_matrix(templates: list[dict[str, Any]], pc: PlanConfig, ec: ExecConfig, **kw: Any) -> dict[str, Any]:
    p = plan(templates, pc)
    return Executor(p, templates, ec, **kw).execute()

