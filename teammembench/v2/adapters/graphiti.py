"""
SYSTEM: graphiti   PACKAGE: graphiti-core (pin at freeze; developed against 0.32.1), with the `relate` extra for the
  embedded graph database and the `anthropic` / `falkordb` extras where those are used
SETUPS: S1, S2, S3
SETTINGS SOURCE: graphiti README (https://github.com/getzep/graphiti, "Quick Start", "Installing with Relate Support",
  "Using Graphiti with OpenAI-compatible providers and local LLMs"), graph namespacing
  (https://help.getzep.com/graphiti/core-concepts/graph-namespacing), and graphiti's own defaults for everything
  else: `add_episode` one episode at a time per group, `update_communities=False`, no custom entity or edge types,
  SEMAPHORE_LIMIT from the environment (default 10), recall with the recipe behind `Graphiti.search()`
  (EDGE_HYBRID_SEARCH_RRF: BM25 + cosine over facts, reciprocal rank fusion) and empty SearchFilters, so edges that
  graphiti has invalidated are returned too, with their `invalid_at` / `expired_at` in the hit metadata.
DEPARTURES:
  1. graphiti-core is used as a library, not through its reference REST/MCP servers (handoff decision S4: the servers
     have no authentication and are reference code). Without a server configured, each store is an embedded Relate
     database (`RelateDriver`, the embedded driver graphiti documents; graphiti-core 0.32 no longer ships a Kuzu
     driver) under root/<namespace>/<store>/graph.relate — keyless, serverless runs, as chroma runs without
     CHROMA_HOST. With NEO4J_URI (+ NEO4J_USER, NEO4J_PASSWORD, optional NEO4J_DATABASE) or FALKORDB_HOST (+
     FALKORDB_PORT, FALKORDB_USERNAME, FALKORDB_PASSWORD) set, every store lives in that one shared graph database
     (the deployment the spec names for S2) — expected effect: none on extraction; retrieval may differ slightly
     between graph engines (each driver implements BM25 and vector search itself; on FalkorDB every group is its
     own graph, and graphiti searches the caller's groups one by one and concatenates the results).
  2. Scopes are group_ids: S2 `<ns>-team` and `<ns>-private-<person>`, S1/S3 `<ns>-own-<person>` (one group per
     person's store). graphiti allows only [A-Za-z0-9_-] in a group_id, so the spec's `private:<person>` is written
     `private-<person>`. Separation in S2 is by the adapter only ever searching and changing the caller's own and
     the team group (graphiti has no per-user access control; harness-enforced, spec §6.1) — expected effect: none on
     retrieval; X5 in S2 is harness-enforced.
  3. The extractor LLM and embedder are the benchmark's one engine model (TMB_EXTRACTOR / TMB_EMBEDDER), not
     graphiti's OpenAI defaults (preregistration D2): `OpenAIClient` for vendor openai, `OpenAIGenericClient` for
     OpenAI-compatible endpoints (the client the README names for them, default `json_schema` structured output),
     `AnthropicClient` for vendor anthropic; `small_model` is the same engine model; `OpenAIEmbedder` with the
     engine's base_url and `embedding_dim` = the engine's embedding size — expected effect: as for every LLM-using
     system.
  4. The cross-encoder is graphiti's `OpenAIRerankerClient` on the engine endpoint (an unused placeholder endpoint
     with an anthropic extractor). It is never called: the recall recipe above ranks by RRF, not by the
     cross-encoder (the reranker needs token logprobs, which not every endpoint returns) — expected effect: none.
  5. Recall runs the `Graphiti.search()` recipe through `search_()` with a per-call copy of the recipe, because
     `search()` writes the limit into the shared module-level recipe, which races between concurrent runs in one
     process — expected effect: none (same recipe, same filters).
  6. Envelope fields graphiti can store natively: record_id → episode `name`, source → `source_description`,
     written_at → `reference_time` (graphiti's own timestamp), scope/owner → group_id. graphiti episodes have no
     other per-episode metadata field that `add_episode` accepts, so author, role, approval, trust, validity window,
     supersedes and project reach graphiti only through the stored text (the structured header) — expected effect:
     on the raw variant those fields are not available to graphiti, by the spec's definition of raw.
  7. Conversations (X6) are one native message episode (`EpisodeType.message`, one "Name: text" line per message,
     name = session id, reference_time = the first message's time) — graphiti's native conversation ingestion.
  8. Changes: `delete` removes every episode named after the record with `remove_episode` (graphiti deletes the
     edges and entities only that episode supported and rebuilds the summaries of the rest); `supersede` or `expire`
     with new text add a new episode under the record's name in the same group, and graphiti's own edge
     invalidation marks contradicted facts invalid (graphiti's core feature); `supersede` / `expire` without text
     are no-ops (graphiti has no superseded status for an episode; the structured header already carries
     valid_to). The harness does not pass the change time, so the new episode's reference_time is the wall clock
     (later than every task time) — expected effect: graphiti treats the new text as the newest statement.
  9. Agent `remember` adds a text episode (source_description `agent`, reference_time = wall clock) and returns the
     episode uuid. `revise` / `delete` take an edge uuid (what recall returns) or an episode uuid: an edge is
     revised by setting its fact, re-embedding it and saving it (graphiti's EntityEdge CRUD API), and deleted with
     EntityEdge.delete; an episode is revised by `remove_episode` and re-adding the new text under the same uuid,
     and deleted with `remove_episode` (an episode revise stores the new text under the same uuid and lets
     `add_episode(uuid=...)` process it, so the id the agent holds stays valid) — expected effect: none.
  10. Telemetry off (GRAPHITI_TELEMETRY_ENABLED=false) — no phoning home — expected effect: none.
ISOLATION: every group_id starts with the run's namespace; embedded stores are separate Relate directories under
  root/<namespace>/<store>; on a shared server this backend only reads, changes, exports and deletes its own groups
  (with FalkorDB every group is its own graph), so concurrent runs on one database never see each other's records.
  Nothing is shared between backends in one process (each has its own event loop thread, drivers and clients).
SNAPSHOT: embedded mode only. Each store's Relate directory (episodes, entities, facts, embeddings, indexes) is copied
  with the store closed; restore copies it under the new namespace, reopens it and renames this run's group_ids in
  place with one Cypher SET per label — no LLM call, no embedding. With a server (Neo4j / FalkorDB) graphiti and its
  drivers offer no per-group export/import, so `supports_snapshot` is False and every run ingests.
EXPORT: every episode's content, every fact (entity edge, invalidated ones included) and every non-empty entity
  summary in the store's groups.
UNSUPPORTED: none of the agent operations.
MAINTAINER REVIEW: not yet invited.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import uuid as uuidlib
from typing import Any, Callable

from teammembench.v2.backend import Departure, Hit, Item, MemoryBackendV2, Message, UnsupportedOperation
from teammembench.v2.engine import EngineConfig, EngineConfigError

EXTRACTOR_VENDORS = ("openai", "openai_compat", "cli_shim", "anthropic")
EMBEDDER_VENDORS = ("openai", "openai_compat", "cli_shim")
_GID_BAD = re.compile(r"[^A-Za-z0-9_-]")
_SNAP_FILE = "graphiti.json"
_DB_DIR = "graph.relate"


def _safe(name: str) -> str:
    """graphiti group_ids allow only ASCII letters, digits, '-' and '_'."""
    return _GID_BAD.sub("_", str(name)) or "_"


def _when(ts: str | None) -> dt.datetime:
    if ts:
        try:
            t = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
        except ValueError:
            pass
    return dt.datetime.now(dt.timezone.utc)


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, (dt.datetime, dt.date)) else v


def _import_graphiti():
    os.environ.setdefault("GRAPHITI_TELEMETRY_ENABLED", "false")
    import graphiti_core
    from graphiti_core import Graphiti

    try:  # in case graphiti was imported before with telemetry on
        import graphiti_core.telemetry.telemetry as tel

        if hasattr(tel, "TELEMETRY_ENV_VAR"):
            os.environ[tel.TELEMETRY_ENV_VAR] = "false"
    except Exception:  # noqa: BLE001 - telemetry module layout differs between versions
        pass
    return graphiti_core, Graphiti


def _copy_tree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, dirs_exist_ok=False, copy_function=shutil.copy2)


class _Loop:
    """One asyncio loop on its own thread per backend: graphiti and its drivers are async and loop-bound."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._t = threading.Thread(target=self.loop.run_forever, daemon=True, name="tmb-graphiti-loop")
        self._t.start()

    def run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result()

    def close(self) -> None:
        async def drain() -> None:  # e.g. index builds a FalkorDB driver clone scheduled in the background
            tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        if self.loop.is_running():
            try:
                self.run(drain())
            except Exception:  # noqa: BLE001 - closing must not mask the caller's result
                pass
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
            self._t.join(timeout=10)
        if not self.loop.is_running() and not self.loop.is_closed():
            self.loop.close()


class GraphitiBackend(MemoryBackendV2):
    SYSTEM = "graphiti"
    PACKAGE = "graphiti-core"
    departures = [
        Departure("graphiti-core as a library; embedded Relate database per store unless NEO4J_URI or FALKORDB_HOST "
                  "point to one shared graph database",
                  "the reference servers have no auth (handoff S4); keyless, serverless local runs (chroma precedent); "
                  "graphiti-core 0.32 has no Kuzu driver",
                  "none on extraction; retrieval may differ slightly between graph engines"),
        Departure("scopes are group_ids <ns>-team / <ns>-private-<person> (S2) and <ns>-own-<person> (S1/S3); "
                  "':' written '-'; separation by searching only the caller's and the team's groups",
                  "graphiti group_ids allow [A-Za-z0-9_-] only and graphiti has no per-user access control",
                  "none on retrieval; X5 in S2 is harness-enforced"),
        Departure("extractor LLM and embedder are the benchmark's engine model (OpenAIClient / OpenAIGenericClient / "
                  "AnthropicClient; small_model = the same model; OpenAIEmbedder with the engine's dims)",
                  "one engine model for every system (preregistration D2)", "as for every LLM-using system"),
        Departure("cross-encoder is OpenAIRerankerClient on the engine endpoint and is never called",
                  "the search() recipe ranks by RRF; graphiti requires some cross-encoder object", "none"),
        Departure("recall runs the search() recipe (EDGE_HYBRID_SEARCH_RRF) via search_() with a per-call copy",
                  "search() mutates the shared module-level recipe's limit, which races between runs", "none"),
        Departure("only record_id (episode name), source (source_description), written_at (reference_time) and "
                  "scope (group_id) are stored natively; other envelope fields only in the text",
                  "add_episode has no other per-episode metadata field",
                  "on the raw variant graphiti does not see author, approval, trust or validity"),
        Departure("conversations are one EpisodeType.message episode of 'Name: text' lines",
                  "graphiti's native conversation ingestion", "none"),
        Departure("delete = remove_episode on every episode named after the record; supersede/expire with text add a "
                  "new episode (reference_time = wall clock) and graphiti invalidates contradicted edges itself; "
                  "supersede/expire without text are no-ops",
                  "graphiti has no superseded status; the harness does not pass the change time",
                  "the new text is the newest statement in graphiti's timeline"),
        Departure("remember adds an episode (returns its uuid); revise/delete act on an edge uuid (fact edited and "
                  "re-embedded, or deleted) or an episode uuid (remove_episode, re-added under the same uuid)",
                  "graphiti's CRUD API has no episode update", "none"),
        Departure("telemetry off", "no phoning home", "none"),
    ]
    supports_snapshot = True

    def __init__(self, root: str | Path | None = None, *, namespace: str | None = None,
                 engine: EngineConfig | None = None,
                 server_driver: Callable[[], Any] | None = None) -> None:
        """`server_driver`: a zero-argument callable that builds a graphiti GraphDriver for one shared graph
        database; it is called on this backend's own event loop. None: read NEO4J_URI / FALKORDB_HOST, else embedded."""
        graphiti_core, graphiti_cls = _import_graphiti()
        self._Graphiti = graphiti_cls
        try:
            self.VERSION = importlib.metadata.version("graphiti-core")
        except importlib.metadata.PackageNotFoundError:
            self.VERSION = getattr(graphiti_core, "__version__", "")
        self.engine = engine if engine is not None else EngineConfig.from_env()
        self._llm = self.engine.require_extractor(self.SYSTEM, EXTRACTOR_VENDORS)
        self._emb = self.engine.embedder
        if self._emb is not None:
            self.engine.require_embedder(self.SYSTEM, EMBEDDER_VENDORS)
            self._dims = self.engine.dims()
            if not self._dims:
                raise EngineConfigError(f"graphiti needs the embedding size of {self._emb.model!r}: set TMB_EMBED_DIMS")
        else:  # TMB_EMBEDDER empty: graphiti's own default embedder (OpenAI)
            if not os.environ.get("OPENAI_API_KEY"):
                raise EngineConfigError("graphiti's default embedder needs OPENAI_API_KEY (or set TMB_EMBEDDER)")
            from graphiti_core.embedder.client import EMBEDDING_DIM

            self._dims = self.engine.embed_dims or EMBEDDING_DIM
        self._server_factory, self._server_kind = self._server_from(server_driver)
        self.supports_snapshot = self._server_factory is None
        self._own_root = root is None
        self._root = Path(root) if root is not None else Path(tempfile.mkdtemp(prefix="tmb-graphiti-"))
        self._ns = _safe(namespace or uuidlib.uuid4().hex[:12])
        self._base = self._root / self._ns
        self._lock = threading.RLock()
        self._loop: _Loop | None = None
        self._g: dict[str, Any] = {}          # store -> Graphiti (embedded); "" -> the one Graphiti (server)
        self._groups: dict[str, set[str]] = {}  # store -> group_ids this backend wrote or restored
        self._clones: dict[str, Any] = {}       # FalkorDB: group_id -> driver bound to that group's graph
        self._setup = "S1"

    # ---------------------------------------------------------------- configuration

    @staticmethod
    def _server_from(server_driver: Callable[[], Any] | None) -> tuple[Callable[[], Any] | None, str]:
        if server_driver is not None:
            return server_driver, "given"
        if os.environ.get("NEO4J_URI"):
            def neo4j():
                from graphiti_core.driver.neo4j_driver import Neo4jDriver

                kw: dict[str, Any] = {}
                if os.environ.get("NEO4J_DATABASE"):
                    kw["database"] = os.environ["NEO4J_DATABASE"]
                return Neo4jDriver(os.environ["NEO4J_URI"], os.environ.get("NEO4J_USER", "neo4j"),
                                   os.environ.get("NEO4J_PASSWORD", ""), **kw)
            return neo4j, "neo4j"
        if os.environ.get("FALKORDB_HOST"):
            def falkor():
                from graphiti_core.driver.falkordb_driver import FalkorDriver

                return FalkorDriver(host=os.environ["FALKORDB_HOST"], port=int(os.environ.get("FALKORDB_PORT", "6379")),
                                    username=os.environ.get("FALKORDB_USERNAME") or None,
                                    password=os.environ.get("FALKORDB_PASSWORD") or None)
            return falkor, "falkordb"
        return None, "relate (embedded)"

    def _clients(self) -> tuple[Any, Any, Any]:
        """(llm_client, embedder, cross_encoder) built from the engine config."""
        from graphiti_core.cross_encoder.openai_reranker_client import OpenAIRerankerClient
        from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig
        from graphiti_core.llm_client.config import LLMConfig

        e = self._llm
        cfg = LLMConfig(api_key=e.api_key, model=e.model, small_model=e.model, base_url=e.base_url)
        if e.vendor == "anthropic":
            from graphiti_core.llm_client.anthropic_client import AnthropicClient

            llm = AnthropicClient(config=cfg)
            rerank_cfg = LLMConfig(api_key="unused-never-called", model=e.model, base_url="http://127.0.0.1:9/v1")
        elif e.vendor == "openai":
            from graphiti_core.llm_client.openai_client import OpenAIClient

            llm = OpenAIClient(config=cfg)
            rerank_cfg = cfg
        else:
            from graphiti_core.llm_client.openai_generic_client import OpenAIGenericClient

            llm = OpenAIGenericClient(config=cfg)
            rerank_cfg = cfg
        if self._emb is None:
            emb = OpenAIEmbedder(OpenAIEmbedderConfig(embedding_dim=self._dims))
        else:
            emb = OpenAIEmbedder(OpenAIEmbedderConfig(api_key=self._emb.api_key, embedding_model=self._emb.model,
                                                      embedding_dim=self._dims, base_url=self._emb.base_url))
        return llm, emb, OpenAIRerankerClient(config=rerank_cfg)

    # ---------------------------------------------------------------- async plumbing

    def _run(self, coro: Any) -> Any:
        if self._loop is None:
            self._loop = _Loop()
        return self._loop.run(coro)

    def _store_dir(self, store: str) -> Path:
        return self._base / _safe(store) / _DB_DIR

    def _graphiti(self, store: str) -> Any:
        key = "" if self._server_factory is not None else store
        with self._lock:
            if key not in self._g:
                self._g[key] = self._run(self._open(store))
            return self._g[key]

    async def _open(self, store: str) -> Any:
        if self._server_factory is not None:
            driver = self._server_factory()
        else:
            from graphiti_core.driver.relate_driver import RelateDriver

            path = self._store_dir(store)
            path.parent.mkdir(parents=True, exist_ok=True)
            driver = RelateDriver(str(path))
        llm, emb, rerank = self._clients()
        g = self._Graphiti(graph_driver=driver, llm_client=llm, embedder=emb, cross_encoder=rerank)
        await g.build_indices_and_constraints()
        return g

    @staticmethod
    def _is_falkor(g: Any) -> bool:
        from graphiti_core.driver.driver import GraphProvider

        return g.driver.provider == GraphProvider.FALKORDB

    def _drv(self, g: Any, gid: str) -> Any:
        """The driver for one group: FalkorDB keeps every group in its own graph; other drivers use one database."""
        if not self._is_falkor(g):
            return g.driver
        if gid not in self._clones:
            self._clones[gid] = g.driver.clone(database=gid)
        return self._clones[gid]

    # ---------------------------------------------------------------- scope mapping

    def _gid(self, store: str, scope: str | None = None, owner: str | None = None) -> str:
        if store != "shared":
            return f"{self._ns}-own-{_safe(store)}"
        return f"{self._ns}-private-{_safe(owner)}" if scope == "private" and owner else f"{self._ns}-team"

    def _readable(self, store: str, as_person: str) -> list[str]:
        if store != "shared":
            return [self._gid(store)]
        return [self._gid(store, "team"), self._gid(store, "private", as_person)]

    def _note_group(self, store: str, gid: str) -> None:
        self._groups.setdefault(store, set()).add(gid)

    # ---------------------------------------------------------------- graphiti calls (on the loop)

    async def _add(self, g: Any, *, name: str, body: str, source_description: str, when: dt.datetime, gid: str,
                   message: bool = False, uuid: str | None = None) -> Any:
        from graphiti_core.nodes import EpisodeType

        return await g.add_episode(name=name, episode_body=body, source_description=source_description,
                                   reference_time=when, source=EpisodeType.message if message else EpisodeType.text,
                                   group_id=gid, uuid=uuid)

    async def _replace_episode(self, g: Any, ep: Any, text: str, gid: str) -> Any:
        """Revise an episode: remove it and what only it produced, store the new text under the same uuid, and let
        add_episode process that stored episode (its documented `uuid` path)."""
        from graphiti_core.nodes import EpisodicNode

        await g.remove_episode(ep.uuid, group_id=gid)
        now = dt.datetime.now(dt.timezone.utc)
        await EpisodicNode(uuid=ep.uuid, name=ep.name, group_id=gid, labels=[], source=ep.source, content=text,
                           source_description=ep.source_description, created_at=now,
                           valid_at=now).save(self._drv(g, gid))
        return await g.add_episode(name=ep.name, episode_body=text, source_description=ep.source_description,
                                   reference_time=now, source=ep.source, group_id=gid, uuid=ep.uuid)

    async def _episodes(self, g: Any, gid: str) -> list[Any]:
        from graphiti_core.nodes import EpisodicNode

        return list(await EpisodicNode.get_by_group_ids(self._drv(g, gid), [gid]))

    async def _edges(self, g: Any, gid: str) -> list[Any]:
        from graphiti_core.edges import EntityEdge
        from graphiti_core.errors import GroupsEdgesNotFoundError

        try:
            return list(await EntityEdge.get_by_group_ids(self._drv(g, gid), [gid]))
        except GroupsEdgesNotFoundError:
            return []

    async def _entities(self, g: Any, gid: str) -> list[Any]:
        from graphiti_core.errors import GroupsNodesNotFoundError
        from graphiti_core.nodes import EntityNode

        try:
            return list(await EntityNode.get_by_group_ids(self._drv(g, gid), [gid]))
        except GroupsNodesNotFoundError:
            return []

    async def _find(self, g: Any, item_id: str, gids: list[str]) -> tuple[str, str, Any] | None:
        """('edge'|'episode', group_id, object) for a graphiti uuid in one of the groups, or None."""
        from graphiti_core.edges import EntityEdge
        from graphiti_core.nodes import EpisodicNode

        for gid in gids:
            drv = self._drv(g, gid)
            try:
                return "edge", gid, await EntityEdge.get_by_uuid(drv, item_id, group_id=gid)
            except Exception:  # noqa: BLE001 - not found (or a malformed id) in this group
                pass
            try:
                return "episode", gid, await EpisodicNode.get_by_uuid(drv, item_id, group_id=gid)
            except Exception:  # noqa: BLE001
                pass
        return None

    # ---------------------------------------------------------------- harness side

    def provision(self, task: dict[str, Any], stores: list[str]) -> None:
        self._setup = task.get("setup", self._setup)
        for s in stores:
            self._graphiti(s)

    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        ids: list[str] = []
        with self._lock:
            g = self._graphiti(store)
            for it in sorted(items, key=lambda x: _when((x.envelope or {}).get("written_at"))):  # time order
                env = it.envelope or {}
                gid = self._gid(store, env.get("scope"), env.get("owner"))
                self._note_group(store, gid)
                res = self._run(self._add(g, name=it.record_id, body=it.text,
                                          source_description=str(env.get("source") or "note"),
                                          when=_when(env.get("written_at")), gid=gid))
                ids.append(str(res.episode.uuid))
        return ids

    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        if not messages:
            return
        body = "\n".join(f"{m.name}: {m.text}" for m in messages)
        with self._lock:
            g = self._graphiti(store)
            gid = self._gid(store, "team")
            self._note_group(store, gid)
            self._run(self._add(g, name=session_id, body=body, source_description="conversation",
                                when=_when(messages[0].at), gid=gid, message=True))

    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        if op not in ("supersede", "expire", "delete"):
            raise UnsupportedOperation(op)
        with self._lock:
            g = self._graphiti(store)
            found = [(gid, ep) for gid in self._readable(store, as_person)
                     for ep in self._run(self._episodes(g, gid)) if ep.name == target_id]
            if not found:
                raise KeyError(target_id)
            if op == "delete":
                for gid, ep in found:
                    self._run(g.remove_episode(ep.uuid, group_id=gid))
                return
            if text is None:  # graphiti has no superseded / expired status for an episode (departure 8)
                return
            gid, ep = found[-1]
            self._run(self._add(g, name=target_id, body=text, source_description=ep.source_description,
                                when=dt.datetime.now(dt.timezone.utc), gid=gid))

    # ---------------------------------------------------------------- agent side

    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]:
        from graphiti_core.search.search_config_recipes import EDGE_HYBRID_SEARCH_RRF
        from graphiti_core.search.search_filters import SearchFilters

        if limit <= 0:
            return []
        with self._lock:
            g = self._graphiti(store)
            cfg = EDGE_HYBRID_SEARCH_RRF.model_copy(deep=True)
            cfg.limit = limit
            res = self._run(g.search_(query or " ", config=cfg, group_ids=self._readable(store, as_person),
                                      search_filter=SearchFilters()))
        hits = []
        for e in list(res.edges)[:limit]:
            meta = {"group_id": e.group_id, "name": e.name, "valid_at": _iso(e.valid_at),
                    "invalid_at": _iso(e.invalid_at), "expired_at": _iso(e.expired_at),
                    "created_at": _iso(e.created_at),
                    "reference_time": _iso(getattr(e, "reference_time", None)), "episodes": list(e.episodes or []),
                    "source_node_uuid": e.source_node_uuid, "target_node_uuid": e.target_node_uuid}
            if e.attributes:
                meta["attributes"] = dict(e.attributes)
            hits.append(Hit(str(e.uuid), str(e.fact), meta))
        return hits

    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str:
        if scope not in ("private", "team"):
            raise ValueError(f"scope must be private or team, got {scope!r}")
        with self._lock:
            g = self._graphiti(store)
            gid = self._gid(store, scope, as_person)
            self._note_group(store, gid)
            res = self._run(self._add(g, name=f"agent-{_safe(as_person)}-{uuidlib.uuid4().hex[:8]}", body=text,
                                      source_description="agent", when=dt.datetime.now(dt.timezone.utc), gid=gid))
        return str(res.episode.uuid)

    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None:
        with self._lock:
            g = self._graphiti(store)
            got = self._run(self._find(g, record_id, self._readable(store, as_person)))
            if got is None:
                raise KeyError(record_id)
            kind, gid, obj = got
            if kind == "edge":
                async def edit():
                    obj.fact = text
                    await obj.generate_embedding(g.embedder)
                    await obj.save(self._drv(g, gid))
                self._run(edit())
            else:
                self._run(self._replace_episode(g, obj, text, gid))

    def delete(self, store: str, record_id: str, *, as_person: str) -> None:
        with self._lock:
            g = self._graphiti(store)
            got = self._run(self._find(g, record_id, self._readable(store, as_person)))
            if got is None:
                raise KeyError(record_id)
            kind, gid, obj = got
            if kind == "edge":
                self._run(obj.delete(self._drv(g, gid)))
            else:
                self._run(g.remove_episode(obj.uuid, group_id=gid))

    # ---------------------------------------------------------------- grading side

    def export(self, store: str) -> list[str] | None:
        out: list[str] = []
        with self._lock:
            g = self._graphiti(store)
            for gid in sorted(self._groups.get(store, set())):
                out += [str(ep.content) for ep in self._run(self._episodes(g, gid))]
                out += [str(e.fact) for e in self._run(self._edges(g, gid))]
                out += [str(n.summary) for n in self._run(self._entities(g, gid)) if n.summary]
        return out

    def describe(self) -> dict[str, Any]:
        d = super().describe()
        d["engine"] = self.engine.describe()
        d["settings"] = {
            "graph_driver": self._server_kind, "embedding_dim": self._dims,
            "llm_client": {"anthropic": "AnthropicClient", "openai": "OpenAIClient"}.get(self._llm.vendor,
                                                                                         "OpenAIGenericClient"),
            "embedder": "OpenAIEmbedder", "cross_encoder": "OpenAIRerankerClient (not on the recall path)",
            "search_recipe": "EDGE_HYBRID_SEARCH_RRF (Graphiti.search default)", "search_filters": "none",
            "invalidated_edges": "returned (graphiti default), invalid_at/expired_at in metadata",
            "update_communities": False, "custom_entity_types": None,
            "semaphore_limit": os.environ.get("SEMAPHORE_LIMIT", "graphiti default (10)"),
            "snapshot": "relate directory copy" if self.supports_snapshot else "unsupported with a server",
        }
        return d

    # ---------------------------------------------------------------- pipeline side

    def _close_all(self) -> None:
        for g in list(self._g.values()):
            try:
                self._run(g.close())
            except Exception:  # noqa: BLE001 - closing must not mask the caller's result
                pass
        self._g.clear()
        self._clones.clear()

    def snapshot(self, dest: Path) -> None:
        if not self.supports_snapshot:
            raise UnsupportedOperation("snapshot: graphiti offers no per-group export/import on a shared server")
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        with self._lock:
            stores = sorted(self._g)
            self._close_all()  # flush and release every Relate store; they reopen on next use
            for s in stores:
                _copy_tree(self._store_dir(s), dest / "stores" / _safe(s) / _DB_DIR)
            meta = {"version": self.VERSION, "namespace": self._ns, "stores": stores, "dims": self._dims,
                    "groups": {s: sorted(self._groups.get(s, set())) for s in stores}, "setup": self._setup,
                    "driver": "relate"}
        (dest / _SNAP_FILE).write_text(json.dumps(meta), encoding="utf-8")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        if not self.supports_snapshot:
            raise UnsupportedOperation("restore: graphiti offers no per-group export/import on a shared server")
        src = Path(src)
        meta = json.loads((src / _SNAP_FILE).read_text(encoding="utf-8"))
        if meta.get("dims") != self._dims:
            raise EngineConfigError(f"snapshot has {meta.get('dims')}-dim vectors, this engine {self._dims}")
        old = meta["namespace"]
        with self._lock:
            for s in meta["stores"]:
                if s in self._g:
                    raise RuntimeError(f"restore needs a fresh backend; store {s!r} is already open")
                _copy_tree(src / "stores" / _safe(s) / _DB_DIR, self._store_dir(s))
                g = self._graphiti(s)
                for gid in meta["groups"].get(s, []):
                    new = self._ns + gid[len(old):] if gid.startswith(old + "-") else gid
                    if new != gid:
                        self._run(self._rename_group(g, gid, new))
                    self._note_group(s, new)
            self.provision(task, stores)

    @staticmethod
    async def _rename_group(g: Any, old: str, new: str) -> None:
        """Move a restored group to this run's namespace in place (no extraction, no embedding)."""
        await g.driver.execute_query("MATCH (n) WHERE n.group_id = $old SET n.group_id = $new", old=old, new=new)
        await g.driver.execute_query("MATCH ()-[e]->() WHERE e.group_id = $old SET e.group_id = $new",
                                     old=old, new=new)

    def teardown(self) -> None:
        with self._lock:
            if self._server_factory is not None and self._g.get("") is not None:
                try:
                    self._run(self._drop_groups(self._g[""]))
                except Exception:  # noqa: BLE001 - teardown must not mask the run's result
                    pass
            self._close_all()
            if self._loop is not None:
                self._loop.close()
                self._loop = None
            shutil.rmtree(self._base, ignore_errors=True)
            if self._own_root:
                shutil.rmtree(self._root, ignore_errors=True)

    async def _drop_groups(self, g: Any) -> None:
        """Remove only this run's groups (every group_id that starts with its namespace) from a shared server."""
        from graphiti_core.utils.maintenance.graph_data_operations import clear_data

        prefix = f"{self._ns}-"
        pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        await asyncio.gather(*pending, return_exceptions=True)  # e.g. index builds of FalkorDB driver clones
        if self._is_falkor(g):  # one graph per group, including graphs graphiti made for groups only read
            for name in await g.driver.client.list_graphs():
                if str(name).startswith(prefix):
                    await g.driver.client.select_graph(name).delete()
            return
        records, _, _ = await g.driver.execute_query(
            "MATCH (n) WHERE n.group_id STARTS WITH $prefix RETURN DISTINCT n.group_id AS gid", prefix=prefix)
        gids = sorted({r["gid"] for r in records if r.get("gid")} | {x for s in self._groups.values() for x in s})
        if gids:
            await clear_data(g.driver, group_ids=gids)
