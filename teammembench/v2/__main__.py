"""TeamMemBench v2 command line.

    python -m teammembench.v2 lint [v2/templates]
    python -m teammembench.v2 calibrate [v2/templates] [--json out.json]
    python -m teammembench.v2 solve-check [v2/templates] [--solvers v2/solvers] [--template ID] [--seeds 1,2,3]
    python -m teammembench.v2 tasks [v2/templates] [--template ID] [--seed 1] [--dump DIR]
    python -m teammembench.v2 run --template ID --setup S1 --variant structured --arm oracle \
        --provider anthropic:<model> [--seed 1] [--mirror] [--lock-control] [--max-turns 40] [--time-cap 120] --out DIR

`--arm memory` needs a real adapter (Phase 2); until then `--arm memory` uses the in-memory test store, which is a
harness check and never a scored system.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from teammembench.v2 import calibrate, lint
from teammembench.v2.contract import SETUPS
from teammembench.v2.templates import COORD, instantiate, load_templates


def _memory_factory(system: str):
    if system == "test-store":
        from teammembench.v2.arms import InMemoryTestStore

        return InMemoryTestStore
    from teammembench.v2.adapters import factory

    return factory(system)


def _resolve_root(root: str, size: str | None = None) -> str:
    if root != "v2/templates":
        return root
    if size == "hard":
        return "v2/templates_hard"
    if size == "diagnostic":
        return "v2/templates_v2_1_diagnostic"
    return root


def _tasks(ns: argparse.Namespace) -> int:
    root_dir = _resolve_root(ns.root, getattr(ns, "size", None))
    templates = load_templates(root_dir)
    if ns.template:
        templates = [t for t in templates if t["template_id"] == ns.template]
    n = 0
    for t in templates:
        for s in t.get("setups", SETUPS):
            for v in t.get("variants", ["structured"]):
                mirrors = [False] + ([True] if t["axis"] != COORD and t.get("mirror", {}).get("mode") != "none" else [])
                for m in mirrors:
                    task = instantiate(t, seed=ns.seed, setup=s, variant=v, mirror=m)
                    n += 1
                    if ns.dump:
                        out = Path(ns.dump) / f"{task['task_id']}.json"
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_text(json.dumps(task, indent=2, ensure_ascii=False), encoding="utf-8")
                    else:
                        print(task["task_id"])
    print(f"{n} tasks", file=sys.stderr)
    return 0


def _run(ns: argparse.Namespace) -> int:
    from teammembench.v2.providers import make_provider
    from teammembench.v2.runner import run_task

    t = next((t for t in load_templates(ns.root) if t["template_id"] == ns.template), None)
    if t is None:
        print(f"no template {ns.template}", file=sys.stderr)
        return 2
    task = instantiate(t, seed=ns.seed, setup=ns.setup, variant=ns.variant, mirror=ns.mirror)
    provider = make_provider(ns.provider)
    out = Path(ns.out)
    bundle = run_task(task, arm=ns.arm, workdir=out / "work", providers=provider,
                      backend_factory=(_memory_factory(ns.system) if ns.arm == "memory" else None),
                      lock_control=ns.lock_control, max_turns=ns.max_turns, time_cap_s=ns.time_cap)
    (out / "bundle.json").write_text(json.dumps(bundle, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"task_id": bundle["task_id"], "outcome": bundle["verdict"]["outcome"]}))
    return 0


def _csv(s: str | None) -> list[str]:
    return [x.strip() for x in (s or "").split(",") if x.strip()]


def _matrix(ns: argparse.Namespace) -> int:
    from teammembench.v2.matrix import ExecConfig, Executor, PlanConfig, plan

    root_dir = _resolve_root(ns.root, ns.size)
    templates = load_templates(root_dir)
    if ns.hidden_dir:
        templates += load_templates(ns.hidden_dir)
    if ns.size not in ("all", "diagnostic"):
        from teammembench.v2.matrix import select_size

        templates, problems = select_size(templates, ns.size)
        for pr in problems:
            print(f"size {ns.size}: {pr}", file=sys.stderr)
        if problems and not ns.allow_incomplete:
            print(f"size {ns.size} is incomplete ({len(problems)} cells short); add templates, pass --hidden-dir for "
                  "the hidden set, or --allow-incomplete", file=sys.stderr)
            return 2
    systems = _csv(ns.systems)
    if systems == ["all"]:
        from teammembench.v2.contract import benchmark_agent_systems

        systems = benchmark_agent_systems()  # own-agent entries (letta_code_memfs) are run and reported separately
    pc = PlanConfig(systems=systems, models=_csv(ns.models), repeats=ns.repeats,
                    seeds=[int(x) for x in _csv(ns.seeds)], baselines=_csv(ns.baselines),
                    template_ids=_csv(ns.templates) or None, max_turns=ns.max_turns, time_cap_s=ns.time_cap,
                    s3_docs_only=not ns.no_s3_docs_only, mirror_one_setup=not ns.no_mirror_one_setup,
                    calib_light=not ns.no_calib_light, raw_one_setup=not ns.no_raw_one_setup,
                    mirror_repeats=ns.mirror_repeats, mirrors_per_cell=ns.mirrors_per_cell,
                    cell_setups=_cell_setups(ns.cell_setups))
    p = plan(templates, pc)
    print(json.dumps(p.summary(), indent=2))
    if ns.plan_only:
        return 0
    if not ns.out:
        print("--out is required to run", file=sys.stderr)
        return 2
    from teammembench.v2 import facility as fac_mod
    from teammembench.v2 import sandbox as sbx

    sandbox_mode = sbx.detect() if ns.sandbox == "auto" else ns.sandbox
    if sandbox_mode == "none" and not ns.allow_unsandboxed:
        print("no sandbox for the agents' run_command on this machine (Linux: install bubblewrap; macOS: sandbox-exec "
              "is built in). Without one, agents can read other runs' files and the benchmark's templates. Check with "
              "`python -m teammembench.v2 sandbox-check`; pass --allow-unsandboxed only for dry or test runs.",
              file=sys.stderr)
        return 2

    fac = fac_mod.load(ns.facility, cpus=ns.cpus, memory_gb=ns.memory_gb, processes=ns.processes,
                       threads_per_run=ns.threads_per_run)
    for item in ns.concurrency:
        model, _, n = item.rpartition("=")
        fac.model_concurrency[model] = int(n)
    if ns.default_concurrency is not None:
        fac.default_model_concurrency = ns.default_concurrency
    costs = fac_mod.cell_costs(p.runs, fac)
    workers = fac.processes or fac_mod.auto_processes(fac.usable_cpus, len(costs))
    workers = max(1, min(workers, len(costs) or 1))
    cell_python = dict(fac.cell_python)
    for item in ns.cell_python:
        cell, _, py = item.partition("=")
        cell_python[cell.strip()] = py.strip()
    shards, worker_python = fac_mod.assign_shards_python(costs, workers, cell_python)
    workers = max(shards.values(), default=0) + 1
    os.environ.update(fac.thread_env())

    def exec_config(cells: set[str] | None, shard: str | None, n_workers: int) -> ExecConfig:
        cpu, mem = fac.worker_budget(n_workers, cells or costs.keys())
        models = {r.model for r in p.runs}
        return ExecConfig(out=Path(ns.out), concurrency={m: fac.per_worker_model_concurrency(m, n_workers) for m in models},
                          default_concurrency=fac.default_model_concurrency,
                          system_concurrency=ns.system_concurrency, smoke=ns.smoke, retries=ns.retries,
                          reingest_per_repeat=ns.reingest_per_repeat, order_seed=ns.order_seed,
                          keep_workdirs=ns.keep_workdirs, retry_failed=not ns.no_retry_failed,
                          rerun_system_errors=ns.rerun_system_errors,
                          gate=fac_mod.ResourceGate(cpu, mem), weight=fac.weight, cells=cells, shard=shard,
                          write_plan=shard is None, sandbox=sandbox_mode)

    if ns.shard:  # a worker process started by the parent below
        i, n = (int(x) for x in ns.shard.split("/"))
        if n != workers:
            print(f"shard count mismatch: parent said {n}, this process computed {workers}", file=sys.stderr)
            return 2
        cells = {c for c, k in shards.items() if k == i}
        summary = Executor(p, templates, exec_config(cells, ns.shard, n)).execute()
        print(json.dumps(summary, indent=2))
        return 1 if summary.get("blocked") else 0

    print(json.dumps({"facility": fac.describe(), "workers": workers,
                      "cells_per_worker": {i: sorted(c for c, k in shards.items() if k == i) for i in range(workers)}},
                     indent=2))
    if workers == 1 and not worker_python:
        summary = Executor(p, templates, exec_config(None, None, 1)).execute()
        print(json.dumps(summary, indent=2))
        return 1 if summary.get("blocked") else 0
    return _run_workers(ns, p, templates, workers, fac, worker_python)


def _run_workers(ns: argparse.Namespace, p, templates, workers: int, fac,  # noqa: ANN001
                 worker_python: dict[int, str] | None = None) -> int:
    """Start one worker process per shard, show progress, merge their summaries."""
    import subprocess
    import time

    from teammembench.v2.matrix import Executor, ExecConfig, utc_now, write_json_atomic

    out = Path(ns.out)
    Executor(p, templates, ExecConfig(out=out)).write_plan_files()
    (out / "logs").mkdir(parents=True, exist_ok=True)
    (out / "shards").mkdir(parents=True, exist_ok=True)
    argv = [a for a in ns.argv if a != "--plan-only"]
    env = {**os.environ, **fac.thread_env(), "PYTHONUNBUFFERED": "1"}
    procs = []
    for i in range(workers):
        log = (out / "logs" / f"worker-{i}.log").open("a", encoding="utf-8")
        py = (worker_python or {}).get(i, sys.executable)  # a cell with its own environment (--cell-python)
        cmd = [py, "-m", "teammembench.v2", *argv, "--shard", f"{i}/{workers}"]
        procs.append((subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env=env), log))
    total = len(p.runs)
    ids = {r.run_id for r in p.runs}
    last = -1
    try:
        while any(pr.poll() is None for pr, _ in procs):
            time.sleep(ns.progress_every)
            done = sum(1 for f in (out / "runs").glob("*.json") if f.stem in ids) if (out / "runs").exists() else 0
            if done != last:
                running = sum(pr.poll() is None for pr, _ in procs)
                print(f"[{utc_now()}] {done}/{total} runs have results; {running}/{workers} workers running", flush=True)
                last = done
    except KeyboardInterrupt:
        for pr, _ in procs:
            pr.terminate()
        raise
    finally:
        for _, log in procs:
            log.close()
    subs = []
    for i in range(workers):
        f = out / "shards" / f"summary-{i}of{workers}.json"
        subs.append(json.loads(f.read_text()) if f.exists() else {"shard": f"{i}/{workers}", "missing": True})
    codes = [pr.returncode for pr, _ in procs]
    merged: dict = {"plan_hash": p.plan_hash, "planned": len(p.runs), "workers": workers, "worker_exit_codes": codes,
                    "blocked": sorted(b for s in subs for b in s.get("blocked", [])), "finished_at": utc_now()}
    for s in subs:
        for k, v in s.items():
            if isinstance(v, int) and k not in ("planned",):
                merged[k] = merged.get(k, 0) + v
    merged["shards"] = subs
    write_json_atomic(out / "summary.json", merged)
    print(json.dumps({k: v for k, v in merged.items() if k != "shards"}, indent=2))
    if any(c != 0 for c in codes):
        print("a worker exited with an error: see " + str(out / "logs"), file=sys.stderr)
    return 1 if merged["blocked"] or any(c not in (0, 1) for c in codes) else 0


def _cell_setups(spec: str | None) -> dict[str, list[str]] | None:
    """`chroma=S2,flat_md_rg=S3+S1` -> {"chroma": ["S2"], "flat_md_rg": ["S3", "S1"]}"""
    if not spec:
        return None
    out: dict[str, list[str]] = {}
    for item in _csv(spec):
        cell, _, setups = item.partition("=")
        out[cell.strip()] = [x.strip() for x in setups.split("+") if x.strip()]
    return out


def _solve_check(ns: argparse.Namespace) -> int:
    import os

    from teammembench.v2.solved import solve_check

    root_dir = _resolve_root(ns.root, getattr(ns, "size", None))
    templates = load_templates(root_dir)
    if ns.template:
        pre = [x.strip() for x in ns.template.split(",") if x.strip()]
        templates = [t for t in templates if any(t["template_id"] == x or t["template_id"].startswith(x) for x in pre)]
    procs = ns.processes or max(1, (os.cpu_count() or 2) - 1)
    r = solve_check(templates, ns.solvers, seeds=[int(x) for x in ns.seeds.split(",")], processes=procs)
    for u in r["unexpected"]:
        want = "pass" if u["expect_pass"] else "fail"
        print(f"UNEXPECTED {u['task_id']} {u['label']}: expected {want}, got {u['outcome']}  {u['detail']}")
    for f, err in r["load_errors"].items():
        print(f"SOLVER FILE ERROR {f}: {err}")
    if r["missing_solvers"]:
        print(f"no solver for {len(r['missing_solvers'])} templates: {', '.join(r['missing_solvers'])}")
    print(f"{r['templates_checked']} templates, {r['graded']} end states graded, {len(r['unexpected'])} unexpected")
    if ns.json:
        Path(ns.json).write_text(json.dumps(r, indent=2), encoding="utf-8")
    bad = bool(r["unexpected"]) or bool(r["load_errors"]) or (ns.require_all and bool(r["missing_solvers"]))
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    from teammembench.v2.engine_shim import ensure_localhost_no_proxy

    ensure_localhost_no_proxy()
    p = argparse.ArgumentParser(prog="python -m teammembench.v2")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("lint")
    a.add_argument("root", nargs="?", default="v2/templates")
    a = sub.add_parser("calibrate")
    a.add_argument("root", nargs="?", default="v2/templates")
    a.add_argument("--json")
    a = sub.add_parser("tasks")
    a.add_argument("root", nargs="?", default="v2/templates")
    a.add_argument("--template")
    a.add_argument("--seed", type=int, default=1)
    a.add_argument("--dump")
    a = sub.add_parser("sandbox-check", help="probe the run_command sandbox on this machine")
    a.add_argument("--mode", default=None, choices=["bwrap", "sandbox-exec", "none"])
    a = sub.add_parser("hidden", help="encrypt, decrypt or verify the hidden test set (see teammembench/v2/hidden.py)")
    a.add_argument("action", choices=["encrypt", "decrypt", "verify"])
    a = sub.add_parser("facility", help="print the CPUs, memory, workers and weights a matrix run would use")
    a.add_argument("--facility", default="auto")
    a.add_argument("--cpus", type=int, default=None)
    a.add_argument("--memory-gb", type=float, default=None)
    a.add_argument("--processes", type=int, default=None)
    a.add_argument("--threads-per-run", type=int, default=None)
    a.add_argument("--cells", type=int, default=20, help="cells the run would have (for the auto worker count)")
    a = sub.add_parser("solve-check", help="reference solutions must pass, plausible wrong end states must fail")
    a.add_argument("root", nargs="?", default="v2/templates")
    a.add_argument("--solvers", default="v2/solvers")
    a.add_argument("--template", default=None, help="comma-separated template ids or prefixes")
    a.add_argument("--seeds", default="1,2,3")
    a.add_argument("--processes", type=int, default=0, help="worker processes (default: the facility's CPU count)")
    a.add_argument("--require-all", action="store_true", help="fail if any template has no solver")
    a.add_argument("--json", default=None)
    a = sub.add_parser("run")
    a.add_argument("--root", default="v2/templates")
    a.add_argument("--template", required=True)
    a.add_argument("--setup", choices=SETUPS, required=True)
    a.add_argument("--variant", default="structured", choices=["structured", "raw"])
    a.add_argument("--arm", default="oracle", choices=["memory", "oracle", "shared_artifacts_only", "no_memory"])
    a.add_argument("--system", default="test-store", help="memory arm: chroma, flat_md_rg, harness_auto_md, or test-store (harness test double)")
    a.add_argument("--provider", required=True, help="vendor:model, e.g. anthropic:<model-id>")
    a.add_argument("--seed", type=int, default=1)
    a.add_argument("--mirror", action="store_true")
    a.add_argument("--lock-control", action="store_true")
    a.add_argument("--max-turns", type=int, default=40)
    a.add_argument("--time-cap", type=float, default=None)
    a.add_argument("--out", required=True)
    a = sub.add_parser("matrix", help="plan and run the full matrix as a pipeline (see v2/RUNNING.md)")
    a.add_argument("--root", default="v2/templates")
    a.add_argument("--systems", default="", help="comma-separated memory systems, e.g. chroma; `all` for every confirmed system (plan only until adapters exist)")
    a.add_argument("--models", required=True, help="comma-separated vendor:model specs")
    a.add_argument("--repeats", type=int, default=2)
    a.add_argument("--mirror-repeats", type=int, default=None)
    a.add_argument("--mirrors-per-cell", type=int, default=1,
                   help="single-user mirrors for the N lowest-numbered templates per track x axis; 0 = all")
    a.add_argument("--size", choices=["mini", "hard", "diagnostic", "S", "L", "all"], default="all",
                   help="mini: .01 + COORD .01; hard: v2-Hard suite (v2/templates_hard); "
                        "diagnostic: v2.1 ontology & governance slices (v2/templates_v2_1_diagnostic); "
                        "S: .01-.02 + COORD .01-.03; L: .01-.05 (needs --hidden-dir) + COORD .01-.03; all: every template")
    a.add_argument("--hidden-dir", default=None, help="folder of decrypted hidden templates (see v2/hidden/README.md)")
    a.add_argument("--allow-incomplete", action="store_true", help="run a size even if some cells are short")
    a.add_argument("--cell-python", action="append", default=[], metavar="CELL=PYTHON",
                   help="run this cell in its own worker with this interpreter (a venv for a system whose pinned "
                        "dependencies conflict, e.g. graphrag=.venv-graphrag/bin/python); repeatable")
    a.add_argument("--cell-setups", default=None, metavar="CELL=S1[+S2],...",
                   help="run these cells only in these setups, e.g. harness_auto_md=S1,chroma=S2,flat_md_rg=S3")
    a.add_argument("--seeds", default="1", help="comma-separated template seeds")
    a.add_argument("--baselines", default="no_memory,shared_artifacts_only,oracle,lock_control",
                   help="comma-separated; empty for none")
    a.add_argument("--templates", default=None, help="comma-separated template ids or prefixes (default: all)")
    for cut in ("s3-docs-only", "mirror-one-setup", "calib-light", "raw-one-setup"):
        a.add_argument(f"--no-{cut}", action="store_true", help=f"switch off the {cut} cut")
    a.add_argument("--max-turns", type=int, default=40)
    a.add_argument("--time-cap", type=float, default=None)
    a.add_argument("--plan-only", action="store_true", help="print the run count and stop; spends nothing")
    a.add_argument("--out", default=None, help="result folder (required unless --plan-only)")
    a.add_argument("--concurrency", action="append", default=[], metavar="MODEL=N",
                   help="parallel runs for one model; repeatable")
    a.add_argument("--default-concurrency", type=int, default=None,
                   help="total parallel runs per model when not given by --concurrency (default: the facility's, 8)")
    a.add_argument("--facility", default="auto", help="auto (detect CPUs and memory) or a TOML file; see "
                   "v2/facility.example.toml")
    a.add_argument("--cpus", type=int, default=None, help="override the facility's CPU count")
    a.add_argument("--memory-gb", type=float, default=None, help="override the facility's memory")
    a.add_argument("--processes", type=int, default=None, help="worker processes (default: facility; auto = about "
                   "one per two usable cores, at most one per cell)")
    a.add_argument("--threads-per-run", type=int, default=None, help="library thread pool size per worker")
    a.add_argument("--progress-every", type=float, default=30.0, help="seconds between progress lines")
    a.add_argument("--shard", default=None, help=argparse.SUPPRESS)
    a.add_argument("--sandbox", default="auto", choices=["auto", "bwrap", "sandbox-exec", "none"],
                   help="confinement of the agents' run_command (see teammembench/v2/sandbox.py)")
    a.add_argument("--allow-unsandboxed", action="store_true", help="run even when no sandbox is available")
    a.add_argument("--system-concurrency", type=int, default=None, help="parallel runs per memory system")
    a.add_argument("--smoke", type=int, default=5)
    a.add_argument("--retries", type=int, default=2)
    a.add_argument("--reingest-per-repeat", action="store_true")
    a.add_argument("--order-seed", type=int, default=0)
    a.add_argument("--keep-workdirs", action="store_true")
    a.add_argument("--no-retry-failed", action="store_true", help="on resume, keep stored harness failures")
    a.add_argument("--rerun-system-errors", action="store_true", help="on resume, run again runs whose system failed to start")
    a = sub.add_parser("judge", help="stage 6: answer the judge checks in a matrix output folder")
    a.add_argument("--out", required=True)
    a.add_argument("--judge", required=True, metavar="VENDOR:MODEL", help="a vendor no agent or extractor uses (D3)")
    a.add_argument("--concurrency", type=int, default=4)
    a.add_argument("--sample", type=int, default=0, metavar="N", help="also write N judged items for human labels")
    a.add_argument("--agreement", default=None, metavar="LABELS.jsonl", help="report agreement with human labels and stop")
    a = sub.add_parser("aggregate", help="stage 7: tables and hypotheses from a matrix output folder")
    a.add_argument("--out", required=True)
    a.add_argument("--judge", default=None, metavar="VENDOR:MODEL", help="the judge used in stage 6, if any")
    a.add_argument("--boot", type=int, default=10_000, help="bootstrap resamples")
    a.add_argument("--seed", type=int, default=0)
    ns = p.parse_args(argv)
    ns.argv = list(sys.argv[1:] if argv is None else argv)
    if ns.cmd == "matrix":
        return _matrix(ns)
    if ns.cmd == "judge":
        from teammembench.v2 import judge

        if ns.agreement:
            print(json.dumps(judge.agreement(Path(ns.out), Path(ns.agreement))))
            return 0
        c = judge.run_judge(Path(ns.out), ns.judge, concurrency=ns.concurrency)
        if ns.sample:
            print(f"sample for human labels: {judge.sample_for_labels(Path(ns.out), ns.judge, n=ns.sample)}")
        return 0 if c["undecided"] == 0 else 1
    if ns.cmd == "aggregate":
        from teammembench.v2.aggregate import run_aggregate

        agg = run_aggregate(Path(ns.out), judge_spec=ns.judge, boot=ns.boot, seed=ns.seed)
        print(f"run outcomes: {agg['counts']}")
        print(f"wrote {Path(ns.out) / 'aggregate.json'} and {Path(ns.out) / 'report.md'}")
        return 0
    if ns.cmd == "sandbox-check":
        from teammembench.v2 import sandbox as sbx

        r = sbx.check(ns.mode)
        print(json.dumps(r, indent=2))
        return 0 if r["ok"] else 1
    if ns.cmd == "hidden":
        from teammembench.v2 import hidden

        return hidden.main([ns.action])
    if ns.cmd == "facility":
        from teammembench.v2 import facility as fm

        f = fm.load(ns.facility, cpus=ns.cpus, memory_gb=ns.memory_gb, processes=ns.processes,
                    threads_per_run=ns.threads_per_run)
        workers = f.processes or fm.auto_processes(f.usable_cpus, ns.cells)
        cpu, mem = f.worker_budget(workers)
        print(json.dumps({**f.describe(), "workers_for_%d_cells" % ns.cells: workers,
                          "per_worker_budget": {"cpu": round(cpu, 2), "memory_gb": round(mem, 2)},
                          "weights": {c: f.weight(c) for c in sorted(set(fm.DEFAULT_WEIGHTS) | set(f.weights))},
                          "thread_env": f.thread_env()}, indent=2))
        return 0
    if ns.cmd == "solve-check":
        return _solve_check(ns)
    if ns.cmd == "lint":
        return lint.main([ns.root])
    if ns.cmd == "calibrate":
        return calibrate.main([ns.root] + (["--json", ns.json] if ns.json else []))
    if ns.cmd == "tasks":
        return _tasks(ns)
    return _run(ns)


if __name__ == "__main__":
    sys.exit(main())
