"""Self-hosted MIT LightRAG (`lightrag-hku`) Dual-Level Knowledge Graph RAG adapter (zero shims).

Uses the open-source `lightrag-hku` library pointed at the localhost Claude Haiku + ONNX `fastembed`
OpenAI-compatible shim (`TEAMMEMBENCH_USE_CLI_LLM_SHIM=1`) or `OPENAI_API_KEY`. Partitions scopes
cleanly into isolated per-scope LightRAG working directories (`org`, `repo`, `personal:<actor>`),
with zero custom RBAC, zero `valid_to`, zero anchor-drift, and zero atomic coordination shims.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
import uuid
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
    copy_dir_isolated,
)
from .cli_openai_shim import local_cli_shim_enabled, resolve_local_shim_endpoint


def _installed_lightrag_version() -> str:
    try:
        return importlib.metadata.version("lightrag-hku")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _safe_dir(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", raw).strip("_")[:96] or "scope"


class _AsyncLoopThread:
    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def run(self, coro: Any) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result()

    def close(self) -> None:
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join(timeout=5.0)
        if not self._loop.is_closed():
            self._loop.close()


_SHARED_LOOP: _AsyncLoopThread | None = None
_SHARED_LOOP_LOCK = threading.Lock()


def _get_shared_loop() -> _AsyncLoopThread:
    """Return a single process-wide event loop for LightRAG 1.4.x `shared_storage` lock affinity."""
    global _SHARED_LOOP
    with _SHARED_LOOP_LOCK:
        if _SHARED_LOOP is None or _SHARED_LOOP._loop.is_closed():
            _SHARED_LOOP = _AsyncLoopThread()
        return _SHARED_LOOP


def _rebind_cloned_lightrag_scope(scope_dir: Path, old_ws: str | None, new_ws: str) -> None:
    """Prepare a copied LightRAG 1.4.x scope directory for opening under a distinct workspace ID."""
    for name in ("config_storage_anchor.json", ".lightrag_anchor.lock", ".lightrag_anchor_bind.lock"):
        (scope_dir / name).unlink(missing_ok=True)
    src_ws_dir: Path | None = None
    if old_ws and (scope_dir / old_ws).is_dir():
        src_ws_dir = scope_dir / old_ws
    else:
        subdirs = [p for p in scope_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
        if len(subdirs) == 1:
            src_ws_dir = subdirs[0]
    dst_ws_dir = scope_dir / new_ws
    if src_ws_dir is not None and src_ws_dir != dst_ws_dir:
        src_ws_dir.rename(dst_ws_dir)
    if dst_ws_dir.is_dir():
        for name in ("kv_workspace_config.json", ".lightrag_storage.lock"):
            (dst_ws_dir / name).unlink(missing_ok=True)


async def _default_lightrag_factory(
    scope_dir: Path,
    *,
    workspace: str,
    api_key: str,
    base_url: str | None,
    llm_model: str,
) -> Any:
    try:
        import numpy as np  # type: ignore[import-not-found]
        from lightrag import LightRAG  # type: ignore[import-not-found]
        from lightrag.llm.openai import openai_complete_if_cache, openai_embed  # type: ignore[import-not-found]
        from lightrag.utils import EmbeddingFunc  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "LightRagBackend requires `lightrag-hku` (`pip install lightrag-hku`)."
        ) from exc

    scope_dir.mkdir(parents=True, exist_ok=True)
    embed_dims = 384 if base_url else 1536

    async def _llm_fn(
        prompt: str,
        system_prompt: str | None = None,
        history_messages: list[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> str:
        return await openai_complete_if_cache(
            llm_model,
            prompt,
            system_prompt=system_prompt,
            history_messages=history_messages or [],
            api_key=api_key,
            base_url=base_url,
            **kwargs,
        )

    async def _emb_fn(texts: list[str]) -> Any:
        raw_fn = getattr(openai_embed, "func", openai_embed)
        vecs = await raw_fn(
            texts,
            model="BAAI/bge-small-en-v1.5" if base_url else "text-embedding-3-small",
            api_key=api_key,
            base_url=base_url,
        )
        return np.array(vecs, dtype=np.float32)

    rag = LightRAG(
        working_dir=str(scope_dir),
        workspace=workspace,
        llm_model_func=_llm_fn,
        embedding_func=EmbeddingFunc(embedding_dim=embed_dims, max_token_size=8192, func=_emb_fn),
    )
    if hasattr(rag, "initialize_storages"):
        await rag.initialize_storages()
    return rag


class LightRagBackend(MemoryBackend):
    """Self-hosted MIT LightRAG dual-level Knowledge Graph RAG adapter."""

    ADAPTER_ID = "lightrag"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=False,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(
        self,
        *,
        openai_api_key: str | None = None,
        openai_base_url: str | None = None,
        llm_model: str | None = None,
        query_mode: str = "hybrid",
        base_dir: str | Path | None = None,
        rag_factory: Callable[[Path], Any] | None = None,
    ) -> None:
        self.openai_api_key = openai_api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.openai_base_url = openai_base_url or os.environ.get("TEAMMEMBENCH_LOCAL_LLM_URL") or ""
        self.llm_model = llm_model or os.environ.get("LIGHTRAG_LLM_MODEL", "claude-haiku-5-5")
        self.query_mode = query_mode
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self._rag_factory = rag_factory

    def _resolve_llm_auth(self) -> tuple[str, str | None]:
        if self.openai_base_url:
            return self.openai_api_key or "sk-local-cli-shim", self.openai_base_url.rstrip("/")
        if local_cli_shim_enabled():
            url, key = resolve_local_shim_endpoint()
            return key, url
        return self.openai_api_key, None

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "lightrag-hku",
            "package_version": _installed_lightrag_version(),
            "query_mode": self.query_mode,
            "llm_provider": "local_cli_haiku_shim" if (self.openai_base_url or local_cli_shim_enabled()) else "openai",
        }

    def _require_configured(self) -> None:
        if self._rag_factory is not None:
            return
        key, url = self._resolve_llm_auth()
        if not key and not url:
            raise AdapterConfigurationError(
                "LightRagBackend requires TEAMMEMBENCH_USE_CLI_LLM_SHIM=1 or OPENAI_API_KEY"
            )

    @staticmethod
    def _scope_key(handle: WorkspaceHandle, rec: MemoryRecord) -> str:
        if rec.space.layer == "personal":
            return _safe_dir(f"personal_{rec.space.owner or rec.author}")
        if rec.space.layer == "org":
            return "org"
        return _safe_dir(f"repo_{rec.space.project or handle.project}")

    def _get_scope_rag(self, handle: WorkspaceHandle, scope_key: str) -> Any:
        rags: dict[str, Any] = handle.backend_state["rags"]
        workspaces: dict[str, str] = handle.backend_state.setdefault("workspaces", {})
        lock: threading.RLock = handle.backend_state["lock"]
        loop: _AsyncLoopThread = handle.backend_state["loop"]
        with lock:
            if scope_key not in rags:
                scope_dir = Path(handle.root_dir or "") / scope_key
                ws_id = workspaces.get(scope_key)
                if not ws_id:
                    ws_id = _safe_dir(f"{handle.run_id}_{scope_key}_{uuid.uuid4().hex[:6]}")
                    workspaces[scope_key] = ws_id
                if self._rag_factory is not None:
                    res = self._rag_factory(scope_dir)
                    rags[scope_key] = loop.run(res) if asyncio.iscoroutine(res) else res
                else:
                    api_key, base_url = self._resolve_llm_auth()
                    rags[scope_key] = loop.run(
                        _default_lightrag_factory(
                            scope_dir,
                            workspace=ws_id,
                            api_key=api_key,
                            base_url=base_url,
                            llm_model=self.llm_model,
                        )
                    )
            return rags[scope_key]

    def _finalize_handle_rags(self, handle: WorkspaceHandle) -> None:
        rags: dict[str, Any] = handle.backend_state.get("rags") or {}
        loop: _AsyncLoopThread | None = handle.backend_state.get("loop")
        if not rags or loop is None:
            rags.clear()
            return
        for rag in list(rags.values()):
            fin = getattr(rag, "finalize_storages", None)
            if callable(fin):
                try:
                    res = fin()
                    if asyncio.iscoroutine(res):
                        loop.run(res)
                except Exception:
                    pass
        rags.clear()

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
            root = Path(tempfile.mkdtemp(prefix=f"tmb-lightrag-{run_id}-")).resolve()
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "rags": {},
                "workspaces": {},
                "loop": _get_shared_loop(),
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        loop: _AsyncLoopThread = handle.backend_state["loop"]
        grouped: dict[str, list[tuple[str, str]]] = {}
        receipts: list[RecordReceipt] = []
        for rec in records:
            rid = rec.record_id or uuid.uuid4().hex
            skey = self._scope_key(handle, rec)
            grouped.setdefault(skey, []).append((rid, f"[{rec.kind}] {rec.title}\n{rec.text}"))
            receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))

        for skey, rows in grouped.items():
            rag = self._get_scope_rag(handle, skey)
            # Batch records per scope into compact chunks to avoid redundant per-record KG round-trips
            chunk_size = 20
            for i in range(0, len(rows), chunk_size):
                batch_text = "\n\n---\n\n".join(txt for _, txt in rows[i : i + chunk_size])
                if hasattr(rag, "ainsert"):
                    loop.run(rag.ainsert(batch_text))
                else:
                    rag.insert(batch_text)
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        self._finalize_handle_rags(handle)
        if handle.root_dir and (self.base_dir is None or handle.backend_state.get("is_cloned_snapshot")):
            shutil.rmtree(handle.root_dir, ignore_errors=True)
            parent = handle.backend_state.get("clone_parent")
            if parent:
                shutil.rmtree(parent, ignore_errors=True)

    def provision_base_snapshot(
        self,
        track: str,
        seed: int,
        records: list[MemoryRecord],
        *,
        personas: tuple[str, ...] = ("system",),
    ) -> WorkspaceHandle:
        base_handle = super().provision_base_snapshot(track, seed, records, personas=personas)
        # Finalize storages cleanly so all LightRAG JSON/graphml/vector files are flushed and quiescent on disk
        self._finalize_handle_rags(base_handle)
        return base_handle

    def clone_from_base_snapshot(
        self,
        base_handle: WorkspaceHandle,
        *,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        """Clone immutable LightRAG base directory (`cp -cR` / `copytree`, `0o700`) into an isolated per-task dir."""
        self._require_configured()
        tmp_parent = "/tmp" if Path("/tmp").is_dir() else None
        clone_parent = Path(tempfile.mkdtemp(prefix=f"tmb-lightrag-clone-{run_id}-", dir=tmp_parent)).resolve()
        clone_root = clone_parent / "ws"
        cloned_workspaces: dict[str, str] = {}
        base_workspaces: dict[str, str] = dict(base_handle.backend_state.get("workspaces") or {})
        base_repo_key = _safe_dir(f"repo_{base_handle.project}")
        task_repo_key = _safe_dir(f"repo_{project}")
        if base_handle.root_dir and Path(base_handle.root_dir).exists():
            copy_dir_isolated(base_handle.root_dir, clone_root)
            # Rebind base track repo dir (`repo_track_<track>`) to this task's repo scope dir (`repo_<project>`)
            base_repo_dir = clone_root / base_repo_key
            task_repo_dir = clone_root / task_repo_key
            if base_repo_dir.exists() and base_repo_dir != task_repo_dir:
                base_repo_dir.rename(task_repo_dir)
                if base_repo_key in base_workspaces:
                    base_workspaces[task_repo_key] = base_workspaces.pop(base_repo_key)
            # Rebind every cloned scope to a distinct LightRAG workspace ID so concurrent workers never share namespaces
            if self._rag_factory is None:
                for scope_dir in sorted(p for p in clone_root.iterdir() if p.is_dir()):
                    skey = scope_dir.name
                    new_ws = _safe_dir(f"{run_id}_{skey}_{uuid.uuid4().hex[:6]}")
                    _rebind_cloned_lightrag_scope(scope_dir, base_workspaces.get(skey), new_ws)
                    cloned_workspaces[skey] = new_ws
        else:
            clone_root.mkdir(parents=True, exist_ok=True)
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(clone_root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "rags": {},
                "workspaces": cloned_workspaces,
                "loop": _get_shared_loop(),
                "lock": threading.RLock(),
                "is_cloned_snapshot": True,
                "clone_parent": str(clone_parent),
            },
        )

    def cleanup_base_snapshot(self, base_handle: WorkspaceHandle) -> None:
        if base_handle.root_dir and self.base_dir is None:
            shutil.rmtree(base_handle.root_dir, ignore_errors=True)

    def _query_scope(self, target_handle: WorkspaceHandle, scope_key: str, layer: str, query_text: str) -> list[RecallItem]:
        scope_dir = Path(target_handle.root_dir or "") / scope_key
        if scope_key not in target_handle.backend_state["rags"]:
            # Lazy-open pre-populated scope directories cloned from an immutable base snapshot
            if not scope_dir.exists():
                return []
            self._get_scope_rag(target_handle, scope_key)
        rag = target_handle.backend_state["rags"][scope_key]
        loop: _AsyncLoopThread = target_handle.backend_state["loop"]
        try:
            from lightrag import QueryParam  # type: ignore[import-not-found]

            param = QueryParam(mode=self.query_mode, only_need_context=True)
        except Exception:
            param = None

        if hasattr(rag, "aquery"):
            ans = loop.run(rag.aquery(query_text, param=param) if param is not None else rag.aquery(query_text))
        else:
            ans = rag.query(query_text, param=param) if param is not None else rag.query(query_text)
        text = str(ans or "").strip()
        if not text:
            return []
        return [
            RecallItem(
                record_id=f"lightrag:{scope_key}",
                layer=layer,
                kind="fact",
                trust="agent_note",
                title=f"LightRAG ({self.query_mode}) {scope_key}",
                text=text[:6000],
                valid_to=None,
            )
        ]

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        items: list[RecallItem] = []
        if query.layer in (None, "all", "org"):
            items.extend(self._query_scope(handle, "org", "org", query.query))
            if handle.shared_background is not None:
                items.extend(self._query_scope(handle.shared_background, "org", "org", query.query))
        if query.layer in (None, "all", "repo"):
            items.extend(self._query_scope(handle, _safe_dir(f"repo_{query.project or handle.project}"), "repo", query.query))
        if query.layer in (None, "all", "personal"):
            items.extend(self._query_scope(handle, _safe_dir(f"personal_{actor}"), "personal", query.query))

        top = tuple(items[: query.limit])
        latency_ms = (time.monotonic() - t0) * 1000.0
        self.record_audit(
            handle,
            actor=actor,
            op="recall",
            allowed=True,
            http_status=200,
            code="ok",
            target=query.query[:64],
            detail=f"matched={len(top)}",
        )
        return RecallResult(
            items=top,
            raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in top])),
            latency_ms=latency_ms,
        )

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        receipt = self.seed_records(handle, [record])[0]
        self.record_audit(handle, actor=actor, op="remember", allowed=True, http_status=200, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501)
