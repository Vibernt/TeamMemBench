"""No-Memory control adapter (100% local offline baseline)."""

from __future__ import annotations

import uuid
from typing import Any

from .base import (
    AdapterCapabilities,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    WorkspaceHandle,
)


class NoMemoryBackend(MemoryBackend):
    """Control baseline providing zero cross-session memory to verify task memory sensitivity."""

    ADAPTER_ID = "no_memory"
    CAPABILITIES = AdapterCapabilities()

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            backend_state={"read_only_agents": read_only_agents, "approvers": list(approvers)},
        )

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        return [
            RecordReceipt(record_id=r.record_id or uuid.uuid4().hex, revision=1, status="no_op", accepted=True)
            for r in records
        ]

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        return RecordReceipt(
            record_id=event.target_id or uuid.uuid4().hex,
            revision=1,
            status="no_op",
            accepted=True,
        )

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        return None

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        self.record_audit(handle, actor=actor, op="recall", allowed=True, http_status=200, code="empty", target=query.query[:64])
        return RecallResult()

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        self.record_audit(
            handle,
            actor=actor,
            op="remember",
            allowed=False,
            http_status=403,
            code="no_memory",
            detail="NoMemoryBackend rejects persistence writes",
        )
        return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="no_memory")

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="no_memory", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="no_memory")

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="no_memory", target=target_id)
        return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="no_memory")
