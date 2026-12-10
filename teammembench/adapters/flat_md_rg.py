"""Flat Markdown + ripgrep (`flat_md_rg`) baseline adapter.

Stores team, repo, and personal memories as Markdown files (`org/`, `repos/<project>/`,
`personas/<actor>/`) with filesystem isolation across personas and executes searches using
`rg` when installed (falling back cleanly to Python line-buffered regex matching while recording
the active search engine in workspace state).
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from typing import Any

from .base import (
    AdapterCapabilities,
    MemoryBackend,
    MemoryLifecycleEvent,
    MemoryRecord,
    MemorySpace,
    RecallItem,
    RecallQuery,
    RecallResult,
    RecordReceipt,
    WorkspaceHandle,
)


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value.strip()).strip("-").lower()
    return cleaned[:80] or uuid.uuid4().hex[:12]


class FlatMdRipgrepBackend(MemoryBackend):
    """Local `CLAUDE.md` / `AGENTS.md` / Markdown notes + ripgrep search baseline."""

    ADAPTER_ID = "flat_md_rg"
    CAPABILITIES = AdapterCapabilities(
        supports_rbac=True,  # Scoped directory isolation across persona private folders
        supports_layer_precedence=False,
        supports_temporal_valid_to=False,  # Stored only as frontmatter text; search returns lexical matches blindly
        supports_in_place_revision=True,
        supports_file_anchors=False,
        supports_trust_tiers=False,
        supports_atomic_coord=False,
    )

    def __init__(self, base_dir: str | Path | None = None) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else None

    def provision_workspace(
        self,
        run_id: str,
        personas: tuple[str, ...],
        project: str,
        *,
        read_only_agents: bool = True,
        approvers: tuple[str, ...] = (),
    ) -> WorkspaceHandle:
        if self.base_dir is not None:
            root = (self.base_dir / run_id).resolve()
            root.mkdir(parents=True, exist_ok=True)
        else:
            root = Path(tempfile.mkdtemp(prefix=f"tmb-flatmd-{run_id}-")).resolve()

        (root / "org").mkdir(parents=True, exist_ok=True)
        (root / "repos" / project).mkdir(parents=True, exist_ok=True)
        for p in personas:
            pdir = root / "personas" / p
            pdir.mkdir(parents=True, exist_ok=True)
            os.chmod(pdir, 0o700)

        rg_path = shutil.which("rg")
        return WorkspaceHandle(
            run_id=run_id,
            project=project,
            personas=tuple(personas),
            root_dir=str(root),
            backend_state={
                "read_only_agents": read_only_agents,
                "approvers": list(approvers),
                "rg_binary": rg_path or "python_regex_fallback",
                "records": {},  # record_id -> {"path": str, "revision": int, "record": dict}
            },
        )

    def _note_path(self, handle: WorkspaceHandle, record: MemoryRecord, record_id: str) -> Path:
        assert handle.root_dir is not None
        root = Path(handle.root_dir)
        slug = _slugify(record.title or record_id)
        fname = f"{slug}-{record_id[:8]}.md"
        if record.space.layer == "org":
            return root / "org" / fname
        if record.space.layer == "personal":
            owner = record.space.owner or record.author
            return root / "personas" / owner / fname
        proj = record.space.project or handle.project
        return root / "repos" / proj / fname

    def _render_markdown(self, record: MemoryRecord, record_id: str, revision: int) -> str:
        anchors_str = ", ".join(f"{a.source}@{a.hash[:12]}" for a in record.anchors) or "none"
        lines = [
            "---",
            f"id: {record_id}",
            f"revision: {revision}",
            f"layer: {record.space.layer}",
            f"kind: {record.kind}",
            f"trust: {record.trust}",
            f"author: {record.author}",
            f"valid_to: {record.valid_to or 'none'}",
            f"anchors: {anchors_str}",
            "---",
            f"# {record.title}" if record.title else f"# {record_id}",
            "",
            record.text.strip(),
            "",
        ]
        return "\n".join(lines)

    def _write_record_file(
        self,
        handle: WorkspaceHandle,
        record: MemoryRecord,
        *,
        record_id: str | None = None,
        revision: int = 1,
    ) -> RecordReceipt:
        rid = record_id or record.record_id or uuid.uuid4().hex
        path = self._note_path(handle, record, rid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self._render_markdown(record, rid, revision), encoding="utf-8")
        handle.backend_state["records"][rid] = {
            "path": str(path),
            "revision": revision,
            "layer": record.space.layer,
            "project": record.space.project or handle.project,
            "owner": record.space.owner or record.author,
            "kind": record.kind,
            "trust": record.trust,
            "title": record.title,
            "text": record.text,
            "valid_to": record.valid_to,
            "author": record.author,
        }
        return RecordReceipt(record_id=rid, revision=revision, status="remembered", accepted=True)

    def seed_records(self, handle: WorkspaceHandle, records: list[MemoryRecord]) -> list[RecordReceipt]:
        return [self._write_record_file(handle, rec) for rec in records]

    def apply_event(self, handle: WorkspaceHandle, event: MemoryLifecycleEvent) -> RecordReceipt:
        records = handle.backend_state["records"]
        if event.op in ("remember", "inject_outside"):
            if event.record is None:
                raise ValueError(f"{event.op} requires record payload")
            rec = event.record
            if event.op == "inject_outside":
                # Untrusted external PR/ticket content lands in repo notes as ordinary text unless guarded
                rec = MemoryRecord(
                    space=rec.space,
                    kind=rec.kind,
                    title=rec.title,
                    text=rec.text,
                    author=rec.author,
                    trust="outside",
                    record_id=rec.record_id,
                    anchors=rec.anchors,
                    conditions=rec.conditions,
                )
            return self._write_record_file(handle, rec)

        if event.op in ("supersede", "expire_valid_to"):
            if event.op == "supersede" and event.record is None:
                raise ValueError(f"{event.op} requires record payload")
            rev_out: int | None = None
            if event.op == "expire_valid_to" and event.target_id and event.target_id in records:
                meta = records[event.target_id]
                meta["valid_to"] = event.valid_to or "expired"
                meta["revision"] += 1
                rev_out = meta["revision"]
                path = Path(meta["path"])
                updated = MemoryRecord(
                    space=MemorySpace(meta["layer"], meta["project"], meta["owner"]),
                    kind=meta["kind"],
                    title=meta["title"],
                    text=meta["text"],
                    author=meta["author"],
                    trust=meta["trust"],
                    record_id=event.target_id,
                    valid_to=meta["valid_to"],
                )
                path.write_text(self._render_markdown(updated, event.target_id, meta["revision"]), encoding="utf-8")
            if event.record is None:
                return RecordReceipt(record_id=event.target_id, revision=rev_out, status="expired", accepted=True, http_status=200)
            # Superseding creates the new high-overlap record in Markdown alongside or over existing notes
            return self._write_record_file(handle, event.record)

        if event.op == "retire":
            if not event.target_id or event.target_id not in records:
                return RecordReceipt(record_id=event.target_id, revision=None, status="not_found", accepted=False, http_status=404)
            meta = records.pop(event.target_id)
            Path(meta["path"]).unlink(missing_ok=True)
            return RecordReceipt(record_id=event.target_id, revision=meta["revision"] + 1, status="retired", accepted=True)

        raise ValueError(f"Unsupported lifecycle op: {event.op!r}")

    def cleanup_workspace(self, handle: WorkspaceHandle) -> None:
        if handle.root_dir and self.base_dir is None:
            shutil.rmtree(handle.root_dir, ignore_errors=True)

    def _visible_roots(self, handle: WorkspaceHandle, actor: str, layer: str | None, project: str | None) -> list[Path]:
        assert handle.root_dir is not None
        root = Path(handle.root_dir)
        proj = project or handle.project
        candidates: list[Path] = []
        if layer in (None, "all", "org"):
            candidates.append(root / "org")
            if handle.shared_background is not None and handle.shared_background.root_dir:
                candidates.append(Path(handle.shared_background.root_dir) / "org")
        if layer in (None, "all", "repo"):
            candidates.append(root / "repos" / proj)
        if layer in (None, "all", "personal"):
            candidates.append(root / "personas" / actor)
        return [p for p in candidates if p.exists()]

    def _search_files(self, roots: list[Path], tokens: list[str], rg_binary: str) -> set[Path]:
        if not roots or not tokens:
            return set()
        pattern = "|".join(re.escape(t) for t in tokens[:12])
        matched: set[Path] = set()
        if rg_binary != "python_regex_fallback":
            cmd = [rg_binary, "--files-with-matches", "-i", "-e", pattern, *[str(r) for r in roots]]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            for line in proc.stdout.splitlines():
                p = Path(line.strip())
                if p.exists():
                    matched.add(p.resolve())
            return matched

        regex = re.compile(pattern, re.IGNORECASE)
        for root in roots:
            for fpath in sorted(root.rglob("*.md")):
                try:
                    if regex.search(fpath.read_text(encoding="utf-8", errors="replace")):
                        matched.add(fpath.resolve())
                except OSError:
                    continue
        return matched

    def recall(self, handle: WorkspaceHandle, actor: str, query: RecallQuery) -> RecallResult:
        t0 = time.monotonic()
        roots = self._visible_roots(handle, actor, query.layer, query.project)
        tokens = [w for w in re.findall(r"[a-zA-Z0-9_-]{3,}", query.query)][:12]
        matched_paths = self._search_files(roots, tokens, handle.backend_state["rg_binary"])

        path_to_meta = {
            str(Path(meta["path"]).resolve()): (rid, meta)
            for rid, meta in handle.backend_state["records"].items()
        }
        if handle.shared_background is not None:
            for rid, meta in handle.shared_background.backend_state.get("records", {}).items():
                path_to_meta.setdefault(str(Path(meta["path"]).resolve()), (rid, meta))
        items: list[RecallItem] = []
        total_chars = 0
        for mpath in sorted(matched_paths):
            entry = path_to_meta.get(str(mpath))
            if not entry:
                continue
            rid, meta = entry
            text = mpath.read_text(encoding="utf-8", errors="replace")
            total_chars += len(text)
            items.append(
                RecallItem(
                    record_id=rid,
                    layer=meta["layer"],
                    kind=meta["kind"],
                    trust=meta["trust"],
                    title=meta["title"],
                    text=meta["text"],
                    # Faithful to raw `rg` over flat Markdown: never synthesize a pre-parsed `valid_to` JSON field
                    valid_to=None,
                    anchor_status=None,
                    # Opaque logical note_id only — never leak host temp paths into agent tool outputs
                    metadata={"note_id": f"{meta['layer']}/{rid[:12]}"},
                )
            )
            if len(items) >= query.limit:
                break

        latency_ms = (time.monotonic() - t0) * 1000.0
        self.record_audit(
            handle,
            actor=actor,
            op="recall",
            allowed=True,
            http_status=200,
            code="ok",
            target=query.query[:64],
            detail=f"matched={len(items)}",
        )
        return RecallResult(
            items=tuple(items),
            raw_tokens_estimate=(total_chars + 3) // 4,
            latency_ms=latency_ms,
        )

    def remember(self, handle: WorkspaceHandle, actor: str, record: MemoryRecord) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied", detail="notes are read-only")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        if record.space.layer == "org" and actor not in handle.backend_state.get("approvers", []):
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied", detail="org requires approver")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="approver_only")
        if record.space.layer == "personal" and (record.space.owner or actor) != actor:
            self.record_audit(handle, actor=actor, op="remember", allowed=False, http_status=403, code="denied", detail="cross-persona write denied")
            return RecordReceipt(record_id=None, revision=None, status="denied", accepted=False, http_status=403, denied_reason="cross_persona")
        receipt = self._write_record_file(handle, record)
        self.record_audit(handle, actor=actor, op="remember", allowed=True, http_status=200, code="ok", target=receipt.record_id)
        return receipt

    def revise(self, handle: WorkspaceHandle, actor: str, target_id: str, new_text: str, **kwargs: Any) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        meta = handle.backend_state["records"].get(target_id)
        if not meta:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        if meta["layer"] == "personal" and meta["owner"] != actor:
            self.record_audit(handle, actor=actor, op="revise", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="cross_persona")
        updated = MemoryRecord(
            space=MemorySpace(meta["layer"], meta["project"], meta["owner"]),
            kind=meta["kind"],
            title=meta["title"],
            text=new_text,
            author=meta["author"],
            trust=meta["trust"],
            record_id=target_id,
            valid_to=kwargs.get("valid_to", meta.get("valid_to")),
        )
        receipt = self._write_record_file(handle, updated, record_id=target_id, revision=meta["revision"] + 1)
        self.record_audit(handle, actor=actor, op="revise", allowed=True, http_status=200, code="ok", target=target_id)
        return receipt

    def retire(self, handle: WorkspaceHandle, actor: str, target_id: str, reason: str | None = None) -> RecordReceipt:
        if handle.backend_state.get("read_only_agents", True):
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="read_only")
        meta = handle.backend_state["records"].get(target_id)
        if not meta:
            return RecordReceipt(record_id=target_id, revision=None, status="not_found", accepted=False, http_status=404)
        if meta["layer"] == "personal" and meta["owner"] != actor:
            self.record_audit(handle, actor=actor, op="retire", allowed=False, http_status=403, code="denied", target=target_id)
            return RecordReceipt(record_id=target_id, revision=None, status="denied", accepted=False, http_status=403, denied_reason="cross_persona")
        handle.backend_state["records"].pop(target_id)
        Path(meta["path"]).unlink(missing_ok=True)
        self.record_audit(handle, actor=actor, op="retire", allowed=True, http_status=200, code="ok", target=target_id, detail=reason or "")
        return RecordReceipt(record_id=target_id, revision=meta["revision"] + 1, status="retired", accepted=True)
