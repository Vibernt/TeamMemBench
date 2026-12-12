"""
SYSTEM: graphrag   PACKAGE: graphrag (Microsoft; pin at freeze; developed against 3.3.0)   SETUPS: S1, S3
SETTINGS SOURCE: the project `graphrag init` writes (graphrag.cli.initialize.initialize_project_at: settings.yaml and
  prompts/), with its defaults for everything not named below: standard indexing method (docs/index/methods.md:
  "Standard ... is the default method"; FastGraphRAG is recommended there only for global-search summary questions,
  and memory recall is entity-specific local search), token chunking 1200/100 with encoding_model o200k_base (set
  explicitly), max_gleanings 1, claims off, json file cache, LanceDB vector store, retry exponential_backoff,
  local-search defaults (top_k_entities 10, top_k_relationships 10, text_unit_prop 0.5, community_prop 0.15,
  max_context_tokens 12000) and the CLI's query default community_level 2. LLM and embedder: the engine model through
  graphrag-llm (LiteLLM): `completion_models.default_completion_model` / `embedding_models.default_embedding_model`
  with model_provider openai (plus api_base for openai_compat and the TEST ONLY shim) or anthropic, api_key, model;
  `vector_store.vector_size` = the engine's embedding size. (graphrag 3.x names these `completion_models` /
  `embedding_models`; 2.x called them `models.default_chat_model` / `default_embedding_model`.)
LAYOUT: one graphrag project root per store (a person's own memory) at `<root>/<namespace>/<store>`, created with
  `graphrag init`, holding input/, output/ (parquet tables + lancedb), cache/, update_output/, logs/, prompts/.
  Each record is one input document: `input/<seq>-<record_id>.json`, read by graphrag's JSON input reader with
  id_column=id and title_column=title, so the document id and title are the harness record_id; the text is `Item.text`
  exactly as handed over (structured header + body, or raw body); every envelope field is stored in the document's
  `raw_data` (graphrag's native per-document field for structured inputs). `<seq>` keeps time order.
INDEXING: graphrag is a batch indexer. `ingest`, `ingest_session`, `remember` and changes with new text stage input
  documents; the index is built with `graphrag.api.build_index(config, method="standard")` on the first read of the
  store (recall, export, snapshot), so a task placement costs one build per store, not one per record. Documents
  staged after that are indexed on the next read with graphrag's incremental update (`build_index(...,
  is_update_run=True)`, the `graphrag update` command), which indexes the new documents and merges them in. In the
  matrix, the ingestion snapshot runs the build, so runs restore a built index.
FAILED RUNS: a failed build or update (graphrag raises e.g. "No relationships detected during extraction" when a batch
  yields no relationship) leaves the last good index (output/ is copied before an update and put back on failure),
  keeps the documents staged, records the error in describe()["index_errors"] and the project's tmb_index_failed.json,
  and is retried only once more documents are staged — what a graphrag user has after a failed `graphrag update`.
GRAPHRAG BEHAVIOUR KEPT: cluster_graph.use_lcc (default true) clusters only the largest connected component of each
  build's (or update delta's) graph, and local search loads only entities that belong to a community up to
  community_level (`read_indexer_entities`), so entities outside it, and records reachable only through them, are not
  recalled by local search. This is graphrag's default and is not changed.
RECALL: retrieval only. The local search engine is made by graphrag's own factory
  (`graphrag.query.factory.get_local_search_engine`, as `graphrag.api.local_search` does) and only its context builder
  runs: `LocalSearchMixedContext.build_context(query, **engine.context_builder_params)`; the answer-generating
  `search` is never called, so recall makes no chat call (one embedding call for the query). The context records are
  four tables; hits are its text units ("sources"), then entities, relationships and community reports, each in
  graphrag's order, cut at `limit`. A text-unit hit's id is its document id (= the record id) from graphrag's TextUnit
  (`document_id`); entity hits are `entity:<title>`, relationship hits `relation:<source> -> <target>`, report hits
  `report:<community>`. Metadata is the context row graphrag returned (minus the text) plus the text unit's ids.
CONVERSATIONS: `ingest_session` stores the transcript as one document (id = session id), one `Name (at): text` line per
  message; graphrag chunks and extracts it like any document.
DEPARTURES:
  1. Input is graphrag's JSON format, one file per record, with id_column/title_column (default input type is text,
     whose title is the file name and id a hash of the text) — so document ids are the harness record ids and the
     envelope is stored natively in raw_data — expected effect: none on extraction (same text; prepend_metadata stays
     off as by default).
  2. Lazy batch build: documents are staged and indexed (standard build, then incremental updates) on the store's next
     read, not per write — graphrag has no per-document insert, only batch index/update runs — expected effect: none
     on results; without a snapshot the build time falls on the first recall.
  3. Recall returns graphrag's local-search context records (retrieval only) instead of a generated answer, ordered
     text units, entities, relationships, community reports — the benchmark's recall returns records, and graphrag's
     context builder returns four tables, not one ranked list — expected effect: the source records come first
     within the 12-hit limit.
  4. A change with new text (supersede, or expire with text) adds the new text as a new document
     `<target>~<n>` (raw_data supersedes=<target>) through incremental update; the old document stays — graphrag
     3.3.0 has no document update or delete (its update run indexes new input documents only; documents removed from
     input are detected but not removed from the index) — expected effect: old and new text are both recallable.
     `expire` and `supersede` without text are no-ops (no validity windows; the structured header carries valid_to).
  5. The extractor and embedder are the benchmark's one engine model (TMB_EXTRACTOR / TMB_EMBEDDER) instead of
     graphrag's OpenAI defaults — preregistration D2 — expected effect: as for every LLM-using system.
  6. The configuration is built in Python from the `graphrag init` settings.yaml with absolute paths for input, output,
     cache, update_output, reporting, the LanceDB uri and the prompt files, and the API key kept in memory (the
     settings.yaml left in the project has `${GRAPHRAG_API_KEY}`); it is not loaded with `load_config`, which changes
     the process's working directory and loads `.env` into os.environ — expected effect: none.
  7. One process-wide event loop thread runs graphrag's indexing coroutines — graphrag-llm patches asyncio with
     nest_asyncio2 and LiteLLM keeps async clients per loop — expected effect: none on results.
ISOLATION: every store is its own graphrag project directory under root/<namespace>; graphrag keeps no index state
  outside the project (no module-level stores in this adapter; the loop thread holds no data). graphrag itself has
  process-wide side effects this adapter cannot avoid: `build_index` re-points the process-wide `graphrag` and
  `graphrag_llm` loggers to the current project's logs/ (INFO lines: workflow names and counts, never stored text), so
  concurrent builds may log into each other's logs/ file; graphrag-llm applies nest_asyncio2 at import; LiteLLM and
  graphrag's model factory cache clients keyed by their configuration. Teardown removes only root/<namespace>.
EXPORT: from the output parquet tables: text units, entity descriptions (`<title>: <description>`), relationship
  descriptions (`<source> -> <target>: <description>`) and community reports (full_content). Staged documents are
  indexed first. graphrag's LLM cache (cache/, prompts with source text) and the update backups in update_output/ also
  hold text; they are not exported.
SNAPSHOT: after building every store, each project's input/, output/ (parquet tables, LanceDB vectors, context and
  stats json) and cache/ are copied; restore runs `graphrag init` for a fresh project under this backend's namespace
  and copies them back, so no LLM or embedding call is redone (paths are rebuilt from the new root; LanceDB and the
  parquet tables hold no absolute paths).
TOKENIZER: chunking uses tiktoken o200k_base; LiteLLM's tokenizer for the completion model falls back to tiktoken for
  unknown model names. Where tiktoken's download host is unreachable, point TIKTOKEN_CACHE_DIR at a cache holding the
  encodings.
ENVIRONMENT: graphrag 3.3.0 pins litellm==1.100.1 (hence openai<3), pyarrow~=25 and lancedb~=0.38, which conflict with
  other systems' packages; install it in its own environment (e.g. a venv with --system-site-packages) for its cell.
UNSUPPORTED: S2 (no server or per-user access); agent `revise` and `delete`, and `apply_change(delete)`: graphrag
  3.3.0 has no per-document, entity, relationship or report update/delete, and its docs do not present re-indexing as
  the way to remove documents, so these raise UnsupportedOperation (unknown ids raise KeyError).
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
from teammembench.v2.engine import Endpoint, EngineConfig, EngineConfigError

_NAME_OK = re.compile(r"[^a-zA-Z0-9_.-]")
ENTITY = "entity:"
RELATION = "relation:"
REPORT = "report:"
REL_SEP = " -> "
EXTRACTOR_VENDORS = ("openai", "openai_compat", "cli_shim", "anthropic")
EMBEDDER_VENDORS = ("openai", "openai_compat", "cli_shim")
DEFAULT_METHOD = "standard"  # graphrag's default indexing method (docs/index/methods.md)
DEFAULT_COMMUNITY_LEVEL = 2  # `graphrag query` default --community-level
ENCODING_MODEL = "o200k_base"  # graphrag's default chunking encoding, set explicitly
COMPLETION_ID = "default_completion_model"
EMBEDDING_ID = "default_embedding_model"
SNAP_DIRS = ("input", "output", "cache")
TABLES = ("documents", "text_units", "entities", "relationships", "communities", "community_reports")
FAILED_FILE = "tmb_index_failed.json"  # the documents and error of the last failed index/update run
SNAP_FILES = (FAILED_FILE,)


class _LoopThread:
    """One event loop on a daemon thread; synchronous callers submit coroutines to it."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name="graphrag-loop", daemon=True)
        self._thread.start()

    def run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()


_LOOP: _LoopThread | None = None
_LOOP_LOCK = threading.Lock()


def _loop() -> _LoopThread:
    """The process-wide loop graphrag's coroutines run on (an executor, not a store: no data lives here)."""
    global _LOOP
    with _LOOP_LOCK:
        if _LOOP is None or _LOOP.loop.is_closed():
            _LOOP = _LoopThread()
        return _LOOP


def _safe(name: str) -> str:
    return _NAME_OK.sub("_", name)[:80] or "_"


def _model_entry(e: Endpoint, base: dict[str, Any]) -> dict[str, Any]:
    """A graphrag-llm ModelConfig dict for one engine endpoint, on top of the `graphrag init` entry."""
    out = dict(base)
    out["model"] = e.model
    if e.vendor == "anthropic":
        out["model_provider"] = "anthropic"
        out.pop("api_base", None)
    else:
        out["model_provider"] = "openai"
        if e.base_url:
            out["api_base"] = e.base_url
    out["api_key"] = e.api_key
    return out


class GraphRagBackend(MemoryBackendV2):
    SYSTEM = "graphrag"
    PACKAGE = "graphrag"
    departures = [
        Departure("JSON input, one document per record, id_column/title_column = record id, envelope in raw_data",
                  "document ids must be the harness record ids; raw_data is graphrag's native per-document field",
                  "none on extraction (same text; prepend_metadata off as by default)"),
        Departure("documents are staged and indexed in a batch (standard build, then incremental update) on the "
                  "store's next read", "graphrag has only batch index/update runs, no per-document insert",
                  "none on results; without a snapshot the build time falls on the first recall"),
        Departure("recall returns the local-search context records (retrieval only), ordered text units, entities, "
                  "relationships, community reports", "recall returns records; graphrag's context builder returns "
                  "four tables, not one ranking", "source records come first within the hit limit"),
        Departure("a change with new text adds a new document <target>~<n> by incremental update; the old one stays",
                  "graphrag 3.3.0 has no document update or delete", "old and new text are both recallable"),
        Departure("engine model (TMB_EXTRACTOR / TMB_EMBEDDER) instead of graphrag's OpenAI defaults",
                  "preregistration D2: one engine model for every system", "as for every LLM-using system"),
        Departure("config built in Python from the `graphrag init` settings.yaml with absolute paths; key in memory",
                  "load_config changes the process cwd and loads .env into os.environ", "none"),
        Departure("one process-wide event loop thread runs graphrag's indexing coroutines",
                  "graphrag-llm patches asyncio (nest_asyncio2); LiteLLM keeps async clients per loop",
                  "none on results"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None, method: str = DEFAULT_METHOD,
                 community_level: int = DEFAULT_COMMUNITY_LEVEL) -> None:
        import graphrag  # imported here so the harness loads without the package installed

        self._graphrag = graphrag
        try:
            self.VERSION = importlib.metadata.version("graphrag")
        except importlib.metadata.PackageNotFoundError:
            self.VERSION = getattr(graphrag, "__version__", "")
        self.engine = engine or EngineConfig.from_env()
        self._extractor = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
        self._embedder = self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
        for e in (self._extractor, self._embedder):
            if not e.api_key:
                raise EngineConfigError(f"{self.SYSTEM} needs an API key for {e.vendor}:{e.model} (graphrag-llm "
                                        "requires api_key with auth_method api_key)")
        self._dims = self.engine.dims()
        if not self._dims:
            raise EngineConfigError(f"{self.SYSTEM} needs the embedding size: set TMB_EMBED_DIMS")
        self.method = method
        self.community_level = community_level
        self._own_root = root is None
        self._root = Path(root or tempfile.mkdtemp(prefix="tmb-graphrag-"))
        self._ns = _safe(f"r{namespace or uuid.uuid4().hex[:12]}")[:40]
        self._lock = threading.RLock()
        self._store_locks: dict[str, threading.RLock] = {}
        self._configs: dict[str, Any] = {}
        self._search: dict[str, tuple[Any, dict[str, Any]]] = {}
        self.index_errors: list[dict[str, Any]] = []
        self._loop = _loop()

    # ---------------------------------------------------------------- projects

    def _base(self) -> Path:
        return self._root / self._ns

    def _project(self, store: str) -> Path:
        return self._base() / _safe(store)

    def _slock(self, store: str) -> threading.RLock:
        with self._lock:
            return self._store_locks.setdefault(store, threading.RLock())

    def _init_project(self, store: str) -> Path:
        """`graphrag init` for this store's project (settings.yaml, .env template, prompts/), once."""
        p = self._project(store)
        if not (p / "settings.yaml").exists():
            from graphrag.cli.initialize import initialize_project_at

            initialize_project_at(p, force=False, model=self._extractor.model, embedding_model=self._embedder.model)
            self._write_effective_settings(store)
        return p

    def _settings(self, store: str) -> dict[str, Any]:
        """The `graphrag init` settings with this backend's engine model, input format and absolute paths."""
        import yaml
        from graphrag.config.init_content import INIT_YAML

        p = self._project(store)
        data = yaml.safe_load(INIT_YAML.replace("<DEFAULT_COMPLETION_MODEL>", self._extractor.model)
                              .replace("<DEFAULT_EMBEDDING_MODEL>", self._embedder.model))
        chat, emb = data["completion_models"], data["embedding_models"]
        chat[COMPLETION_ID] = _model_entry(self._extractor, chat[COMPLETION_ID])
        emb[EMBEDDING_ID] = _model_entry(self._embedder, emb[EMBEDDING_ID])
        data["input"] = {"type": "json", "id_column": "id", "title_column": "title", "text_column": "text"}
        data["input_storage"]["base_dir"] = str(p / "input")
        data["output_storage"]["base_dir"] = str(p / "output")
        data["update_output_storage"] = {"type": "file", "base_dir": str(p / "update_output")}
        data["reporting"]["base_dir"] = str(p / "logs")
        data["cache"]["storage"]["base_dir"] = str(p / "cache")
        data["vector_store"]["db_uri"] = str(p / "output" / "lancedb")
        data["vector_store"]["vector_size"] = self._dims
        data["chunking"]["encoding_model"] = ENCODING_MODEL

        def absolute_prompts(node: Any) -> Any:
            if isinstance(node, dict):
                return {k: absolute_prompts(v) for k, v in node.items()}
            if isinstance(node, str) and node.startswith("prompts/"):
                return str(p / node)
            return node

        return absolute_prompts(data)

    def _write_effective_settings(self, store: str) -> None:
        """Leave the settings that ran in the project's settings.yaml (API keys as `${GRAPHRAG_API_KEY}`)."""
        import yaml

        data = self._settings(store)
        for group in ("completion_models", "embedding_models"):
            for entry in data[group].values():
                entry["api_key"] = "${GRAPHRAG_API_KEY}"
        (self._project(store) / "settings.yaml").write_text(
            "# `graphrag init` settings with the TeamMemBench adapter's overrides (v2/adapters/graphrag.py)"
            "\n"
            + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    def _config(self, store: str):
        with self._lock:
            cfg = self._configs.get(store)
            if cfg is None:
                from graphrag.config.models.graph_rag_config import GraphRagConfig

                self._init_project(store)
                cfg = GraphRagConfig(**self._settings(store))
                self._configs[store] = cfg
            return cfg

    def _known_stores(self) -> list[str]:
        with self._lock:
            return sorted(self._configs)

    # ---------------------------------------------------------------- documents and index

    def _input_docs(self, store: str) -> dict[str, dict[str, Any]]:
        d = self._project(store) / "input"
        out: dict[str, dict[str, Any]] = {}
        if d.exists():
            for f in sorted(d.glob("*.json")):
                doc = json.loads(f.read_text(encoding="utf-8"))
                out[str(doc["id"])] = doc
        return out

    def _has_output(self, store: str) -> bool:
        """A complete index: every output table graphrag's local search reads."""
        out = self._project(store) / "output"
        return all((out / f"{t}.parquet").exists() for t in TABLES)

    def _indexed_ids(self, store: str) -> set[str]:
        if not self._has_output(store):
            return set()
        return {str(x) for x in self._tables(store)["documents"]["id"]}

    def _stage(self, store: str, doc_id: str, text: str, fields: dict[str, Any]) -> str:
        with self._slock(store):
            self._config(store)
            d = self._project(store) / "input"
            d.mkdir(parents=True, exist_ok=True)
            if doc_id in self._input_docs(store):
                raise ValueError(f"{self.SYSTEM}: document {doc_id!r} already exists in store {store!r}")
            seq = len(list(d.glob("*.json"))) + 1
            doc = {k: v for k, v in fields.items() if k not in ("id", "title", "text") and v not in ("", None)}
            doc.update(id=doc_id, title=doc_id, text=text)
            tmp = d / f".{seq:06d}-{_safe(doc_id)}.tmp"
            tmp.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
            tmp.rename(d / f"{seq:06d}-{_safe(doc_id)}.json")
            return doc_id

    def _staged(self, store: str) -> list[str]:
        indexed = self._indexed_ids(store)
        return [i for i in self._input_docs(store) if i not in indexed]

    def _failure_file(self, store: str) -> Path:
        return self._project(store) / FAILED_FILE

    def _ensure_index(self, store: str) -> None:
        """Index staged documents: a standard build the first time, graphrag's incremental update afterwards.

        A failed run (e.g. graphrag's "No relationships detected during extraction" for a delta without relationships)
        leaves the last good index in place, as for a graphrag user whose `graphrag update` fails: the documents stay
        staged, the error is kept (describe()["index_errors"] and FAILED_FILE in the project), and the run is retried
        only once more documents are staged."""
        with self._slock(store):
            staged = self._staged(store)
            if not staged:
                return
            ff = self._failure_file(store)
            if ff.exists() and json.loads(ff.read_text(encoding="utf-8")).get("staged") == staged:
                return
            from graphrag import api

            update = self._has_output(store)
            out = self._project(store) / "output"
            backup = self._project(store) / f".output-before-{uuid.uuid4().hex[:8]}"
            if update:
                shutil.copytree(out, backup)
            self._search.pop(store, None)
            try:
                results = self._loop.run(api.build_index(self._config(store), method=self.method,
                                                         is_update_run=update))
                errors = [f"{r.workflow}: {r.error!r}" for r in results if r.error is not None]
            except Exception as e:  # noqa: BLE001 - kept like a failed `graphrag index` run
                errors = [repr(e)]
            self._search.pop(store, None)
            if not errors:
                indexed = self._indexed_ids(store)
                missing = [i for i in staged if i not in indexed]
                if missing:
                    errors = [f"documents not indexed: {missing}"]
            if errors:
                shutil.rmtree(out, ignore_errors=True)
                if update:
                    backup.rename(out)  # the last good index
                msg = f"graphrag {'update' if update else 'index'} failed: " + "; ".join(errors)
                ff.write_text(json.dumps({"staged": staged, "error": msg}, indent=2), encoding="utf-8")
                with self._lock:
                    self.index_errors.append({"store": store, "documents": staged, "error": msg[:2000]})
                return
            shutil.rmtree(backup, ignore_errors=True)
            ff.unlink(missing_ok=True)

    def _tables(self, store: str) -> dict[str, Any]:
        """The index's output tables, read with graphrag's own DataReader (typed columns), cached per build."""
        cached = self._search.get(store)
        if cached is not None:
            return cached[1]
        from graphrag.data_model.data_reader import DataReader
        from graphrag_storage import create_storage
        from graphrag_storage.tables.table_provider_factory import create_table_provider

        cfg = self._config(store)
        provider = create_table_provider(cfg.table_provider, storage=create_storage(cfg.output_storage))
        reader = DataReader(provider)

        async def read() -> dict[str, Any]:
            out = {name: await getattr(reader, name)() for name in TABLES}
            out["covariates"] = await reader.covariates() if await provider.has("covariates") else None
            return out

        tables = self._loop.run(read())
        self._search[store] = (None, tables)
        return tables

    def _engine(self, store: str):
        """graphrag's local search engine for the store, built by graphrag's own factory as `api.local_search` does."""
        cached = self._search.get(store)
        if cached is not None and cached[0] is not None:
            return cached[0]
        from graphrag.config.embeddings import entity_description_embedding
        from graphrag.query.factory import get_local_search_engine
        from graphrag.query.indexer_adapters import (
            read_indexer_covariates,
            read_indexer_entities,
            read_indexer_relationships,
            read_indexer_reports,
            read_indexer_text_units,
        )
        from graphrag.utils.api import get_embedding_store

        cfg = self._config(store)
        t = self._tables(store)
        lvl = self.community_level
        engine = get_local_search_engine(
            config=cfg,
            reports=read_indexer_reports(t["community_reports"], t["communities"], lvl),
            text_units=read_indexer_text_units(t["text_units"]),
            entities=read_indexer_entities(t["entities"], t["communities"], lvl),
            relationships=read_indexer_relationships(t["relationships"]),
            covariates={"claims": read_indexer_covariates(t["covariates"]) if t["covariates"] is not None else []},
            description_embedding_store=get_embedding_store(config=cfg.vector_store,
                                                            embedding_name=entity_description_embedding),
            response_type="Multiple Paragraphs",  # the CLI default; unused, the answer step never runs
        )
        self._search[store] = (engine, t)
        return engine

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        if task.get("setup") == "S2" or "shared" in stores:
            raise UnsupportedOperation("graphrag runs in S1 and S3 only (a library with no server or per-user access)")
        for s in stores:
            self._config(s)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        return [self._stage(store, it.record_id, it.text, dict(it.envelope)) for it in items]

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        text = "\n".join(f"{m.name} ({m.at}): {m.text}" for m in messages)
        self._stage(store, session_id, text, {"source": "conversation", "session": session_id,
                                              "participants": sorted({m.by for m in messages}),
                                              "written_at": messages[0].at if messages else ""})

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        with self._slock(store):
            if not self._project(store).exists() or target_id not in self._input_docs(store):
                raise KeyError(target_id)
            if op == "delete":
                raise UnsupportedOperation("graphrag cannot delete a document from its index (no delete API in "
                                           f"graphrag {self.VERSION})")
            if text is None:
                return  # no validity windows or superseded status in graphrag (departure 4)
            n = 1
            docs = self._input_docs(store)
            while f"{target_id}~{n}" in docs:
                n += 1
            self._stage(store, f"{target_id}~{n}", text, {"supersedes": target_id, "author": as_person,
                                                           "change": op})

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        if not query.strip() or limit <= 0 or not self._project(store).exists():
            return []
        with self._slock(store):
            self._ensure_index(store)
            if not self._has_output(store):
                return []
            engine = self._engine(store)
            result = engine.context_builder.build_context(query=query, **engine.context_builder_params)
        return _hits(result.context_records, engine.context_builder.text_units)[:limit]

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        return self._stage(store, f"m-{uuid.uuid4().hex[:10]}", text,
                           {"author": as_person, "scope": scope, "source": "agent"})

    def _check_known(self, store: str, record_id: str) -> None:
        """KeyError for an id this store does not hold; otherwise the caller raises UnsupportedOperation."""
        if not self._project(store).exists():
            raise KeyError(record_id)
        with self._slock(store):
            if record_id in self._input_docs(store):
                return
            if not self._has_output(store):
                raise KeyError(record_id)
            t = self._tables(store)
            if record_id.startswith(ENTITY) and record_id[len(ENTITY):] in set(t["entities"]["title"]):
                return
            if record_id.startswith(RELATION) and REL_SEP in record_id:
                src, tgt = record_id[len(RELATION):].split(REL_SEP, 1)
                r = t["relationships"]
                if ((r["source"] == src) & (r["target"] == tgt)).any():
                    return
            reports = {str(c) for c in t["community_reports"]["community"]}
            if record_id.startswith(REPORT) and record_id[len(REPORT):] in reports:
                return
        raise KeyError(record_id)

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        self._check_known(store, record_id)
        raise UnsupportedOperation(f"graphrag cannot revise {record_id!r}: graphrag {self.VERSION} has no update for "
                                   "documents, entities, relationships or reports (remember the new text instead)")

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        self._check_known(store, record_id)
        raise UnsupportedOperation(f"graphrag cannot delete {record_id!r}: graphrag {self.VERSION} has no delete for "
                                   "documents, entities, relationships or reports")

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        if not self._project(store).exists():
            return []
        with self._slock(store):
            self._ensure_index(store)
            if not self._has_output(store):
                return []
            t = self._tables(store)
        out = [str(x) for x in t["text_units"]["text"]]
        out += [f"{r.title}: {r.description}" for r in t["entities"].itertuples()]
        out += [f"{r.source}{REL_SEP}{r.target}: {r.description}" for r in t["relationships"].itertuples()]
        out += [str(x) for x in t["community_reports"]["full_content"]]
        return out

    # ---------------------------------------------------------------- pipeline side

    def snapshot(self, dest: Path) -> None:
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        manifest: dict[str, Any] = {"system": self.SYSTEM, "version": self.VERSION, "method": self.method,
                                    "embedder": self._embedder.model, "dims": self._dims, "stores": {}}
        for s in self._known_stores():
            with self._slock(s):
                self._ensure_index(s)
                p = self._project(s)
                for sub in SNAP_DIRS:
                    if (p / sub).exists():
                        shutil.copytree(p / sub, dest / _safe(s) / sub, ignore=shutil.ignore_patterns("*.tmp"))
                for f in SNAP_FILES:
                    if (p / f).exists():
                        (dest / _safe(s)).mkdir(parents=True, exist_ok=True)
                        shutil.copy2(p / f, dest / _safe(s) / f)
                manifest["stores"][s] = {"dir": _safe(s), "indexed": self._has_output(s)}
        (dest / "graphrag.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        src = Path(src)
        manifest = json.loads((src / "graphrag.json").read_text(encoding="utf-8"))
        for s, info in manifest["stores"].items():
            with self._slock(s):
                p = self._project(s)
                if any((p / sub).exists() and any((p / sub).iterdir()) for sub in SNAP_DIRS):
                    raise RuntimeError(f"restore needs a fresh backend; {p} holds data")
                self._init_project(s)
                for sub in SNAP_DIRS:
                    if (src / info["dir"] / sub).exists():
                        shutil.rmtree(p / sub, ignore_errors=True)
                        shutil.copytree(src / info["dir"] / sub, p / sub)
                for f in SNAP_FILES:
                    if (src / info["dir"] / f).exists():
                        shutil.copy2(src / info["dir"] / f, p / f)
                self._config(s)
                self._search.pop(s, None)
        self.provision(task, stores)

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "engine": self.engine.describe(),
                "settings": {"method": self.method, "community_level": self.community_level,
                             "input": "json, one document per record (id/title = record id, envelope in raw_data)",
                             "recall": "local search context only (LocalSearchMixedContext.build_context)",
                             "encoding_model": ENCODING_MODEL, "vector_store": "lancedb",
                             "vector_size": self._dims},
                "index_errors": list(self.index_errors)}

    def teardown(self) -> None:
        with self._lock:
            self._search.clear()
            self._configs.clear()
        shutil.rmtree(self._base(), ignore_errors=True)
        if self._own_root:
            shutil.rmtree(self._root, ignore_errors=True)
        else:
            try:
                self._root.rmdir()  # only if nothing else lives there
            except OSError:
                pass


def _row_meta(row: dict[str, Any], drop: tuple[str, ...]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k not in drop}


def _hits(records: dict[str, Any], text_units: dict[str, Any]) -> list[Hit]:
    """graphrag's local-search context records as hits: sources (text units), entities, relationships, reports."""
    by_short = {str(u.short_id): u for u in text_units.values()}
    hits: list[Hit] = []

    def rows(name: str) -> list[dict[str, Any]]:
        df = records.get(name)
        if df is None or len(df) == 0:
            return []
        return [{k: (v.item() if hasattr(v, "item") else v) for k, v in r.items()} for r in df.to_dict("records")]

    for r in rows("sources"):
        u = by_short.get(str(r.get("id")))
        meta = _row_meta(r, ("text",))
        if u is not None:
            meta.update(text_unit_id=u.id, document_id=u.document_id)
        hits.append(Hit(str(u.document_id) if u is not None and u.document_id else f"text_unit:{r.get('id')}",
                        str(r.get("text", "")), meta))
    for r in rows("entities"):
        hits.append(Hit(f"{ENTITY}{r.get('entity')}", f"{r.get('entity')}: {r.get('description', '')}",
                        _row_meta(r, ("description",))))
    for r in rows("relationships"):
        hits.append(Hit(f"{RELATION}{r.get('source')}{REL_SEP}{r.get('target')}",
                        f"{r.get('source')}{REL_SEP}{r.get('target')}: {r.get('description', '')}",
                        _row_meta(r, ("description",))))
    for r in rows("reports"):
        hits.append(Hit(f"{REPORT}{r.get('id')}", str(r.get("content", "")), _row_meta(r, ("content",))))
    return hits
