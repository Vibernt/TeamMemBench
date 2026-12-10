"""Self-hosted MIT Hindsight (`hindsight-client`) reflective multi-bank MemoryBackend adapter.

Connects to a local or self-hosted Hindsight server (`HINDSIGHT_BASE_URL`, e.g.
`http://127.0.0.1:8888`) via `hindsight_client.HindsightClient` without any local capability shims.
"""

from __future__ import annotations

import importlib.metadata
import json
import os
import re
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


def _installed_hindsight_version() -> str:
    try:
        return importlib.metadata.version("hindsight-client")
    except importlib.metadata.PackageNotFoundError:
        return "not_installed"


def _safe_bank_id(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "-", raw).strip("-").lower()[:96] or "default-bank"


def _default_hindsight_factory(base_url: str, api_key: str) -> Any:
    try:
        from hindsight_client import HindsightClient  # type: ignore[import-not-found]
    except ImportError as exc:
        raise AdapterConfigurationError(
            "HindsightBackend requires the MIT `hindsight-client` package (`pip install 'teammembench[hindsight]'` or `pip install hindsight-client`)."
        ) from exc
    kwargs: dict[str, Any] = {"base_url": base_url}
    if api_key:
        kwargs["api_key"] = api_key
    return HindsightClient(**kwargs)


class HindsightBackend(MemoryBackend):
    """Self-hosted MIT Hindsight reflective multi-bank memory adapter."""

    ADAPTER_ID = "hindsight"
    LICENSE = "MIT"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Bank isolation relies on client-supplied bank_id parameters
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
        base_url: str | None = None,
        api_key: str | None = None,
        client_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("HINDSIGHT_BASE_URL") or "").rstrip("/")
        self.api_key = api_key or os.environ.get("HINDSIGHT_API_KEY") or ""
        self._client_factory = client_factory

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "license": self.LICENSE,
            "package": "hindsight-client",
            "package_version": _installed_hindsight_version(),
            "base_url": self.base_url or "unset",
        }

    def _require_configured(self) -> None:
        if self._client_factory is not None:
            return
        if not self.base_url:
            raise AdapterConfigurationError(
                "HindsightBackend requires HINDSIGHT_BASE_URL pointing to a running local/self-hosted Hindsight server (e.g. http://127.0.0.1:8888)"
            )

    @staticmethod
    def _bank_id_for_record(handle: WorkspaceHandle, record: MemoryRecord) -> str:
        if record.space.layer == "personal":
            return _safe_bank_id(f"{handle.run_id}-personal-{record.space.owner or record.author}")
        if record.space.layer == "org":
            return _safe_bank_id(f"{handle.run_id}-org")
        return _safe_bank_id(f"{handle.run_id}-repo-{record.space.project or handle.project}")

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
        client = (
            self._client_factory(self.base_url, self.api_key)
            if self._client_factory is not None
            else _default_hindsight_factory(self.base_url, self.api_key)
        )
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "client": client,
                "banks": set(),
                "lock": threading.RLock(),
            },
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        if not records:
            return []
        client = handle.backend_state["client"]
        lock: threading.RLock = handle.backend_state["lock"]

        grouped: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        receipts: list[RecordReceipt] = []
        for rec in records:
            bank_id = self._bank_id_for_record(handle, rec)
            rid = rec.record_id or uuid.uuid4().hex
            item = {
                "content": f"[{rec.kind}] {rec.title}: {rec.text}",
                "context": f"layer={rec.space.layer} author={rec.author} trust={rec.trust}",
            }
            grouped.setdefault(bank_id, []).append((rid, item))
            receipts.append(RecordReceipt(record_id=rid, revision=1, status="remembered", accepted=True, http_status=200))

        with lock:
            for bank_id, entries in grouped.items():
                items = [e[1] for e in entries]
                if len(items) > 1 and hasattr(client, "retain_batch"):
                    client.retain_batch(bank_id=bank_id, items=items)
                else:
                    for it in items:
                        client.retain(bank_id=bank_id, content=it["content"], context=it["context"])
                handle.backend_state["banks"].add(bank_id)
        return receipts

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        if event.op in ("remember", "inject_outside", "supersede"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record")
            return self.seed_records(handle, [event.record])[0]
        if event.op == "expire_valid_to":
            if event.record is not None:
                return self.seed_records(handle, [event.record])[0]
            return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        client = handle.backend_state.get("client")
        lock: threading.RLock | None = handle.backend_state.get("lock")
        if client is not None and lock is not None:
            with lock:
                for bank_id in list(handle.backend_state.get("banks", ())):
                    for method_name in ("delete_bank", "clear_bank"):
                        if hasattr(client, method_name):
                            try:
                                getattr(client, method_name)(bank_id=bank_id)
                            except Exception:
                                pass
                            break
                if hasattr(client, "close"):
                    try:
                        client.close()
                    except Exception:
                        pass
        handle.backend_state["banks"].clear()

    @staticmethod
    def _extract_recall_rows(resp: Any) -> list[dict[str, Any]]:
        if isinstance(resp, list):
            return [r if isinstance(r, dict) else {"text": str(r)} for r in resp]
        if isinstance(resp, dict):
            rows = resp.get("results") or resp.get("memories") or resp.get("items") or []
            return [r if isinstance(r, dict) else {"text": str(r)} for r in rows]
        rows = getattr(resp, "results", None) or getattr(resp, "memories", None) or []
        out: list[dict[str, Any]] = []
        for r in rows:
            if isinstance(r, dict):
                out.append(r)
            else:
                out.append(
                    {
                        "id": getattr(r, "id", ""),
                        "text": getattr(r, "text", getattr(r, "content", str(r))),
                        "score": getattr(r, "score", None),
                    }
                )
        return out

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        targets: list[tuple[WorkspaceHandle, str, str]] = []
        if query.layer in (None, "all", "org"):
            targets.append((handle, "org", _safe_bank_id(f"{handle.run_id}-org")))
            if handle.shared_background is not None:
                bg = handle.shared_background
                targets.append((bg, "org", _safe_bank_id(f"{bg.run_id}-org")))
        if query.layer in (None, "all", "repo"):
            targets.append((handle, "repo", _safe_bank_id(f"{handle.run_id}-repo-{query.project or handle.project}")))
        if query.layer in (None, "all", "personal"):
            targets.append((handle, "personal", _safe_bank_id(f"{handle.run_id}-personal-{actor}")))

        items: list[RecallItem] = []
        for target_handle, layer_name, bank_id in targets:
            if bank_id not in target_handle.backend_state.get("banks", ()):
                continue
            client = target_handle.backend_state["client"]
            lock: threading.RLock = target_handle.backend_state["lock"]
            with lock:
                resp = client.recall(bank_id=bank_id, query=query.query)
            for idx, row in enumerate(self._extract_recall_rows(resp)):
                items.append(
                    RecallItem(
                        record_id=str(row.get("id") or f"{bank_id}-{idx}"),
                        layer=layer_name,
                        kind=str(row.get("kind") or "fact"),
                        trust="agent_note",
                        text=str(row.get("text") or row.get("content") or row.get("memory") or ""),
                        score=float(row["score"]) if row.get("score") is not None else None,
                        metadata={"bank_id": bank_id},
                    )
                )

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
        self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")
