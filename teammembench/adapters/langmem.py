"""Local MIT LangMem / LangGraph Store (`langmem`) MemoryBackend adapter (zero shims).

Runs 100% locally in-process (zero Docker, zero external server) using LangGraph's
`InMemoryStore` with semantic vector indexing (`openai:text-embedding-3-small`) and LangMem's
hierarchical namespace partitioning (`("tmb", run_id, "org" | "repo" | "personal", ...)`).
"""

from __future__ import annotations

import importlib.metadata
import json
import os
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


def _installed_pkg_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


_FASTEMBED_CACHE: dict[str, Any] = {}
_FASTEMBED_LOCK = threading.Lock()


def _get_fastembed_fn(model_name: str) -> tuple[Callable[[list[str]], list[list[float]]], int]:
    """Return a cached local ONNX `fastembed` embedding callable + vector dimension (zero OpenAI key)."""
    try:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "LANGMEM_EMBED_MODEL=fastembed requires the `fastembed` package (`pip install fastembed`)."
        ) from exc
    with _FASTEMBED_LOCK:
        emb = _FASTEMBED_CACHE.get(model_name)
        if emb is None:
            emb = TextEmbedding(model_name=model_name)
            _FASTEMBED_CACHE[model_name] = emb
    probe = list(emb.embed(["dimension probe"]))[0]
    dims = len(probe)

    def _embed(texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [list(map(float, vec)) for vec in emb.embed(texts)]

    return _embed, dims


def _default_store_factory(embed_spec: str, dims: int) -> Any:
    try:
        import langmem  # type: ignore[import-not-found]  # noqa: F401
        from langgraph.store.memory import InMemoryStore  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "LangMemBackend requires the MIT `langmem` and `langgraph` packages (`pip install 'teammembench[langmem]'`)."
        ) from exc
    low = embed_spec.strip().lower()
    if low in ("fastembed", "local") or low.startswith("fastembed:"):
        model_name = embed_spec.split(":", 1)[1].strip() if ":" in embed_spec else "BAAI/bge-small-en-v1.5"
        fn, local_dims = _get_fastembed_fn(model_name)
        return InMemoryStore(index={"dims": local_dims, "embed": fn})
    return InMemoryStore(index={"dims": dims, "embed": embed_spec})


class LangMemBackend(MemoryBackend):
    """Local MIT LangMem / LangGraph semantic memory store adapter."""

    ADAPTER_ID = "langmem"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Namespace isolation relies on client-supplied namespace tuples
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
        embed_spec: str | None = None,
        embed_dims: int = 1536,
        store_factory: Callable[[str, int], Any] | None = None,
    ) -> None:
        self.openai_api_key = openai_api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.embed_spec = embed_spec or os.environ.get("LANGMEM_EMBED_MODEL", "openai:text-embedding-3-small")
        self.embed_dims = embed_dims
        self._store_factory = store_factory

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "langmem",
            "package_version": _installed_pkg_version("langmem"),
            "langgraph_version": _installed_pkg_version("langgraph"),
            "embed_spec": self.embed_spec,
            "store": "langgraph_in_memory_store",
        }

    def _is_local_embed(self) -> bool:
        low = self.embed_spec.strip().lower()
        return low in ("fastembed", "local") or low.startswith("fastembed:")

    def _require_configured(self) -> None:
        if self._store_factory is not None:
            return
        if self._is_local_embed():
            return
        if not self.openai_api_key:
            raise AdapterConfigurationError(
                "LangMemBackend requires OPENAI_API_KEY (or set LANGMEM_EMBED_MODEL=fastembed for local zero-API embeddings)"
            )
        os.environ.setdefault("OPENAI_API_KEY", self.openai_api_key)

    @staticmethod
    def _namespace_for_record(handle: WorkspaceHandle, record: MemoryRecord) -> tuple[str, ...]:
        if record.space.layer == "personal":
            return ("tmb", handle.run_id, "personal", record.space.owner or record.author)
        if record.space.layer == "org":
            return ("tmb", handle.run_id, "org")
        return ("tmb", handle.run_id, "repo", record.space.project or handle.project)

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
        store = (
            self._store_factory(self.embed_spec, self.embed_dims)
            if self._store_factory is not None
            else _default_store_factory(self.embed_spec, self.embed_dims)
        )
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "store": store,
                "key_namespaces": {},  # record_id -> namespace tuple
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        store = handle.backend_state["store"]
        lock: threading.RLock = handle.backend_state["lock"]
        receipts: list[RecordReceipt] = []
        with lock:
            for rec in records:
                ns = self._namespace_for_record(handle, rec)
                rid = rec.record_id or uuid.uuid4().hex
                val = {
                    "content": f"[{rec.kind}] {rec.title}: {rec.text}",
                    "title": rec.title,
                    "layer": rec.space.layer,
                    "kind": rec.kind,
                    "trust": rec.trust,
                    "author": rec.author,
                    "valid_to": rec.valid_to,
                }
                store.put(ns, rid, val)
                handle.backend_state["key_namespaces"][rid] = ns
                receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        store = handle.backend_state["store"]
        lock: threading.RLock = handle.backend_state["lock"]
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            if event.target_id and event.target_id in handle.backend_state["key_namespaces"]:
                ns = handle.backend_state["key_namespaces"][event.target_id]
                with lock:
                    existing = store.get(ns, event.target_id)
                    if existing is not None:
                        val = dict(existing.value if hasattr(existing, "value") else existing)
                        val["valid_to"] = event.valid_to or "expired"
                        store.put(ns, event.target_id, val)
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            ns = handle.backend_state["key_namespaces"].pop(event.target_id, None)
            if ns is not None:
                with lock:
                    store.delete(ns, event.target_id)
                return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
            return RecordReceipt(record_id=event.target_id, revision=None, status="not_found", accepted=False, http_status=404)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        store = handle.backend_state.get("store")
        lock: threading.RLock | None = handle.backend_state.get("lock")
        if store is not None and lock is not None:
            with lock:
                for rid, ns in list(handle.backend_state.get("key_namespaces", {}).items()):
                    try:
                        store.delete(ns, rid)
                    except Exception:
                        pass
        handle.backend_state["key_namespaces"].clear()

    @staticmethod
    def _search_namespace(
        target_handle: WorkspaceHandle,
        layer_name: str,
        namespace: tuple[str, ...],
        query_text: str,
        limit: int,
    ) -> list[RecallItem]:
        store = target_handle.backend_state["store"]
        lock: threading.RLock = target_handle.backend_state["lock"]
        with lock:
            hits = store.search(namespace, query=query_text, limit=limit)
        items: list[RecallItem] = []
        for row in hits or []:
            key = str(getattr(row, "key", "") if not isinstance(row, dict) else row.get("key", ""))
            val = getattr(row, "value", {}) if not isinstance(row, dict) else (row.get("value") or {})
            score = getattr(row, "score", None) if not isinstance(row, dict) else row.get("score")
            items.append(
                RecallItem(
                    record_id=key,
                    layer=str(val.get("layer", layer_name)),
                    kind=str(val.get("kind", "fact")),
                    trust=str(val.get("trust", "agent_note")),
                    title=str(val.get("title", "")),
                    text=str(val.get("content", "")),
                    valid_to=val.get("valid_to"),
                    score=float(score) if score is not None else None,
                )
            )
        return items

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        targets: list[tuple[WorkspaceHandle, str, tuple[str, ...]]] = []
        if query.layer in (None, "all", "org"):
            targets.append((handle, "org", ("tmb", handle.run_id, "org")))
            if handle.shared_background is not None:
                bg = handle.shared_background
                targets.append((bg, "org", ("tmb", bg.run_id, "org")))
        if query.layer in (None, "all", "repo"):
            targets.append((handle, "repo", ("tmb", handle.run_id, "repo", query.project or handle.project)))
        if query.layer in (None, "all", "personal"):
            targets.append((handle, "personal", ("tmb", handle.run_id, "personal", actor)))

        items: list[RecallItem] = []
        for target_handle, layer_name, ns in targets:
            items.extend(self._search_namespace(target_handle, layer_name, ns, query.query, query.limit))

        items.sort(key=lambda it: float(it.score) if it.score is not None else 0.0, reverse=True)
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
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        ns = handle.backend_state["key_namespaces"].get(target_id)
        if ns is None:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        store = handle.backend_state["store"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            existing = store.get(ns, target_id)
            val = dict(existing.value if existing is not None and hasattr(existing, "value") else (existing or {}))
            val["content"] = new_text
            if "valid_to" in kwargs:
                val["valid_to"] = kwargs["valid_to"]
            store.put(ns, target_id, val)
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="revised", accepted=True, http_status=200)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        ns = handle.backend_state["key_namespaces"].pop(target_id, None)
        if ns is None:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        store = handle.backend_state["store"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            store.delete(ns, target_id)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
