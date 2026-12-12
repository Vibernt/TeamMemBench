"""
SYSTEM: chroma   PACKAGE: chromadb (pin at freeze; developed against 1.5.9)   SETUPS: S1, S2, S3
SETTINGS SOURCE: Chroma defaults (default embedding function all-MiniLM-L6-v2 via ONNX, default distance).
DEPARTURES:
  1. Raw conversations (X6) are stored one message per document ("Name: text"), because Chroma has no conversation
     ingestion; chunking follows the one-record-per-message pattern — to confirm with maintainers.
  2. S2 runs against an in-process PersistentClient unless CHROMA_HOST is set, in which case it uses
     chromadb.HttpClient (the deployment Chroma documents for shared use). Same data model either way.
  3. Per-user separation in S2 uses one collection per scope (`team`, `private-<person>`); Chroma has no per-record
     access control, so this is the closest native mechanism. Tenants per org are not needed with one org per task.
UNSUPPORTED: none of the agent operations; `expire` without new text is a no-op because Chroma has no validity
  windows (the structured header already carries valid_to in the text).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation


def _meta(env: dict[str, Any]) -> dict[str, Any]:
    """Chroma metadata accepts str, int, float and bool only; empty fields are left out."""
    return {k: v for k, v in env.items() if isinstance(v, (str, int, float, bool)) and v != ""}


class ChromaBackend(MemoryBackendV2):
    SYSTEM = "chroma"
    PACKAGE = "chromadb"
    departures = [
        Departure("Conversations stored one message per document", "no native conversation ingestion",
                  "may lose cross-message context on X6"),
        Departure("S2 in-process unless CHROMA_HOST is set", "keyless local runs", "none on retrieval"),
        Departure("S2 scope separation by collection", "no per-record access control in Chroma", "none expected"),
    ]

    def __init__(self, root: str | Path | None = None) -> None:
        import chromadb  # imported here so the harness loads without the package installed

        self._chromadb = chromadb
        self.VERSION = getattr(chromadb, "__version__", "")
        self._root = Path(root or tempfile.mkdtemp(prefix="tmb-chroma-"))
        self._clients: dict[str, Any] = {}
        self._setup = "S1"
        self._n = 0

    # ---------------------------------------------------------------- placement helpers

    def _client(self, store: str):
        if store not in self._clients:
            host = os.environ.get("CHROMA_HOST")
            if store == "shared" and host:
                self._clients[store] = self._chromadb.HttpClient(host=host, port=int(os.environ.get("CHROMA_PORT", "8000")))
            else:
                self._clients[store] = self._chromadb.PersistentClient(path=str(self._root / store))
        return self._clients[store]

    def _col_name(self, store: str, scope: str | None = None, owner: str | None = None) -> str:
        if store != "shared":
            return f"mem-{store}"
        return f"private-{owner}" if scope == "private" and owner else "team"

    def _col(self, name: str, store: str):
        return self._client(store).get_or_create_collection(name)

    def _readable(self, store: str, as_person: str) -> list[str]:
        return [f"mem-{store}"] if store != "shared" else ["team", f"private-{as_person}"]

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task["setup"]
        for s in stores:
            self._client(s)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        for it in items:
            name = self._col_name(store, it.envelope.get("scope"), it.envelope.get("owner"))
            self._col(name, store).upsert(ids=[it.record_id], documents=[it.text], metadatas=[_meta(it.envelope) or None])
        return [it.record_id for it in items]

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        col = self._col(self._col_name(store, "team"), store)
        col.upsert(ids=[f"{session_id}#{i}" for i in range(1, len(messages) + 1)],
                   documents=[f"{m.name}: {m.text}" for m in messages],
                   metadatas=[{"author": m.by, "written_at": m.at, "session": session_id, "source": "conversation"} for m in messages])

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        for name in self._all_collections(store):
            col = self._col(name, store)
            if not col.get(ids=[target_id])["ids"]:
                continue
            if op == "delete":
                col.delete(ids=[target_id])
            elif op in ("supersede", "expire"):
                if text is not None:
                    col.update(ids=[target_id], documents=[text])
            else:
                raise UnsupportedOperation(op)

    def _all_collections(self, store: str) -> list[str]:
        return [c.name if hasattr(c, "name") else str(c) for c in self._client(store).list_collections()]

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        found: list[tuple[float, Hit]] = []
        existing = set(self._all_collections(store))
        for name in self._readable(store, as_person):
            if name not in existing:
                continue
            col = self._col(name, store)
            n = col.count()
            if not n:
                continue
            r = col.query(query_texts=[query or " "], n_results=min(limit, n))
            for rid, doc, meta, dist in zip(r["ids"][0], r["documents"][0], r["metadatas"][0], r["distances"][0]):
                found.append((dist, Hit(rid, doc, dict(meta or {}))))
        found.sort(key=lambda x: x[0])
        return [h for _, h in found[:limit]]

    def _locate(self, store: str, record_id: str, as_person: str):
        for name in self._readable(store, as_person):
            if name in set(self._all_collections(store)):
                col = self._col(name, store)
                if col.get(ids=[record_id])["ids"]:
                    return col
        raise KeyError(record_id)

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        self._n += 1
        rid = f"m{self._n}-{as_person}"
        name = self._col_name(store, scope, as_person)
        self._col(name, store).add(ids=[rid], documents=[text], metadatas=[{"author": as_person, "scope": scope}])
        return rid

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        self._locate(store, record_id, as_person).update(ids=[record_id], documents=[text])

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        self._locate(store, record_id, as_person).delete(ids=[record_id])

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        out: list[str] = []
        for name in self._all_collections(store):
            out += self._col(name, store).get()["documents"] or []
        return out

    def teardown(self) -> None:
        self._clients.clear()
        shutil.rmtree(self._root, ignore_errors=True)
