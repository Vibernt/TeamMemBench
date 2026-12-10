"""Built-in harness default auto-memory (`harness_auto_md`) baseline adapter.

Models the default built-in memory architecture shipped by modern coding agents
(Claude Code `CLAUDE.md` + `MEMORY.md` 200-line / 25 KB auto-injected index, Codex `AGENTS.md`,
Hermes `MEMORY.md` / `USER.md`, and Antigravity Knowledge Item index):
  1. Auto-injects a bounded `MEMORY.md` index (`<= 200` lines and `<= 25,000` bytes) visible to
     the active persona into the session system context at session start.
  2. Allows on-demand topic-file search (`memory_recall` via `rg` / regex) for entries beyond
     the 200-line truncation window.

Honest capability limits (zero shims): inherits Flat-MD's lack of native `valid_to` temporal
invalidation, SHA-256 file-anchor drift detection, `outside` prompt-injection quarantine,
org > repo > personal conflict precedence, and atomic concurrent `coord_claim` locking.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .base import AdapterCapabilities, WorkspaceHandle
from .flat_md_rg import FlatMdRipgrepBackend


class HarnessAutoMdBackend(FlatMdRipgrepBackend):
    """Built-in harness auto-memory baseline (bounded 200-line `MEMORY.md` auto-injection + topic `.md` lookup)."""

    ADAPTER_ID = "harness_auto_md"
    MAX_INDEX_LINES = 200
    MAX_INDEX_BYTES = 25_000
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=True,  # Per-persona private folder isolation
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(
        self,
        base_dir: str | Path | None = None,
        *,
        max_index_lines: int = MAX_INDEX_LINES,
        max_index_bytes: int = MAX_INDEX_BYTES,
    ) -> None:
        super().__init__(base_dir=base_dir)
        self.max_index_lines = max_index_lines
        self.max_index_bytes = max_index_bytes

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "pattern": "claude_code_codex_hermes_memory_md_auto_inject",
            "max_index_lines": self.max_index_lines,
            "max_index_bytes": self.max_index_bytes,
        }

    def _visible_entries(self, handle: WorkspaceHandle, actor: str, project: str | None) -> list[dict[str, Any]]:
        proj = project or handle.project
        entries: list[dict[str, Any]] = []

        # Standing org background appears first in chronological append order (realistically filling MEMORY.md)
        if handle.shared_background is not None:
            for meta in handle.shared_background.backend_state.get("records", {}).values():
                if meta.get("layer") == "org":
                    entries.append(meta)

        for meta in handle.backend_state.get("records", {}).values():
            layer = meta.get("layer")
            if layer == "org":
                entries.append(meta)
            elif layer == "repo" and meta.get("project") == proj:
                entries.append(meta)
            elif layer == "personal" and meta.get("owner") == actor:
                entries.append(meta)

        return entries

    def session_context_prefix(self, handle: WorkspaceHandle, actor: str, project: str | None = None) -> str:
        """Render the bounded auto-injected `MEMORY.md` index (capped at 200 lines / 25 KB)."""
        entries = self._visible_entries(handle, actor, project)
        if not entries:
            return ""

        lines: list[str] = [
            "## Auto-Injected Workspace Memory Index (`MEMORY.md` / `CLAUDE.md`)",
            f"<!-- Harness default auto-memory cap: {self.max_index_lines} lines / {self.max_index_bytes} bytes -->",
        ]
        byte_budget = sum(len(ln.encode("utf-8")) + 1 for ln in lines)
        truncated = 0

        for idx, meta in enumerate(entries):
            title = str(meta.get("title") or "Note").strip()
            snippet = " ".join(str(meta.get("text") or "").split())[:200]
            line = f"- [{meta.get('layer')}/{meta.get('kind')}] **{title}**: {snippet}"
            line_bytes = len(line.encode("utf-8")) + 1
            if len(lines) + 1 >= self.max_index_lines or byte_budget + line_bytes > self.max_index_bytes:
                truncated = len(entries) - idx
                break
            lines.append(line)
            byte_budget += line_bytes

        if truncated > 0:
            lines.append(
                f"[... MEMORY.md truncated after {len(lines) - 2} entries ({truncated} additional entries omitted due to "
                f"{self.max_index_lines}-line / {self.max_index_bytes}-byte cap; call `memory_recall` to search topic files ...]"
            )
        return "\n".join(lines)
