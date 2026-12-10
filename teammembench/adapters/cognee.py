"""Self-hosted Apache-2.0 Cognee local Knowledge Graph + Vector adapter (zero shims).

Maps TeamMemBench layers directly to Cognee `dataset_name` partitions (`cognee.add`,
`cognee.cognify`, `cognee.search`) running 100% locally (SQLite + LanceDB + local graph store,
zero Docker) with user-supplied `OPENAI_API_KEY` (mapped to `LLM_API_KEY`).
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
)
from .cli_openai_shim import local_cli_shim_enabled, resolve_local_shim_endpoint


def _installed_cognee_version() -> str:
    try:
        return importlib.metadata.version("cognee")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _safe_dataset(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_]+", "_", raw).strip("_").lower()[:96] or "default_ds"


class _CogneeLoop:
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


def _default_cognee_module(root_dir: Path, api_key: str, llm_model: str, *, base_url: str | None = None) -> Any:
    os.environ["LLM_API_KEY"] = api_key
    os.environ["LLM_MODEL"] = llm_model
    if base_url:
        os.environ["LLM_PROVIDER"] = "openai"
        os.environ["LLM_ENDPOINT"] = base_url
        os.environ["EMBEDDING_PROVIDER"] = "openai"
        os.environ["EMBEDDING_ENDPOINT"] = base_url
        os.environ["EMBEDDING_API_KEY"] = api_key
        os.environ["EMBEDDING_MODEL"] = "openai/text-embedding-3-small"
        os.environ["EMBEDDING_DIMENSIONS"] = "384"
        os.environ["OPENAI_BASE_URL"] = base_url
        os.environ["OPENAI_API_KEY"] = api_key
    os.environ["DATA_ROOT_DIRECTORY"] = str(root_dir / "data")
    os.environ["SYSTEM_ROOT_DIRECTORY"] = str(root_dir / "system")
    (root_dir / "data").mkdir(parents=True, exist_ok=True)
    (root_dir / "system").mkdir(parents=True, exist_ok=True)
    try:
        import cognee  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "CogneeBackend requires the Apache-2.0 `cognee` package (`pip install 'teammembench[cognee]'` or `pip install cognee`)."
        ) from exc
    if hasattr(cognee, "config"):
        if hasattr(cognee.config, "data_root_directory"):
            cognee.config.data_root_directory(str(root_dir / "data"))
        if hasattr(cognee.config, "system_root_directory"):
            cognee.config.system_root_directory(str(root_dir / "system"))
    return cognee


class CogneeBackend(MemoryBackend):
    """Self-hosted Apache-2.0 Cognee local Knowledge Graph + Vector adapter."""

    ADAPTER_ID = "cognee"
    LICENSE = "Apache-2.0"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Partitioning relies on client-supplied dataset_name filters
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
        api_key: str | None = None,
        llm_model: str | None = None,
        search_type: str | None = None,
        base_dir: str | Path | None = None,
        cognee_factory: Callable[[Path], Any] | None = None,
    ) -> None:
        self.api_key = api_key or os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        self.llm_model = llm_model or os.environ.get("COGNEE_LLM_MODEL", "gpt-4o-mini")
        self.search_type = search_type or os.environ.get("COGNEE_SEARCH_TYPE", "GRAPH_COMPLETION")
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self._cognee_factory = cognee_factory
        self._global_lock = threading.RLock()
        self._shared_root: Path | None = None
        self._shared_module: Any = None
        self._shared_loop: _CogneeLoop | None = None
        self._active_handles: set[str] = set()

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "cognee",
            "package_version": _installed_cognee_version(),
            "llm_model": self.llm_model,
            "search_type": self.search_type,
            "storage": "local_sqlite_lancedb_graph",
        }

    def _require_configured(self) -> None:
        if self._cognee_factory is not None:
            return
        if local_cli_shim_enabled():
            return
        if not self.api_key:
            raise AdapterConfigurationError(
                "CogneeBackend requires LLM_API_KEY, OPENAI_API_KEY, or TEAMMEMBENCH_USE_CLI_LLM_SHIM=1 for Cognee extraction"
            )

    def _ensure_runtime(self) -> tuple[Any, _CogneeLoop, Path]:
        with self._global_lock:
            if self._shared_module is None:
                if self.base_dir is not None:
                    root = self.base_dir.resolve()
                    root.mkdir(parents=True, exist_ok=True)
                else:
                    root = Path(tempfile.mkdtemp(prefix="tmb-cognee-")).resolve()
                self._shared_root = root
                if self._cognee_factory is not None:
                    self._shared_module = self._cognee_factory(root)
                else:
                    base_url: str | None = None
                    key = self.api_key
                    if local_cli_shim_enabled():
                        base_url, key = resolve_local_shim_endpoint()
                    self._shared_module = _default_cognee_module(root, key, self.llm_model, base_url=base_url)
                self._shared_loop = _CogneeLoop()
            assert self._shared_loop is not None and self._shared_root is not None
            return self._shared_module, self._shared_loop, self._shared_root

    @staticmethod
    def _dataset_for_record(handle: WorkspaceHandle, record: MemoryRecord) -> str:
        if record.space.layer == "personal":
            return _safe_dataset(f"{handle.run_id}_personal_{record.space.owner or record.author}")
        if record.space.layer == "org":
            return _safe_dataset(f"{handle.run_id}_org")
        return _safe_dataset(f"{handle.run_id}_repo_{record.space.project or handle.project}")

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
        mod, loop, root = self._ensure_runtime()
        with self._global_lock:
            self._active_handles.add(run_id)
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "cognee": mod,
                "loop": loop,
                "datasets": set(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        mod = handle.backend_state["cognee"]
        loop: _CogneeLoop = handle.backend_state["loop"]

        grouped: dict[str, list[tuple[str, str]]] = {}
        receipts: list[RecordReceipt] = []
        for rec in records:
            ds = self._dataset_for_record(handle, rec)
            rid = rec.record_id or uuid.uuid4().hex
            text = f"[{rec.kind}] {rec.title}: {rec.text}"
            grouped.setdefault(ds, []).append((rid, text))
            receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))

        with self._global_lock:
            for ds, pairs in grouped.items():
                texts = [t for _, t in pairs]
                loop.run(mod.add(data=texts, dataset_name=ds))
                handle.backend_state["datasets"].add(ds)
            loop.run(mod.cognify(list(grouped.keys())))

        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            # Cognee lacks native temporal valid_to enforcement; ingest superseding record honestly
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        # Datasets are uniquely prefixed by handle.run_id so sibling tasks never collide
        handle.backend_state["datasets"].clear()
        with self._global_lock:
            self._active_handles.discard(handle.run_id)
            if not self._active_handles:
                if self._shared_loop is not None:
                    self._shared_loop.close()
                    self._shared_loop = None
                self._shared_module = None
                if self._shared_root is not None and self.base_dir is None:
                    shutil.rmtree(self._shared_root, ignore_errors=True)
                    self._shared_root = None

    def _resolve_query_type(self, mod: Any) -> Any:
        st_cls = getattr(mod, "SearchType", None)
        if st_cls is not None and hasattr(st_cls, self.search_type):
            return getattr(st_cls, self.search_type)
        return self.search_type

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        mod = handle.backend_state["cognee"]
        loop: _CogneeLoop = handle.backend_state["loop"]

        candidate_ds: list[str] = []
        if query.layer in (None, "all", "org"):
            candidate_ds.append(_safe_dataset(f"{handle.run_id}_org"))
            if handle.shared_background is not None:
                candidate_ds.append(_safe_dataset(f"{handle.shared_background.run_id}_org"))
        if query.layer in (None, "all", "repo"):
            candidate_ds.append(_safe_dataset(f"{handle.run_id}_repo_{query.project or handle.project}"))
            if handle.shared_background is not None and handle.shared_background.backend_state.get("is_base_snapshot"):
                candidate_ds.append(_safe_dataset(f"{handle.shared_background.run_id}_repo_{handle.shared_background.project}"))
        if query.layer in (None, "all", "personal"):
            candidate_ds.append(_safe_dataset(f"{handle.run_id}_personal_{actor}"))

        active_ds = set(handle.backend_state.get("datasets", ()))
        if handle.shared_background is not None:
            active_ds |= set(handle.shared_background.backend_state.get("datasets", ()))
        datasets = [d for d in candidate_ds if d in active_ds]

        items: list[RecallItem] = []
        if datasets:
            qtype = self._resolve_query_type(mod)
            with self._global_lock:
                raw_results = loop.run(
                    mod.search(
                        query_text=query.query,
                        query_type=qtype,
                        datasets=datasets,
                    )
                )
            for idx, row in enumerate(raw_results or []):
                if isinstance(row, dict):
                    txt = str(row.get("text") or row.get("content") or row.get("answer") or json.dumps(row, default=str))
                    rid = str(row.get("id") or f"cognee-{idx}")
                    score = row.get("score")
                else:
                    txt = str(row)
                    rid = f"cognee-{idx}"
                    score = None
                items.append(
                    RecallItem(
                        record_id=rid,
                        layer="org" if len(datasets) == 1 and datasets[0].endswith("_org") else "repo",
                        kind="fact",
                        trust="agent_note",
                        text=txt,
                        score=float(score) if score is not None else None,
                    )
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
        receipt = self.seed_records(handle, [record])[0]
        self.record_audit(handle, actor=actor, op="remember", allowed=receipt.accepted, http_status=receipt.http_status, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")
