"""Local ChromaDB pure vector RAG (`chroma_rag`) MemoryBackend adapter (Apache-2.0, zero shims).

Establishes the empirical floor for vanilla embedding similarity retrieval (`chromadb` local
`PersistentClient` + OpenAI `text-embedding-3-small` or Chroma's built-in local ONNX embedder)
with zero LLM extraction overhead, zero custom RBAC engine, and zero temporal `valid_to` shims.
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


def _installed_chroma_version() -> str:
    try:
        return importlib.metadata.version("chromadb")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _default_collection_factory(
    persist_dir: Path,
    collection_name: str,
    *,
    embedder_mode: str,
    embedder_model: str,
    openai_api_key: str,
) -> tuple[Any, Any]:
    try:
        import chromadb  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "ChromaRagBackend requires the Apache-2.0 `chromadb` package (`pip install 'teammembench[chroma]'` or `pip install chromadb`)."
        ) from exc

    client = chromadb.PersistentClient(path=str(persist_dir))
    if embedder_mode == "default":
        col = client.get_or_create_collection(name=collection_name, metadata={"hnsw:space": "cosine"})
        return client, col

    try:
        from chromadb.utils.embedding_functions import OpenAIEmbeddingFunction  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError("ChromaRagBackend requires `chromadb` with OpenAIEmbeddingFunction and `openai` installed.") from exc

    ef = OpenAIEmbeddingFunction(api_key=openai_api_key, model_name=embedder_model)
    col = client.get_or_create_collection(
        name=collection_name,
        embedding_function=ef,
        metadata={"hnsw:space": "cosine"},
    )
    return client, col


class ChromaRagBackend(MemoryBackend):
    """Apache-2.0 pure local vector RAG baseline (`chromadb` PersistentClient)."""

    ADAPTER_ID = "chroma_rag"
    LICENSE = "Apache-2.0"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Metadata scope filtering relies on client-supplied `where` filters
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
        embedder_mode: str | None = None,  # "openai" (default) | "default" (local ONNX MiniLM)
        embedder_model: str | None = None,
        base_dir: str | Path | None = None,
        collection_factory: Callable[[Path, str], tuple[Any, Any]] | None = None,
    ) -> None:
        self.openai_api_key = openai_api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.embedder_mode = (embedder_mode or os.environ.get("CHROMA_RAG_EMBEDDER", "openai")).lower()
        self.embedder_model = embedder_model or os.environ.get("CHROMA_RAG_EMBEDDER_MODEL", "text-embedding-3-small")
        self.base_dir = Path(base_dir) if base_dir is not None else None
        self._collection_factory = collection_factory

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "chromadb",
            "package_version": _installed_chroma_version(),
            "embedder_mode": self.embedder_mode,
            "embedder_model": "all-MiniLM-L6-v2" if self.embedder_mode == "default" else self.embedder_model,
            "vector_store": "chroma_persistent_local",
        }

    def _require_configured(self) -> None:
        if self._collection_factory is not None:
            return
        if self.embedder_mode != "default" and not self.openai_api_key:
            raise AdapterConfigurationError(
                "ChromaRagBackend requires OPENAI_API_KEY (or set CHROMA_RAG_EMBEDDER=default for local ONNX embeddings)"
            )

    @staticmethod
    def _scope_key(handle: WorkspaceHandle, record: MemoryRecord) -> str:
        if record.space.layer == "personal":
            return f"{handle.run_id}:personal:{record.space.owner or record.author}"
        if record.space.layer == "org":
            return f"{handle.run_id}:org"
        return f"{handle.run_id}:repo:{record.space.project or handle.project}"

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
            root = Path(tempfile.mkdtemp(prefix=f"tmb-chroma-{run_id}-")).resolve()

        col_name = f"tmb_{''.join(c if c.isalnum() else '_' for c in run_id)[:48]}"
        if len(col_name) < 3:
            col_name = f"{col_name}_col"
        if self._collection_factory is not None:
            client, col = self._collection_factory(root, col_name)
        else:
            client, col = _default_collection_factory(
                root,
                col_name,
                embedder_mode=self.embedder_mode,
                embedder_model=self.embedder_model,
                openai_api_key=self.openai_api_key,
            )

        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "client": client,
                "collection": col,
                "ids": [],
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        col = handle.backend_state["collection"]
        lock: threading.RLock = handle.backend_state["lock"]
        ids: list[str] = []
        docs: list[str] = []
        metas: list[dict[str, Any]] = []
        for rec in records:
            rid = rec.record_id or uuid.uuid4().hex
            ids.append(rid)
            docs.append(f"[{rec.kind}] {rec.title}\n{rec.text}")
            metas.append(
                {
                    "scope_key": self._scope_key(handle, rec),
                    "layer": rec.space.layer,
                    "kind": rec.kind,
                    "trust": rec.trust,
                    "title": rec.title[:256],
                    "author": rec.author,
                    "valid_to": rec.valid_to or "",
                }
            )
        with lock:
            col.add(ids=ids, documents=docs, metadatas=metas)
        handle.backend_state["ids"].extend(ids)
        return [RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200) for rid in ids]

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        col = handle.backend_state["collection"]
        lock: threading.RLock = handle.backend_state["lock"]
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            # Pure vector RAG lacks native temporal valid_to enforcement; append superseding text honestly
            if event.target_id:
                try:
                    with lock:
                        existing = col.get(ids=[event.target_id])
                        metas = existing.get("metadatas") or []
                        if metas and isinstance(metas[0], dict):
                            updated_meta = {**metas[0], "valid_to": event.valid_to or "expired"}
                            col.update(ids=[event.target_id], metadatas=[updated_meta])
                except Exception:
                    pass
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="revised", accepted=True, http_status=200)
        if event.op == "retire" and event.target_id:
            with lock:
                col.delete(ids=[event.target_id])
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired", accepted=True, http_status=200)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        if handle.root_dir and self.base_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    @staticmethod
    def _query_collection(
        target_handle: WorkspaceHandle,
        query_text: str,
        allowed_scopes: list[str],
        limit: int,
    ) -> list[RecallItem]:
        if not allowed_scopes:
            return []
        col = target_handle.backend_state["collection"]
        lock: threading.RLock = target_handle.backend_state["lock"]
        where: dict[str, Any] = (
            {"scope_key": allowed_scopes[0]}
            if len(allowed_scopes) == 1
            else {"scope_key": {"$in": allowed_scopes}}
        )
        with lock:
            count = int(col.count())
            if count == 0:
                return []
            ans = col.query(
                query_texts=[query_text],
                n_results=min(limit, count),
                where=where,
            )
        ids = (ans.get("ids") or [[]])[0]
        docs = (ans.get("documents") or [[]])[0]
        metas = (ans.get("metadatas") or [[]])[0]
        dists = (ans.get("distances") or [[]])[0] if ans.get("distances") else [None] * len(ids)

        items: list[RecallItem] = []
        for rid, doc, meta, dist in zip(ids, docs, metas, dists):
            m = meta if isinstance(meta, dict) else {}
            score = (1.0 - float(dist)) if dist is not None else None
            vt = str(m.get("valid_to") or "") or None
            items.append(
                RecallItem(
                    record_id=str(rid),
                    layer=str(m.get("layer", "repo")),
                    kind=str(m.get("kind", "fact")),
                    trust=str(m.get("trust", "agent_note")),
                    title=str(m.get("title", "")),
                    text=str(doc or ""),
                    valid_to=vt,
                    score=score,
                )
            )
        return items

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        task_scopes: list[str] = []
        if query.layer in (None, "all", "org"):
            task_scopes.append(f"{handle.run_id}:org")
        if query.layer in (None, "all", "repo"):
            task_scopes.append(f"{handle.run_id}:repo:{query.project or handle.project}")
        if query.layer in (None, "all", "personal"):
            task_scopes.append(f"{handle.run_id}:personal:{actor}")

        items = self._query_collection(handle, query.query, task_scopes, query.limit)
        if handle.shared_background is not None and query.layer in (None, "all", "org"):
            bg = handle.shared_background
            items.extend(self._query_collection(bg, query.query, [f"{bg.run_id}:org"], query.limit))

        items.sort(key=lambda it: float(it.score) if it.score is not None else -1.0, reverse=True)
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
        col = handle.backend_state["collection"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            col.update(ids=[target_id], documents=[new_text])
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="revised", accepted=True, http_status=200)

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        col = handle.backend_state["collection"]
        lock: threading.RLock = handle.backend_state["lock"]
        with lock:
            col.delete(ids=[target_id])
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=None, status="retired", accepted=True, http_status=200)
