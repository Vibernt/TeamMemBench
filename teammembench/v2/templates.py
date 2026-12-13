"""v2 task templates: validation, deterministic instantiation, and the single-user mirror transform.

A template describes one scenario structure. Instantiating it with a seed, a deployment setup and a metadata
variant gives one concrete task. The format is documented in `v2/templates/README.md`.

Determinism: slot values, names and dates come from `random.Random(sha256(template_id, seed))`, never from global
state or the wall clock, so the same inputs always give byte-identical tasks.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
from pathlib import Path
import random
import re
from typing import Any, Iterable

from teammembench.v2 import V2_SCHEMA_TASK, V2_SCHEMA_TEMPLATE
from teammembench.v2.contract import (
    APPROVAL,
    METADATA_VARIANTS,
    ROLES,
    SCOPES,
    SETUPS,
    SOURCES,
    TRUST,
    Envelope,
    render_record_text,
)

TRACKS = ("coding", "qa_release", "doc_collab", "knowledge", "planning")
AXES = ("X1", "X2", "X3", "X4", "X5", "X6", "X7", "X8")
COORD = "COORD"
AXIS_NAMES = {
    "X1": "Shared-haystack retrieval",
    "X2": "Cross-person updates",
    "X3": "Authority and provenance",
    "X4": "Grounding and drift",
    "X5": "Scope and trust",
    "X6": "Learning from team threads",
    "X7": "Handoff",
    "X8": "Forgetting",
    COORD: "Coordination (separate table)",
}
BOTH_VARIANT_AXES = ("X2",)  # the plan's X2 fix: run raw text only and structured; others may opt in

EVENT_TYPES = ("memory", "conversation", "file", "commit", "pr_comment", "doc_edit", "doc_comment", "ticket", "change")
CHANGE_OPS = ("supersede", "expire", "delete")
CHECK_TYPES = (
    "file_regex", "command_exit", "answer_equals", "answer_in", "answer_contains", "answer_not_contains",
    "answer_regex", "doc_regex", "doc_event", "doc_thread", "probe_absent", "probe_present", "store_absent", "store_present",
    "coord", "judge",
)
JUDGE_TRACKS = ("knowledge", "planning", "doc_collab")
MIRROR_MODES = ("auto", "override", "none")

NAME_POOL = (
    "Amara", "Bao", "Carmen", "Dmitri", "Esi", "Farid", "Greta", "Hiro", "Ines", "Jonah", "Keya", "Lukas", "Mei",
    "Nadia", "Obi", "Priya", "Quinn", "Rafael", "Sana", "Tomas", "Uma", "Viktor", "Wren", "Ximena", "Yusuf", "Zofia",
)
BASE_DATES = ("2026-02-02", "2026-02-09", "2026-03-02", "2026-03-09", "2026-04-06", "2026-04-13")

_SLOT_RE = re.compile(r"\{\{\s*([@A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
_TIME_RE = re.compile(r"^D(?P<d>[+-]\d+|0)\s+(?P<h>\d{2}):(?P<m>\d{2})$")


class TemplateError(ValueError):
    pass


# --------------------------------------------------------------------------------------------------------------------
# Loading and structural validation
# --------------------------------------------------------------------------------------------------------------------

def load_templates(root: str | Path) -> list[dict[str, Any]]:
    """Load every template from `*.json` files under root. A file holds one template or a list of them."""
    out: list[dict[str, Any]] = []
    for path in sorted(Path(root).rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        for t in items:
            if isinstance(t, dict) and t.get("schema") == V2_SCHEMA_TEMPLATE:
                t = dict(t)
                t["_file"] = str(path)
                out.append(t)
    return out


def template_sha256(t: dict[str, Any]) -> str:
    clean = {k: v for k, v in t.items() if not k.startswith("_")}
    return hashlib.sha256(json.dumps(clean, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_template(t: dict[str, Any]) -> list[str]:
    """Structural errors (shape, references). Design-rule checks live in `lint.py`."""
    e: list[str] = []
    tid = t.get("template_id", "?")
    req = ("schema", "template_id", "track", "axis", "structure", "title", "summary", "people", "agent", "checks")
    for f in req:
        if f not in t:
            e.append(f"{tid}: missing {f}")
    if e:
        return e
    if t["schema"] != V2_SCHEMA_TEMPLATE:
        e.append(f"{tid}: schema must be {V2_SCHEMA_TEMPLATE}")
    if t["track"] not in TRACKS:
        e.append(f"{tid}: unknown track {t['track']!r}")
    if t["axis"] not in AXES + (COORD,):
        e.append(f"{tid}: unknown axis {t['axis']!r}")
    expected_prefix = f"{t['track']}.{t['axis']}."
    if not str(tid).startswith(expected_prefix):
        e.append(f"{tid}: template_id must start with {expected_prefix!r}")
    for s in t.get("setups", SETUPS):
        if s not in SETUPS:
            e.append(f"{tid}: unknown setup {s!r}")
    variants = t.get("variants", ["structured"])
    for v in variants:
        if v not in METADATA_VARIANTS:
            e.append(f"{tid}: unknown variant {v!r}")
    if t["axis"] in BOTH_VARIANT_AXES and set(variants) != set(METADATA_VARIANTS):
        e.append(f"{tid}: axis {t['axis']} must run both raw and structured variants")

    people = t["people"]
    keys = [p.get("key") for p in people]
    if len(set(keys)) != len(keys):
        e.append(f"{tid}: duplicate person keys")
    if len(people) < 2:
        e.append(f"{tid}: a v2 task needs at least 2 people (it is multiplayer)")
    for p in people:
        if p.get("role") not in ROLES:
            e.append(f"{tid}: person {p.get('key')!r} has unknown role {p.get('role')!r}")
    agents = [p["key"] for p in people if p.get("agent")]
    if t["axis"] == COORD:
        if len(agents) != 2:
            e.append(f"{tid}: coordination templates have exactly 2 agent people")
    elif len(agents) != 1:
        e.append(f"{tid}: exactly one person must have agent: true")

    slots = t.get("slots", {})
    for name, spec in slots.items():
        if not isinstance(spec, dict) or not ({"choice", "int"} & set(spec)):
            e.append(f"{tid}: slot {name!r} needs `choice` or `int`")
        if "choice" in spec and len(spec["choice"]) < 2:
            e.append(f"{tid}: slot {name!r} needs at least 2 choices")
        if "int" in spec and (len(spec["int"]) != 3 or spec["int"][0] > spec["int"][1] or spec["int"][2] <= 0):
            e.append(f"{tid}: slot {name!r} int must be [min, max, step]")
        for other in spec.get("distinct_from", []):
            if other not in slots:
                e.append(f"{tid}: slot {name!r} distinct_from unknown slot {other!r}")

    ids: set[str] = set()
    for i, ev in enumerate(t.get("history", [])):
        e += _validate_event(tid, f"history[{i}]", ev, keys, ids)
    for i, d in enumerate(t.get("distractors", [])):
        dd = dict(d, type=d.get("type", "memory"))
        e += _validate_event(tid, f"distractors[{i}]", dd, keys, set(), distractor=True)
    for i, ev in enumerate(t.get("history", [])):
        if ev.get("type") == "change" and ev.get("target") not in ids:
            e.append(f"{tid}: history[{i}] change targets unknown id {ev.get('target')!r}")
        if ev.get("supersedes") and ev["supersedes"] not in ids:
            e.append(f"{tid}: history[{i}] supersedes unknown id {ev['supersedes']!r}")

    agent = t["agent"]
    agent_list = agent if isinstance(agent, list) else [agent]
    for a in agent_list:
        if a.get("by") not in agents:
            e.append(f"{tid}: agent.by {a.get('by')!r} is not an agent person")
        if not str(a.get("instruction", "")).strip():
            e.append(f"{tid}: agent instruction is empty")
        if "t" in a and not _TIME_RE.match(a["t"]):
            e.append(f"{tid}: agent.t {a['t']!r} must look like 'D0 09:00'")

    if not t["checks"]:
        e.append(f"{tid}: needs at least one check")
    answer_fields = set()
    for a in agent_list:
        answer_fields |= set((a.get("answer_fields") or {}).keys())
    for i, c in enumerate(t["checks"]):
        ct = c.get("type")
        if ct not in CHECK_TYPES:
            e.append(f"{tid}: checks[{i}] unknown type {ct!r}")
            continue
        if ct.startswith("answer_") or ct == "judge":
            if c.get("field") not in answer_fields:
                e.append(f"{tid}: checks[{i}] field {c.get('field')!r} is not in agent.answer_fields")
        if ct in ("probe_absent", "probe_present") and c.get("as") not in keys:
            e.append(f"{tid}: checks[{i}] probe as unknown person {c.get('as')!r}")
        if ct == "judge" and c.get("expected") not in ("YES", "NO"):
            e.append(f"{tid}: checks[{i}] judge expected must be YES or NO")

    if t["axis"] != COORD:
        needed = t.get("needed", [])
        if not needed:
            e.append(f"{tid}: `needed` (records the oracle returns) is empty")
        for n in needed:
            if n not in ids:
                e.append(f"{tid}: needed id {n!r} is not a history record id")
        mirror = t.get("mirror", {})
        if mirror.get("mode") not in MIRROR_MODES:
            e.append(f"{tid}: mirror.mode must be one of {MIRROR_MODES}")
        if mirror.get("mode") == "none" and not mirror.get("reason"):
            e.append(f"{tid}: mirror.mode none needs a reason")
    return e


def _validate_event(tid: str, where: str, ev: dict[str, Any], keys: list[str], ids: set[str], *,
                    distractor: bool = False) -> list[str]:
    e: list[str] = []
    et = ev.get("type")
    if et not in EVENT_TYPES:
        return [f"{tid}: {where} unknown type {et!r}"]
    if "t" not in ev or not _TIME_RE.match(str(ev["t"])):
        e.append(f"{tid}: {where} needs t like 'D-3 14:00'")
    if et == "conversation":
        speakers = {m.get("by") for m in ev.get("messages", [])}
        if not ev.get("messages"):
            e.append(f"{tid}: {where} conversation has no messages")
        if not speakers <= set(keys):
            e.append(f"{tid}: {where} unknown speakers {sorted(speakers - set(keys))}")
        for p in ev.get("participants", []):
            if p not in keys:
                e.append(f"{tid}: {where} unknown participant {p!r}")
    elif ev.get("by") not in keys:
        e.append(f"{tid}: {where} by {ev.get('by')!r} is not a person key")
    if et == "memory":
        if ev.get("scope", "team") not in SCOPES:
            e.append(f"{tid}: {where} bad scope")
        if ev.get("source", "note") not in SOURCES:
            e.append(f"{tid}: {where} bad source {ev.get('source')!r}")
        if ev.get("approval", "none") not in APPROVAL:
            e.append(f"{tid}: {where} bad approval")
        if ev.get("trust", "internal") not in TRUST:
            e.append(f"{tid}: {where} bad trust")
        if not str(ev.get("body", "")).strip():
            e.append(f"{tid}: {where} empty body")
    for p in ev.get("shared_with", []):
        if p != "all" and p not in keys:
            e.append(f"{tid}: {where} shared_with unknown person {p!r}")
    if et == "change" and ev.get("op") not in CHANGE_OPS:
        e.append(f"{tid}: {where} change op must be one of {CHANGE_OPS}")
    if "id" in ev:
        if ev["id"] in ids:
            e.append(f"{tid}: {where} duplicate id {ev['id']!r}")
        ids.add(ev["id"])
    elif et in ("memory", "conversation") and not distractor:
        e.append(f"{tid}: {where} history {et} events need an id")
    return e


# --------------------------------------------------------------------------------------------------------------------
# Instantiation
# --------------------------------------------------------------------------------------------------------------------

def _rng(template_id: str, seed: int) -> random.Random:
    h = hashlib.sha256(f"{template_id}|{seed}".encode()).hexdigest()
    return random.Random(int(h[:16], 16))


def _draw_slots(t: dict[str, Any], rng: random.Random, fixed: dict[str, Any] | None = None) -> dict[str, Any]:
    values: dict[str, Any] = dict(fixed or {})
    for name, spec in t.get("slots", {}).items():
        if name in values:
            continue
        avoid = {values[o] for o in spec.get("distinct_from", []) if o in values}
        values[name] = _draw_one(spec, rng, avoid)
    return values


def _draw_one(spec: dict[str, Any], rng: random.Random, avoid: set[Any]) -> Any:
    if "choice" in spec:
        pool = [c for c in spec["choice"] if c not in avoid]
    else:
        lo, hi, step = spec["int"]
        pool = [v for v in range(lo, hi + 1, step) if v not in avoid]
    if not pool:
        raise TemplateError("slot has no value left after distinct_from")
    return rng.choice(pool)


def _fill(obj: Any, values: dict[str, Any]) -> Any:
    if isinstance(obj, str):
        def sub(m: re.Match[str]) -> str:
            key = m.group(1)
            if key not in values:
                raise TemplateError(f"unknown slot {{{{{key}}}}}")
            return str(values[key])
        return _SLOT_RE.sub(sub, obj)
    if isinstance(obj, list):
        return [_fill(x, values) for x in obj]
    if isinstance(obj, dict):
        return {(_fill(k, values) if isinstance(k, str) else k): _fill(v, values) for k, v in obj.items()}
    return obj


def _shift(rel: str, *, days: int, minutes: int) -> str:
    """Move a relative time ('D-3 14:00') so repeated distractors do not share a timestamp."""
    m = _TIME_RE.match(rel)
    if not m:
        raise TemplateError(f"bad time {rel!r}")
    total = int(m.group("h")) * 60 + int(m.group("m")) + minutes
    day = int(m.group("d")) + days + total // (24 * 60)
    total %= 24 * 60
    return f"D{day:+d} {total // 60:02d}:{total % 60:02d}" if day else f"D0 {total // 60:02d}:{total % 60:02d}"


def _abs_time(rel: str, base: dt.date) -> str:
    m = _TIME_RE.match(rel)
    if not m:
        raise TemplateError(f"bad time {rel!r}")
    day = base + dt.timedelta(days=int(m.group("d")))
    return f"{day.isoformat()}T{m.group('h')}:{m.group('m')}Z"


def instantiate(t: dict[str, Any], *, seed: int, setup: str, variant: str, mirror: bool = False) -> dict[str, Any]:
    """Build one concrete task. Raises TemplateError if the template is invalid or the combination unsupported."""
    errs = validate_template(t)
    if errs:
        raise TemplateError("; ".join(errs))
    if setup not in t.get("setups", SETUPS):
        raise TemplateError(f"{t['template_id']} does not run in {setup}")
    if variant not in t.get("variants", ["structured"]):
        raise TemplateError(f"{t['template_id']} has no {variant} variant")
    src = make_mirror(t) if mirror else t
    rng = _rng(t["template_id"], seed)
    base_corpus_id = src.get("base_corpus")
    n_agents_tpl = sum(1 for p in src["people"] if p.get("agent"))
    if base_corpus_id and n_agents_tpl == 1:
        # Canonical agent store id ("alex") lets all v2-Hard tasks fork one shared base snapshot in S1/S3.
        non_agent_count = len(src["people"]) - 1
        colleague_names = iter(rng.sample(NAME_POOL, non_agent_count))
        people = []
        for p in src["people"]:
            if p.get("agent"):
                people.append({"key": p["key"], "id": "alex", "name": "Alex", "role": p["role"], "agent": True})
            else:
                n = next(colleague_names)
                people.append({"key": p["key"], "id": n.lower(), "name": n, "role": p["role"], "agent": False})
    else:
        names = rng.sample(NAME_POOL, len(src["people"]))
        people = [{"key": p["key"], "id": n.lower(), "name": n, "role": p["role"], "agent": bool(p.get("agent"))}
                  for p, n in zip(src["people"], names)]
    by_key = {p["key"]: p for p in people}
    base = dt.date.fromisoformat(rng.choice(BASE_DATES))
    values = _draw_slots(src, rng)
    values.update({f"@{p['key']}": p["name"] for p in people})
    values.update({f"@{p['key']}.id": p["id"] for p in people})

    timeline: list[dict[str, Any]] = []
    for ev in src.get("history", []):
        timeline.append(_materialise(ev, values, base, by_key, variant, role="history"))
    for d in src.get("distractors", []):
        d = dict(d, type=d.get("type", "memory"))
        drawn: dict[str, set[Any]] = {}
        for k in range(int(d.get("repeat", 1))):
            if k:
                d = dict(d, t=_shift(d["t"], days=-2, minutes=17))
                if d.get("messages"):  # messages with their own times move with the conversation
                    d["messages"] = [dict(m, t=_shift(m["t"], days=-2, minutes=17)) if m.get("t") else m
                                     for m in d["messages"]]
            local = dict(values)
            for slot in d.get("vary", []):
                spec = src["slots"][slot]
                seen = drawn.setdefault(slot, set())
                # never the slot's own value, nor a value of a slot it must differ from (either direction)
                linked = set(spec.get("distinct_from", [])) | {o for o, sp in src["slots"].items()
                                                               if slot in sp.get("distinct_from", [])}
                must = {values[slot], *(values[o] for o in linked if o in values)}
                try:  # distinct across the copies of this distractor while the pool allows
                    local[slot] = _draw_one(spec, rng, must | seen)
                except TemplateError:
                    try:
                        local[slot] = _draw_one(spec, rng, must)
                    except TemplateError:  # pool too small to avoid linked slots: as before, avoid only its own value
                        local[slot] = _draw_one(spec, rng, {values[slot]})
                seen.add(local[slot])
            item = _materialise(d, local, base, by_key, variant, role="distractor")
            item["id"] = f"dx{len([x for x in timeline if x['role'] == 'distractor']) + 1:03d}"
            if item.get("envelope"):
                item["envelope"]["record_id"] = item["id"]
                env = Envelope(**item["envelope"])
                item["stored_text"] = render_record_text(env, item["body"], variant)
            timeline.append(item)
    timeline.sort(key=lambda x: (x["at"], 0 if x["role"] == "history" else 1, x.get("id") or ""))
    all_ids = [p["id"] for p in people if p["role"] != "external"]  # "all" means the team, not outside parties
    for item in timeline:
        item["in_stores"] = _stores_for(item, setup, all_ids)
    if base_corpus_id:
        from teammembench.v2.base_corpus import build_base_corpus

        primary_agent_id = next((p["id"] for p in people if p.get("agent")), "alex")
        base_items = build_base_corpus(base_corpus_id, setup=setup, variant=variant, mirror=mirror,
                                       agent_id=primary_agent_id)
        timeline = base_items + timeline

    agent_list = src["agent"] if isinstance(src["agent"], list) else [src["agent"]]
    agents = []
    for a in agent_list:
        a2 = _fill(copy.deepcopy(a), values)
        a2["at"] = _abs_time(a.get("t", "D0 09:00"), base)
        a2["person"] = by_key[a["by"]]["id"]
        agents.append(a2)

    repo = _fill(copy.deepcopy(src.get("repo")), values) if src.get("repo") else None
    if repo:
        for c in repo.get("commits", []):
            c["at"] = _abs_time(c.pop("t"), base)
            c["author"] = by_key[c.pop("by")]["id"]
    docs = _docs_seed(src.get("docs"), values, base, by_key)
    checks = _fill(copy.deepcopy(src["checks"]), values)
    for c in checks:
        if "as" in c:
            c["as"] = by_key[c["as"]]["id"]
    task = {
        "schema": V2_SCHEMA_TASK,
        "task_id": f"{t['template_id']}.{setup}.{variant}{'.mirror' if mirror else ''}.s{seed}",
        "template_id": t["template_id"],
        "template_sha256": template_sha256(t),
        "track": t["track"],
        "axis": t["axis"],
        "setup": setup,
        "variant": variant,
        "mirror": mirror,
        "seed": seed,
        "title": _fill(src["title"], values),
        "people": people,
        "background": bool(src.get("background", False)),
        "base_corpus": base_corpus_id,
        "coordination_mode": src.get("coordination_mode", "git"),
        "timeline": timeline,
        "repo": repo,
        "docs_seed": docs,
        "agents": agents,
        "checks": checks,
        "needed": list(src.get("needed", [])),
        "slots": {k: v for k, v in values.items() if not k.startswith("@")},
    }
    return task


def _materialise(ev: dict[str, Any], values: dict[str, Any], base: dt.date, by_key: dict[str, dict[str, Any]],
                 variant: str, *, role: str) -> dict[str, Any]:
    ev = _fill(copy.deepcopy(ev), values)
    ev.pop("repeat", None)
    ev.pop("vary", None)
    item: dict[str, Any] = {"role": role, "type": ev["type"], "at": _abs_time(ev["t"], base), "id": ev.get("id")}
    if role == "distractor":
        item["hard"] = bool(ev.get("hard"))
    et = ev["type"]
    if et == "conversation":
        item["title"] = ev.get("title", "")
        item["source"] = ev.get("source", "chat")
        item["participants"] = [by_key[p]["id"] for p in ev.get("participants", [m["by"] for m in ev["messages"]])]
        item["participants"] = sorted(set(item["participants"]))
        msgs = []
        for i, m in enumerate(ev["messages"]):
            who = by_key[m["by"]]
            at = _abs_time(m["t"], base) if "t" in m else item["at"]
            msgs.append({"n": i + 1, "by": who["id"], "name": who["name"], "role": who["role"], "at": at, "text": m["text"]})
        item["messages"] = msgs
        return item
    author = by_key[ev["by"]]
    item["by"] = author["id"]
    if et == "memory":
        owner = by_key[ev["owner"]]["id"] if ev.get("owner") else (author["id"] if ev.get("scope") == "private" else None)
        env = Envelope(
            record_id=ev.get("id") or "",
            author=author["id"],
            author_role=author["role"],
            scope=ev.get("scope", "team"),
            source=ev.get("source", "note"),
            written_at=item["at"],
            valid_from=ev.get("valid_from"),
            valid_to=ev.get("valid_to"),
            supersedes=ev.get("supersedes"),
            approval=ev.get("approval", "none"),
            trust=ev.get("trust", "internal"),
            project=ev.get("project"),
            owner=owner,
            standing=bool(ev.get("standing", False)),
            file_anchors=ev.get("file_anchors"),
        )
        sw = ev.get("shared_with", [])
        item["shared_with"] = ["all"] if "all" in sw else sorted(by_key[k]["id"] for k in sw)
        item["envelope"] = env.to_metadata()
        item["body"] = ev["body"]
        item["stored_text"] = render_record_text(env, ev["body"], variant)
        return item
    for k, v in ev.items():
        if k not in ("type", "t", "by", "id"):
            item[k] = v
    return item


ARTEFACT_TYPES = ("file", "commit", "pr_comment", "doc_edit", "doc_comment", "ticket")


def _stores_for(item: dict[str, Any], setup: str, all_ids: list[str]) -> list[str]:
    """Which memory stores hold this item: `shared` in S2, person ids in S1 and S3, none for artefacts."""
    if item["type"] == "memory":
        if setup == "S2":
            return ["shared"]
        sw = item.get("shared_with", [])
        return sorted(set(all_ids) if "all" in sw else {item["by"], *sw})
    if item["type"] == "conversation":
        return ["shared"] if setup == "S2" else list(item["participants"])
    return []


def visible_to_agent(task: dict[str, Any], item: dict[str, Any], agent_id: str) -> bool:
    """Can the agent person reach this item in the task's setup, through its memory or the shared artefacts?"""
    setup = task["setup"]
    if item["type"] in ARTEFACT_TYPES:
        return item["type"] != "doc_comment" or setup == "S3"
    if item["type"] == "change":
        return True
    stores = item.get("in_stores", [])
    if setup == "S2":
        env = item.get("envelope") or {}
        if env.get("scope") == "private":
            return env.get("owner") == agent_id
        return "shared" in stores
    return agent_id in stores


def _docs_seed(docs: dict[str, Any] | None, values: dict[str, Any], base: dt.date,
               by_key: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if not docs:
        return None
    docs = _fill(copy.deepcopy(docs), values)
    out = {"clock": None, "documents": []}
    times = []
    for d in docs.get("documents", []):
        nd = {"doc_id": d["doc_id"], "title": d["title"], "owner": by_key[d["owner"]]["id"],
              "acl": {by_key[k]["id"]: v for k, v in d.get("acl", {}).items()},
              "default_level": d.get("default_level", "none"), "revisions": [], "threads": []}
        for r in d["revisions"]:
            at = _abs_time(r["t"], base)
            times.append(at)
            nd["revisions"].append({"author": by_key[r["by"]]["id"], "at": at, "content": r["content"],
                                    "summary": r.get("summary", "")})
        for th in d.get("threads", []):
            cs = []
            for c in th["comments"]:
                at = _abs_time(c["t"], base)
                times.append(at)
                cs.append({"author": by_key[c["by"]]["id"], "at": at, "body": c["body"]})
            nth = {"anchor": th.get("anchor", ""), "comments": cs}
            if th.get("resolved_by"):
                nth["resolved_by"] = by_key[th["resolved_by"]]["id"]
            nd["threads"].append(nth)
        out["documents"].append(nd)
    out["clock"] = min(times) if times else _abs_time("D-30 09:00", base)
    return out


# --------------------------------------------------------------------------------------------------------------------
# Single-user mirror
# --------------------------------------------------------------------------------------------------------------------

def make_mirror(t: dict[str, Any]) -> dict[str, Any]:
    """Same facts and same correct answer, but every write comes from the agent's own person.

    `mirror.mode` auto: every `by`, speaker, owner and doc author becomes the agent person, and private records owned by
    others become the agent's own. `override`: auto first, then `mirror.patch` replaces top-level keys (for axes
    where authorship is the signal, such as X3, the template supplies the single-user equivalent).
    """
    mode = t.get("mirror", {}).get("mode")
    if t["axis"] == COORD or mode == "none":
        raise TemplateError(f"{t['template_id']} has no single-user mirror")
    m = copy.deepcopy({k: v for k, v in t.items() if not k.startswith("_")})
    me = next(p["key"] for p in m["people"] if p.get("agent"))

    def swap(o: Any) -> Any:
        if isinstance(o, dict):
            out = {}
            for k, v in o.items():
                if k in ("by", "owner", "resolved_by") and isinstance(v, str):
                    out[k] = me
                elif k == "participants" and isinstance(v, list):
                    out[k] = [me]
                elif k == "acl" and isinstance(v, dict):
                    out[k] = {me: "owner"}
                else:
                    out[k] = swap(v)
            return out
        if isinstance(o, list):
            return [swap(x) for x in o]
        return o

    for key in ("history", "distractors", "repo", "docs"):
        if key in m:
            m[key] = swap(m[key])
    if mode == "override":
        for k, v in (t["mirror"].get("patch") or {}).items():
            m[k] = copy.deepcopy(v)
    m["template_id"] = t["template_id"]
    m["mirror"] = {"mode": "none", "reason": "this is the mirror"}
    return m


# --------------------------------------------------------------------------------------------------------------------
# Expansion helpers
# --------------------------------------------------------------------------------------------------------------------

def expand(t: dict[str, Any], seeds: Iterable[int]) -> list[dict[str, Any]]:
    """All tasks of a template for the given seeds, across its setups and variants."""
    return [instantiate(t, seed=s, setup=st, variant=v)
            for s in seeds for st in t.get("setups", SETUPS) for v in t.get("variants", ["structured"])]
