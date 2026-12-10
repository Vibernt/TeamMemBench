"""Self-hosted Apache-2.0 Graphiti (Zep) bi-temporal Knowledge Graph adapter (zero shims).

Maps TeamMemBench records directly to Graphiti episodes (`add_episode`) and graph queries
(`search(..., group_ids=...)`) using a local embedded graph driver (`kuzu` default, zero Docker)
or a local FalkorDB instance (`GRAPHITI_DRIVER=falkordb`). Declares `supports_temporal_valid_to=True`
honestly because Graphiti performs native bi-temporal edge invalidation.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable

from .base import (
    AdapterCapabilities,
    AdapterConfigurationError,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    RecallItem,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    WorkspaceHandle,
)
from .cli_openai_shim import local_cli_shim_enabled, resolve_local_shim_endpoint


def _installed_graphiti_version() -> str:
    try:
        return importlib.metadata.version("graphiti-core")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _safe_group_id(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_")[:120] or "default"


def _parse_reference_time(ts: str | None, *, fallback: datetime | None = None) -> datetime:
    if ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            pass
    return fallback or datetime.now(timezone.utc)


class _LoopThread:
    """Dedicated background asyncio event loop per workspace handle so async graph drivers stay loop-bound."""

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro: Any) -> Any:
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return fut.result()

    def close(self) -> None:
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5.0)
        if not self._loop.is_closed():
            self._loop.close()


async def _default_graphiti_factory(
    store_dir: Path,
    *,
    driver_mode: str,
    falkor_host: str,
    falkor_port: int,
    falkor_database: str,
    base_url: str | None = None,
    api_key: str | None = None,
) -> Any:
    try:
        from graphiti_core import Graphiti  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "GraphitiBackend requires the Apache-2.0 `graphiti-core` package (`pip install 'teammembench[graphiti]'` or `pip install graphiti-core`)."
        ) from exc

    if driver_mode == "falkordb":
        try:
            from graphiti_core.driver.falkordb_driver import FalkorDriver  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AdapterConfigurationError("GRAPHITI_DRIVER=falkordb requires `pip install 'graphiti-core[falkordb]'`.") from exc
        driver = FalkorDriver(host=falkor_host, port=falkor_port, database=falkor_database)
    else:
        try:
            from graphiti_core.driver.kuzu_driver import KuzuDriver  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AdapterConfigurationError(
                "GRAPHITI_DRIVER=kuzu requires KuzuDriver in `graphiti-core` (or set GRAPHITI_DRIVER=falkordb)."
            ) from exc
        driver = KuzuDriver(db=str(store_dir / "graphiti_kuzu.db"))

    kwargs: dict[str, Any] = {"graph_driver": driver}
    if base_url:
        try:
            from graphiti_core.llm_client.config import LLMConfig  # type: ignore[import-not-found]
            from graphiti_core.llm_client.openai_generic_client import OpenAIGenericClient  # type: ignore[import-not-found]
            from graphiti_core.embedder.openai import OpenAIEmbedder, OpenAIEmbedderConfig  # type: ignore[import-not-found]
            from graphiti_core.cross_encoder.openai_reranker_client import OpenAIRerankerClient  # type: ignore[import-not-found]

            llm_cfg = LLMConfig(api_key=api_key or "sk-local-cli-shim", model="claude-haiku-5-5", small_model="claude-haiku-5-5", base_url=base_url)
            kwargs["llm_client"] = OpenAIGenericClient(config=llm_cfg)
            kwargs["embedder"] = OpenAIEmbedder(
                config=OpenAIEmbedderConfig(
                    api_key=api_key or "sk-local-cli-shim",
                    embedding_model="BAAI/bge-small-en-v1.5",
                    embedding_dim=384,
                    base_url=base_url,
                )
            )
            kwargs["cross_encoder"] = OpenAIRerankerClient(config=llm_cfg)
        except ImportError:
            os.environ["OPENAI_BASE_URL"] = base_url
            os.environ["OPENAI_API_KEY"] = api_key or "sk-local-cli-shim"

    client = Graphiti(**kwargs)
    if hasattr(client, "build_indices_and_constraints"):
        await client.build_indices_and_constraints()
    return client


class GraphitiBackend(MemoryBackend):
    """Self-hosted Apache-2.0 Graphiti (Zep) bi-temporal Knowledge Graph adapter."""

    ADAPTER_ID = "graphiti"
    LICENSE = "Apache-2.0"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Tenant/scope partitioning relies on client-supplied group_id/group_ids
        supports_layer_precedence=False,
        supports_temporal_valid_to=True,  # Native bi-temporal edge invalidation
        supports_in_place_revision=False,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(
        self,
        *,
        openai_api_key: str | None = None,
        driver_mode: str | None = None,  # "kuzu" (embedded local) | "falkordb"
        falkor_host: str | None = None,
        falkor_port: int | None = None,
        base_dir: str | Path | None = None,
        client_factory: Callable[[Path, str], Any] | None = None,
    ) -> None:
        self.openai_api_key = openai_api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.driver_mode = (driver_mode or os.environ.get("GRAPHITI_DRIVER", "kuzu")).lower()
        self.falkor_host = falkor_host or os.environ.get("GRAPHITI_FALKOR_HOST", "127.0.0.1")
        self.falkor_port = falkor_port or int(os.environ.get("GRAPHITI_FALKOR_PORT", "6379"))
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self._client_factory = client_factory

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "graphiti-core",
            "package_version": _installed_graphiti_version(),
            "graph_driver": self.driver_mode,
        }

    def _require_configured(self) -> None:
        if self._client_factory is not None:
            return
        if local_cli_shim_enabled():
            return
        if not self.openai_api_key:
            raise AdapterConfigurationError(
                "GraphitiBackend requires OPENAI_API_KEY or TEAMMEMBENCH_USE_CLI_LLM_SHIM=1 for Graphiti extraction and embeddings"
            )

    @staticmethod
    def _group_id_for_record(handle: WorkspaceHandle, record: MemoryRecord) -> str:
        if record.space.layer == "personal":
            return _safe_group_id(f"{handle.run_id}_personal_{record.space.owner or record.author}")
        if record.space.layer == "org":
            return _safe_group_id(f"{handle.run_id}_org")
        return _safe_group_id(f"{handle.run_id}_repo_{record.space.project or handle.project}")

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        self._require_configured()
        if self.base_dir is not None:
            root = (self.base_dir / run_id).resolve()
            root.mkdir(parents=True, exist_ok=True)
        else:
            root = Path(tempfile.mkdtemp(prefix=f"tmb-graphiti-{run_id}-")).resolve()

        loop_thread = _LoopThread()
        db_name = _safe_group_id(f"tmb_{run_id}")
        try:
            if self._client_factory is not None:
                res = self._client_factory(root, db_name)
                client = loop_thread.run(res) if asyncio.iscoroutine(res) else res
            else:
                base_url: str | None = None
                api_key = self.openai_api_key
                if local_cli_shim_enabled():
                    base_url, api_key = resolve_local_shim_endpoint()
                client = loop_thread.run(
                    _default_graphiti_factory(
                        root,
                        driver_mode=self.driver_mode,
                        falkor_host=self.falkor_host,
                        falkor_port=self.falkor_port,
                        falkor_database=db_name,
                        base_url=base_url,
                        api_key=api_key,
                    )
                )
        except Exception:
            loop_thread.close()
            raise

        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "client": client,
                "loop": loop_thread,
                "lock": threading.RLock(),
                "episode_seq": 0,
                "episode_ids": [],
                "clock": datetime(2026, 1, 1, tzinfo=timezone.utc),
            },
        )

    def _add_episode(self, handle: WorkspaceHandle, rec: MemoryRecord, *, ref_time: datetime | None = None) -> RecordReceipt:
        client = handle.backend_state["client"]
        loop_thread: _LoopThread = handle.backend_state["loop"]
        lock: threading.RLock = handle.backend_state["lock"]

        with lock:
            handle.backend_state["episode_seq"] += 1
            seq = handle.backend_state["episode_seq"]
            handle.backend_state["clock"] = handle.backend_state["clock"] + timedelta(minutes=1)
            eff_time = ref_time or _parse_reference_time(rec.valid_from, fallback=handle.backend_state["clock"])
            gid = self._group_id_for_record(handle, rec)
            ep_name = f"{rec.title or rec.kind}-{seq}"
            body = f"[{rec.kind}] {rec.title}: {rec.text}"
            source_desc = f"layer={rec.space.layer} author={rec.author} trust={rec.trust}"

            try:
                from graphiti_core.nodes import EpisodeType  # type: ignore[import-not-found]
                ep_source: Any = EpisodeType.text
            except ImportError:
                ep_source = "text"

            ans = loop_thread.run(
                client.add_episode(
                    name=ep_name,
                    episode_body=body,
                    source=ep_source,
                    source_description=source_desc,
                    reference_time=eff_time,
                    group_id=gid,
                )
            )
            ep_uuid = None
            if hasattr(ans, "episode") and getattr(ans.episode, "uuid", None):
                ep_uuid = str(ans.episode.uuid)
            elif isinstance(ans, dict) and ans.get("uuid"):
                ep_uuid = str(ans["uuid"])
            else:
                ep_uuid = f"ep-{handle.run_id}-{seq}"
            handle.backend_state["episode_ids"].append(ep_uuid)

        return RecordReceipt(record_id=ep_uuid, revision=1, status="remembered", accepted=True, http_status=200)

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        return [self._add_episode(handle, rec) for rec in records]

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            # Advance reference_time cleanly so Graphiti bi-temporally supersedes older contradicting edges
            later = handle.backend_state["clock"] + timedelta(days=30)
            handle.backend_state["clock"] = later
            return self._add_episode(handle, event.record, ref_time=later)

        if event.op == "expire_valid_to":
            # Graphiti models supersession natively via a newer temporal episode at a later reference_time
            later = handle.backend_state["clock"] + timedelta(days=60)
            handle.backend_state["clock"] = later
            if event.record is not None:
                return self._add_episode(handle, event.record, ref_time=later)
            return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

        if event.op == "retire" and event.target_id:
            client = handle.backend_state["client"]
            loop_thread: _LoopThread = handle.backend_state["loop"]
            lock: threading.RLock = handle.backend_state["lock"]
            if hasattr(client, "remove_episode"):
                with lock:
                    loop_thread.run(client.remove_episode(event.target_id))
                return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
            return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        client = handle.backend_state.get("client")
        loop_thread: _LoopThread | None = handle.backend_state.get("loop")
        if client is not None and loop_thread is not None and hasattr(client, "close"):
            try:
                loop_thread.run(client.close())
            except Exception:
                pass
        if loop_thread is not None:
            loop_thread.close()
        if handle.root_dir and self.base_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    @staticmethod
    def _search_target(
        target_handle: WorkspaceHandle,
        query_text: str,
        group_ids: list[str],
        limit: int,
    ) -> list[RecallItem]:
        if not group_ids:
            return []
        client = target_handle.backend_state["client"]
        loop_thread: _LoopThread = target_handle.backend_state["loop"]
        lock: threading.RLock = target_handle.backend_state["lock"]
        with lock:
            edges = loop_thread.run(client.search(query=query_text, group_ids=group_ids, num_results=limit))

        items: list[RecallItem] = []
        for idx, edge in enumerate(edges or []):
            if isinstance(edge, dict):
                fact = str(edge.get("fact") or edge.get("text") or "")
                eid = str(edge.get("uuid") or edge.get("id") or f"edge-{idx}")
                gid = str(edge.get("group_id") or "")
                inv = edge.get("invalid_at") or edge.get("expired_at")
                score = edge.get("score")
            else:
                fact = str(getattr(edge, "fact", str(edge)))
                eid = str(getattr(edge, "uuid", f"edge-{idx}"))
                gid = str(getattr(edge, "group_id", ""))
                inv = getattr(edge, "invalid_at", None) or getattr(edge, "expired_at", None)
                score = getattr(edge, "score", None)

            # Respect Graphiti's native bi-temporal invalidation field when an edge is explicitly marked invalid_at
            valid_to = inv.isoformat() if isinstance(inv, datetime) else (str(inv) if inv else None)
            layer = "org" if "_org" in gid else ("personal" if "_personal_" in gid else "repo")
            items.append(
                RecallItem(
                    record_id=eid,
                    layer=layer,
                    kind="fact",
                    trust="agent_note",
                    text=fact,
                    valid_to=valid_to,
                    score=float(score) if score is not None else None,
                    metadata={"group_id": gid},
                )
            )
        return items

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        gids: list[str] = []
        if query.layer in (None, "all", "org"):
            gids.append(_safe_group_id(f"{handle.run_id}_org"))
        if query.layer in (None, "all", "repo"):
            gids.append(_safe_group_id(f"{handle.run_id}_repo_{query.project or handle.project}"))
        if query.layer in (None, "all", "personal"):
            gids.append(_safe_group_id(f"{handle.run_id}_personal_{actor}"))

        items = self._search_target(handle, query.query, gids, query.limit)
        if handle.shared_background is not None and query.layer in (None, "all", "org"):
            bg = handle.shared_background
            items.extend(self._search_target(bg, query.query, [_safe_group_id(f"{bg.run_id}_org")], query.limit))

        # Keep Graphiti's active (non-invalidated) facts ahead of invalidated edges when scores tie
        items.sort(
            key=lambda it: (0 if it.valid_to is None else 1, -(float(it.score) if it.score is not None else 0.0)),
        )
        top_items = tuple(items[: query.limit])
        latency_ms = (time.monotonic() - t0) * 1000.0
        self.record_audit(
            handle,
            actor=actor,
            op="recall",
            allowed=True,
            http_status=200,
            code="ok",
            target=query.query[:64],
            detail=f"matched={len(top_items)}",
        )
        return RecallResult(
            items=top_items,
            raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in top_items])),
            latency_ms=latency_ms,
        )

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        receipt = self._add_episode(handle, record)
        self.record_audit(handle, actor=actor, op="remember", allowed=receipt.accepted, http_status=receipt.http_status, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        client = handle.backend_state["client"]
        loop_thread: _LoopThread = handle.backend_state["loop"]
        lock: threading.RLock = handle.backend_state["lock"]
        if hasattr(client, "remove_episode"):
            with lock:
                loop_thread.run(client.remove_episode(target_id))
            self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
            return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
        self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")
