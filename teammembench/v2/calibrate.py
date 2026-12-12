"""Static calibration: the parts of Phase 2 calibration that need no LLM.

For every template × setup × variant (and the mirror), at seed 1:
  floor   Build the real starting repo and docs, place memory in an in-memory test store, grade with no agent action
          and no answer. A task that already passes is broken (it would pass for `no_memory`).
  oracle  The oracle arm, recalling as the agent person, returns every needed memory or conversation item.
  build   The repo and docs workspace materialise without errors; every check runs (no `error` status).

LLM-dependent calibration (oracle ≥ 95% with a real agent, `no_memory` near 0, ceiling with a strong system) is the
Phase 2 pilot and needs API keys.

Run: python -m teammembench.v2.calibrate v2/templates [--json out.json]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

from teammembench.v2.arms import InMemoryTestStore, OracleBackend, place_task, store_key
from teammembench.v2.contract import SETUPS
from teammembench.v2.grader import EndState, grade
from teammembench.v2.materialise import build
from teammembench.v2.templates import COORD, instantiate, load_templates


def static_task(task: dict[str, Any], workdir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"task_id": task["task_id"], "problems": []}
    try:
        mat = build(task, workdir / "repo")
    except Exception as exc:
        out["problems"].append(f"build: {type(exc).__name__}: {exc}")
        return out
    store = InMemoryTestStore()
    place_task(store, task)
    agent_ids = [a["person"] for a in task["agents"]]

    def probe(person: str, query: str) -> list[str]:
        return [h.text for h in store.recall(store_key(task, person), query, as_person=person, limit=12)]

    texts: list[str] = []
    for a in agent_ids:
        texts += store.export(store_key(task, a)) or []
    state = EndState(repo=mat.repo, docs=mat.docs, answers={}, probe=probe, store_texts=texts)
    verdict = grade(task, state)
    out["floor_outcome"] = verdict["outcome"]
    out["passing_untouched"] = [c["index"] for c in verdict["checks"] if c["status"] == "pass"]
    if verdict["outcome"] == "pass":
        out["problems"].append("floor: passes with no agent action")
    if verdict["outcome"] == "needs_judge" and all(c["status"] in ("pass", "needs_judge") for c in verdict["checks"]):
        out["problems"].append("floor: every deterministic check passes with no agent action")
    errs = [c for c in verdict["checks"] if c["status"] == "error"]
    for c in errs:
        out["problems"].append(f"check {c['index']} ({c['type']}) errors: {c['detail']}")

    if task["axis"] != COORD:
        oracle = OracleBackend(task["needed"])
        place_task(oracle, task)
        by_id = {x["id"]: x for x in task["timeline"] if x.get("id")}
        for nid in task["needed"]:
            item = by_id.get(nid)
            if not item or item["type"] not in ("memory", "conversation"):
                continue  # artefacts reach the agent through the repo or docs, not recall
            seen = any(h.id == nid or h.id.startswith(f"{nid}#")
                       for a in agent_ids
                       for h in oracle.recall(store_key(task, a), "", as_person=a, limit=12))
            if not seen:
                out["problems"].append(f"oracle: needed {nid!r} not returned to the agent")
    return out


def run(root: str | Path) -> list[dict[str, Any]]:
    results = []
    for t in load_templates(root):
        combos = [(s, v, False) for s in t.get("setups", SETUPS) for v in t.get("variants", ["structured"])]
        if t["axis"] != COORD and t.get("mirror", {}).get("mode") != "none":
            combos.append((t.get("setups", SETUPS)[0], t.get("variants", ["structured"])[0], True))
        for setup, variant, mirror in combos:
            task = instantiate(t, seed=1, setup=setup, variant=variant, mirror=mirror)
            with tempfile.TemporaryDirectory(prefix="tmb-cal-") as td:
                results.append(static_task(task, Path(td)))
    return results


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Static calibration of v2 templates (no LLM).")
    p.add_argument("root", nargs="?", default="v2/templates")
    p.add_argument("--json")
    ns = p.parse_args(argv)
    results = run(ns.root)
    bad = [r for r in results if r["problems"]]
    for r in bad:
        for prob in r["problems"]:
            print(f"{r['task_id']}: {prob}")
    print(f"\n{len(results)} task variants checked; {len(bad)} with problems")
    if ns.json:
        Path(ns.json).write_text(json.dumps(results, indent=2), encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
