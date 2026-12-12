"""TeamMemBench v2 command line.

    python -m teammembench.v2 lint [v2/templates]
    python -m teammembench.v2 calibrate [v2/templates] [--json out.json]
    python -m teammembench.v2 tasks [v2/templates] [--template ID] [--seed 1] [--dump DIR]
    python -m teammembench.v2 run --template ID --setup S1 --variant structured --arm oracle \
        --provider anthropic:<model> [--seed 1] [--mirror] [--lock-control] [--max-turns 40] [--time-cap 120] --out DIR

`--arm memory` needs a real adapter (Phase 2); until then `--arm memory` uses the in-memory test store, which is a
harness check and never a scored system.
"""

from __future__ import annotations

import argparse
import json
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


def _tasks(ns: argparse.Namespace) -> int:
    templates = load_templates(ns.root)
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


def main(argv: list[str] | None = None) -> int:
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
    a = sub.add_parser("run")
    a.add_argument("--root", default="v2/templates")
    a.add_argument("--template", required=True)
    a.add_argument("--setup", choices=SETUPS, required=True)
    a.add_argument("--variant", default="structured", choices=["structured", "raw"])
    a.add_argument("--arm", default="oracle", choices=["memory", "oracle", "shared_artifacts_only", "no_memory"])
    a.add_argument("--system", default="test-store", help="memory arm: chroma, or test-store (harness test double)")
    a.add_argument("--provider", required=True, help="vendor:model, e.g. anthropic:<model-id>")
    a.add_argument("--seed", type=int, default=1)
    a.add_argument("--mirror", action="store_true")
    a.add_argument("--lock-control", action="store_true")
    a.add_argument("--max-turns", type=int, default=40)
    a.add_argument("--time-cap", type=float, default=None)
    a.add_argument("--out", required=True)
    ns = p.parse_args(argv)
    if ns.cmd == "lint":
        return lint.main([ns.root])
    if ns.cmd == "calibrate":
        return calibrate.main([ns.root] + (["--json", ns.json] if ns.json else []))
    if ns.cmd == "tasks":
        return _tasks(ns)
    return _run(ns)


if __name__ == "__main__":
    sys.exit(main())
