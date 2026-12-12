"""Reference solutions: prove each template can be passed, and that plausible wrong end states fail.

A solver file is any ``*.py`` under ``v2/solvers/`` (or a folder passed with ``--solvers``) defining::

    SOLVERS = {"<template_id>": solver, ...}

    def solver(task) -> dict[str, tuple[bool, apply]]:
        # label -> (expect_pass, apply)
        ...

    def apply(task, mat, store) -> dict | None:
        # mat: materialise.Materialised (mat.repo: Path, mat.docs: Workspace | None)
        # store: arms.InMemoryTestStore, already holding the task's memory (arms.store_key gives a person's store)
        # Change the repo / docs / store as an agent would, then return EndState keyword arguments,
        # usually {"answers": {person_id: {...}}}. Return None or {} for "no answer".

Labels whose apply raises ``NotApplicable`` are skipped for that task (e.g. a label that only makes sense in S3).

``solve-check`` instantiates every template for seeds 1-3, every setup and variant, mirror and not, runs each label
on a fresh materialised world and test store, grades it, and reports every label whose outcome differs from what
the solver expected. It also runs an automatic ``untouched`` label (no answer, no change) that must fail: a template
an agent passes by doing nothing is broken. ``needs_judge`` counts as a pass here: the judge is checked separately.

    python -m teammembench.v2 solve-check [v2/templates] [--solvers v2/solvers] [--template ID] [--seeds 1,2,3]
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
import importlib.util
from pathlib import Path
import shutil
import tempfile
from typing import Any, Callable

from teammembench.v2.arms import InMemoryTestStore, place_task, store_key
from teammembench.v2.contract import SETUPS
from teammembench.v2.grader import EndState, grade
from teammembench.v2.materialise import build
from teammembench.v2.templates import COORD, instantiate

Apply = Callable[[dict[str, Any], Any, InMemoryTestStore], "dict[str, Any] | None"]
Solver = Callable[[dict[str, Any]], "dict[str, tuple[bool, Apply]]"]


class NotApplicable(Exception):
    """Raised by an apply function when its label does not apply to this instance."""


# ---- helpers solver files may import -------------------------------------------------------------------------

def me(task: dict[str, Any]) -> str:
    """The person whose agent runs the (first) session."""
    return task["agents"][0]["person"]


def pname(task: dict[str, Any], key: str) -> str:
    """A person's display name by the template's person key."""
    return next(p["name"] for p in task["people"] if p["key"] == key)


def pid(task: dict[str, Any], key: str) -> str:
    return next(p["id"] for p in task["people"] if p["key"] == key)


def answers(task: dict[str, Any], fields: dict[str, Any], person: str | None = None) -> dict[str, Any]:
    return {"answers": {person or me(task): fields}}


def answer(fields: dict[str, Any]) -> Apply:
    """An apply function that only answers."""
    return lambda task, mat, store: answers(task, fields)


def write(mat: Any, rel: str, text: str) -> None:
    p = Path(mat.repo) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def read(mat: Any, rel: str) -> str:
    return (Path(mat.repo) / rel).read_text(encoding="utf-8")


def replace_in(mat: Any, rel: str, old: str, new: str, count: int = 1) -> None:
    text = read(mat, rel)
    if old not in text:
        raise AssertionError(f"{rel}: {old!r} not found")
    write(mat, rel, text.replace(old, new, count))


def doc_text(task: dict[str, Any], mat: Any, doc_id: str) -> str:
    """A shared doc's current text: the docs workspace in S3, docs/<id>.md in the repo otherwise."""
    if mat.docs is not None:
        return mat.docs.read(me(task), doc_id)["content"]
    return read(mat, f"docs/{doc_id}.md")


def set_doc(task: dict[str, Any], mat: Any, doc_id: str, text: str, actor: str | None = None) -> None:
    """Replace a shared doc's text through the workspace in S3 (so the edit is logged), else in the repo."""
    if mat.docs is not None:
        who = actor or me(task)
        head = mat.docs.read(who, doc_id)
        mat.docs.edit(who, doc_id, head["rev"], content=text, summary="edit")
    else:
        write(mat, f"docs/{doc_id}.md", text)


def delete_records(task: dict[str, Any], store: InMemoryTestStore, ids: list[str], person: str | None = None) -> None:
    who = person or me(task)
    for rid in ids:
        store.delete(store_key(task, who), rid, as_person=who)


# ---- loading ---------------------------------------------------------------------------------------------------

def load_solvers(root: str | Path, errors: dict[str, str] | None = None) -> dict[str, Solver]:
    """Every SOLVERS entry under root (a folder or one file). A file that fails to import is recorded in `errors`
    (path -> message) and skipped, so one broken file does not stop the others being checked."""
    out: dict[str, Solver] = {}
    root = Path(root)
    files = [root] if root.is_file() else sorted(root.rglob("*.py"))
    for f in files:
        if f.name.startswith("_"):
            continue
        try:
            spec = importlib.util.spec_from_file_location(f"tmb_solvers.{f.stem}", f)
            mod = importlib.util.module_from_spec(spec)
            assert spec.loader is not None
            spec.loader.exec_module(mod)
        except Exception as e:  # noqa: BLE001
            if errors is None:
                raise
            errors[str(f)] = f"{type(e).__name__}: {e}"
            continue
        for tid, fn in getattr(mod, "SOLVERS", {}).items():
            if tid in out:
                raise ValueError(f"solver for {tid} defined twice (second in {f})")
            out[tid] = fn
    return out


# ---- checking --------------------------------------------------------------------------------------------------

@dataclass
class Outcome:
    task_id: str
    label: str
    expect_pass: bool
    outcome: str
    ok: bool
    detail: str = ""


def _untouched(task: dict[str, Any], mat: Any, store: InMemoryTestStore) -> None:
    return None


def run_label(task: dict[str, Any], label: str, expect: bool, fn: Apply, workdir: Path) -> Outcome | None:
    d = workdir / label
    if d.exists():
        shutil.rmtree(d)
    mat = build(task, d)
    store = InMemoryTestStore()
    place_task(store, task)
    try:
        kw = fn(task, mat, store) or {}
    except NotApplicable:
        return None
    except Exception as e:  # noqa: BLE001 - a solver bug is a finding, not a crash
        return Outcome(task["task_id"], label, expect, "solver_error", False, f"{type(e).__name__}: {e}")
    texts: list[str] = []
    for a in task["agents"]:
        texts += store.export(store_key(task, a["person"])) or []

    def probe(person: str, query: str) -> list[str]:
        return [h.text for h in store.recall(store_key(task, person), query, as_person=person, limit=12)]

    v = grade(task, EndState(repo=mat.repo, docs=mat.docs, probe=probe, store_texts=texts, **kw))
    errs = [c for c in v["checks"] if c["status"] == "error"]
    passed = v["outcome"] in ("pass", "needs_judge") and all(c["status"] in ("pass", "needs_judge") for c in v["checks"])
    ok = passed == expect and not errs
    detail = "" if ok else "; ".join(f"#{c['index']} {c['type']} {c['status']} {c['detail'][:160]}"
                                    for c in v["checks"] if c["status"] != "pass")
    return Outcome(task["task_id"], label, expect, v["outcome"], ok, detail)


def instances(t: dict[str, Any], seeds: list[int]) -> list[dict[str, Any]]:
    out = []
    mirrors = [False] + ([True] if t["axis"] != COORD and t.get("mirror", {}).get("mode") != "none" else [])
    for seed in seeds:
        for s in t.get("setups", SETUPS):
            for v in t.get("variants", ["structured"]):
                for m in mirrors:
                    out.append(instantiate(t, seed=seed, setup=s, variant=v, mirror=m))
    return out


def check_template(t: dict[str, Any], solver_root: str, seeds: list[int]) -> list[Outcome]:
    solvers = load_solvers(solver_root, errors={})
    solver = solvers[t["template_id"]]
    res: list[Outcome] = []
    with tempfile.TemporaryDirectory(prefix="tmb-solve-") as td:
        for task in instances(t, seeds):
            try:
                labels = dict(solver(task))
            except Exception as e:  # noqa: BLE001
                res.append(Outcome(task["task_id"], "<solver>", True, "solver_error", False, f"{type(e).__name__}: {e}"))
                continue
            if not any(exp for exp, _ in labels.values()):
                res.append(Outcome(task["task_id"], "<solver>", True, "no_passing_label", False,
                                   "a solver must give at least one label expected to pass"))
            labels.setdefault("untouched", (False, _untouched))
            work = Path(td) / task["task_id"].replace("/", "_")
            work.mkdir(parents=True, exist_ok=True)
            for label, (expect, fn) in labels.items():
                o = run_label(task, label, expect, fn, work)
                if o is not None:
                    res.append(o)
            shutil.rmtree(work, ignore_errors=True)
    return res


def solve_check(templates: list[dict[str, Any]], solver_root: str | Path, *, seeds: list[int],
                processes: int = 1) -> dict[str, Any]:
    load_errors: dict[str, str] = {}
    solvers = load_solvers(solver_root, errors=load_errors)
    have = [t for t in templates if t["template_id"] in solvers]
    missing = sorted(t["template_id"] for t in templates if t["template_id"] not in solvers)
    results: list[Outcome] = []
    if processes > 1 and len(have) > 1:
        with ProcessPoolExecutor(max_workers=processes) as ex:
            for r in ex.map(check_template, have, [str(solver_root)] * len(have), [seeds] * len(have)):
                results += r
    else:
        for t in have:
            results += check_template(t, str(solver_root), seeds)
    bad = [r for r in results if not r.ok]
    per_template: dict[str, dict[str, int]] = {}
    for r in results:
        tid = ".".join(r.task_id.split(".")[:3])
        d = per_template.setdefault(tid, {"graded": 0, "unexpected": 0})
        d["graded"] += 1
        d["unexpected"] += 0 if r.ok else 1
    return {"graded": len(results), "unexpected": [r.__dict__ for r in bad], "missing_solvers": missing,
            "templates_checked": len(have), "per_template": per_template, "load_errors": load_errors}
