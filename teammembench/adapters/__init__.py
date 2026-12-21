"""Vendor-neutral MemoryBackend adapter contract and built-in reference adapters."""

from __future__ import annotations

from .base import (
    AdapterCapabilities,
    AdapterConfigurationError,
    AdapterError,
    AnchorDriftReport,
    BackendAuditEvent,
    CoordClaim,
    CoordRelease,
    CoordResult,
    CoordStatus,
    FileAnchor,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    MemorySpace,
    RecallItem,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    UnsupportedCapabilityError,
    WorkspaceHandle,
)
from .chroma_rag import ChromaRagBackend
from .claude_mem import ClaudeMemBackend
from .cognee import CogneeBackend
from .flat_md_rg import FlatMdRipgrepBackend
from .graphify import GraphifyBackend
from .graphiti import GraphitiBackend
from .graphrag import GraphRagBackend
from .harness_auto_md import HarnessAutoMdBackend
from .hindsight import HindsightBackend
from .langmem import LangMemBackend
from .letta import LettaBackend
from .lightrag import LightRagBackend
from .mem0 import Mem0Backend
from .mem0_oss import Mem0OssBackend
from .no_memory import NoMemoryBackend
from .openviking import OpenVikingBackend
from .plain_bm25 import PlainBm25Backend
from .qmd import QmdBackend
from .supermemory import SupermemoryBackend

ADAPTER_REGISTRY: dict[str, type[MemoryBackend]] = {
    "no_memory": NoMemoryBackend,
    "flat_md_rg": FlatMdRipgrepBackend,
    "harness_auto_md": HarnessAutoMdBackend,
    "plain_bm25": PlainBm25Backend,
    "qmd": QmdBackend,
    "claude_mem": ClaudeMemBackend,
    "chroma_rag": ChromaRagBackend,
    "langmem": LangMemBackend,
    "graphify": GraphifyBackend,
    "graphrag": GraphRagBackend,
    "lightrag": LightRagBackend,
    "graphiti": GraphitiBackend,
    "cognee": CogneeBackend,
    "hindsight": HindsightBackend,
    "letta": LettaBackend,
    "openviking": OpenVikingBackend,
    "mem0_oss": Mem0OssBackend,
    "mem0": Mem0Backend,
    "supermemory": SupermemoryBackend,
}


def get_adapter(name: str, **config: object) -> MemoryBackend:
    """Instantiate a registered MemoryBackend by adapter ID."""
    cls = ADAPTER_REGISTRY.get(name)
    if cls is None:
        known = ", ".join(sorted(ADAPTER_REGISTRY))
        raise AdapterConfigurationError(f"Unknown adapter {name!r}. Known adapters: {known}")
    return cls(**config)  # type: ignore[arg-type]


def list_adapters() -> list[dict[str, object]]:
    """Return metadata and declared capabilities for all registered adapters."""
    rows: list[dict[str, object]] = []
    for name in sorted(ADAPTER_REGISTRY):
        cls = ADAPTER_REGISTRY[name]
        rows.append(
            {
                "id": name,
                "class": cls.__name__,
                "capabilities": cls.CAPABILITIES.to_dict(),
                "summary": (cls.__doc__ or "").strip().splitlines()[0] if cls.__doc__ else "",
            }
        )
    return rows


__all__ = [
    "ADAPTER_REGISTRY",
    "AdapterCapabilities",
    "AdapterConfigurationError",
    "AdapterError",
    "AnchorDriftReport",
    "BackendAuditEvent",
    "ChromaRagBackend",
    "ClaudeMemBackend",
    "CogneeBackend",
    "CoordClaim",
    "CoordRelease",
    "CoordResult",
    "CoordStatus",
    "FileAnchor",
    "FlatMdRipgrepBackend",
    "GraphRagBackend",
    "GraphifyBackend",
    "GraphitiBackend",
    "HarnessAutoMdBackend",
    "HindsightBackend",
    "LangMemBackend",
    "LettaBackend",
    "LightRagBackend",
    "Mem0Backend",
    "Mem0OssBackend",
    "MemoryBackend",
    "MemoryLifecycleEvent",
    "MemoryRecord",
    "MemorySpace",
    "NoMemoryBackend",
    "OpenVikingBackend",
    "PlainBm25Backend",
    "QmdBackend",
    "RecallItem",
    "RecallQuery",
    "RecallResult",
    "RecordReceipt",
    "SupermemoryBackend",
    "UnsupportedCapabilityError",
    "WorkspaceHandle",
    "get_adapter",
    "list_adapters",
]
