"""
SYSTEM: chroma   PACKAGE: chromadb (pin at freeze; developed against 1.5.9)   SETUPS: S1, S2, S3
SETTINGS SOURCE: Chroma defaults (default embedding function all-MiniLM-L6-v2 via ONNX, default distance).
DEPARTURES:
  1. Raw conversations (X6) are stored one message per document ("Name: text"), because Chroma has no conversation
     ingestion; chunking follows the one-record-per-message pattern — to confirm with maintainers.
  2. S2 runs against an in-process PersistentClient unless CHROMA_HOST is set (or a shared client is passed), in which
     case every run talks to the one Chroma server, the deployment Chroma documents for shared use.
  3. Per-user separation in S2 uses one collection per scope (`team`, `private-<person>`); Chroma has no per-record
     access control, so this is the closest native mechanism.
ISOLATION: every collection name starts with the run's namespace, and this backend only lists, reads, exports and
  deletes collections under its own namespace, so concurrent runs on one server never see each other's records.
SNAPSHOT: ids, documents, metadata and stored vectors are saved after ingestion; restore adds them back with the same
  vectors, so no re-embedding happens and the restored store is the one the system built.
UNSUPPORTED: none of the agent operations; `expire` without new text is a no-op because Chroma has no validity
  windows (the structured header already carries valid_to in the text).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid
from typing import Any

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation

_NAME_OK = re.compile(r"[^a-zA-Z0-9._-]")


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
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 shared_client: Any | None = None) -> None:
        import chromadb  # imported here so the harness loads without the package installed

        self._chromadb = chromadb
        self.VERSION = getattr(chromadb, "__version__", "")
        self._root = Path(root or tempfile.mkdtemp(prefix="tmb-chroma-"))
        ns = namespace or uuid.uuid4().hex[:12]
        self._ns = _NAME_OK.sub("-", f"r{ns}")[:40]
        self._shared = shared_client
        self._clients: dict[str, Any] = {}
        self._n = 0

    # ---------------------------------------------------------------- placement helpers

    def _client(self, store: str):
        if store not in self._clients:
            host = os.environ.get("CHROMA_HOST")
            if store == "shared" and self._shared is not None:
                self._clients[store] = self._shared
            elif store == "shared" and host:
                self._clients[store] = self._chromadb.HttpClient(host=host, port=int(os.environ.get("CHROMA_PORT", "8000")))
            else:
                self._clients[store] = self._chromadb.PersistentClient(path=str(self._root / store))
        return self._clients[store]

    def _is_server(self, store: str) -> bool:
        return store == "shared" and (self._shared is not None or bool(os.environ.get("CHROMA_HOST")))

    def _name(self, local: str) -> str:
        return _NAME_OK.sub("-", f"{self._ns}-{local}")[:512]

    def _col_name(self, store: str, scope: str | None = None, owner: str | None = None) -> str:
        if store != "shared":
            return self._name(f"mem-{store}")
        return self._name(f"private-{owner}" if scope == "private" and owner else "team")

    def _col(self, name: str, store: str):
        return self._client(store).get_or_create_collection(name)

    def _readable(self, store: str, as_person: str) -> list[str]:
        if store != "shared":
            return [self._name(f"mem-{store}")]
        return [self._name("team"), self._name(f"private-{as_person}")]

    def _all_collections(self, store: str) -> list[str]:
        """This run's collections in a store; other namespaces on a shared server are never listed."""
        names = [c.name if hasattr(c, "name") else str(c) for c in self._client(store).list_collections()]
        return [n for n in names if n.startswith(f"{self._ns}-")]

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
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
        existing = set(self._all_collections(store))
        for name in self._readable(store, as_person):
            if name in existing:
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

    # ---------------------------------------------------------------- pipeline side

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        data: dict[str, dict[str, Any]] = {}
        for store in sorted(self._clients):
            cols = {}
            for name in self._all_collections(store):
                got = self._col(name, store).get(include=["documents", "metadatas", "embeddings"])
                emb = got.get("embeddings")
                cols[name[len(self._ns) + 1:]] = {
                    "ids": list(got["ids"]), "documents": list(got["documents"] or []),
                    "metadatas": [dict(m) if m else None for m in (got["metadatas"] or [])],
                    "embeddings": [[float(x) for x in e] for e in emb] if emb is not None else None,
                }
            data[store] = cols
        (dest / "chroma.json").write_text(json.dumps({"version": self.VERSION, "stores": data}), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        self.provision(task, stores)
        snap = json.loads((Path(src) / "chroma.json").read_text(encoding="utf-8"))
        for store, cols in snap["stores"].items():
            for local, c in cols.items():
                col = self._col(self._name(local), store)
                for i, rid in enumerate(c["ids"]):
                    kw: dict[str, Any] = {"ids": [rid], "documents": [c["documents"][i]]}
                    if c["metadatas"][i]:
                        kw["metadatas"] = [c["metadatas"][i]]
                    if c["embeddings"] is not None:
                        kw["embeddings"] = [c["embeddings"][i]]
                    col.add(**kw)

    def teardown(self) -> None:
        for store, client in list(self._clients.items()):
            if self._is_server(store):
                for name in self._all_collections(store):  # remove only this run's collections from the server
                    try:
                        client.delete_collection(name)
                    except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                        pass
        self._clients.clear()
        shutil.rmtree(self._root, ignore_errors=True)
