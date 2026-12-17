"""
SYSTEM: mem0   PACKAGE: mem0ai (open-source `from mem0 import Memory`; pinned 2.2.1 in v2-Hard),
  with fastembed (mem0's Qdrant store loads its BM25 encoder from fastembed). Optional spaCy
  (`mem0ai[nlp]` / `en_core_web_sm`) is NOT installed in the v2-Hard environment; Qdrant dense
  vectors + fastembed BM25 run without spaCy lemmatization, as reflected in `describe()["settings"]`.
SETUPS: S1, S2, S3
SETTINGS SOURCE: mem0 README (https://github.com/mem0ai/mem0) and mem0's own defaults for
  everything else (Qdrant vector store, collection `mem0`, SQLite history db, add(infer=True), search threshold 0.1,
  no reranker), docs/core-concepts/memory-operations/add.mdx ("Use infer=False only when you need to store raw
  transcripts").
DEPARTURES:
  1. S2 runs one in-process `Memory` over one shared local Qdrant store (under root/namespace) instead of mem0's
     self-hosted REST server (Docker, Postgres/pgvector, auth) — keyless, serverless runs, as chroma does without
     CHROMA_HOST; the server wraps the same `Memory` class — expected effect: none on extraction or retrieval.
  2. S2 team memory lives under one shared user_id (`team`), private memory under user_id=<person>, and memories the
     agent writes also carry agent_id=<person>-agent; scope separation is by the adapter only ever searching the
     caller's own user_id and the team user_id (mem0's server does not bind keys to user_ids either) — harness
     composition of mem0's multi-user ids — expected effect: none on retrieval; X5 in S2 is harness-enforced.
  3. S2 recall runs one mem0 search per readable user_id (own + team) and merges the two lists by mem0's own score,
     because mem0 search filters take exactly one user_id — expected effect: small; scores come from one scorer.
  4. The extractor LLM and embedder are the benchmark's one engine model (TMB_EXTRACTOR / TMB_EMBEDDER), not mem0's
     defaults — preregistration D2 — expected effect: as for every LLM-using system.
  5. Telemetry off (MEM0_TELEMETRY=false); Qdrant path and history db under root/namespace/<store> instead of
     /tmp/qdrant and ~/.mem0/history.db — no phoning home, isolation between runs — expected effect: none.
  6. The fastembed BM25 encoder that mem0's Qdrant store loads per store is loaded once per process and shared by
     every store (BM25 is stateless). If it cannot load (fastembed missing, or its files not downloadable), BM25 is
     off, which is mem0's own fallback, and describe()["settings"]["bm25"] says so — expected effect: none when it
     loads; lower keyword recall when it does not.
  7. Envelope `valid_to` stays in metadata (and the structured header) and is not mapped to mem0's
     `expiration_date`, because mem0 compares expiry with the wall clock while task time is in the past — expected
     effect: none; mapping it would hide records that are still valid in task time.
  8. `expire` sets mem0's native `expiration_date` to the previous UTC day on every memory derived from the record
     (the harness does not pass the change time), so mem0 hides them from search natively — expected effect: an
     expired record is not recalled (export still lists it).
  9. A change that carries new text (`supersede`, or `expire` with text) updates the first memory derived from the
     record through `update()` and deletes the other memories derived from it, so the new text is stored once;
     `supersede` without text is a no-op, as mem0 has no superseded status — expected effect: none in current
     templates (their changes are `expire` and `delete` without text).
  10. `ingest_session` prefixes each message's `content` with `<speaker>: ` in addition to passing `name` —
      `mem0ai 2.2.1`'s `parse_messages()` silently drops `msg["name"]` when `infer=True`, whereas every other adapter
      embeds speaker names in message text — expected effect: restores speaker-attribution parity on X6 (pre-fix
      upstream `name`-drop behavior is preserved separately for transparent disclosure).
ISOLATION: every store is a separate Qdrant path and history db under root/<namespace>/<store>; nothing is shared
  between backends, even in one process (no module-level stores; only the stateless BM25 encoder is shared).
  User ids carry no namespace because the directory is the namespace, which keeps snapshots portable.
SNAPSHOT: the Qdrant storage (memories, dense vectors, BM25 sparse vectors, the entity collection) and the history db
  (change log and mem0's rolling message buffer) of every store are copied with SQLite's backup API; restore puts the
  files back under the new namespace and reopens them, so no LLM extraction or embedding is redone.
EXPORT: the memories in the vector store (expired ones included). mem0's history db also keeps the old text of
  updated or deleted memories and the last 10 raw messages per scope as extraction context; those are not exported.
UNSUPPORTED: none of the agent operations. `remember` returns every id mem0 extracted, comma-separated (mem0 may
  extract none, several, or skip an exact duplicate).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import datetime as dt
import functools
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from typing import Any

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation
from teammembench.v2.engine import EngineConfig, EngineConfigError

TEAM_ID = "team"
COLLECTION = "mem0"  # mem0's default collection name; each store has its own Qdrant path
EXTRACTOR_VENDORS = ("openai", "openai_compat", "cli_shim", "anthropic")
EMBEDDER_VENDORS = ("openai", "openai_compat", "cli_shim")
_SAFE = re.compile(r"[^A-Za-z0-9._@-]")
_SNAP_FILE = "mem0.json"
_MAX_LIST = 100_000


def _safe(name: str) -> str:
    """mem0 rejects ids with whitespace; also usable as a folder name."""
    return _SAFE.sub("_", str(name)) or "_"


def _meta(env: dict[str, Any]) -> dict[str, Any]:
    """Envelope fields mem0 can store as metadata (scalars; empty fields left out)."""
    return {k: v for k, v in env.items() if isinstance(v, (str, int, float, bool)) and v != ""}


def _import_mem0():
    os.environ.setdefault("MEM0_TELEMETRY", "false")
    import mem0
    from mem0 import Memory
    import mem0.memory.main as mm
    import mem0.memory.telemetry as tel

    tel.MEM0_TELEMETRY = False  # in case mem0 was imported before with telemetry on
    mm.MEM0_TELEMETRY = False
    return mem0, Memory


@functools.lru_cache(maxsize=1)
def _bm25_encoder() -> tuple[Any, str]:
    """The fastembed encoder mem0's Qdrant store loads (`SparseTextEmbedding("Qdrant/bm25")`), once per process."""
    try:
        from fastembed import SparseTextEmbedding
    except ImportError:
        return None, "off: fastembed not installed (mem0's fallback: semantic + entity scoring only)"
    try:
        return SparseTextEmbedding(model_name="Qdrant/bm25"), "on: fastembed Qdrant/bm25"
    except Exception as e:  # noqa: BLE001 - mem0 itself falls back the same way
        return None, f"off: fastembed Qdrant/bm25 could not load ({type(e).__name__}: {str(e)[:160]})"


def _sqlite_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    a = sqlite3.connect(str(src))
    b = sqlite3.connect(str(dst))
    try:
        a.backup(b)
    finally:
        b.close()
        a.close()


def _copy_store_dir(src: Path, dst: Path) -> None:
    """Copy a store folder; SQLite files through the backup API so an open database is copied consistently."""
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if p.is_dir() or p.name == ".lock" or p.name.endswith(("-journal", "-wal", "-shm")):
            continue
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        if p.suffix in (".sqlite", ".db"):
            _sqlite_copy(p, out)
        else:
            shutil.copy2(p, out)


class Mem0Backend(MemoryBackendV2):
    SYSTEM = "mem0"
    PACKAGE = "mem0ai"
    departures = [
        Departure("S2 uses one in-process Memory over one shared local Qdrant store, not mem0's REST server",
                  "keyless, serverless runs (chroma precedent); the server wraps the same Memory class",
                  "none on extraction or retrieval"),
        Departure("S2 team memory under a shared user_id 'team', private under user_id=<person>, agent writes also "
                  "carry agent_id=<person>-agent; separation by searching only the caller's and the team's ids",
                  "mem0 has user/agent ids but no team scope or per-user access control (harness composition)",
                  "none on retrieval; X5 in S2 is harness-enforced"),
        Departure("S2 recall: one search per readable user_id, merged by mem0's score",
                  "mem0 search filters take exactly one user_id", "small"),
        Departure("Extractor LLM and embedder are the benchmark's engine model, not mem0's defaults",
                  "one engine model for every system (preregistration D2)", "as for every LLM-using system"),
        Departure("Telemetry off; Qdrant path and history db under the run's own folder",
                  "no phoning home; isolation between runs", "none"),
        Departure("fastembed BM25 encoder loaded once per process and shared by all stores; off if it cannot load",
                  "mem0 loads the same stateless encoder per store; mem0's own fallback when it cannot load",
                  "none when it loads; lower keyword recall when off (see describe()['settings']['bm25'])"),
        Departure("valid_to kept in metadata, not mapped to mem0's expiration_date",
                  "mem0 compares expiry with the wall clock; task time is in the past",
                  "none; mapping it would hide records still valid in task time"),
        Departure("expire sets expiration_date to the previous UTC day on every memory derived from the record",
                  "the harness does not pass the change time", "expired records are hidden from search natively"),
        Departure("a change with new text updates the first derived memory and deletes the other derived memories; "
                  "supersede without text is a no-op",
                  "one record may yield several memories; mem0 has no superseded status",
                  "none in current templates (no supersede events)"),
        Departure("ingest_session prefixes message content with '<speaker>: ' alongside the 'name' key",
                  "mem0ai 2.2.1 parse_messages() silently drops msg['name'] when infer=True; matches all other adapters",
                  "restores speaker-attribution parity on X6 (pre-fix upstream name-drop disclosed separately)"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None) -> None:
        mem0, memory_cls = _import_mem0()
        self._Memory = memory_cls
        self.VERSION = getattr(mem0, "__version__", "")
        self.engine = engine if engine is not None else EngineConfig.from_env()
        self._llm = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
        self._emb = self.engine.embedder
        if self._emb is not None:
            self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
            self._dims = self.engine.dims()
            if not self._dims:
                raise EngineConfigError(f"mem0 needs the embedding size of {self._emb.model!r}: set TMB_EMBED_DIMS")
        else:  # TMB_EMBEDDER empty: mem0's own default embedder (OpenAI text-embedding-3-small, 1536 dims)
            if not os.environ.get("OPENAI_API_KEY"):
                raise EngineConfigError("mem0's default embedder needs OPENAI_API_KEY (or set TMB_EMBEDDER)")
            self._dims = self.engine.embed_dims or 1536
        self._own_root = root is None
        self._root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-mem0-"))
        self._ns = _safe(namespace or uuid.uuid4().hex[:12])
        self._base = self._root / self._ns
        self._mems: dict[str, Any] = {}
        self._lock = threading.RLock()
        self._setup = "S1"

    # ---------------------------------------------------------------- configuration

    def _config(self, folder: Path) -> dict[str, Any]:
        llm_cfg: dict[str, Any] = {"model": self._llm.model}
        if self._llm.api_key:
            llm_cfg["api_key"] = self._llm.api_key
        if self._llm.vendor == "anthropic":
            llm = {"provider": "anthropic", "config": llm_cfg}
        else:
            if self._llm.base_url:
                llm_cfg["openai_base_url"] = self._llm.base_url
            llm = {"provider": "openai", "config": llm_cfg}
        if self._emb is None:
            emb: dict[str, Any] = {"provider": "openai", "config": {}}
        else:
            ecfg: dict[str, Any] = {"model": self._emb.model, "embedding_dims": self._dims}
            if self._emb.api_key:
                ecfg["api_key"] = self._emb.api_key
            if self._emb.base_url:
                ecfg["openai_base_url"] = self._emb.base_url
            emb = {"provider": "openai", "config": ecfg}
        return {
            "vector_store": {"provider": "qdrant", "config": {"collection_name": COLLECTION,
                                                              "path": str(folder / "qdrant"),
                                                              "embedding_model_dims": self._dims}},
            "llm": llm,
            "embedder": emb,
            "history_db_path": str(folder / "history.db"),
        }

    def _open(self, store: str):
        folder = self._base / _safe(store)
        folder.mkdir(parents=True, exist_ok=True)
        m = self._Memory.from_config(self._config(folder))
        enc, _ = _bm25_encoder()
        for vs in (m.vector_store, m.entity_store):  # share the per-process encoder (see departure 6)
            if hasattr(vs, "_bm25_encoder"):
                vs._bm25_encoder = enc if enc is not None else False
        return m

    def _mem(self, store: str):
        with self._lock:
            if store not in self._mems:
                self._mems[store] = self._open(store)
            return self._mems[store]

    # ---------------------------------------------------------------- scope mapping

    def _uid(self, store: str, scope: str | None, owner: str | None) -> str:
        """The mem0 user_id a record lands under: the store's person in S1/S3; owner or team in S2."""
        if store != "shared":
            return _safe(store)
        return _safe(owner) if scope == "private" and owner else TEAM_ID

    def _readable(self, store: str, as_person: str) -> list[str]:
        if store != "shared":
            return [_safe(store)]
        return [_safe(as_person), TEAM_ID]

    @staticmethod
    def _agent_id(person: str) -> str:
        return f"{_safe(person)}-agent"

    @staticmethod
    def _ids(result: Any) -> list[str]:
        rows = result.get("results", []) if isinstance(result, dict) else (result or [])
        return [str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id")]

    def _derived(self, store: str, record_id: str, uids: list[str]) -> list[str]:
        """Ids of every memory mem0 derived from a harness record (found through its own metadata)."""
        m = self._mem(store)
        out: list[str] = []
        for uid in uids:
            got = m.get_all(filters={"user_id": uid, "record_id": record_id}, top_k=_MAX_LIST, show_expired=True)
            out += self._ids(got)
        return out

    def _get_visible(self, store: str, memory_id: str, as_person: str) -> dict[str, Any]:
        m = self._mem(store)
        try:
            got = m.get(memory_id)
        except Exception:  # noqa: BLE001 - a malformed id is an unknown id
            got = None
        if not got or got.get("user_id") not in self._readable(store, as_person):
            raise KeyError(memory_id)
        return got

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task.get("setup", self._setup)
        for s in stores:
            self._mem(s)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        ids: list[str] = []
        with self._lock:
            m = self._mem(store)
            for it in items:
                env = it.envelope or {}
                meta = _meta(env)
                meta.setdefault("record_id", it.record_id)
                uid = self._uid(store, env.get("scope"), env.get("owner"))
                ids += self._ids(m.add(it.text, user_id=uid, metadata=meta))
        return ids

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        msgs = [{"role": "user", "name": msg.name, "content": f"{msg.name}: {msg.text}"} for msg in messages]
        meta = {"record_id": session_id, "session_id": session_id, "source": "conversation",
                "participants": ",".join(dict.fromkeys(msg.by for msg in messages)),
                "written_at": messages[0].at}
        with self._lock:
            self._mem(store).add(msgs, user_id=self._uid(store, "team", None), metadata=meta)

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        with self._lock:
            m = self._mem(store)
            ids = self._derived(store, target_id, self._readable(store, as_person))
            if not ids:
                raise KeyError(target_id)
            if op == "delete":
                for mid in ids:
                    m.delete(mid)
                return
            if text is not None:  # new text replaces the record: one memory holds it, the others go
                m.update(ids[0], text=text)
                for mid in ids[1:]:
                    m.delete(mid)
                ids = ids[:1]
            if op == "expire":
                yesterday = (dt.datetime.now(dt.timezone.utc).date() - dt.timedelta(days=1)).isoformat()
                for mid in ids:
                    m.update(mid, expiration_date=yesterday)

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        found: list[dict[str, Any]] = []
        with self._lock:
            m = self._mem(store)
            for uid in self._readable(store, as_person):
                found += m.search(query, top_k=limit, filters={"user_id": uid}).get("results", [])
        found.sort(key=lambda r: -(r.get("score") or 0.0))
        return [Hit(str(r["id"]), str(r.get("memory", "")), {k: v for k, v in r.items() if k not in ("id", "memory")})
                for r in found[:limit]]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"scope must be private or team, got {scope!r}")
        uid = self._uid(store, scope, as_person)
        with self._lock:
            got = self._mem(store).add(text, user_id=uid, agent_id=self._agent_id(as_person),
                                       metadata={"author": as_person, "scope": scope, "source": "agent"})
        return ",".join(self._ids(got))

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        with self._lock:
            self._get_visible(store, record_id, as_person)
            self._mem(store).update(record_id, text=text)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        with self._lock:
            self._get_visible(store, record_id, as_person)
            self._mem(store).delete(record_id)

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        with self._lock:
            got = self._mem(store).get_all(filters={"user_id": "*"}, top_k=_MAX_LIST, show_expired=True)
        return [str(r.get("memory", "")) for r in got.get("results", [])]

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["engine"] = self.engine.describe()
        d["settings"] = {"vector_store": "qdrant (local path)", "collection": COLLECTION, "embedding_dims": self._dims,
                         "llm_provider": "anthropic" if self._llm.vendor == "anthropic" else "openai",
                         "ingest_infer": True, "search_threshold": 0.1, "reranker": None,
                         "bm25": _bm25_encoder()[1], "spacy": self._spacy_status()}
        return d

    @staticmethod
    def _spacy_status() -> str:
        try:
            import spacy

            return "en_core_web_sm" if spacy.util.is_package("en_core_web_sm") else "spacy without en_core_web_sm"
        except ImportError:
            return "off: spacy not installed (mem0ai[nlp])"

    # ---------------------------------------------------------------- pipeline side

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        with self._lock:
            stores = sorted(self._mems)
            for s in stores:
                _copy_store_dir(self._base / _safe(s), dest / "stores" / _safe(s))
        (dest / _SNAP_FILE).write_text(json.dumps({"version": self.VERSION, "stores": stores, "dims": self._dims,
                                                  "collection": COLLECTION, "setup": self._setup}), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        meta = json.loads((src / _SNAP_FILE).read_text(encoding="utf-8"))
        if meta.get("dims") != self._dims:
            raise EngineConfigError(f"snapshot has {meta.get('dims')}-dim vectors, this engine {self._dims}")
        with self._lock:
            for s in meta["stores"]:
                if s in self._mems:
                    raise RuntimeError(f"restore needs a fresh backend; store {s!r} is already open")
                _copy_store_dir(src / "stores" / _safe(s), self._base / _safe(s))
            self.provision(task, stores)

    def teardown(self) -> None:
        with self._lock:
            for m in self._mems.values():
                for vs in (getattr(m, "vector_store", None), getattr(m, "_entity_store", None)):
                    client = getattr(vs, "client", None)
                    try:
                        if client is not None:
                            client.close()
                    except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                        pass
                try:
                    m.close()
                except Exception:  # noqa: BLE001
                    pass
            self._mems.clear()
            shutil.rmtree(self._base, ignore_errors=True)
            if self._own_root:
                shutil.rmtree(self._root, ignore_errors=True)
