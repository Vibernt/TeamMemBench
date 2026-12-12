"""
SYSTEM: lightrag   PACKAGE: lightrag-hku (pin at freeze; developed against 1.5.8)   SETUPS: S1, S3
SETTINGS SOURCE: LightRAG's SDK guide (docs/ProgramingWithCore.md) and its officially supported OpenAI-compatible
  demo (examples/lightrag_openai_compatible_demo.py): default file storages (JsonKVStorage, NanoVectorDBStorage,
  NetworkXStorage, JsonDocStatusStorage), default chunking (fixed-token, 1200/100), default gleaning, default LLM cache,
  default tokenizer (TiktokenTokenizer), QueryParam defaults (mode "mix", top_k, chunk_top_k, token budgets). LLM:
  the engine extractor through `openai_complete_if_cache` (or `anthropic_complete_if_cache` for an anthropic engine)
  with the engine's base_url and api_key, exactly as the demo's `llm_model_func`. Embeddings: the engine embedder
  through `openai_embed.func` with base_url, wrapped in `EmbeddingFunc(embedding_dim=engine.dims())`.
LAYOUT: one LightRAG instance per store (a person's own memory): working_dir `<root>/<store>`, workspace
  `<namespace>__<store>`. Each record is inserted as one LightRAG document whose doc id is the harness record_id
  (`ainsert(text, ids=[record_id])`); the text is `Item.text` exactly as handed over (structured header + body, or raw
  body). LightRAG documents carry no free-form metadata, so the envelope reaches LightRAG only through the header text.
CONVERSATIONS: `ingest_session` inserts the whole transcript as one document (doc id = session id), one
  `Name (at): text` line per message; LightRAG chunks and extracts it like any document (its native ingestion).
RECALL: `aquery_data` (LightRAG's documented retrieval-only API; it runs the query pipeline with
  only_need_context=True and never calls the answer model) in the default mode, "mix" (knowledge graph + vector
  chunks). Mix mode makes one LLM call per new query for LightRAG's own keyword extraction (cached in its LLM cache).
  Hits are LightRAG's retrieved chunks, then entities, then relationships, cut at `limit`. Chunk hits carry the
  document id (the record id) as `id`, read from LightRAG's own chunk store (`full_doc_id`); entity hits have id
  `entity:<name>`, relationship hits `relation:<src> -> <tgt>`. Metadata is the item LightRAG returned (minus the
  text). Text is the chunk content, `<name> (<type>): <description>` for entities, `<src> -> <tgt>: <description>` for
  relationships (the fields LightRAG's own context shows its answer model).
CHANGES: delete -> `adelete_by_doc_id(id, delete_llm_cache=True)`; supersede (and expire with new text) -> delete the
  old document and insert the new text under the same doc id, LightRAG's documented way to replace a document
  (it has no in-place document update); expire without text -> no-op. A change applies to everything LightRAG derived
  from that document (its chunks, and entities/relations only it supports; shared ones are rebuilt by LightRAG).
  Agent `revise`/`delete` take the same ids recall returns: a doc id (as above), `entity:<name>` (`aedit_entity` with
  a new description / `adelete_by_entity`) or `relation:<src> -> <tgt>` (`aedit_relation` / `adelete_by_relation`).
DEPARTURES:
  1. `delete_llm_cache=True` on every document deletion (default False) — a deletion is meant to forget, and
     LightRAG's extraction cache otherwise keeps the deleted text (prompt and extraction result) — LightRAG forgets
     more completely on X8; surviving documents are rebuilt from their own cache rows, as by default.
  2. `file_paths=[record_id]` on insert (default "unknown_source") — LightRAG's citation field is the only per-document
     field it returns in retrieval results; it makes entity/relationship hits name the records they came from — the
     agent can trace KG items to records; no effect on ranking.
  3. One process-wide event loop thread runs every LightRAG coroutine in the process (LightRAG is async-only; its
     shared-storage locks bind to an event loop) — none on results.
  4. A document LightRAG rejects as a duplicate of existing content (its native content-hash dedupe) maps to the
     original document's id: `ingest`/`remember` return that id instead of failing — none on results.
ISOLATION: LightRAG keeps process-global state in `lightrag.kg.shared_storage` (pipeline_status, namespace data and
  locks, the default workspace, a registry allowing one working_dir per workspace per process). All of it is keyed by
  workspace, and every workspace is `<namespace>__<store>`, unique per backend, so two backends (even in one process,
  even restored from the same snapshot) never share LightRAG state or files. All files live under `root`; teardown
  finalizes this backend's instances and removes only `root`.
EXPORT: documents, chunks, entity and relationship descriptions, and the content side of LightRAG's LLM cache
  (`extract` and `summary` rows: prompts with the source text and their results). Query-side cache rows (`keywords`,
  `query`) hold the agent's own queries and are left out. `delete_llm_cache=True` removes a deleted document's
  `extract` rows; LightRAG keeps `summary` rows (merged entity descriptions), which export reports as stored.
SNAPSHOT: LightRAG keeps everything in files under each working_dir (kv json stores incl. the LLM cache,
  nano-vectordb vectors, the graphml graph, doc status, its configuration anchor). `snapshot` finalizes the instances
  (flushing every store), copies each store's working_dir (lock files excluded) and reopens lazily; `restore` copies
  them back and renames the workspace to this backend's (directory, the anchor's member list and the workspace keys
  of `kv_workspace_config.json`). LightRAG then opens with the recorded embedding baseline: no LLM or embedding call.
TOKENIZER: LightRAG's default TiktokenTokenizer needs the tiktoken encodings (o200k_base, cl100k_base) in a local
  cache when the encoding host is unreachable: LightRAG documents `lightrag-download-cache` into `~/.tiktoken_cache`
  or `TIKTOKEN_CACHE_DIR` (tiktoken verifies each file against its pinned SHA-256).
UNSUPPORTED: S2 (no private scope inside a workspace; issue #2220); `expire` without new text is a no-op because
  LightRAG has no validity windows (the structured header carries valid_to in the text).
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import re
import shutil
import tempfile
import threading
import uuid
from functools import partial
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

_NAME_OK = re.compile(r"[^a-zA-Z0-9_-]")
ENTITY = "entity:"
RELATION = "relation:"
REL_SEP = " -> "
EXTRACTOR_VENDORS = ("openai", "openai_compat", "cli_shim", "anthropic")
EMBEDDER_VENDORS = ("openai", "openai_compat", "cli_shim")
MAX_EMBED_TOKENS = 8192  # the value LightRAG's OpenAI-compatible demo uses
DEFAULT_QUERY_MODE = "mix"  # QueryParam's default mode
QUERY_CACHE_TYPES = ("keywords", "query")  # LLM-cache rows keyed by a query, not by stored content


class _LoopThread:
    """One event loop on a daemon thread; synchronous callers submit coroutines to it."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name="lightrag-loop", daemon=True)
        self._thread.start()

    def run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()


_LOOP: _LoopThread | None = None
_LOOP_LOCK = threading.Lock()


def _loop() -> _LoopThread:
    """The process-wide loop every LightRAG coroutine runs on (an executor, not a store: no data lives here)."""
    global _LOOP
    with _LOOP_LOCK:
        if _LOOP is None or _LOOP.loop.is_closed():
            _LOOP = _LoopThread()
        return _LOOP


def _safe(name: str) -> str:
    return _NAME_OK.sub("_", name)[:80] or "_"


def rebind_workspace(working_dir: Path, old: str, new: str) -> None:
    """Rename a copied LightRAG workspace inside `working_dir` so it can be opened under a new workspace name.

    LightRAG's file storages hold the workspace name in three places: the workspace directory, the configuration
    anchor's member list (`config_storage_anchor.json`) and the per-workspace configuration shard
    (`kv_workspace_config.json`, whose embedding-baseline keys start with the workspace). Data files do not name it.
    """
    wd = Path(working_dir)
    if old == new:
        return
    (wd / old).rename(wd / new)
    anchor = wd / "config_storage_anchor.json"
    if anchor.exists():
        a = json.loads(anchor.read_text(encoding="utf-8"))
        a["members"] = [new if m == old else m for m in a.get("members", [])]
        anchor.write_text(json.dumps(a, indent=2, sort_keys=True), encoding="utf-8")
    shard = wd / new / "kv_workspace_config.json"
    if shard.exists():
        out: dict[str, Any] = {}
        for k, v in json.loads(shard.read_text(encoding="utf-8")).items():
            if k.startswith(old + "/"):
                k = new + k[len(old):]
                if isinstance(v, dict):
                    v["_id"] = k
            if isinstance(v, dict):
                if v.get("workspace") == old:
                    v["workspace"] = new
                val = v.get("value")
                if k == "$meta/json_shard" and isinstance(val, dict) and val.get("workspace") == old:
                    val["workspace"] = new
            out[k] = v
        shard.write_text(json.dumps(out, indent=2, ensure_ascii=False), encoding="utf-8")


class LightRagBackend(MemoryBackendV2):
    SYSTEM = "lightrag"
    PACKAGE = "lightrag-hku"
    departures = [
        Departure("delete_llm_cache=True on every document deletion", "a deletion is meant to forget; LightRAG's "
                  "extraction cache otherwise keeps the deleted text", "more complete forgetting on X8"),
        Departure("file_paths=[record_id] on insert", "LightRAG's citation field is the only per-document field its "
                  "retrieval returns", "entity/relationship hits name their source records; no effect on ranking"),
        Departure("one process-wide event loop thread for all LightRAG coroutines", "LightRAG is async-only and its "
                  "shared-storage locks bind to an event loop", "none on results"),
        Departure("a document rejected by LightRAG's content-hash dedupe maps to the original document id",
                  "the harness needs an id for every write", "none on results"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None, query_mode: str = DEFAULT_QUERY_MODE) -> None:
        import lightrag  # imported here so the harness loads without the package installed

        self._lightrag = lightrag
        try:
            self.VERSION = importlib.metadata.version("lightrag-hku")
        except importlib.metadata.PackageNotFoundError:
            self.VERSION = getattr(lightrag, "__version__", "")
        self.engine = engine or EngineConfig.from_env()
        self._extractor = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
        self._embedder = self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
        self._dims = self.engine.dims()
        if not self._dims:
            raise EngineConfigError(f"{self.SYSTEM} needs the embedding size: set TMB_EMBED_DIMS")
        self.query_mode = query_mode
        self._root = Path(root or tempfile.mkdtemp(prefix="tmb-lightrag-"))
        self._ns = _safe(f"r{namespace or uuid.uuid4().hex[:12]}")[:40]
        self._rags: dict[str, Any] = {}
        self._known: set[str] = set()
        self._lock = threading.RLock()
        self._loop = _loop()

    # ---------------------------------------------------------------- LightRAG instances

    def _dir(self, store: str) -> Path:
        return self._root / _safe(store)

    def _ws(self, store: str) -> str:
        return f"{self._ns}__{_safe(store)}"

    def _llm_func(self):
        e = self._extractor
        if e.vendor == "anthropic":
            from lightrag.llm.anthropic import anthropic_complete_if_cache as complete
        else:
            from lightrag.llm.openai import openai_complete_if_cache as complete

        async def llm_model_func(prompt, system_prompt=None, history_messages=None, keyword_extraction=False,
                                 **kwargs):
            return await complete(e.model, prompt, system_prompt=system_prompt,
                                  history_messages=history_messages or [], api_key=e.api_key, base_url=e.base_url,
                                  **kwargs)

        return llm_model_func

    def _embedding_func(self):
        from lightrag.llm.openai import openai_embed
        from lightrag.utils import EmbeddingFunc

        e = self._embedder
        return EmbeddingFunc(embedding_dim=self._dims, max_token_size=MAX_EMBED_TOKENS, model_name=e.model,
                             func=partial(openai_embed.func, model=e.model, base_url=e.base_url, api_key=e.api_key))

    def _rag(self, store: str):
        with self._lock:
            rag = self._rags.get(store)
            if rag is None:
                d = self._dir(store)
                d.mkdir(parents=True, exist_ok=True)
                rag = self._lightrag.LightRAG(working_dir=str(d), workspace=self._ws(store),
                                              llm_model_func=self._llm_func(), llm_model_name=self._extractor.model,
                                              embedding_func=self._embedding_func())
                self._loop.run(rag.initialize_storages())  # also initializes this workspace's pipeline_status
                self._rags[store] = rag
                self._known.add(store)
            return rag

    def _run(self, coro: Any) -> Any:
        return self._loop.run(coro)

    def _close(self) -> None:
        with self._lock:
            for rag in self._rags.values():
                try:
                    self._run(rag.finalize_storages())
                except Exception:  # noqa: BLE001 - closing must not mask the run's result
                    pass
            self._rags.clear()

    # ---------------------------------------------------------------- document helpers

    def _insert(self, store: str, texts: list[str], ids: list[str]) -> list[str]:
        """Insert documents; returns each one's doc id (the original's id for LightRAG's content duplicates)."""
        rag = self._rag(store)
        track = self._run(rag.ainsert(texts, ids=ids, file_paths=list(ids)))
        status = self._run(rag.aget_docs_by_track_id(track))
        out = []
        for rid in ids:
            st = status.get(rid)
            if st is not None and _status(st) == "processed":
                out.append(rid)
                continue
            if st is not None and _status(st) == "failed":
                raise RuntimeError(f"LightRAG failed to index {rid}: {getattr(st, 'error_msg', '')}")
            dup = next((s for s in status.values() if getattr(s, "file_path", None) == rid
                        and (getattr(s, "metadata", None) or {}).get("is_duplicate")), None)
            if dup is not None:
                out.append(str(dup.metadata.get("original_doc_id") or rid))
                continue
            raise RuntimeError(f"LightRAG did not index {rid}: status {_status(st) if st else 'missing'}")
        return out

    def _has_doc(self, store: str, doc_id: str) -> bool:
        got = self._run(self._rag(store).aget_docs_by_ids([doc_id]))
        return doc_id in got

    def _delete_doc(self, store: str, doc_id: str) -> None:
        r = self._run(self._rag(store).adelete_by_doc_id(doc_id, delete_llm_cache=True))
        if r.status == "not_found":
            raise KeyError(doc_id)
        if r.status != "success":
            raise RuntimeError(f"LightRAG could not delete {doc_id}: {r.message}")

    def _replace_doc(self, store: str, doc_id: str, text: str) -> None:
        self._delete_doc(store, doc_id)
        self._insert(store, [text], [doc_id])

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        if task.get("setup") == "S2" or "shared" in stores:
            raise UnsupportedOperation("lightrag runs in S1 and S3 only (no private scope inside a workspace)")
        for s in stores:
            self._rag(s)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        if not items:
            return []
        return self._insert(store, [it.text for it in items], [it.record_id for it in items])

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        text = "\n".join(f"{m.name} ({m.at}): {m.text}" for m in messages)
        self._insert(store, [text], [session_id])

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        if not self._has_doc(store, target_id):
            raise KeyError(target_id)
        if op == "delete":
            self._delete_doc(store, target_id)
        elif text is not None:  # supersede, or expire with replacement text
            self._replace_doc(store, target_id, text)
        # expire without text: no validity windows in LightRAG (departure in the header)

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        if not query.strip():
            return []
        rag = self._rag(store)
        res = self._run(rag.aquery_data(query, param=self._lightrag.QueryParam(mode=self.query_mode)))
        data = res.get("data") or {} if isinstance(res, dict) else {}
        chunks = list(data.get("chunks") or [])
        doc_of: dict[str, str] = {}
        ids = [c["chunk_id"] for c in chunks if c.get("chunk_id")]
        if ids:
            rows = self._run(rag.text_chunks.get_by_ids(ids))
            doc_of = {cid: row.get("full_doc_id") for cid, row in zip(ids, rows) if row and row.get("full_doc_id")}
        hits: list[Hit] = []
        for c in chunks:
            meta = {k: v for k, v in c.items() if k != "content"}
            if c.get("chunk_id") in doc_of:
                meta["full_doc_id"] = doc_of[c["chunk_id"]]
            hits.append(Hit(doc_of.get(c.get("chunk_id"), c.get("chunk_id", "")), c.get("content", ""), meta))
        for e in data.get("entities") or []:
            meta = {k: v for k, v in e.items() if k != "description"}
            hits.append(Hit(f"{ENTITY}{e.get('entity_name')}",
                            f"{e.get('entity_name')} ({e.get('entity_type')}): {e.get('description', '')}", meta))
        for r in data.get("relationships") or []:
            meta = {k: v for k, v in r.items() if k != "description"}
            hits.append(Hit(f"{RELATION}{r.get('src_id')}{REL_SEP}{r.get('tgt_id')}",
                            f"{r.get('src_id')}{REL_SEP}{r.get('tgt_id')}: {r.get('description', '')}", meta))
        return hits[:limit]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        rid = f"m-{uuid.uuid4().hex[:10]}"
        return self._insert(store, [text], [rid])[0]

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        rag = self._rag(store)
        if record_id.startswith(ENTITY):
            name = record_id[len(ENTITY):]
            if not self._run(rag.chunk_entity_relation_graph.has_node(name)):
                raise KeyError(record_id)
            self._run(rag.aedit_entity(name, {"description": text}, allow_rename=False))
        elif record_id.startswith(RELATION):
            src, tgt = _rel(record_id)
            if not self._run(rag.chunk_entity_relation_graph.has_edge(src, tgt)):
                raise KeyError(record_id)
            self._run(rag.aedit_relation(src, tgt, {"description": text}))
        else:
            if not self._has_doc(store, record_id):
                raise KeyError(record_id)
            self._replace_doc(store, record_id, text)

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        rag = self._rag(store)
        if record_id.startswith(ENTITY):
            r = self._run(rag.adelete_by_entity(record_id[len(ENTITY):]))
        elif record_id.startswith(RELATION):
            r = self._run(rag.adelete_by_relation(*_rel(record_id)))
        else:
            self._delete_doc(store, record_id)
            return
        if r.status == "not_found":
            raise KeyError(record_id)
        if r.status != "success":
            raise RuntimeError(f"LightRAG could not delete {record_id}: {r.message}")

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        """Every text LightRAG holds for the store: documents, chunks, entity and relationship descriptions, and the
        content side of its LLM cache (extraction and description-summary prompts and results). Query-side cache rows
        (`keywords`, `query`) are left out: they hold the agent's own queries, not stored memory."""
        if store not in self._known and not self._dir(store).exists():
            return []
        rag = self._rag(store)

        async def collect() -> list[str]:
            out: list[str] = []
            for kv, fields in ((rag.full_docs, ("content",)), (rag.text_chunks, ("content",)),
                               (rag.llm_response_cache, ("original_prompt", "return"))):
                async for row in kv.iter_rows():
                    if row.get("cache_type") in QUERY_CACHE_TYPES:
                        continue
                    out += [row[f] for f in fields if isinstance(row.get(f), str) and row[f]]
            g = rag.chunk_entity_relation_graph
            for n in await g.get_all_nodes():
                out.append(f"{n.get('entity_id', n.get('id', ''))}: {n.get('description', '')}")
            for e in await g.get_all_edges():
                out.append(f"{e.get('source', '')}{REL_SEP}{e.get('target', '')}: {e.get('description', '')}")
            return out

        return self._run(collect())

    # ---------------------------------------------------------------- pipeline side

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        with self._lock:
            stores = sorted(self._known)
            self._close()  # finalize flushes every file storage; instances reopen lazily on next use
            manifest = {"system": self.SYSTEM, "version": self.VERSION, "embedder": self._embedder.model,
                        "dims": self._dims, "stores": {}}
            for s in stores:
                if self._dir(s).exists():
                    shutil.copytree(self._dir(s), dest / _safe(s), ignore=shutil.ignore_patterns("*.lock"))
                    manifest["stores"][s] = {"dir": _safe(s), "workspace": self._ws(s)}
        (dest / "lightrag.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        manifest = json.loads((src / "lightrag.json").read_text(encoding="utf-8"))
        with self._lock:
            for s, info in manifest["stores"].items():
                d = self._dir(s)
                if d.exists():
                    raise RuntimeError(f"restore needs a fresh backend; {d} exists")
                shutil.copytree(src / info["dir"], d)
                rebind_workspace(d, info["workspace"], self._ws(s))
                self._known.add(s)
        self.provision(task, stores)

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "engine": self.engine.describe(), "query_mode": self.query_mode,
                "storages": "LightRAG defaults (JsonKVStorage, NanoVectorDBStorage, NetworkXStorage, "
                            "JsonDocStatusStorage)"}

    def teardown(self) -> None:
        self._close()
        self._known.clear()
        shutil.rmtree(self._root, ignore_errors=True)


def _status(st: Any) -> str:
    s = getattr(st, "status", st)
    return str(getattr(s, "value", s))


def _rel(record_id: str) -> tuple[str, str]:
    body = record_id[len(RELATION):]
    if REL_SEP not in body:
        raise KeyError(record_id)
    src, tgt = body.split(REL_SEP, 1)
    return src, tgt
