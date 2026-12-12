"""
SYSTEM: langmem   PACKAGE: langmem (pin at freeze; developed against 0.0.30) + langgraph store (langgraph 1.3.3,
  langgraph-checkpoint-postgres 3.3.0 for S2 on a server)   SETUPS: S1, S2, S3
SETTINGS SOURCE: LangMem's own docs (docs/docs/guides/memory_tools.md, "Memory management" and the
  `create_memory_store_manager` API reference): a LangGraph BaseStore with a vector index (`dims` + `embed`, default
  index fields `$`), memories extracted from conversations by `create_memory_store_manager` with its default
  instructions, schema (`Memory`), `enable_inserts=True`, `enable_deletes=False`, `query_limit=5`, no query model;
  recall is the store's semantic `search`, which is what langmem's `create_search_memory_tool` calls.
ENGINE: the extractor is the run's engine model through langchain's `init_chat_model` (openai, anthropic natively;
  openai_compat and cli_shim as openai with base_url); embeddings are the engine embedder through
  `langchain_openai.OpenAIEmbeddings` (base_url), with `dims` from the engine config (probed once if unknown).
LAYOUT: one store per person in S1/S3 (an InMemoryStore each), every item in namespace ("tmb", <run>, "memories",
  <person>). S2: one shared store with namespaces ("tmb", <run>, "org", "team") and ("tmb", <run>, "org", "user",
  <person>), the spec's (org, team) / (org, user, <person>) behind the run prefix. Items use the memory manager's own
  shape: value = {"kind": "Memory", "content": {"content": <text>}} plus the provenance fields below.
DEPARTURES:
  1. Pre-written records (`ingest`) are put into the store as items (key = record_id, value = manager-shaped memory
     plus every non-empty envelope field), not run through the memory manager. LangMem's docs use the manager to
     extract memories from conversations; a record that is already a written memory is stored directly, as its
     hot-path `manage_memory` tool does (a plain `store.put`, no LLM). Running the extractor over each record would
     rewrite its text and drop the record id the agent and grader use. Effect: records are recalled verbatim; LLM
     extraction is used for conversations (X6), its documented purpose.
  2. The agent's remember / revise / delete and the harness's changes are `BaseStore.put` / `delete` calls in the
     memory manager's item shape, not `create_manage_memory_tool`: that tool writes `{"content": ...}` values, which
     the store manager cannot read in the same namespace (it needs `kind`). Effect: none on retrieval.
  3. Envelope fields live in the item value (a LangGraph item has no separate metadata), so the default index (`$`,
     the whole value as JSON) embeds them with the text. Effect: embeddings carry the envelope; slight ranking effect.
  4. S2 uses LangGraph's PostgresStore when TMB_LANGMEM_PG_URI is set (the shared server the spec names); otherwise
     one in-process InMemoryStore shared by the run's agents. Effect: none on retrieval (same index, same search).
  5. S2 private/team separation is by namespace and is enforced by the adapter (it only searches the caller's own
     user namespace and the team namespace); LangGraph's store has no per-caller access control outside LangGraph
     Platform auth handlers. Effect: X5 in S2 is harness-enforced (spec §6.1).
  6. Conversations (`ingest_session`) go to the store manager in one call per conversation, each message as a user
     message "Name: text" (no timestamps; all speakers are people, none is the assistant). New memories it creates
     are then re-put with {"record_id": <session id>, "session": <session id>, "source": "conversation"} so changes can
     find what a conversation produced (one extra embedding per new memory, no LLM call). In S2 conversations go to
     the team namespace.
  7. Embeddings: the engine embedder, not the docs' example `openai:text-embedding-3-small`; for openai_compat and
     cli_shim endpoints `check_embedding_ctx_length=False` (tiktoken pre-tokenisation is OpenAI-specific). Document
     embeddings are memoised by exact text in the adapter (same vectors; used for snapshots).
  8. Extractor: the engine model, not the docs' example model; langchain/langmem defaults otherwise.
ISOLATION: every namespace starts with ("tmb", <run namespace>); the adapter only lists, searches, exports and deletes
  under its own prefix, so concurrent runs on one Postgres database never see each other's items. In-process stores
  belong to one backend instance; nothing is module-global.
SNAPSHOT: every item under the run prefix (namespace relative to the prefix, key, value) plus the vector the store
  embedded for each item's index text, captured from the store's own embed calls. Restore puts the items back
  through the store's normal `put`, and the embed function serves those saved vectors, so restore makes no LLM call
  and no embedding call. Item timestamps (created_at / updated_at) are set by the store at restore time, as they are
  at ingestion time in a fresh run.
POSTGRES: PostgresStore creates its vector table with the first run's `dims`; a database then serves one embedding
  size only, and the adapter refuses a mismatch with a config error (use one database per embedder).
TEST SHIM NOTE: with the test-only cli_shim extractor, the memory manager's update path fails: whenever the target
  namespace already holds memories, trustcall offers its `PatchDoc` tool, whose `planned_edits` field asks the model to
  "think step-by-step, reasoning over each required update", and the CLI model's safeguards refuse that request as
  reasoning extraction (every attempt; trustcall then retries up to LangGraph's recursion limit). Conversations into
  an empty namespace (insert-only) work. Native API extractors are not affected by the shim; whether a provider's own
  safeguards refuse the same tool schema must be checked in the pilot.
UNSUPPORTED: none of the agent operations; `expire` without new text is a no-op (the store has no validity windows;
  the structured header carries valid_to in the text). LangGraph TTLs are wall-clock minutes, not validity dates.
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from teammembench.v2.backend import (
    Departure,
    Hit,
    Item,
    MemoryBackendV2,
    Message,
    UnsupportedOperation,
)
from teammembench.v2.engine import EngineConfig, EngineConfigError

PG_ENV = "TMB_LANGMEM_PG_URI"
ORG = "org"
_LABEL_OK = re.compile(r"[^a-zA-Z0-9_@:+-]")  # LangGraph namespace labels may not contain "."
_PAGE = 1000


def _label(s: str) -> str:
    return _LABEL_OK.sub("-", str(s)) or "-"


def _pkg_version(name: str) -> str:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:  # noqa: BLE001
        return ""


def pg_vector_dims(uri: str) -> int | None:
    """The vector size of an existing PostgresStore vector table (pgvector keeps it in atttypmod), or None."""
    import psycopg

    with psycopg.connect(uri, autocommit=True) as conn:
        row = conn.execute("SELECT a.atttypmod FROM pg_attribute a WHERE a.attrelid = to_regclass('store_vectors') "
                           "AND a.attname = 'embedding'").fetchone()
    return int(row[0]) if row and row[0] and row[0] > 0 else None


def _content_text(value: dict[str, Any]) -> str:
    c = value.get("content")
    if isinstance(c, dict) and isinstance(c.get("content"), str):
        return c["content"]
    if isinstance(c, str):
        return c
    return json.dumps(c if c is not None else value, ensure_ascii=False, sort_keys=True)


def _memory_value(text: str, **fields: Any) -> dict[str, Any]:
    """The memory manager's item shape (kind + content), with provenance fields alongside."""
    v: dict[str, Any] = {"kind": "Memory", "content": {"content": text}}
    v.update({k: x for k, x in fields.items() if x not in (None, "") and k not in ("kind", "content")})
    return v


def _recorder(inner: Any) -> Any:
    """Wrap the engine embedder: remember each document text's vector, so a snapshot holds the vectors the store
    embedded and a restore re-puts items without embedding again. Queries go straight to the embedder."""
    from langchain_core.embeddings import Embeddings  # imported lazily with the package

    class Recorder(Embeddings):
        def __init__(self) -> None:
            self.inner = inner
            self.vectors: dict[str, list[float]] = {}
            self.calls = 0  # embedding requests for document texts not seen before
            self.lock = threading.Lock()

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            with self.lock:
                missing = [t for t in dict.fromkeys(texts) if t not in self.vectors]
            if missing:
                vecs = self.inner.embed_documents(missing)
                with self.lock:
                    self.calls += 1
                    for t, v in zip(missing, vecs):
                        self.vectors[t] = [float(x) for x in v]
            with self.lock:
                return [list(self.vectors[t]) for t in texts]

        def embed_query(self, text: str) -> list[float]:
            return [float(x) for x in self.inner.embed_query(text)]

    return Recorder()


class LangMemBackend(MemoryBackendV2):
    SYSTEM = "langmem"
    PACKAGE = "langmem"
    departures = [
        Departure("Pre-written records stored as store items (key = record_id, manager item shape + envelope)",
                  "LangMem's manager extracts from conversations; written memories are stored directly (hot path)",
                  "records recalled verbatim; LLM extraction only on conversations (X6)"),
        Departure("Agent remember/revise/delete and harness changes use BaseStore put/delete, not manage_memory tool",
                  "the tool's {content} values are unreadable by the store manager in the same namespace",
                  "none on retrieval"),
        Departure("Envelope fields stored in the item value and embedded by the default '$' index",
                  "LangGraph items have no separate metadata", "slight ranking effect"),
        Departure(f"S2 in-process InMemoryStore unless {PG_ENV} is set (then LangGraph PostgresStore)",
                  "keyless local runs", "none on retrieval"),
        Departure("S2 scope separation by namespace (org,team) / (org,user,<person>), enforced by the adapter",
                  "LangGraph store has no per-caller access control outside LangGraph Platform", "X5 S2 harness-enforced"),
        Departure("Conversations: one store-manager call per conversation, messages as user 'Name: text'; new "
                  "memories re-put with the session id", "multi-person chat has no assistant turns; changes must find "
                  "derived memories", "one extra embedding per new memory"),
        Departure("Embeddings: engine embedder via OpenAIEmbeddings; ctx-length check off for compatible endpoints; "
                  "document vectors memoised by text", "one engine embedder for all systems; snapshots",
                  "none on retrieval"),
        Departure("Extractor: engine model via init_chat_model", "one extractor model for all systems (D2)",
                  "model differs from docs' example"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None, pg_uri: str | None = None, shared_store: Any | None = None,
                 chat_model: Any | None = None, embeddings: Any | None = None) -> None:
        import langmem  # imported here so the harness loads without the package installed
        from langgraph.store.memory import InMemoryStore

        self._langmem = langmem
        self._InMemoryStore = InMemoryStore
        self.VERSION = _pkg_version("langmem")
        self.engine = engine if engine is not None else EngineConfig.from_env()
        self._root = Path(root or tempfile.mkdtemp(prefix="tmb-langmem-"))
        self._ns = _label(namespace or uuid.uuid4().hex[:12])[:60]
        self._prefix = ("tmb", self._ns)
        self._pg_uri = pg_uri if pg_uri is not None else (os.environ.get(PG_ENV) or None)
        self._shared_store = shared_store
        # engine models (fail fast on missing / unsupported vendors)
        self._chat = chat_model if chat_model is not None else self._make_chat()
        inner = embeddings if embeddings is not None else self._make_embeddings()
        self._emb = _recorder(inner)
        self._dims = self.engine.dims() if embeddings is None else None
        self._stores: dict[str, Any] = {}
        self._pg_ctx: Any = None
        self._managers: dict[tuple[str, ...], Any] = {}
        self._lock = threading.RLock()
        self._setup = ""

    # ---------------------------------------------------------------- engine

    def _make_chat(self):
        from langchain.chat_models import init_chat_model

        e = self.engine.require_extractor(self.SYSTEM, ("openai", "openai_compat", "cli_shim", "anthropic"))
        if e.vendor == "anthropic":
            return init_chat_model(e.model, model_provider="anthropic", api_key=e.api_key)
        kw: dict[str, Any] = {"api_key": e.api_key or "unused"}
        if e.base_url:
            kw["base_url"] = e.base_url
        return init_chat_model(e.model, model_provider="openai", **kw)

    def _make_embeddings(self):
        from langchain_openai import OpenAIEmbeddings

        e = self.engine.require_embedder(self.SYSTEM, ("openai", "openai_compat", "cli_shim"))
        kw: dict[str, Any] = {"model": e.model, "api_key": e.api_key or "unused"}
        if e.base_url:
            kw["base_url"] = e.base_url
        if e.vendor != "openai":
            kw["check_embedding_ctx_length"] = False
        if self.engine.embed_dims and e.vendor == "openai" and e.model.startswith("text-embedding-3"):
            kw["dimensions"] = self.engine.embed_dims
        return OpenAIEmbeddings(**kw)

    def _index(self) -> dict[str, Any]:
        if self._dims is None:
            self._dims = len(self._emb.embed_query("dimension probe"))
        return {"dims": self._dims, "embed": self._emb}

    # ---------------------------------------------------------------- placement helpers

    def _is_server(self, store: str) -> bool:
        return store == "shared" and (self._shared_store is not None or bool(self._pg_uri))

    def _store(self, store: str):
        with self._lock:
            if store not in self._stores:
                if store == "shared" and self._shared_store is not None:
                    self._stores[store] = self._shared_store
                elif store == "shared" and self._pg_uri:
                    self._stores[store] = self._open_pg()
                else:
                    self._stores[store] = self._InMemoryStore(index=self._index())
            return self._stores[store]

    def _open_pg(self):
        from langgraph.store.postgres import PostgresStore

        self._pg_ctx = PostgresStore.from_conn_string(self._pg_uri, pool_config={"min_size": 1, "max_size": 4},
                                                      index=self._index())
        st = self._pg_ctx.__enter__()
        for attempt in range(5):  # concurrent runs may race on the migrations table
            try:
                st.setup()
                break
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(0.5 * (attempt + 1))
        have = pg_vector_dims(self._pg_uri)
        if have is not None and have != self._dims:
            self._pg_ctx.__exit__(None, None, None)
            self._pg_ctx = None
            raise EngineConfigError(f"{PG_ENV} database stores {have}-dim vectors but the embedder gives {self._dims}: "
                                    "PostgresStore fixes the vector size when its tables are created; use a database "
                                    "per embedding size")
        return st

    def _person_ns(self, store: str) -> tuple[str, ...]:
        return (*self._prefix, "memories", _label(store))

    def _team_ns(self) -> tuple[str, ...]:
        return (*self._prefix, ORG, "team")

    def _user_ns(self, person: str) -> tuple[str, ...]:
        return (*self._prefix, ORG, "user", _label(person))

    def _write_ns(self, store: str, scope: str | None, owner: str | None) -> tuple[str, ...]:
        if store != "shared":
            return self._person_ns(store)
        return self._user_ns(owner) if scope == "private" and owner else self._team_ns()

    def _readable(self, store: str, as_person: str) -> list[tuple[str, ...]]:
        if store != "shared":
            return [self._person_ns(store)]
        return [self._team_ns(), self._user_ns(as_person)]

    def _all_items(self, store: str, prefix: tuple[str, ...] | None = None) -> list[Any]:
        """Every item under this run's prefix (or a narrower one) in a store; other runs' namespaces never listed."""
        st, out, offset = self._store(store), [], 0
        while True:
            page = st.search(prefix or self._prefix, limit=_PAGE, offset=offset)
            out += page
            if len(page) < _PAGE:
                return out
            offset += _PAGE

    def _manager(self, store: str, ns: tuple[str, ...]):
        with self._lock:
            if ns not in self._managers:
                self._managers[ns] = self._langmem.create_memory_store_manager(
                    self._chat, namespace=ns, store=self._store(store))
            return self._managers[ns]

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task.get("setup", "")
        for s in stores:
            self._store(s)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        st = self._store(store)
        for it in items:
            env = it.envelope
            ns = self._write_ns(store, env.get("scope"), env.get("owner"))
            fields = {k: v for k, v in env.items() if isinstance(v, (str, int, float, bool))}
            fields.setdefault("record_id", it.record_id)
            st.put(ns, it.record_id, _memory_value(it.text, **fields))
        return [it.record_id for it in items]

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        ns = self._write_ns(store, "team", None)
        st = self._store(store)
        before = {it.key for it in self._all_items(store, ns)}
        convo = [{"role": "user", "content": f"{m.name}: {m.text}"} for m in messages]
        puts = self._manager(store, ns).invoke({"messages": convo})
        for p in puts or []:
            pns, key = tuple(p["namespace"]), p["key"]
            if key in before:
                continue
            cur = st.get(pns, key)
            if cur is None:
                continue
            st.put(pns, key, {**cur.value, "record_id": session_id, "session": session_id, "source": "conversation"})

    def _find(self, store: str, record_id: str) -> list[Any]:
        """Items derived from a harness record: keyed by it, or carrying it as record_id (conversation memories)."""
        st = self._store(store)
        found = {(tuple(i.namespace), i.key): i for i in st.search(self._prefix, filter={"record_id": record_id},
                                                                     limit=_PAGE)}
        for ns in {tuple(i.namespace) for i in self._all_items(store)}:
            got = st.get(ns, record_id)
            if got is not None:
                found[(ns, record_id)] = got
        return list(found.values())

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        hits = self._find(store, target_id)
        if not hits:
            raise KeyError(target_id)
        st = self._store(store)
        for it in hits:
            if op == "delete":
                st.delete(tuple(it.namespace), it.key)
            elif text is not None:
                st.put(tuple(it.namespace), it.key, {**it.value, "content": {"content": text}})

    # ---------------------------------------------------------------- agent side

    def _hit(self, it: Any) -> Hit:
        meta = {k: v for k, v in it.value.items() if k != "content"}
        meta["namespace"] = list(it.namespace[len(self._prefix):])
        score = getattr(it, "score", None)
        if score is not None:
            meta["score"] = float(score)
        for k in ("created_at", "updated_at"):
            t = getattr(it, k, None)
            if t is not None:
                meta[k] = t.isoformat()
        return Hit(str(it.key), _content_text(it.value), meta)

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        st = self._store(store)
        found: list[Any] = []
        for ns in self._readable(store, as_person):
            found += st.search(ns, query=query or " ", limit=limit)
        found.sort(key=lambda i: i.score if getattr(i, "score", None) is not None else float("-inf"), reverse=True)
        return [self._hit(i) for i in found[:limit]]

    def _locate(self, store: str, record_id: str, as_person: str) -> tuple[tuple[str, ...], Any]:
        st = self._store(store)
        for ns in self._readable(store, as_person):
            got = st.get(ns, record_id)
            if got is not None:
                return ns, got
        raise KeyError(record_id)

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"scope must be private or team, got {scope!r}")
        key = str(uuid.uuid4())
        ns = self._write_ns(store, scope, as_person)
        self._store(store).put(ns, key, _memory_value(text, author=as_person, scope=scope,
                                                      owner=as_person if scope == "private" else None))
        return key

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        with self._lock:
            ns, cur = self._locate(store, record_id, as_person)
            self._store(store).put(ns, record_id, {**cur.value, "content": {"content": text}})

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        ns, _ = self._locate(store, record_id, as_person)
        self._store(store).delete(ns, record_id)

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        return [_content_text(i.value) for i in self._all_items(store)]

    # ---------------------------------------------------------------- pipeline side

    def _index_texts(self, value: dict[str, Any]) -> list[str]:
        from langgraph.store.base.embed import get_text_at_path

        return get_text_at_path(value, "$")

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        stores: dict[str, list[dict[str, Any]]] = {}
        vectors: dict[str, list[float]] = {}
        missing = 0
        for store in sorted(self._stores):
            rows = []
            items = sorted(self._all_items(store), key=lambda i: (i.created_at, i.updated_at))
            for it in items:
                rows.append({"namespace": list(it.namespace[len(self._prefix):]), "key": it.key, "value": it.value})
                for t in self._index_texts(it.value):
                    if t in self._emb.vectors:
                        vectors[t] = self._emb.vectors[t]
                    else:
                        missing += 1
            stores[store] = rows
        (dest / "langmem.json").write_text(json.dumps({"version": self.VERSION, "dims": self._dims, "stores": stores,
                                                       "vectors": vectors, "missing_vectors": missing}),
                                           encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        snap = json.loads((Path(src) / "langmem.json").read_text(encoding="utf-8"))
        if snap.get("dims") and self._dims is None:
            self._dims = int(snap["dims"])
        with self._emb.lock:
            self._emb.vectors.update(snap["vectors"])
        self.provision(task, stores)
        for store, rows in snap["stores"].items():
            st = self._store(store)
            for r in rows:
                st.put((*self._prefix, *r["namespace"]), r["key"], r["value"])

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d.update(engine=self.engine.describe(),
                 packages={"langmem": self.VERSION, "langgraph": _pkg_version("langgraph"),
                           "langchain": _pkg_version("langchain"), "langchain-openai": _pkg_version("langchain-openai"),
                           "langgraph-checkpoint-postgres": _pkg_version("langgraph-checkpoint-postgres")},
                 s2_store="postgres" if self._pg_uri else ("shared_store" if self._shared_store is not None
                                                            else "in_process"),
                 index={"dims": self._dims, "fields": ["$"]},
                 manager={"factory": "create_memory_store_manager", "schemas": ["Memory"], "enable_inserts": True,
                          "enable_deletes": False, "query_limit": 5, "query_model": None})
        return d

    def teardown(self) -> None:
        for store, st in list(self._stores.items()):
            if self._is_server(store):
                try:  # remove only this run's items from the shared store
                    for it in self._all_items(store):
                        st.delete(tuple(it.namespace), it.key)
                except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                    pass
        if self._pg_ctx is not None:
            try:
                self._pg_ctx.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
            self._pg_ctx = None
        self._stores.clear()
        self._managers.clear()
        shutil.rmtree(self._root, ignore_errors=True)


__all__ = ["PG_ENV", "EngineConfigError", "LangMemBackend"]
