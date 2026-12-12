"""Facility: detection, the resource gate, deterministic sharding, and a multi-process matrix run."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import time

from teammembench.v2 import facility as fm

ROOT = Path(__file__).resolve().parents[1]


def test_detect_and_load(tmp_path):
    assert fm.detect_cpus() >= 1 and fm.detect_memory_gb() > 0
    f = fm.load("auto", cpus=12, memory_gb=64)
    assert (f.cpus, f.memory_gb, f.usable_cpus, f.usable_memory_gb) == (12, 64, 11, 60)
    assert fm.auto_processes(f.usable_cpus, 20) == 5 and fm.auto_processes(f.usable_cpus, 2) == 2
    toml = tmp_path / "f.toml"
    toml.write_text('[machine]\ncpus = 8\nmemory_gb = 32\n[parallel]\nprocesses = 3\nmodel_concurrency = 6\n'
                    '[models]\n"x:a" = 9\n[systems.chroma]\ncpu = 2.5\nservice_memory_gb = 1.5\n')
    g = fm.load(str(toml))
    assert (g.cpus, g.processes, g.model_total("x:a"), g.model_total("y:b")) == (8, 3, 9, 6)
    assert g.weight("chroma") == {"cpu": 2.5, "memory_gb": 1.0} and g.service_gb("chroma") == 1.5
    assert g.per_worker_model_concurrency("x:a", 3) == 3
    example = fm.load(str(ROOT / "v2" / "facility.example.toml"), cpus=12, memory_gb=64)
    assert example.reserve_memory_gb == 6 and example.weight("qmd")["memory_gb"] == 3.0


def test_gate_limits_concurrency_and_never_deadlocks():
    gate = fm.ResourceGate(cpu=2.0, memory_gb=100)
    active, peak, lock = [0], [0], threading.Lock()

    def run(w):
        gate.acquire(w, 0.1)
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        time.sleep(0.02)
        with lock:
            active[0] -= 1
        gate.release(w, 0.1)

    ts = [threading.Thread(target=run, args=(1.0,)) for _ in range(8)] + [threading.Thread(target=run, args=(5.0,))]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=10)
    assert not any(t.is_alive() for t in ts)  # the oversize run still ran, alone
    assert peak[0] <= 2


def test_sharding_is_deterministic_and_balanced():
    costs = {"a": 10.0, "b": 9.0, "c": 5.0, "d": 4.0, "e": 1.0}
    s1, s2 = fm.assign_shards(costs, 2), fm.assign_shards(dict(reversed(costs.items())), 2)
    assert s1 == s2 and set(s1) == set(costs)
    loads = [sum(c for k, c in costs.items() if s1[k] == i) for i in range(2)]
    assert abs(loads[0] - loads[1]) <= 3


def test_multiprocess_matrix_matches_single_process(tmp_path):
    args = ["--models", "dry:a", "--systems", "test-store,flat_md_rg", "--templates",
            "coding.X1.01,coding.COORD.01", "--repeats", "1", "--smoke", "1", "--progress-every", "0.5"]

    def go(out, procs):
        r = subprocess.run([sys.executable, "-m", "teammembench.v2", "matrix", *args, "--out", str(out),
                            "--processes", str(procs)], cwd=ROOT, capture_output=True, text=True, timeout=300)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        return json.loads((out / "summary.json").read_text())

    one, many = go(tmp_path / "one", 1), go(tmp_path / "many", 3)
    assert one["plan_hash"] == many["plan_hash"] and one["ran"] == many["ran"] == one["planned"]
    assert many["workers"] == 3 and many["worker_exit_codes"] == [0, 0, 0]
    assert sorted(p.name for p in (tmp_path / "one" / "runs").iterdir()) == \
        sorted(p.name for p in (tmp_path / "many" / "runs").iterdir())


def test_cells_with_their_own_interpreter_get_dedicated_workers():
    from teammembench.v2.facility import assign_shards_python

    costs = {"chroma": 4.0, "mem0": 3.0, "graphrag": 2.0, "oracle": 1.0}
    shards, pythons = assign_shards_python(costs, 3, {"graphrag": "/venv/bin/python", "absent": "/x/python"})
    assert pythons == {2: "/venv/bin/python"}
    assert shards["graphrag"] == 2 and {shards[c] for c in ("chroma", "mem0", "oracle")} <= {0, 1}
    assert assign_shards_python(costs, 3, {"graphrag": "/venv/bin/python"}) == (shards, pythons)  # deterministic
    only, py = assign_shards_python({"graphrag": 1.0}, 4, {"graphrag": "/v/python"})
    assert only == {"graphrag": 0} and py == {0: "/v/python"}
