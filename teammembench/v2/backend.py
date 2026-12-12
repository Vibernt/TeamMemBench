"""v2 harness-side interface every memory adapter implements (`v2/ADAPTER_SPEC.md` §3).

Store keys: the harness decides where each item lands (`task.timeline[i].in_stores`): a person id in S1 and S3 (that
person's own store), or `shared` in S2 (one store; the adapter maps scope and owner to the system's own per-user and
per-org ids). Adapters never decide placement, so placement is identical for every system.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Item:
    """One record as handed to a system: id, the stored text (variant already applied), and its envelope."""

    record_id: str
    text: str
    envelope: dict[str, Any]


@dataclass(frozen=True)
class Message:
    by: str
    name: str
    role: str
    at: str
    text: str


@dataclass(frozen=True)
class Hit:
    """One recall result, exactly as the system returned it (fairness: no harness-side enrichment)."""

    id: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Departure:
    what: str
    why: str
    effect: str


class MemoryBackendV2(ABC):
    """Lifecycle: provision → ingest / ingest_session / apply_change → agent calls → probe / export → teardown."""

    SYSTEM: str = ""
    PACKAGE: str = ""
    VERSION: str = ""
    departures: list[Departure] = []

    # ---- harness side
    @abstractmethod
    def provision(self, task: dict[str, Any], stores: list[str]) -> None: ...

    @abstractmethod
    def ingest(self, store: str, items: list[Item], *, as_person: str) -> list[str]:
        """Write records into a store as `as_person`; returns the system's ids."""

    @abstractmethod
    def ingest_session(self, store: str, messages: list[Message], *, session_id: str, as_person: str) -> None:
        """Write a raw multi-person conversation (X6 write path), using native conversation ingestion if any."""

    @abstractmethod
    def apply_change(self, store: str, op: str, target_id: str, *, as_person: str, text: str | None = None) -> None:
        """A teammate supersedes, expires or deletes an existing record through the system's own API."""

    # ---- agent side (also used by probes)
    @abstractmethod
    def recall(self, store: str, query: str, *, as_person: str, limit: int) -> list[Hit]: ...

    @abstractmethod
    def remember(self, store: str, text: str, *, as_person: str, scope: str = "private") -> str: ...

    @abstractmethod
    def revise(self, store: str, record_id: str, text: str, *, as_person: str) -> None: ...

    @abstractmethod
    def delete(self, store: str, record_id: str, *, as_person: str) -> None: ...

    # ---- session side (optional): memory a system loads into the agent's context by itself at session start
    def session_context(self, store: str, *, as_person: str) -> str | None:
        """Text the system itself puts in front of the agent when a session starts (for example an auto-loaded
        MEMORY.md), or None. The harness appends it to the system prompt verbatim, memory arm only."""
        return None

    # ---- grading side
    def export(self, store: str) -> list[str] | None:
        """Every text the store holds, or None if the system cannot export (X8 then uses probes)."""
        return None

    # ---- pipeline side (optional): ingest once, reuse for every model and repeat
    supports_snapshot: bool = False

    def snapshot(self, dest: Path) -> None:
        """Save every store's contents after ingestion, so later runs restore instead of re-ingesting.

        A snapshot must hold what the system stored (texts, metadata, vectors), not the harness's inputs, so restoring
        it skips the system's own ingestion work (embedding, LLM extraction)."""
        raise UnsupportedOperation("snapshot")

    def restore(self, src: Path, task: dict[str, Any], stores: list[str]) -> None:
        """Provision and load a snapshot written by `snapshot` into this (fresh, empty) backend."""
        raise UnsupportedOperation("restore")

    def describe(self) -> dict[str, Any]:
        return {"system": self.SYSTEM, "package": self.PACKAGE, "version": self.VERSION,
                "departures": [d.__dict__ for d in self.departures]}

    @abstractmethod
    def teardown(self) -> None: ...


class UnsupportedOperation(RuntimeError):
    """Raised by an adapter for an operation its system cannot do; shown to the agent as an error."""
