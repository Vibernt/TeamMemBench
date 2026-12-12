"""Self-hosted Apache 2.0 Mem0 OSS (`mem0ai`) MemoryBackend adapter (zero local capability shims).

Uses the open-source `mem0ai` library (`from mem0 import Memory`) backed by a local on-disk
Qdrant vector store and user-supplied OpenAI extraction/embedding credentials (`OPENAI_API_KEY`).
Recommended for published competitive benchmarks because Mem0 OSS is Apache 2.0 licensed and
avoids the commercial anti-benchmarking clause in Mem0 Cloud's Platform Access & Usage Agreement.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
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
    copy_dir_isolated,
)
from .cli_openai_shim import local_cli_shim_enabled, resolve_local_shim_endpoint


def _installed_mem0_version() -> str:
    try:
        return importlib.metadata.version("mem0ai")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _default_memory_factory(config: dict[str, Any]) -> Any:
    # Disable Mem0's shared `~/.mem0/migrations_qdrant` telemetry store so concurrent
    # workers with isolated per-workspace Qdrant directories never collide on file locks.
    os.environ.setdefault("MEM0_TELEMETRY", "false")
    try:
        from mem0 import Memory  # type: ignore[import-not-found]
        import mem0.memory.main as _mem0_main  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "Mem0OssBackend requires the Apache-2.0 `mem0ai` package (`pip install 'teammembench[mem0-oss]'` or `pip install mem0ai`)."
        ) from exc
    if os.environ.get("MEM0_TELEMETRY", "").strip().lower() in ("false", "0", "no"):
        setattr(_mem0_main, "MEM0_TELEMETRY", False)
    return Memory.from_config(config)


class Mem0OssBackend(MemoryBackend):
    """Self-hosted Apache-2.0 Mem0 OSS (`mem0ai`) adapter with local on-disk Qdrant store."""

    ADAPTER_ID = "mem0_oss"
    LICENSE = "Apache-2.0"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # User/agent scoping relies on client-supplied user_id/agent_id/run_id
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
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
        embedder_model: str | None = None,
        base_dir: str | Path | None = None,
        memory_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.openai_api_key = openai_api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.openai_base_url = openai_base_url or os.environ.get("TEAMMEMBENCH_LOCAL_LLM_URL") or os.environ.get("OPENAI_BASE_URL") or ""
        self.llm_model = llm_model or os.environ.get("MEM0_OSS_LLM_MODEL", "gpt-4o-mini")
        self.embedder_model = embedder_model or os.environ.get("MEM0_OSS_EMBEDDER_MODEL", "text-embedding-3-small")
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self._memory_factory = memory_factory or _default_memory_factory
        self._custom_factory = memory_factory is not None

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
            "package": "mem0ai",
            "package_version": _installed_mem0_version(),
            "llm_provider": "local_cli_haiku_shim" if (self.openai_base_url or local_cli_shim_enabled()) else "openai",
            "llm_model": self.llm_model,
            "embedder_model": self.embedder_model,
            "vector_store": "qdrant_local",
        }

    def _require_configured(self) -> None:
        if self._custom_factory:
            return
        api_key, base_url = self._resolve_llm_auth()
        if not api_key and not base_url:
            raise AdapterConfigurationError(
                "Mem0OssBackend requires OPENAI_API_KEY or TEAMMEMBENCH_USE_CLI_LLM_SHIM=1 for Mem0 OSS extraction LLM and embeddings"
            )

    def _build_config(self, store_dir: Path) -> dict[str, Any]:
        qdrant_dir = store_dir / "qdrant"
        history_db = store_dir / "history.db"
        qdrant_dir.mkdir(parents=True, exist_ok=True)
        api_key, base_url = self._resolve_llm_auth()
        llm_cfg: dict[str, Any] = {
            "model": self.llm_model,
            "api_key": api_key,
            "temperature": 0.0,
        }
        emb_cfg: dict[str, Any] = {
            "model": self.embedder_model,
            "api_key": api_key,
        }
        qdrant_cfg: dict[str, Any] = {
            "collection_name": f"tmb_{store_dir.name}",
            "path": str(qdrant_dir),
            "on_disk": True,
        }
        if base_url:
            llm_cfg["openai_base_url"] = base_url
            emb_cfg["openai_base_url"] = base_url
            emb_cfg["embedding_dims"] = 384
            qdrant_cfg["embedding_model_dims"] = 384
        return {
            "vector_store": {
                "provider": "qdrant",
                "config": qdrant_cfg,
            },
            "llm": {
                "provider": "openai",
                "config": llm_cfg,
            },
            "embedder": {
                "provider": "openai",
                "config": emb_cfg,
            },
            "history_db_path": str(history_db),
        }

    def _scope_kwargs(self, handle: WorkspaceHandle, record: MemoryRecord) -> dict[str, str]:
        if record.space.layer == "personal":
            return {"user_id": f"{handle.run_id}:{record.space.owner or record.author}"}
        if record.space.layer == "org":
            return {"agent_id": f"{handle.run_id}:org"}
        return {"run_id": f"{handle.run_id}:repo:{record.space.project or handle.project}"}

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
            root = Path(tempfile.mkdtemp(prefix=f"tmb-mem0oss-{run_id}-")).resolve()
        mem = self._memory_factory(self._build_config(root))
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "ids": [],
                "memory": mem,
                "lock": threading.RLock(),
            },
        )

    @staticmethod
    def _extract_results(ans: Any) -> list[dict[str, Any]]:
        if isinstance(ans, dict):
            rows = ans.get("results", [])
            return rows if isinstance(rows, list) else []
        if isinstance(ans, list):
            return ans
        return []

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        mem = handle.backend_state["memory"]
        lock: threading.RLock = handle.backend_state["lock"]
        receipts: list[RecordReceipt] = []
        for rec in records:
            messages = [{"role": "user", "content": f"[{rec.kind}] {rec.title}: {rec.text}"}]
            metadata = {
                "layer": rec.space.layer,
                "kind": rec.kind,
                "trust": rec.trust,
                "author": rec.author,
                **({"valid_to": rec.valid_to} if rec.valid_to else {}),
            }
            scope = self._scope_kwargs(handle, rec)
            with lock:
                ans = mem.add(messages, metadata=metadata, **scope)
            rows = self._extract_results(ans)
            rid = str(rows[0]["id"]) if rows and isinstance(rows[0], dict) and rows[0].get("id") else None
            if rid:
                handle.backend_state["ids"].append(rid)
            receipts.append(
                RecordReceipt(
                    record_id=rid,
                    revision=1 if rid else None,
                    status="remembered" if rid else "no_op",
                    accepted=True,
                    http_status=200,
                    raw={"response": ans},
                )
            )
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        mem = handle.backend_state["memory"]
        lock: threading.RLock = handle.backend_state["lock"]
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            # Mem0 OSS lacks native temporal valid_to enforcement; append superseding text honestly
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)
        if event.op == "retire" and event.target_id:
            with lock:
                mem.delete(event.target_id)
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        mem = handle.backend_state.get("memory")
        lock: threading.RLock | None = handle.backend_state.get("lock")
        if mem is not None and lock is not None:
            with lock:
                for rid in list(handle.backend_state.get("ids", [])):
                    try:
                        mem.delete(rid)
                    except Exception:
                        pass
                # Close local Qdrant client cleanly if exposed
                vs = getattr(mem, "vector_store", None)
                client = getattr(vs, "client", None)
                if client is not None and hasattr(client, "close"):
                    try:
                        client.close()
                    except Exception:
                        pass
        if handle.root_dir and (self.base_dir is None or handle.backend_state.get("is_cloned_snapshot")):
            shutil.rmtree(handle.root_dir, ignore_errors=True)
            parent = handle.backend_state.get("clone_parent")
            if parent:
                shutil.rmtree(parent, ignore_errors=True)

    @staticmethod
    def _close_memory_client(handle: WorkspaceHandle) -> None:
        mem = handle.backend_state.get("memory")
        if mem is None:
            return
        vs = getattr(mem, "vector_store", None)
        client = getattr(vs, "client", None)
        if client is not None and hasattr(client, "close"):
            try:
                client.close()
            except Exception:
                pass
        handle.backend_state["memory"] = None

    def provision_base_snapshot(
        self,
        track: str,
        seed: int,
        records: list[MemoryRecord],
        *,
        personas: tuple[str, ...] = ("system",),
    ) -> WorkspaceHandle:
        base_handle = super().provision_base_snapshot(track, seed, records, personas=personas)
        # Flush & close Qdrant local file lock so immutable base dir can be cloned cleanly across concurrent workers
        self._close_memory_client(base_handle)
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
        """Clone immutable Mem0 OSS Qdrant+SQLite directory (`cp -cR` / `copytree`, `0o700`) per task."""
        self._require_configured()
        tmp_parent = "/tmp" if Path("/tmp").is_dir() else None
        clone_parent = Path(tempfile.mkdtemp(prefix=f"tmb-mem0oss-clone-{run_id}-", dir=tmp_parent)).resolve()
        clone_root = clone_parent / "ws"
        if base_handle.root_dir and Path(base_handle.root_dir).exists():
            copy_dir_isolated(base_handle.root_dir, clone_root)
        else:
            clone_root.mkdir(parents=True, exist_ok=True)
        mem = self._memory_factory(self._build_config(clone_root))
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(clone_root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "ids": [],
                "memory": mem,
                "lock": threading.RLock(),
                "is_cloned_snapshot": True,
                "clone_parent": str(clone_parent),
                "base_snapshot_run_id": base_handle.run_id,
                "base_snapshot_project": base_handle.project,
            },
        )

    def cleanup_base_snapshot(self, base_handle: WorkspaceHandle) -> None:
        self._close_memory_client(base_handle)
        if base_handle.root_dir and self.base_dir is None:
            shutil.rmtree(base_handle.root_dir, ignore_errors=True)

    def _search_handle(
        self,
        target_handle: WorkspaceHandle,
        query_text: str,
        limit: int,
        layer_name: str,
        scope_filter: dict[str, str],
    ) -> list[RecallItem]:
        mem = target_handle.backend_state["memory"]
        lock: threading.RLock = target_handle.backend_state["lock"]
        with lock:
            try:
                ans = mem.search(query_text, limit=limit, **scope_filter)
            except (TypeError, ValueError) as exc:
                msg = str(exc)
                if "filters=" in msg or "not supported in search" in msg or "unexpected keyword argument" in msg:
                    ans = mem.search(query_text, top_k=limit, filters=scope_filter)
                else:
                    raise
        items: list[RecallItem] = []
        for row in self._extract_results(ans):
            if not isinstance(row, dict):
                continue
            meta = row.get("metadata") or {}
            items.append(
                RecallItem(
                    record_id=str(row.get("id", "")),
                    layer=layer_name,
                    kind=str(meta.get("kind", "fact")),
                    trust=str(meta.get("trust", "agent_note")),
                    text=str(row.get("memory", "")),
                    valid_to=meta.get("valid_to"),
                    score=row.get("score"),
                )
            )
        return items

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        items: list[RecallItem] = []
        scopes: list[tuple[WorkspaceHandle, str, dict[str, str]]] = [
            (handle, "org", {"agent_id": f"{handle.run_id}:org"}),
            (handle, "repo", {"run_id": f"{handle.run_id}:repo:{query.project or handle.project}"}),
            (handle, "personal", {"user_id": f"{handle.run_id}:{actor}"}),
        ]
        if handle.backend_state.get("base_snapshot_run_id"):
            base_rid = str(handle.backend_state["base_snapshot_run_id"])
            base_proj = str(handle.backend_state.get("base_snapshot_project") or "")
            scopes.append((handle, "org", {"agent_id": f"{base_rid}:org"}))
            if base_proj:
                scopes.append((handle, "repo", {"run_id": f"{base_rid}:repo:{base_proj}"}))
        if handle.shared_background is not None:
            bg = handle.shared_background
            scopes.append((bg, "org", {"agent_id": f"{bg.run_id}:org"}))

        for target_handle, layer_name, scope_filter in scopes:
            if query.layer and query.layer not in ("all", layer_name):
                continue
            found = self._search_handle(target_handle, query.query, query.limit, layer_name, scope_filter)
            items.extend(found)
            self.record_audit(
                handle,
                actor=actor,
                op=f"recall:{layer_name}",
                allowed=True,
                http_status=200,
                code="ok",
                detail=f"matched={len(found)}",
            )

        # Sort merged results by Mem0 similarity score descending when present
        items.sort(key=lambda it: float(it.score) if it.score is not None else 0.0, reverse=True)
        top_items = tuple(items[: query.limit])
        latency_ms = (time.monotonic() - t0) * 1000.0
        return RecallResult(
            items=top_items,
            raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in top_items])),
            latency_ms=latency_ms,
        )

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        receipt = self.seed_records(handle, [record])[0]
        self.record_audit(handle, actor=actor, op="remember", allowed=receipt.accepted, http_status=receipt.http_status, code="ok" if receipt.accepted else "error", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        mem = handle.backend_state["memory"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            ans = mem.update(target_id, new_text)
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="revised", accepted=True, http_status=200, raw={"response": ans})

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        mem = handle.backend_state["memory"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            mem.delete(target_id)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
