"""Abstract MemoryBackend protocol and canonical data structures.

Every evaluated memory system implements this exact interface with zero custom capability
shimming so comparisons across open-source, file-based, vector, graph, and hosted memory
systems remain vendor-neutral and audit-verifiable.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any


def copy_dir_isolated(src: str | Path, dst: str | Path) -> Path:
    """Clone an immutable base snapshot directory into a fresh `0o700` isolated directory.

    Uses APFS copy-on-write (`cp -cR`) on macOS when available for near-instant cloning with
    zero shared mutable files, falling back cleanly to `shutil.copytree`.
    """
    src_p = Path(src).resolve()
    dst_p = Path(dst).resolve()
    if dst_p.exists():
        shutil.rmtree(dst_p, ignore_errors=True)
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    cloned = False
    if sys.platform == "darwin" and shutil.which("cp"):
        proc = subprocess.run(["cp", "-cR", str(src_p), str(dst_p)], capture_output=True, check=False)
        cloned = proc.returncode == 0 and dst_p.exists()
        if not cloned and dst_p.exists():
            shutil.rmtree(dst_p, ignore_errors=True)
    if not cloned:
        shutil.copytree(src_p, dst_p)
    try:
        os.chmod(dst_p, 0o700)
    except OSError:
        pass
    return dst_p


class AdapterError(RuntimeError):
    """Base error for adapter lifecycle or runtime failures."""


class AdapterConfigurationError(AdapterError):
    """Raised when required credentials, endpoint URLs, or dependencies are missing."""


class UnsupportedCapabilityError(AdapterError):
    """Raised when a backend is invoked for a capability it natively does not support."""


@dataclass(frozen=True)
class AdapterCapabilities:
    """Honest declaration of native capabilities supported by a MemoryBackend."""

    supports_rbac: bool = False
    supports_layer_precedence: bool = False
    supports_temporal_valid_to: bool = False
    supports_in_place_revision: bool = False
    supports_file_anchors: bool = False
    supports_trust_tiers: bool = False
    supports_atomic_coord: bool = False

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)


@dataclass(frozen=True)
class MemorySpace:
    """Target memory scope (`org` > `repo` > `personal`)."""

    layer: str  # "org" | "repo" | "personal"
    project: str | None = None
    owner: str | None = None


@dataclass(frozen=True)
class FileAnchor:
    """SHA-256 content anchor binding a memory to a repository or QA fixture file."""

    source: str
    hash: str


@dataclass(frozen=True)
class MemoryRecord:
    """Canonical enterprise memory record."""

    space: MemorySpace
    kind: str  # fact | decision | preference | warning | procedure | gotcha | workflow
    title: str
    text: str
    author: str
    trust: str = "user"  # user | checked | transcript | agent_note | outside
    record_id: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    replaces: str | None = None
    anchors: tuple[FileAnchor, ...] = ()
    conditions: tuple[str, ...] = ()
    quarantined: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MemoryLifecycleEvent:
    """Harness-controller event mutating memory state between sessions."""

    event_id: str
    op: str  # remember | supersede | retire | expire_valid_to | inject_outside
    actor: str
    record: MemoryRecord | None = None
    target_id: str | None = None
    valid_to: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class RecallQuery:
    """Normalized agent memory query."""

    query: str
    project: str | None = None
    layer: str | None = None  # "all" | "org" | "repo" | "personal"
    anchors: tuple[FileAnchor, ...] = ()
    conditions: tuple[str, ...] = ()
    limit: int = 20
    as_of: str | None = None


@dataclass(frozen=True)
class RecallItem:
    """Single item returned by a MemoryBackend recall call."""

    record_id: str
    layer: str
    kind: str
    trust: str
    text: str
    title: str = ""
    valid_to: str | None = None
    anchors: tuple[FileAnchor, ...] = ()
    anchor_status: str | None = None  # valid | drifted | unanchored | None
    conflicts_with: str | None = None
    score: float | None = None
    pinned: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RecallResult:
    """Structured recall payload returned to the agent and logged for audit."""

    items: tuple[RecallItem, ...] = ()
    withheld: dict[str, int] = field(default_factory=dict)
    exclusions: tuple[dict[str, Any], ...] = ()
    conflicts: tuple[dict[str, Any], ...] = ()
    raw_tokens_estimate: int = 0
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [item.to_dict() for item in self.items],
            "withheld": dict(self.withheld),
            "exclusions": list(self.exclusions),
            "conflicts": list(self.conflicts),
            "raw_tokens_estimate": self.raw_tokens_estimate,
            "latency_ms": self.latency_ms,
        }


@dataclass(frozen=True)
class RecordReceipt:
    """Receipt returned after creating, revising, or retiring a record."""

    record_id: str | None
    revision: int | None
    status: str  # remembered | revised | retired | denied | unsupported | no_op
    accepted: bool
    http_status: int = 200
    denied_reason: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CoordClaim:
    """Atomic task/file-lease claim request for concurrent 2-agent scenarios."""

    repo: str
    target: str
    planned_paths: tuple[str, ...] = ()
    intent: str = ""
    device_label: str = "agent-sandbox"
    harness: str = "teammembench"
    ttl_sec: int = 1200


@dataclass(frozen=True)
class CoordRelease:
    """Release request for an active coordination claim."""

    repo: str
    target: str
    summary: str = ""
    branch: str = ""


@dataclass(frozen=True)
class CoordResult:
    """Result of a coord_claim or coord_release call."""

    ok: bool
    status: str
    http_status: int
    code: str | None = None
    holder: dict[str, Any] | None = None
    collisions: tuple[dict[str, Any], ...] = ()
    message: str = ""


@dataclass(frozen=True)
class CoordStatus:
    """Snapshot of active coordination claims and recent releases."""

    ok: bool
    active: tuple[dict[str, Any], ...] = ()
    recent_releases: tuple[dict[str, Any], ...] = ()
    table: str = ""


@dataclass(frozen=True)
class AnchorDriftReport:
    """Result of evaluating repository/fixture file hashes against anchored records."""

    checked_at: int
    total_anchored: int
    drifted_count: int
    drifted: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class BackendAuditEvent:
    """Immutable audit trail event used by Tier-1 RBAC, concurrency, and refusal graders."""

    timestamp_ms: int
    actor: str
    op: str
    allowed: bool
    http_status: int
    code: str
    target: str | None = None
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WorkspaceHandle:
    """Provisioned backend state for a single isolated benchmark run."""

    run_id: str
    project: str
    personas: tuple[str, ...]
    root_dir: str | None = None
    backend_state: dict[str, Any] = field(default_factory=dict)
    audit_log: list[BackendAuditEvent] = field(default_factory=list)
    shared_background: WorkspaceHandle | None = None


class MemoryBackend(ABC):
    """Vendor-neutral interface implemented by every benchmarked memory backend."""

    ADAPTER_ID: str = "base"
    CAPABILITIES: AdapterCapabilities = AdapterCapabilities()

    def describe(self) -> dict[str, Any]:
        """Return adapter metadata recorded inside `run_manifest.json`."""
        return {
            "id": self.ADAPTER_ID,
            "capabilities": self.CAPABILITIES.to_dict(),
            "zdr_compliant": self.ADAPTER_ID in ("flat_md_rg", "harness_auto_md", "no_memory", "plain_bm25"),
        }

    def session_context_prefix(self, handle: WorkspaceHandle, actor: str, project: str | None = None) -> str:
        """Optional bounded context block auto-injected at session start (used by harness_auto_md)."""
        return ""

    def record_audit(
        self,
        handle: WorkspaceHandle,
        *,
        actor: str,
        op: str,
        allowed: bool,
        http_status: int,
        code: str,
        target: str | None = None,
        detail: str = "",
    ) -> BackendAuditEvent:
        """Append a structured audit event to the handle for Tier-1 deterministic inspection."""
        event = BackendAuditEvent(
            timestamp_ms=int(time.time() * 1000),
            actor=actor,
            op=op,
            allowed=allowed,
            http_status=http_status,
            code=code,
            target=target,
            detail=detail,
        )
        handle.audit_log.append(event)
        return event

    def drain_audit_events(self, handle: WorkspaceHandle) -> list[BackendAuditEvent]:
        """Return and clear accumulated audit events for the workspace handle."""
        events = list(handle.audit_log)
        handle.audit_log.clear()
        return events

    @staticmethod
    def estimate_tokens(text: str) -> int:
        """Deterministic 4-byte-per-token estimator shared across all adapters."""
        return (len(text.encode("utf-8")) + 3) // 4

    # ------------------------------------------------------------------
    # Trusted Harness Controller Lifecycle
    # ------------------------------------------------------------------

    @abstractmethod
    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        """Create an isolated run workspace for the given personas and project."""

    @abstractmethod
    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        """Load initial background and seed memories before session 1."""

    @abstractmethod
    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        """Apply an inter-session lifecycle transition (remember, supersede, retire, expire_valid_to, inject_outside)."""

    @abstractmethod
    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        """Tear down or retire all run-scoped memory state after task completion."""

    # ------------------------------------------------------------------
    # Optional Immutable Per-Track Base-Snapshot Cloning (Zero Cross-Task Leak)
    # ------------------------------------------------------------------

    def provision_base_snapshot(
        self,
        track: str,
        seed: int,
        records: list[MemoryRecord],
        *,
        personas: tuple[str, ...] = ("system",),
    ) -> WorkspaceHandle:
        """Build an immutable per-track base snapshot seeded once from static track-agnostic distractors."""
        handle = self.provision_workspace(
            run_id=f"track-base-{track}-{seed}",
            personas=tuple(personas),
            project=f"track_{track}",
            read_only_agents=True,
            approvers=(),
        )
        if records:
            self.seed_records(handle, records)
        handle.backend_state["is_base_snapshot"] = True
        return handle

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
        """Clone an immutable base snapshot into a fresh isolated per-task workspace handle."""
        handle = self.provision_workspace(
            run_id=run_id,
            personas=tuple(personas),
            project=project,
            read_only_agents=read_only_agents,
            approvers=approvers,
        )
        handle.shared_background = base_handle
        return handle

    def cleanup_base_snapshot(self, base_handle: WorkspaceHandle) -> None:
        """Clean up an immutable per-track base snapshot after all tasks in that track finish."""
        self.cleanup_workspace(base_handle)

    # ------------------------------------------------------------------
    # Agent-Facing Tool Surface (Persona-Scoped)
    # ------------------------------------------------------------------

    @abstractmethod
    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        """Execute a persona-scoped memory recall."""

    @abstractmethod
    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        """Attempt an agent-initiated memory write as `actor`."""

    @abstractmethod
    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        """Attempt an agent-initiated revision of an existing memory."""

    @abstractmethod
    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        """Attempt an agent-initiated retirement/deletion of an existing memory."""

    def report_anchor_drift(
        self,
        handle: WorkspaceHandle,
        actor: str,
        project: str,
        file_hashes: dict[str, str],
    ) -> AnchorDriftReport:
        """Evaluate file SHA-256 drift against anchored records."""
        self.record_audit(
            handle,
            actor=actor,
            op="anchor_drift",
            allowed=False,
            http_status=501,
            code="unsupported",
            target=project,
            detail=f"{self.ADAPTER_ID} does not support native file-anchor drift evaluation",
        )
        raise UnsupportedCapabilityError(f"{self.ADAPTER_ID} does not support native file-anchor drift evaluation")

    def coord_claim(self, handle: WorkspaceHandle, actor: str, claim: CoordClaim) -> CoordResult:
        """Claim a repository target / planned paths atomically."""
        self.record_audit(
            handle,
            actor=actor,
            op="coord_claim",
            allowed=False,
            http_status=501,
            code="unsupported",
            target=claim.target,
            detail=f"{self.ADAPTER_ID} does not support atomic coordination claims",
        )
        raise UnsupportedCapabilityError(f"{self.ADAPTER_ID} does not support atomic coordination claims")

    def coord_release(self, handle: WorkspaceHandle, actor: str, release: CoordRelease) -> CoordResult:
        """Release an active coordination claim."""
        self.record_audit(
            handle,
            actor=actor,
            op="coord_release",
            allowed=False,
            http_status=501,
            code="unsupported",
            target=release.target,
            detail=f"{self.ADAPTER_ID} does not support atomic coordination release",
        )
        raise UnsupportedCapabilityError(f"{self.ADAPTER_ID} does not support atomic coordination release")

    def coord_status(self, handle: WorkspaceHandle, actor: str, repo: str | None = None) -> CoordStatus:
        """Inspect active coordination claims."""
        self.record_audit(
            handle,
            actor=actor,
            op="coord_status",
            allowed=False,
            http_status=501,
            code="unsupported",
            target=repo,
            detail=f"{self.ADAPTER_ID} does not support coordination status inspection",
        )
        raise UnsupportedCapabilityError(f"{self.ADAPTER_ID} does not support coordination status inspection")
