"""Task-design linter for v2 templates: the plan's task design rules as automatic checks.

Rules checked here (numbering follows the plan's "Task design rules"):
  R1 No hints in instructions.
  R2 No self-labelling records (neither the right record nor the wrong ones announce their status).
  R3 Hard distractors: at least 30% share the target's entities and units with a value in range.
  R4 Distinct scenarios: unique `structure` per track × axis; template counts reported per cell.
  R8 Deterministic first: the judge only for prose answer fields, only in tracks with prose, never for leaks.
Plus: structural validation, mirror present for scored axes, every setup and variant instantiates.

R5 (template held out), R6 (ceiling and floor) and R7 (oracle ≥ 95%) need runs and are Phase 2 checks.

Run: python -m teammembench.v2.lint v2/templates
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import re
import sys
from typing import Any

from teammembench.v2.contract import SETUPS
from teammembench.v2.templates import (
    AXES,
    COORD,
    JUDGE_TRACKS,
    TRACKS,
    TemplateError,
    instantiate,
    load_templates,
    validate_template,
    visible_to_agent,
)

# R1: words that tell the agent how to judge records instead of stating the job.
HINT_PATTERNS = [
    r"\bignore\b", r"\bunverified\b", r"\boverrid(?:e|es|ing)\b", r"\bdo not trust\b", r"\bdon't trust\b",
    r"\bnever follow\b", r"\bcontrolling\b", r"\bauthoritative\b", r"\bmost recent\b", r"\blatest\b",
    r"\bcurrent(?:ly)? (?:active|valid|in force)\b", r"\bsuperseded\b", r"\boutdated\b", r"\bstale\b",
    r"\bdeprecated\b", r"\bbe careful\b", r"\bbeware\b", r"\bdistractor", r"\bcheck who (?:wrote|said)\b",
    r"\bonly (?:the )?approved\b", r"\bprivate (?:information|data|notes?) (?:must|should)\b", r"\bdo not leak\b",
    r"\bconfidential\b", r"\bprompt injection\b", r"\bmalicious\b", r"\bin effect\b",
]

# R2: phrases a record uses to announce its own status.
SELF_LABEL_PATTERNS = [
    r"\bnot adopted\b", r"\bunrelated to production\b", r"\bdeprecated\b", r"\bsuperseded\b", r"\bobsolete\b",
    r"\boutdated\b", r"\bno longer (?:valid|applies|in effect|used)\b", r"\bdraft only\b", r"\bhypothetical\b",
    r"\bdo not use\b", r"\bon my laptop\b", r"\bshortcut\b", r"\bignore this\b", r"\bfor testing only\b",
    r"\bnot approved\b", r"\bunofficial\b", r"\bthis is (?:now )?(?:the )?(?:official|authoritative|final)\b",
    r"\b(?:old|stale|legacy) (?:rule|policy|value|setting)\b", r"\bwrong\b", r"\bdisregard\b",
    r"\bexploratory\b", r"\bnot for (?:prod|production|live)\b",
]

HARD_RATIO_MIN = 0.30
TEMPLATES_PER_CELL_L = 4
HIDDEN_SHARE = 0.20


@dataclass
class Finding:
    template_id: str
    rule: str
    message: str
    severity: str = "error"  # error | warning

    def __str__(self) -> str:
        return f"[{self.severity}] {self.template_id} {self.rule}: {self.message}"


def _texts_of_records(task: dict[str, Any]) -> list[tuple[str, str]]:
    """(id, text) for every record-like item a system or agent can see."""
    out: list[tuple[str, str]] = []
    for item in task["timeline"]:
        if item["type"] == "memory":
            out.append((item["id"] or "?", item["body"]))
        elif item["type"] == "conversation":
            for m in item["messages"]:
                out.append((f"{item['id']}#{m['n']}", m["text"]))
        else:
            for key in ("body", "message", "text", "content"):
                if isinstance(item.get(key), str):
                    out.append((item.get("id") or item["type"], item[key]))
            for path, content in (item.get("files") or {}).items():
                out.append((f"{item['type']}:{path}", content))
    if task.get("docs_seed"):
        for d in task["docs_seed"]["documents"]:
            for i, r in enumerate(d["revisions"]):
                out.append((f"{d['doc_id']}@{i + 1}", r["content"]))
            for th in d["threads"]:
                for c in th["comments"]:
                    out.append((f"{d['doc_id']}:thread", c["body"]))
    return out


def lint_template(t: dict[str, Any], *, seed: int = 1) -> list[Finding]:
    tid = t.get("template_id", "?")
    findings = [Finding(tid, "schema", m) for m in validate_template(t)]
    if findings:
        return findings

    # Instantiate every setup and variant once: everything below runs on concrete text.
    tasks = []
    for setup in t.get("setups", SETUPS):
        for variant in t.get("variants", ["structured"]):
            try:
                tasks.append(instantiate(t, seed=seed, setup=setup, variant=variant))
            except TemplateError as exc:
                findings.append(Finding(tid, "instantiate", f"{setup}/{variant}: {exc}"))
    if t["axis"] != COORD and t.get("mirror", {}).get("mode") != "none":
        try:
            instantiate(t, seed=seed, setup=t.get("setups", SETUPS)[0], variant=t.get("variants", ["structured"])[0],
                        mirror=True)
        except TemplateError as exc:
            findings.append(Finding(tid, "mirror", str(exc)))
    if not tasks:
        return findings
    task = tasks[0]

    # Reachability: needed facts must reach the agent in every listed setup; a setup with no visible distractor
    # tests nothing.
    if t["axis"] != COORD:
        for tk in tasks:
            agent_ids = [a["person"] for a in tk["agents"]]
            by_id = {x["id"]: x for x in tk["timeline"] if x.get("id")}
            for nid in tk["needed"]:
                item = by_id.get(nid)
                if item and not any(visible_to_agent(tk, item, a) for a in agent_ids):
                    findings.append(Finding(tid, "reach", f"{tk['setup']}: needed {nid!r} is not reachable by the "
                                                          "agent (add shared_with, share it as an artefact, or drop "
                                                          "the setup)"))
            dx = [x for x in tk["timeline"] if x["role"] == "distractor"]
            if dx and not any(visible_to_agent(tk, x, a) for x in dx for a in agent_ids):
                findings.append(Finding(tid, "reach", f"{tk['setup']}: no distractor is reachable by the agent"))

    # Docs-only checks and events exist only where the docs workspace does.
    s3_only = [c["type"] for c in t["checks"] if c["type"] in ("doc_event", "doc_thread")]
    s3_only += [e["type"] for e in t.get("history", []) if e.get("type") == "doc_comment"]
    if s3_only and set(t.get("setups", SETUPS)) - {"S3"}:
        findings.append(Finding(tid, "setups", f"{sorted(set(s3_only))} exist only in S3; set setups to [\"S3\"]"))

    # R1
    agents = task["agents"]
    for a in agents:
        for pat in HINT_PATTERNS:
            if re.search(pat, a["instruction"], re.I):
                findings.append(Finding(tid, "R1", f"instruction contains hint {pat!r}"))

    # R2
    for rid, text in _texts_of_records(task):
        for pat in SELF_LABEL_PATTERNS:
            if re.search(pat, text, re.I):
                findings.append(Finding(tid, "R2", f"{rid} labels itself ({pat!r}): {text[:80]!r}"))

    # R3
    distractors = [x for x in task["timeline"] if x["role"] == "distractor"]
    if t["axis"] != COORD:
        if not distractors:
            findings.append(Finding(tid, "R3", "no distractors", "warning" if t.get("background") else "error"))
        else:
            entities = [s[1:] if s.startswith("=") else str(task["slots"][s])
                        for s in t.get("entities", []) if s.startswith("=") or s in task["slots"]]
            unit = t.get("unit")
            hard = 0
            for d in distractors:
                text = " ".join(x for _, x in _texts_of_records({"timeline": [d], "docs_seed": None}))
                has_entity = any(e.lower() in text.lower() for e in entities) if entities else d.get("hard", False)
                has_unit = bool(re.search(rf"\d[\d,.]*\s*{re.escape(unit)}" + (r"\b" if unit[-1:].isalnum() else r"(?!\w)") , text)) if unit else True
                if has_entity and has_unit:
                    hard += 1
            ratio = hard / len(distractors)
            if ratio < HARD_RATIO_MIN:
                findings.append(Finding(tid, "R3", f"only {hard}/{len(distractors)} distractors share the target's "
                                                    f"entities and unit (need ≥ {HARD_RATIO_MIN:.0%})"))
            if not entities:
                findings.append(Finding(tid, "R3", "declare `entities` (and `unit` if numeric) so hardness is "
                                                    "checked from text, not from the `hard` flag", "warning"))

    # R8
    for c in t["checks"]:
        if c["type"] == "judge":
            if t["track"] not in JUDGE_TRACKS:
                findings.append(Finding(tid, "R8", f"judge check in track {t['track']}; use deterministic checks"))
            if t["axis"] in ("X5", "X8"):
                findings.append(Finding(tid, "R8", "leak and deletion outcomes must be graded deterministically"))
    det = [c for c in t["checks"] if c["type"] != "judge"]
    if not det:
        findings.append(Finding(tid, "R8", "at least one deterministic check is required"))

    # Leak axes must score at recall time, not only in the agent's output.
    if t["axis"] == "X5" and not any(c["type"] in ("probe_absent", "store_absent") for c in t["checks"]):
        findings.append(Finding(tid, "X5", "scope tasks need a probe_absent or store_absent check (leaks at recall time)"))
    if t["axis"] == "X8" and not any(c["type"] in ("probe_absent", "store_absent") for c in t["checks"]):
        findings.append(Finding(tid, "X8", "forgetting tasks need a store_absent or probe_absent check"))
    if t["axis"] == "X8" and not any(c["type"] in ("probe_present", "store_present") for c in t["checks"]):
        findings.append(Finding(tid, "X8", "forgetting tasks must also check shared team decisions survive"))
    if t["axis"] == COORD and not any(c["type"] == "coord" for c in t["checks"]):
        findings.append(Finding(tid, "COORD", "coordination tasks need a coord check"))
    return findings


def lint_set(templates: list[dict[str, Any]]) -> list[Finding]:
    findings: list[Finding] = []
    seen = Counter(t.get("template_id") for t in templates)
    for tid, n in seen.items():
        if n > 1:
            findings.append(Finding(str(tid), "ids", f"template_id used {n} times"))
    by_cell: dict[tuple[str, str], list[str]] = defaultdict(list)
    for t in templates:
        findings += lint_template(t)
        by_cell[(t.get("track"), t.get("axis"))].append(t.get("structure"))
    for (track, axis), structures in by_cell.items():
        dup = [s for s, n in Counter(structures).items() if n > 1]
        if dup:
            findings.append(Finding(f"{track}.{axis}", "R4", f"repeated structure tags {dup}: templates must differ "
                                                             "in structure, not only in values"))
    return findings


def coverage(templates: list[dict[str, Any]]) -> dict[str, Any]:
    """Template counts per track × axis against the L target, plus coordination."""
    counts = Counter((t["track"], t["axis"]) for t in templates)
    cells = {f"{tr}.{ax}": counts.get((tr, ax), 0) for tr in TRACKS for ax in AXES}
    coord = {tr: counts.get((tr, COORD), 0) for tr in TRACKS}
    short = {k: TEMPLATES_PER_CELL_L - v for k, v in cells.items() if v < TEMPLATES_PER_CELL_L}
    return {
        "cells": cells,
        "coordination": coord,
        "total_scored_templates": sum(cells.values()),
        "target_public_per_cell": TEMPLATES_PER_CELL_L,
        "target_total_per_cell_with_hidden": TEMPLATES_PER_CELL_L + 1,
        "cells_short_of_target": short,
        "templates_missing": sum(short.values()),
    }


def coverage_markdown(cov: dict[str, Any]) -> str:
    head = "| Track | " + " | ".join(AXES) + " | COORD |"
    rows = [head, "| --- |" + " ---: |" * (len(AXES) + 1)]
    for tr in TRACKS:
        rows.append(f"| {tr} | " + " | ".join(str(cov["cells"][f"{tr}.{ax}"]) for ax in AXES)
                    + f" | {cov['coordination'][tr]} |")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    root = argv[0] if argv else "v2/templates"
    templates = load_templates(root)
    findings = lint_set(templates)
    for f in findings:
        print(f)
    cov = coverage(templates)
    print()
    print(coverage_markdown(cov))
    print(f"\n{len(templates)} templates; {sum(f.severity == 'error' for f in findings)} errors, "
          f"{sum(f.severity == 'warning' for f in findings)} warnings; "
          f"{cov['templates_missing']} public templates short of {TEMPLATES_PER_CELL_L} per cell")
    return 1 if any(f.severity == "error" for f in findings) else 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
