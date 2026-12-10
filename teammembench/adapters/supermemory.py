"""Supermemory hosted API MemoryBackend adapter contract (zero local capability shims)."""

from __future__ import annotations

import json
import os
from typing import Any
import urllib.error
import urllib.request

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


class SupermemoryBackend(MemoryBackend):
    """Hosted Supermemory REST API adapter (`https://api.supermemory.ai/v3`)."""

    ADAPTER_ID = "supermemory"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=False,  # Container tag scoping relies on client-supplied containerTags
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=False,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(self, *, api_key: str | None = None, base_url: str = "https://api.supermemory.ai", timeout_s: float = 30.0) -> None:
        self.api_key = api_key or os.environ.get("SUPERMEMORY_API_KEY") or ""
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def _require_key(self) -> None:
        if not self.api_key:
            raise AdapterConfigurationError("SupermemoryBackend requires SUPERMEMORY_API_KEY")

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
        self._require_key()
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers={
                "authorization": f"Bearer {self.api_key}",
                "content-type": "application/json",
            },
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b"{}")
            except ValueError:
                return exc.code, {"error": str(exc)}

    def _container_tag(self, handle: WorkspaceHandle, record: MemoryRecord) -> str:
        if record.space.layer == "personal":
            return f"tmb:{handle.run_id}:personal:{record.space.owner or record.author}"
        if record.space.layer == "org":
            return f"tmb:{handle.run_id}:org"
        return f"tmb:{handle.run_id}:repo:{record.space.project or handle.project}"

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        self._require_key()
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={"read_only_agents": read_only_agents, "approvers": list(approvers), "ids": []},
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        receipts: list[RecordReceipt] = []
        for rec in records:
            body = {
                "content": f"[{rec.kind}] {rec.title}\n{rec.text}",
                "containerTags": [self._container_tag(handle, rec)],
                "metadata": {
                    "layer": rec.space.layer,
                    "kind": rec.kind,
                    "trust": rec.trust,
                    "author": rec.author,
                    **({"valid_to": rec.valid_to} if rec.valid_to else {}),
                },
            }
            status, ans = self._request("POST", "/v3/documents", body)
            ok = status in (200, 201, 202)
            rid = ans.get("id") if isinstance(ans, dict) else None
            if rid:
                handle.backend_state["ids"].append(rid)
            receipts.append(RecordReceipt(record_id=rid, revision=1 if ok else None, status="remembered" if ok else "error", accepted=ok, http_status=status, raw={"response": ans}))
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
        if event.op == "retire" and event.target_id:
            status, ans = self._request("DELETE", f"/v3/documents/{event.target_id}")
            ok = status in (200, 204)
            return RecordReceipt(record_id=event.target_id, revision=None, status="retired" if ok else "error", accepted=ok, http_status=status, raw={"response": ans})
        return RecordReceipt(record_id=event.target_id, revision=None, status="unsupported", accepted=False, http_status=501)

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        for rid in list(handle.backend_state.get("ids", [])):
            self._request("DELETE", f"/v3/documents/{rid}")

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        tags = []
        if query.layer in (None, "all", "org"):
            tags.append(f"tmb:{handle.run_id}:org")
            if handle.shared_background is not None:
                tags.append(f"tmb:{handle.shared_background.run_id}:org")
        if query.layer in (None, "all", "repo"):
            tags.append(f"tmb:{handle.run_id}:repo:{query.project or handle.project}")
        if query.layer in (None, "all", "personal"):
            tags.append(f"tmb:{handle.run_id}:personal:{actor}")
        status, ans = self._request("POST", "/v3/search", {"q": query.query, "containerTags": tags, "limit": query.limit})
        self.record_audit(handle, actor=actor, op="recall", allowed=status == 200, http_status=status, code="ok" if status == 200 else "error")
        items: list[RecallItem] = []
        rows = ans.get("results", []) if isinstance(ans, dict) else []
        for row in rows:
            meta = row.get("metadata") or {}
            chunks = row.get("chunks") or []
            text = "\n".join(c.get("content", "") for c in chunks) if chunks else str(row.get("content", ""))
            items.append(
                RecallItem(
                    record_id=str(row.get("documentId") or row.get("id") or ""),
                    layer=str(meta.get("layer", "repo")),
                    kind=str(meta.get("kind", "fact")),
                    trust=str(meta.get("trust", "agent_note")),
                    title=str(row.get("title", "")),
                    text=text,
                    valid_to=meta.get("valid_to"),
                    score=row.get("score"),
                )
            )
        return RecallResult(items=tuple(items[: query.limit]), raw_tokens_estimate=self.estimate_tokens(json.dumps([i.to_dict() for i in items])))

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        return self.seed_records(handle, [record])[0]

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=501, code="unsupported", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="unsupported", accepted=False, http_status=501, denied_reason="unsupported")

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        status, ans = self._request("DELETE", f"/v3/documents/{target_id}")
        ok = status in (200, 204)
        self.record_audit(handle, actor=actor, op="retire", allowed=ok, http_status=status, code="ok" if ok else "error", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="retired" if ok else "error", accepted=ok, http_status=status, raw={"response": ans})
