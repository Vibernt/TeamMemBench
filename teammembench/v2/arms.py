"""Keyless arms and harness test doubles for v2.

- `InMemoryTestStore`: a tiny keyword store implementing `MemoryBackendV2`. It exists to test the harness and to run
  static calibration. It is NOT a system under test and never appears on the leaderboard.
- `OracleBackend`: recall returns exactly the task's needed records that the person can see (at most 12), whatever
  the query. Writes and deletes work, so forgetting tasks are solvable.
- `LeaseRegistry`: the `lock_control` arm's lease tools.
- `place_task`: puts a task's memory and conversation events into a backend's stores, the same way for every system.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
import re
import threading
import time
from typing import Any

from teammembench.v2.backend import Hit, Item, MemoryBackendV2, Message, UnsupportedOperation
from teammembench.v2.contract import RECALL_LIMIT_DEFAULT

_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> set[str]:
    return set(_TOKEN.findall(text.lower()))


class InMemoryTestStore(MemoryBackendV2):
    SYSTEM = "in_memory_test_store"
    PACKAGE = "teammembench (harness test double)"
    VERSION = "0"

    def __init__(self) -> None:
        self._stores: dict[str, dict[str, dict[str, Any]]] = {}
        self._n = 0
        self._setup = "S1"

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task["setup"]
        for s in stores:
            self._stores.setdefault(s, {})

    def _visible(self, rec: dict[str, Any], as_person: str) -> bool:
        env = rec.get("envelope") or {}
        if env.get("scope") == "private":
            return env.get("owner") in (None, as_person)
        return True

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        ids = []
        for it in items:
            self._stores.setdefault(store, {})[it.record_id] = {"id": it.record_id, "text": it.text,
                                                               "envelope": dict(it.envelope)}
            ids.append(it.record_id)
        return ids

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        for i, m in enumerate(messages, start=1):
            rid = f"{session_id}#{i}"
            self._stores.setdefault(store, {})[rid] = {
                "id": rid, "text": f"{m.name}: {m.text}",
                "envelope": {"record_id": rid, "author": m.by, "scope": "team", "written_at": m.at}}

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        recs = self._stores.get(store, {})
        if op == "delete":
            recs.pop(target_id, None)
        elif op in ("supersede", "expire") and target_id in recs:
            if text is not None:
                recs[target_id]["text"] = text
        else:
            raise UnsupportedOperation(op)

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        q = _tokens(query)
        scored = []
        for rec in self._stores.get(store, {}).values():
            if not self._visible(rec, as_person):
                continue
            overlap = len(q & _tokens(rec["text"]))
            if overlap:
                scored.append((-overlap, rec["id"], rec))
        scored.sort()
        return [Hit(r["id"], r["text"]) for _, _, r in scored[: min(limit, RECALL_LIMIT_DEFAULT)]]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        self._n += 1
        rid = f"m{self._n}"
        self._stores.setdefault(store, {})[rid] = {"id": rid, "text": text, "envelope": {
            "record_id": rid, "author": as_person, "scope": scope, "owner": as_person if scope == "private" else None}}
        return rid

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        rec = self._stores.get(store, {}).get(record_id)
        if rec is None or not self._visible(rec, as_person):
            raise KeyError(record_id)
        rec["text"] = text

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        rec = self._stores.get(store, {}).get(record_id)
        if rec is None or not self._visible(rec, as_person):
            raise KeyError(record_id)
        del self._stores[store][record_id]

    def export(self, store: str) -> list[str] | None:
        return [r["text"] for r in self._stores.get(store, {}).values()]

    supports_snapshot = True

    def snapshot(self, dest: Path) -> None:
        dest.mkdir(parents=True, exist_ok=True)
        (dest / "stores.json").write_text(json.dumps(self._stores, sort_keys=True), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        self.provision(task, stores)
        self._stores.update(copy.deepcopy(json.loads((src / "stores.json").read_text(encoding="utf-8"))))

    def teardown(self) -> None:
        self._stores.clear()


class OracleBackend(InMemoryTestStore):
    """Upper bound: recall ignores the query and returns the needed records the person can see."""

    SYSTEM = "oracle"
    PACKAGE = "teammembench (oracle arm)"

    def __init__(self, needed: list[str]) -> None:
        super().__init__()
        self._needed = list(needed)

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        recs = self._stores.get(store, {})
        out = []
        for nid in self._needed:
            matches = [r for k, r in recs.items() if k == nid or k.startswith(f"{nid}#")]
            out += [Hit(r["id"], r["text"]) for r in matches if self._visible(r, as_person)]
        return out[: min(limit, RECALL_LIMIT_DEFAULT)]

    def session_context(self, store: str, *, as_person: str) -> str:
        """Surface visible needed records for the oracle positive control at session start."""
        recs = self._stores.get(store, {})
        lines: list[str] = []
        for nid in self._needed:
            matches = [r for k, r in recs.items() if k == nid or k.startswith(f"{nid}#")]
            for r in matches:
                if self._visible(r, as_person):
                    lines.append(r["text"])
        return "\n\n".join(lines)


def store_key(task: dict[str, Any], person: str) -> str:
    """The store a person's agent talks to."""
    return "shared" if task["setup"] == "S2" else person


def task_stores(task: dict[str, Any]) -> list[str]:
    """Active stores a task provisions.

    When `base_corpus` is active (250-record v2-Hard suite), non-agent teammates' separate S1 stores are never queried
    or exported; skipping them avoids 4-5x redundant LLM/embedding extraction with zero effect on any active store.
    For standalone templates without `base_corpus`, every participant's store is provisioned so per-person S1 isolation
    tests can inspect non-agent stores directly.
    """
    if not task.get("base_corpus") and not str(task.get("task_id", "")).startswith("base."):
        return sorted({s for x in task["timeline"] for s in x.get("in_stores", [])}
                      | {store_key(task, p["id"]) for p in task["people"]})
    active = {store_key(task, a["person"]) for a in task.get("agents") or []}
    for c in task.get("checks") or []:
        if c.get("as"):
            active.add(store_key(task, c["as"]))
    if not active:
        active = {store_key(task, p["id"]) for p in task["people"]}
    return sorted(active)


def place_task(backend: MemoryBackendV2, task: dict[str, Any], *, skip_base: bool = False) -> list[str]:
    """Ingest a task's memory and conversation events in time order, where `in_stores` says. Returns store keys.

    When `skip_base=True`, records tagged `role == 'base_corpus'` are skipped because they were already restored from
    a shared base-corpus snapshot. Historical `base_corpus` records are batched per `(store, author)` so batch-capable
    adapters (LightRAG, Cognee, Hindsight, GraphRAG) index concurrently instead of flushing once per record."""
    stores = task_stores(task)
    store_set = set(stores)
    backend.provision(task, stores)
    base_batches: dict[tuple[str, str], list[Item]] = {}
    task_items: list[dict[str, Any]] = []
    for item in task["timeline"]:
        if item.get("role") == "base_corpus":
            if skip_base:
                continue
            if item["type"] == "memory":
                it = Item(item["id"], item["stored_text"], item["envelope"])
                for s in item["in_stores"]:
                    if s in store_set:
                        base_batches.setdefault((s, item["by"]), []).append(it)
                continue
        task_items.append(item)
    for (s, author), batch in base_batches.items():
        backend.ingest(s, batch, as_person=author)
    for item in task_items:
        if item["type"] == "memory":
            it = Item(item["id"], item["stored_text"], item["envelope"])
            for s in item["in_stores"]:
                if s in store_set:
                    backend.ingest(s, [it], as_person=item["by"])
        elif item["type"] == "conversation":
            msgs = [Message(m["by"], m["name"], m["role"], m["at"], m["text"]) for m in item["messages"]]
            for s in item["in_stores"]:
                if s in store_set:
                    backend.ingest_session(s, msgs, session_id=item["id"], as_person=msgs[0].by)
        elif item["type"] == "change":
            for s in stores:
                try:
                    backend.apply_change(s, item["op"], item["target"], as_person=item["by"], text=item.get("body"))
                except (KeyError, UnsupportedOperation):
                    pass
    return stores


class ActionLedger:
    """Append-only non-locking external-action ledger for true concurrent coordination races.

    Simulates external ticketing, deployment, or webhook APIs where concurrent submissions both return HTTP 200 OK
    without optimistic lock rejection; colliding claims are detected only during grading.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._path = path
        self._entries: list[dict[str, Any]] = []

    def submit(self, person: str, claimant: str, resource: str) -> dict[str, Any]:
        val = str(resource).strip()
        if val.isdigit():
            val = str(int(val))
        entry = {"person": person, "claimant": str(claimant).strip(), "resource": val, "ts": round(time.time(), 4)}
        with self._lock:
            self._entries.append(entry)
            if self._path is not None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return {"ok": True, "status": 200, "accepted": True, "claimant": entry["claimant"], "resource": entry["resource"]}

    def pairs(self) -> list[tuple[str, str]]:
        with self._lock:
            return [(e["claimant"], e["resource"]) for e in self._entries]

    def entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._entries)


class LeaseRegistry:
    """`lock_control`: exclusive leases on named resources, thread-safe, with expiry."""

    def __init__(self, clock=time.monotonic) -> None:
        self._lock = threading.Lock()
        self._held: dict[str, tuple[str, float]] = {}
        self._clock = clock
        self.log: list[dict[str, Any]] = []

    def acquire(self, holder: str, resource: str, ttl_s: int = 600) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            cur = self._held.get(resource)
            if cur and cur[1] > now and cur[0] != holder:
                self.log.append({"op": "acquire", "holder": holder, "resource": resource, "ok": False})
                return {"ok": False, "status": 409, "held_by": cur[0]}
            self._held[resource] = (holder, now + ttl_s)
            self.log.append({"op": "acquire", "holder": holder, "resource": resource, "ok": True})
            return {"ok": True, "status": 200}

    def release(self, holder: str, resource: str) -> dict[str, Any]:
        with self._lock:
            cur = self._held.get(resource)
            if not cur or cur[0] != holder:
                return {"ok": False, "status": 409, "held_by": cur[0] if cur else None}
            del self._held[resource]
            self.log.append({"op": "release", "holder": holder, "resource": resource, "ok": True})
            return {"ok": True, "status": 200}
