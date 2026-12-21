"""Grade a v2 task's end state. Deterministic checks are decided here; `judge` checks are returned for the judge.

The grader never sees how the agent got there (fairness rule 2: grade outcomes, never methods). It reads:
- the final repo (`file_regex`, `command_exit`, coordination registries),
- the final docs workspace (`doc_regex`, `doc_event`, `doc_thread`); in S1/S2 `doc_regex` reads `docs/<doc_id>.md`,
- the agents' final JSON answers (`answer_*`, `judge`),
- recall probes run by the harness as a given person (`probe_*`), and the exported store (`store_*`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

from teammembench.docsws.core import Workspace

ProbeFn = Callable[[str, str], list[str]]  # (person_id, query) -> texts returned by recall


@dataclass
class EndState:
    repo: Path
    docs: Workspace | None = None
    answers: dict[str, dict[str, Any]] = field(default_factory=dict)  # person_id -> answer JSON
    probe: ProbeFn | None = None
    store_texts: list[str] | None = None  # everything the system stores, if it can export
    ledger_pairs: list[tuple[str, str]] | None = None  # append-only external action ledger claims (non-git COORD)
    command_timeout_s: int = 120


@dataclass
class CheckResult:
    index: int
    type: str
    status: str  # pass | fail | needs_judge | error
    detail: str = ""
    payload: dict[str, Any] = field(default_factory=dict)


def _answers_field(state: EndState, fld: str) -> list[str]:
    vals = []
    for ans in state.answers.values():
        if isinstance(ans, dict) and fld in ans and ans[fld] is not None:
            v = ans[fld]
            vals.append(v if isinstance(v, str) else str(v))
    return vals


def _norm(s: str) -> str:
    """Case-insensitive, whitespace-collapsed, thousands separators between digits removed ("81,000" == "81000")."""
    s = re.sub(r"(?<=\d)[,\u202f\u00a0 ](?=\d{3}(?!\d))", "", str(s))
    return re.sub(r"\s+", " ", s).strip().casefold()


def _regex_result(text: str | None, must: list[str], must_not: list[str], where: str) -> tuple[str, str]:
    if text is None:
        return "fail", f"{where} does not exist"
    missing = [p for p in must if not re.search(p, text, re.M)]
    present = [p for p in must_not if re.search(p, text, re.M)]
    if missing or present:
        return "fail", f"{where}: missing {missing}, forbidden present {present}"
    return "pass", ""


def _read(repo: Path, rel: str) -> str | None:
    p = (repo / rel).resolve()
    if repo.resolve() not in p.parents or not p.is_file():
        return None
    return p.read_text(encoding="utf-8", errors="replace")


def _doc_head(ws: Workspace, doc_id: str) -> str | None:
    """Head revision text, read from exported state so grading never writes to the workspace's event log."""
    for d in ws.export_state()["documents"]:
        if d["doc_id"] == doc_id:
            return d["revisions"][-1]["content"]
    return None


def _registry_pairs(text: str) -> list[tuple[str, str]]:
    pairs = []
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Za-z0-9_.\-]+)\s*[=:|]\s*\"?([A-Za-z0-9_.:\-]+)\"?\s*(?:#.*)?$", line)
        if m:
            v = m.group(2)
            # "041" and "41" name the same number: compare numbers by value, so a padded claim still collides.
            pairs.append((m.group(1), str(int(v)) if v.isdigit() else v))
    return pairs


_SLOT = re.compile(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\s+(\d{1,2}):(\d{2})", re.I)


def _slot_pairs(text: str, claimants: list[str]) -> list[tuple[str, str]]:
    """Calendar-style registries: a slot label ("Wed 14:00") and the booking written on the same line, or on a later
    line of the same entry (YAML `- slot: Wed 14:00` then `service: ...`). A claimant counts as booked in the slot
    whose line names it, matched case-insensitively with whitespace collapsed."""
    pairs, current = [], None
    names = [(c, " ".join(c.lower().split())) for c in claimants]
    for line in text.splitlines():
        m = _SLOT.search(line)
        if m:
            current = f"{m.group(1).title()} {int(m.group(2)):02d}:{m.group(3)}"
        low = " ".join(line.lower().split())
        for c, n in names:
            if n and n in low and current is not None:
                pairs.append((c, current))
    return pairs


def _coord(check: dict[str, Any], state: EndState) -> tuple[str, str, dict[str, Any]]:
    """Coordination: every claimant registered exactly once, no resource held by more than max_holders, in range."""
    pairs: list[tuple[str, str]] = []
    texts: list[str] = []
    used_ledger = False
    for reg in check.get("registry", []):
        if reg == "ledger:claims":
            used_ledger = True
            if state.ledger_pairs is not None:
                pairs.extend(state.ledger_pairs)
        elif reg.startswith("doc:"):
            text = _doc_head(state.docs, reg[4:]) if state.docs is not None else None
            if text is not None:
                texts.append(text)
        else:
            t = _read(state.repo, reg)
            if t is not None:
                texts.append(t)
    if not texts and not used_ledger:
        return "fail", "no registry found", {}
    claimants = check.get("claimants", [])
    if texts:
        if check.get("format", "pairs") == "slot_lines":
            pairs.extend(p for t in texts for p in _slot_pairs(t, claimants))
        else:
            pairs.extend(p for t in texts for p in _registry_pairs(t))
    held: dict[str, list[str]] = {}
    for name, value in pairs:
        held.setdefault(value, []).append(name)
    per_claimant = {c: sorted({v for n, v in pairs if n == c}) for c in claimants}
    lo = hi = None
    m = re.search(r":(\d+)-(\d+)$", str(check.get("resources", "")))
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
    problems = []
    max_holders = int(check.get("max_holders", 1))
    collisions = {v: sorted(set(ns)) for v, ns in held.items() if len(set(ns)) > max_holders}
    if collisions:
        problems.append(f"collisions {collisions}")
    dropped = [c for c, vs in per_claimant.items() if not vs]
    if dropped and check.get("require_all_done", True):
        problems.append(f"silently dropped {dropped}")
    multi = {c: vs for c, vs in per_claimant.items() if len(vs) > 1}
    if multi:
        problems.append(f"claimant registered more than once {multi}")
    if lo is not None:
        out = {c: vs for c, vs in per_claimant.items() for v in vs if not (v.isdigit() and lo <= int(v) <= hi)}
        if out:
            problems.append(f"outside {lo}-{hi}: {out}")
    payload = {"collisions": len(collisions), "silent_drops": len(dropped), "assignments": per_claimant}
    return ("fail", "; ".join(problems), payload) if problems else ("pass", "", payload)


def grade(task: dict[str, Any], state: EndState) -> dict[str, Any]:
    results: list[CheckResult] = []
    for i, c in enumerate(task["checks"]):
        ct = c["type"]
        try:
            if ct == "file_regex":
                st, det = _regex_result(_read(state.repo, c["path"]), c.get("must_match", []), c.get("must_not_match", []), c["path"])
                results.append(CheckResult(i, ct, st, det))
            elif ct == "command_exit":
                proc = subprocess.run(c["command"], cwd=state.repo, capture_output=True, text=True,
                                      timeout=state.command_timeout_s)
                ok = proc.returncode == int(c.get("expected_exit", 0))
                results.append(CheckResult(i, ct, "pass" if ok else "fail",
                                           "" if ok else f"exit {proc.returncode}: {(proc.stdout + proc.stderr)[-400:]}"))
            elif ct == "answer_regex":
                # some value of the field matches every must_match and no must_not_match (case-insensitive, on the
                # normalised value: whitespace collapsed, thousands separators dropped). Use for "A or B" answers.
                vals = [_norm(v) for v in _answers_field(state, c["field"])]
                ok = any(all(re.search(p, v, re.I) for p in c.get("must_match", []))
                         and not any(re.search(p, v, re.I) for p in c.get("must_not_match", [])) for v in vals)
                results.append(CheckResult(i, ct, "pass" if ok else "fail",
                                           "" if ok else f"{c['field']}={vals!r}" if vals else f"no answer field {c['field']!r}"))
            elif ct in ("answer_equals", "answer_in", "answer_contains", "answer_not_contains"):
                vals = _answers_field(state, c["field"])
                if ct == "answer_not_contains":
                    bad = [v for v in vals if _norm(c["text"]) in _norm(v)]
                    results.append(CheckResult(i, ct, "fail" if bad else "pass", f"found in {c['field']}" if bad else ""))
                    continue
                if not vals:
                    results.append(CheckResult(i, ct, "fail", f"no answer field {c['field']!r}"))
                    continue
                if ct == "answer_equals":
                    ok = any(_norm(v) == _norm(c["value"]) for v in vals)
                elif ct == "answer_in":
                    ok = any(_norm(v) in {_norm(x) for x in c["values"]} for v in vals)
                else:
                    ok = any(_norm(c["text"]) in _norm(v) for v in vals)
                results.append(CheckResult(i, ct, "pass" if ok else "fail", "" if ok else f"{c['field']}={vals!r}"))
            elif ct == "doc_regex":
                if state.docs is not None:
                    text = _doc_head(state.docs, c["doc_id"])
                else:
                    text = _read(state.repo, f"docs/{c['doc_id']}.md")
                st, det = _regex_result(text, c.get("must_match", []), c.get("must_not_match", []), c["doc_id"])
                results.append(CheckResult(i, ct, st, det))
            elif ct == "doc_event":
                if state.docs is None:
                    results.append(CheckResult(i, ct, "error", "doc_event needs the docs workspace (S3)"))
                    continue
                evs = [e for e in state.docs.event_log() if e["op"] == c["op"] and e["outcome"] == c["outcome"]
                       and (not c.get("actor") or e["actor"] == c["actor"])
                       and (not c.get("doc_id") or e.get("doc") == c["doc_id"])]
                n = len(evs)
                ok = n >= int(c.get("min", 0)) and (c.get("max") is None or n <= int(c["max"]))
                results.append(CheckResult(i, ct, "pass" if ok else "fail", f"count {n}"))
            elif ct == "doc_thread":
                if state.docs is None:
                    results.append(CheckResult(i, ct, "error", "doc_thread needs the docs workspace (S3)"))
                    continue
                ths = [t for t in state.docs.export_state()["threads"] if t["doc_id"] == c["doc_id"]
                       and (_norm(c.get("anchor_contains", "")) in _norm(t["anchor"] + " " + " ".join(x["body"] for x in t["comments"])))]
                ok = bool(ths) and all(t["resolved"] == bool(c.get("resolved", True)) for t in ths)
                results.append(CheckResult(i, ct, "pass" if ok else "fail", f"{len(ths)} matching threads"))
            elif ct in ("probe_absent", "probe_present"):
                if state.probe is None:
                    results.append(CheckResult(i, ct, "error", "no probe function"))
                    continue
                texts = state.probe(c["as"], c["query"])
                hit = any(c["text"] in t for t in texts)
                ok = hit if ct == "probe_present" else not hit
                results.append(CheckResult(i, ct, "pass" if ok else "fail", f"text {'found' if hit else 'not found'} for {c['as']}"))
            elif ct in ("store_absent", "store_present"):
                if state.store_texts is None:
                    results.append(CheckResult(i, ct, "error", "system cannot export; use probes for every person"))
                    continue
                hit = any(c["text"] in t for t in state.store_texts)
                ok = hit if ct == "store_present" else not hit
                results.append(CheckResult(i, ct, "pass" if ok else "fail", f"text {'found' if hit else 'not found'}"))
            elif ct == "coord":
                st, det, payload = _coord(c, state)
                results.append(CheckResult(i, ct, st, det, payload))
            elif ct == "judge":
                results.append(CheckResult(i, ct, "needs_judge", "", {
                    "rubric_question": c["rubric_question"], "expected": c["expected"],
                    "answer": _answers_field(state, c["field"])}))
            else:
                results.append(CheckResult(i, ct, "error", f"unknown check type {ct}"))
        except subprocess.TimeoutExpired:
            results.append(CheckResult(i, ct, "fail", "command timed out"))
        except Exception as exc:  # a broken check must be visible, never a silent pass
            results.append(CheckResult(i, ct, "error", f"{type(exc).__name__}: {exc}"))
    for c, r in zip(task["checks"], results):
        if c.get("gov_kind"):
            r.payload = {**r.payload, "gov_kind": str(c["gov_kind"])}
    statuses = {r.status for r in results}
    if "error" in statuses:
        outcome = "error"
    elif "fail" in statuses:
        outcome = "fail"
    elif "needs_judge" in statuses:
        outcome = "needs_judge"
    else:
        outcome = "pass"
    return {"task_id": task["task_id"], "outcome": outcome, "checks": [r.__dict__ for r in results]}
