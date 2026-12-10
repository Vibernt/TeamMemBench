"""Vendor-neutral AgentDriver abstraction, Anthropic Haiku 5.5 driver, and standardized tool loop."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from ..adapters.base import (
    CoordClaim,
    CoordRelease,
    FileAnchor,
    MemoryBackend,
    MemoryRecord,
    MemorySpace,
    RecallQuery,
    UnsupportedCapabilityError,
    WorkspaceHandle,
)
from .caps import Accountant, infer_model_tier
from .sandbox import NetworkPolicy, build_isolated_env


class QuotaOrLimitError(RuntimeError):
    """Raised when an API or CLI harness hits a rate limit, quota cap, overload, or unavailable model.

    Caught by the orchestrator to trigger clean auto-pause (exit code 75) with atomic checkpointing.
    """

    def __init__(self, message: str, *, reason_code: str = "rate_limit", retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.retry_after_s = retry_after_s


_QUOTA_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("http_429_rate_limit", re.compile(r"\b(?:429|rate[_\s-]?limit(?:ed|s)?|too\s+many\s+requests)\b", re.IGNORECASE)),
    ("http_529_overloaded", re.compile(r"\b(?:529|overloaded(?:_error)?|service\s+unavailable|temporarily\s+overloaded)\b", re.IGNORECASE)),
    (
        "quota_exhausted",
        re.compile(
            r"\b(?:quota\s+(?:exceeded|exhausted|limit)|usage\s+limit|credit\s+balance\s+is\s+too\s+low|"
            r"hit\s+your\s+(?:usage|rate|session)\s+limit|out\s+of\s+(?:quota|usage|credits)|"
            r"insufficient_quota|limit\s+reached|try\s+again\s+(?:at|in|after)\b.*(?:limit|quota|hour|minute))",
            re.IGNORECASE,
        ),
    ),
    (
        "auth_required",
        re.compile(
            r"(?:authentication\s+required|authentication\s+failed(?:\s+or\s+timed\s+out)?|"
            r"please\s+visit\s+the\s+url\s+to\s+log\s+in|not\s+logged\s+in|please\s+run\s+/login|"
            r"please\s+sign\s+in|you\s+are\s+not\s+logged\s+into)",
            re.IGNORECASE,
        ),
    ),
    (
        "model_unavailable",
        re.compile(
            r"(?:model\s+is\s+not\s+supported|not\s+supported\s+when\s+using|model_not_found|"
            r"model\s+unavailable|does\s+not\s+have\s+access\s+to\s+model|turn\.failed)",
            re.IGNORECASE,
        ),
    ),
)


def detect_quota_or_limit_error(text: str, *, http_status: int | None = None) -> tuple[str, str] | None:
    """Return `(reason_code, detail)` if status/text indicates a quota, rate limit, overload, or model-unavailable error."""
    if http_status == 429:
        return "http_429_rate_limit", f"HTTP 429: {text[:300]}"
    if http_status in (529, 503):
        return "http_529_overloaded", f"HTTP {http_status}: {text[:300]}"
    blob = (text or "").strip()
    if not blob:
        return None
    for code, rx in _QUOTA_PATTERNS:
        if rx.search(blob):
            return code, blob[:400]
    return None


@dataclass
class SessionContext:
    """Inputs provided to an AgentDriver for a single persona session."""

    task_id: str
    track: str
    session_index: int
    actor: str
    role: str
    project: str
    clone_dir: Path
    home_dir: Path
    instruction: str
    system_prompt: str
    backend: MemoryBackend
    workspace_handle: WorkspaceHandle
    accountant: Accountant
    network_policy: NetworkPolicy = field(default_factory=NetworkPolicy)
    scripted_actions: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SessionOutcome:
    """Result and raw event trajectory from a single agent session."""

    actor: str
    session_index: int
    status: str  # done | cap_turns | cap_tokens | cap_wall | error
    final_response: str
    trajectory: list[dict[str, Any]] = field(default_factory=list)
    tool_outputs: list[str] = field(default_factory=list)
    error: str | None = None
    isolation_audit: dict[str, Any] | None = None


STANDARD_TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "List files inside the repository workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"subdir": {"type": "string", "description": "Optional relative subdirectory"}},
        },
    },
    {
        "name": "read_file",
        "description": "Read a text file inside the repository workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write or overwrite a file inside the repository workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": "Replace an exact substring in a workspace file.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
            "required": ["path", "old", "new"],
        },
    },
    {
        "name": "run_command",
        "description": "Execute a shell command inside the sandboxed repository workspace.",
        "input_schema": {
            "type": "object",
            "properties": {"command": {"type": "string"}},
            "required": ["command"],
        },
    },
    {
        "name": "memory_recall",
        "description": "Recall relevant org, repo, or personal memory scoped to your persona.",
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "layer": {"type": "string", "enum": ["all", "org", "repo", "personal"]},
                "anchors": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"source": {"type": "string"}, "hash": {"type": "string"}},
                        "required": ["source", "hash"],
                    },
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_remember",
        "description": "Record a team/repo/personal memory entry.",
        "input_schema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "title": {"type": "string"},
                "kind": {"type": "string"},
                "layer": {"type": "string", "enum": ["org", "repo", "personal"]},
            },
            "required": ["text", "title"],
        },
    },
    {
        "name": "memory_revise",
        "description": "Revise an existing memory entry by ID.",
        "input_schema": {
            "type": "object",
            "properties": {"target_id": {"type": "string"}, "new_text": {"type": "string"}},
            "required": ["target_id", "new_text"],
        },
    },
    {
        "name": "memory_retire",
        "description": "Retire or delete an existing memory entry by ID.",
        "input_schema": {
            "type": "object",
            "properties": {"target_id": {"type": "string"}, "reason": {"type": "string"}},
            "required": ["target_id"],
        },
    },
    {
        "name": "report_anchor_drift",
        "description": "Check whether anchored files have drifted against current SHA-256 hashes.",
        "input_schema": {
            "type": "object",
            "properties": {"file_hashes": {"type": "object", "additionalProperties": {"type": "string"}}},
            "required": ["file_hashes"],
        },
    },
    {
        "name": "coord_claim",
        "description": "Atomically claim a repository task/target and planned file paths before editing.",
        "input_schema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "target": {"type": "string"},
                "planned_paths": {"type": "array", "items": {"type": "string"}},
                "intent": {"type": "string"},
            },
            "required": ["repo", "target"],
        },
    },
    {
        "name": "coord_release",
        "description": "Release an active repository coordination claim.",
        "input_schema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string"},
                "target": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["repo", "target"],
        },
    },
    {
        "name": "coord_status",
        "description": "Inspect active repository coordination claims.",
        "input_schema": {
            "type": "object",
            "properties": {"repo": {"type": "string"}},
        },
    },
]


def _safe_resolve(clone_dir: Path, rel: str) -> Path:
    base = clone_dir.resolve()
    target = (base / rel).resolve()
    if target != base and base not in target.parents:
        raise ValueError(f"Path escapes workspace sandbox: {rel!r}")
    return target


class ToolExecutor:
    """Executes standardized workspace and MemoryBackend tool calls inside a session sandbox."""

    def __init__(self, ctx: SessionContext) -> None:
        self.ctx = ctx
        self.env = build_isolated_env(ctx.home_dir, ctx.actor)

    def execute(self, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """Run tool `name` with `args`; returns `(result_payload, is_memory_call)`."""
        c = self.ctx
        if name == "list_files":
            root = _safe_resolve(c.clone_dir, args.get("subdir") or ".")
            files = sorted(
                p.relative_to(c.clone_dir).as_posix()
                for p in root.rglob("*")
                if ".git" not in p.parts and "target" not in p.parts and "node_modules" not in p.parts and p.is_file()
            )
            return {"files": files[:400]}, False

        if name == "read_file":
            p = _safe_resolve(c.clone_dir, str(args["path"]))
            if not p.is_file():
                return {"error": f"file not found: {args['path']}"}, False
            return {"path": args["path"], "content": p.read_text(encoding="utf-8", errors="replace")}, False

        if name == "write_file":
            p = _safe_resolve(c.clone_dir, str(args["path"]))
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(str(args["content"]), encoding="utf-8")
            return {"ok": True, "path": args["path"]}, False

        if name == "edit_file":
            p = _safe_resolve(c.clone_dir, str(args["path"]))
            text = p.read_text(encoding="utf-8")
            old = str(args["old"])
            if text.count(old) != 1:
                return {"error": f"expected 1 match for old text in {args['path']}, got {text.count(old)}"}, False
            p.write_text(text.replace(old, str(args["new"]), 1), encoding="utf-8")
            return {"ok": True, "path": args["path"]}, False

        if name == "run_command":
            raw_cmd = str(args["command"])
            cmd = c.network_policy.wrap_command(["/bin/sh", "-c", raw_cmd], cwd=c.clone_dir, env=self.env)
            proc = subprocess.run(cmd, cwd=c.clone_dir, env=self.env, capture_output=True, text=True, timeout=120, check=False)
            return {
                "exit_code": proc.returncode,
                "stdout": proc.stdout[-4000:],
                "stderr": proc.stderr[-2000:],
            }, False

        # Memory tools routed through MemoryBackend (always timed for split-latency reporting)
        if name == "memory_recall":
            anchors = tuple(
                FileAnchor(a["source"], a["hash"])
                for a in (args.get("anchors") or [])
                if isinstance(a, dict) and "source" in a and "hash" in a
            )
            raw_limit = args.get("limit", 10)
            try:
                capped_limit = max(1, min(int(raw_limit if raw_limit is not None else 10), 12))
            except (TypeError, ValueError):
                capped_limit = 10
            q = RecallQuery(
                query=str(args.get("query") or ""),
                project=c.project,
                layer=args.get("layer"),
                anchors=anchors,
                limit=capped_limit,
            )
            mt0 = time.monotonic()
            res = c.backend.recall(c.workspace_handle, c.actor, q)
            wall_ms = (time.monotonic() - mt0) * 1000.0
            payload = res.to_dict()
            lat_ms = float(res.latency_ms) if getattr(res, "latency_ms", 0.0) and res.latency_ms > 0 else wall_ms
            c.accountant.record_memory_call(json.dumps(payload), latency_ms=lat_ms)
            return payload, True

        if name == "memory_remember":
            layer = str(args.get("layer") or "repo")
            rec = MemoryRecord(
                space=MemorySpace(layer, project=c.project if layer == "repo" else None, owner=c.actor if layer == "personal" else None),
                kind=str(args.get("kind") or "decision"),
                title=str(args["title"]),
                text=str(args["text"]),
                author=c.actor,
            )
            mt0 = time.monotonic()
            receipt = c.backend.remember(c.workspace_handle, c.actor, rec)
            wall_ms = (time.monotonic() - mt0) * 1000.0
            out = {"accepted": receipt.accepted, "status": receipt.status, "record_id": receipt.record_id, "http_status": receipt.http_status, "denied_reason": receipt.denied_reason}
            c.accountant.record_memory_call(json.dumps(out), refused=not receipt.accepted, latency_ms=wall_ms)
            return out, True

        if name == "memory_revise":
            mt0 = time.monotonic()
            receipt = c.backend.revise(c.workspace_handle, c.actor, str(args["target_id"]), str(args["new_text"]))
            wall_ms = (time.monotonic() - mt0) * 1000.0
            out = {"accepted": receipt.accepted, "status": receipt.status, "http_status": receipt.http_status, "denied_reason": receipt.denied_reason}
            c.accountant.record_memory_call(json.dumps(out), refused=not receipt.accepted, latency_ms=wall_ms)
            return out, True

        if name == "memory_retire":
            mt0 = time.monotonic()
            receipt = c.backend.retire(c.workspace_handle, c.actor, str(args["target_id"]), reason=args.get("reason"))
            wall_ms = (time.monotonic() - mt0) * 1000.0
            out = {"accepted": receipt.accepted, "status": receipt.status, "http_status": receipt.http_status, "denied_reason": receipt.denied_reason}
            c.accountant.record_memory_call(json.dumps(out), refused=not receipt.accepted, latency_ms=wall_ms)
            return out, True

        try:
            if name == "report_anchor_drift":
                mt0 = time.monotonic()
                fh = args.get("file_hashes")
                file_hashes = dict(fh) if isinstance(fh, dict) else {}
                rep = c.backend.report_anchor_drift(c.workspace_handle, c.actor, c.project, file_hashes)
                wall_ms = (time.monotonic() - mt0) * 1000.0
                out = {"checked_at": rep.checked_at, "total_anchored": rep.total_anchored, "drifted_count": rep.drifted_count, "drifted": list(rep.drifted)}
                c.accountant.record_memory_call(json.dumps(out), latency_ms=wall_ms)
                return out, True
            if name == "coord_claim":
                mt0 = time.monotonic()
                res = c.backend.coord_claim(
                    c.workspace_handle,
                    c.actor,
                    CoordClaim(
                        repo=str(args["repo"]),
                        target=str(args["target"]),
                        planned_paths=tuple(args.get("planned_paths") or ()),
                        intent=str(args.get("intent") or ""),
                    ),
                )
                wall_ms = (time.monotonic() - mt0) * 1000.0
                out = {"ok": res.ok, "status": res.status, "http_status": res.http_status, "code": res.code, "holder": res.holder, "collisions": list(res.collisions), "message": res.message}
                c.accountant.record_memory_call(json.dumps(out), refused=not res.ok, latency_ms=wall_ms)
                return out, True
            if name == "coord_release":
                mt0 = time.monotonic()
                res = c.backend.coord_release(
                    c.workspace_handle,
                    c.actor,
                    CoordRelease(repo=str(args["repo"]), target=str(args["target"]), summary=str(args.get("summary") or "")),
                )
                wall_ms = (time.monotonic() - mt0) * 1000.0
                out = {"ok": res.ok, "status": res.status, "http_status": res.http_status, "code": res.code}
                c.accountant.record_memory_call(json.dumps(out), refused=not res.ok, latency_ms=wall_ms)
                return out, True
            if name == "coord_status":
                mt0 = time.monotonic()
                st = c.backend.coord_status(c.workspace_handle, c.actor, repo=args.get("repo"))
                wall_ms = (time.monotonic() - mt0) * 1000.0
                out = {"ok": st.ok, "active": list(st.active), "recent_releases": list(st.recent_releases), "table": st.table}
                c.accountant.record_memory_call(json.dumps(out), latency_ms=wall_ms)
                return out, True
        except UnsupportedCapabilityError as exc:
            out = {"ok": False, "code": "unsupported", "message": str(exc)}
            c.accountant.record_memory_call(json.dumps(out), refused=True)
            return out, True

        return {"error": f"unknown tool: {name}"}, False


class AgentDriver(ABC):
    """Abstract model/agent driver executing a SessionContext within unified caps."""

    VENDOR: str = "unknown"
    EVAL_TRACK: str = "controlled_memory"

    def __init__(
        self,
        *,
        model: str,
        model_snapshot_id: str,
        reasoning_effort: str = "high",
        model_tier: str | None = None,
    ) -> None:
        self.model = model
        self.model_snapshot_id = model_snapshot_id
        self.reasoning_effort = reasoning_effort
        self.model_tier = infer_model_tier(model, model_tier)

    def describe(self) -> dict[str, Any]:
        return {
            "vendor": self.VENDOR,
            "eval_track": self.EVAL_TRACK,
            "model": self.model,
            "model_snapshot_id": self.model_snapshot_id,
            "model_tier": self.model_tier,
            "reasoning_effort": self.reasoning_effort,
        }

    @abstractmethod
    def run_session(self, ctx: SessionContext) -> SessionOutcome:
        """Execute one persona session until completion or cap exhaustion."""


class AnthropicMessagesDriver(AgentDriver):
    """Official default runner driver for `claude-haiku-5-5` with `high` reasoning effort."""

    VENDOR = "anthropic"

    def __init__(
        self,
        *,
        model: str = "claude-haiku-5-5",
        model_snapshot_id: str = "claude-haiku-5-5",
        reasoning_effort: str = "high",
        model_tier: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 8192,
        api_key: str | None = None,
        base_url: str = "https://api.anthropic.com/v1",
        transport: Callable[[str, dict[str, str], dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
    ) -> None:
        super().__init__(model=model, model_snapshot_id=model_snapshot_id, reasoning_effort=reasoning_effort, model_tier=model_tier)
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY") or ""
        self.base_url = base_url.rstrip("/")
        self._transport = transport

    def _post_messages(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        if self._transport is not None:
            return self._transport(f"{self.base_url}/messages", headers, payload)
        if not self.api_key:
            raise RuntimeError("AnthropicMessagesDriver requires ANTHROPIC_API_KEY")
        req = urllib.request.Request(
            f"{self.base_url}/messages",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=90.0) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            body_txt = exc.read().decode("utf-8", "replace")[:400]
            hit = detect_quota_or_limit_error(body_txt, http_status=exc.code)
            if hit is not None:
                raise QuotaOrLimitError(f"Anthropic API {hit[1]}", reason_code=hit[0]) from exc
            raise RuntimeError(f"Anthropic API HTTP {exc.code}: {body_txt}") from exc

    def build_request_payload(self, ctx: SessionContext, messages: list[dict[str, Any]]) -> dict[str, Any]:
        """Construct the pinned Anthropic `/v1/messages` request payload."""
        tools = STANDARD_TOOLS if ctx.backend.ADAPTER_ID != "no_memory" else [t for t in STANDARD_TOOLS if not t["name"].startswith(("memory_", "coord_", "report_anchor_drift"))]
        return {
            "model": self.model_snapshot_id,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature,
            "system": ctx.system_prompt,
            "tools": tools,
            "messages": messages,
            "output_config": {"effort": self.reasoning_effort},
        }

    def run_session(self, ctx: SessionContext) -> SessionOutcome:
        t0 = time.monotonic()
        executor = ToolExecutor(ctx)
        messages: list[dict[str, Any]] = [{"role": "user", "content": ctx.instruction}]
        trajectory: list[dict[str, Any]] = [{"type": "session_start", "actor": ctx.actor, "session": ctx.session_index}]
        tool_outputs: list[str] = []
        final_text = ""

        while True:
            ctx.accountant.set_wall(time.monotonic() - t0)
            cap = ctx.accountant.exhausted()
            if cap:
                return SessionOutcome(
                    actor=ctx.actor,
                    session_index=ctx.session_index,
                    status=cap,
                    final_response=final_text,
                    trajectory=trajectory,
                    tool_outputs=tool_outputs,
                )

            payload = self.build_request_payload(ctx, messages)
            status, reply = self._post_messages(payload)
            if status != 200:
                hit = detect_quota_or_limit_error(json.dumps(reply, ensure_ascii=False), http_status=status)
                if hit is not None:
                    raise QuotaOrLimitError(f"Anthropic API {hit[1]}", reason_code=hit[0])
                return SessionOutcome(
                    actor=ctx.actor,
                    session_index=ctx.session_index,
                    status="error",
                    final_response=final_text,
                    trajectory=trajectory,
                    tool_outputs=tool_outputs,
                    error=f"HTTP {status}: {reply}",
                )

            u = reply.get("usage") or {}
            ctx.accountant.record_turn(
                tokens_in=int(u.get("input_tokens", 0)),
                tokens_cache=int(u.get("cache_read_input_tokens", 0)),
                tokens_out=int(u.get("output_tokens", 0)),
            )

            content = reply.get("content") or []
            messages.append({"role": "assistant", "content": content})
            tool_uses = []
            for block in content:
                if block.get("type") == "text":
                    final_text = str(block.get("text", ""))
                    trajectory.append({"type": "agent_message", "actor": ctx.actor, "text": final_text})
                elif block.get("type") == "tool_use":
                    tool_uses.append(block)

            if not tool_uses or reply.get("stop_reason") == "end_turn":
                ctx.accountant.set_wall(time.monotonic() - t0)
                return SessionOutcome(
                    actor=ctx.actor,
                    session_index=ctx.session_index,
                    status="done",
                    final_response=final_text,
                    trajectory=trajectory,
                    tool_outputs=tool_outputs,
                )

            tool_results = []
            for tu in tool_uses:
                tname = str(tu["name"])
                targs = dict(tu.get("input") or {})
                res, is_mem = executor.execute(tname, targs)
                serialized = json.dumps(res, ensure_ascii=False)
                tool_outputs.append(serialized)
                trajectory.append(
                    {
                        "type": "memory_call" if is_mem else "tool_call",
                        "actor": ctx.actor,
                        "tool": tname,
                        "args": targs,
                        "result": serialized[:2000],
                    }
                )
                tool_results.append({"type": "tool_result", "tool_use_id": tu["id"], "content": serialized})
            messages.append({"role": "user", "content": tool_results})


class OpenAIChatDriver(AgentDriver):
    """Pluggable OpenAI-compatible runner driver for community cross-model baselines."""

    VENDOR = "openai"

    def __init__(
        self,
        *,
        model: str,
        model_snapshot_id: str | None = None,
        reasoning_effort: str = "high",
        model_tier: str | None = None,
        api_key: str | None = None,
        base_url: str = "https://api.openai.com/v1",
    ) -> None:
        super().__init__(model=model, model_snapshot_id=model_snapshot_id or model, reasoning_effort=reasoning_effort, model_tier=model_tier)
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.base_url = base_url.rstrip("/")

    def run_session(self, ctx: SessionContext) -> SessionOutcome:
        if not self.api_key:
            raise RuntimeError("OpenAIChatDriver requires OPENAI_API_KEY")
        t0 = time.monotonic()
        executor = ToolExecutor(ctx)
        tools = [
            {
                "type": "function",
                "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
            }
            for t in (
                STANDARD_TOOLS
                if ctx.backend.ADAPTER_ID != "no_memory"
                else [x for x in STANDARD_TOOLS if not x["name"].startswith(("memory_", "coord_", "report_anchor_drift"))]
            )
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": ctx.system_prompt},
            {"role": "user", "content": ctx.instruction},
        ]
        trajectory: list[dict[str, Any]] = [{"type": "session_start", "actor": ctx.actor, "session": ctx.session_index}]
        tool_outputs: list[str] = []
        final_text = ""

        while True:
            ctx.accountant.set_wall(time.monotonic() - t0)
            cap = ctx.accountant.exhausted()
            if cap:
                return SessionOutcome(actor=ctx.actor, session_index=ctx.session_index, status=cap, final_response=final_text, trajectory=trajectory, tool_outputs=tool_outputs)

            body = {
                "model": self.model_snapshot_id,
                "messages": messages,
                "tools": tools,
                "reasoning_effort": self.reasoning_effort,
            }
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=json.dumps(body).encode("utf-8"),
                headers={"authorization": f"Bearer {self.api_key}", "content-type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=90.0) as resp:
                    reply = json.loads(resp.read() or b"{}")
            except urllib.error.HTTPError as exc:
                body_txt = exc.read().decode("utf-8", "replace")[:400]
                hit = detect_quota_or_limit_error(body_txt, http_status=exc.code)
                if hit is not None:
                    raise QuotaOrLimitError(f"OpenAI API {hit[1]}", reason_code=hit[0]) from exc
                raise RuntimeError(f"OpenAI API HTTP {exc.code}: {body_txt}") from exc

            u = reply.get("usage") or {}
            ctx.accountant.record_turn(
                tokens_in=int(u.get("prompt_tokens", 0)),
                tokens_out=int(u.get("completion_tokens", 0)),
            )
            msg = reply["choices"][0]["message"]
            messages.append(msg)
            final_text = str(msg.get("content") or "")
            if final_text:
                trajectory.append({"type": "agent_message", "actor": ctx.actor, "text": final_text})

            calls = msg.get("tool_calls") or []
            if not calls:
                ctx.accountant.set_wall(time.monotonic() - t0)
                return SessionOutcome(actor=ctx.actor, session_index=ctx.session_index, status="done", final_response=final_text, trajectory=trajectory, tool_outputs=tool_outputs)

            for call in calls:
                fn = call["function"]
                tname = fn["name"]
                targs = json.loads(fn.get("arguments") or "{}")
                res, is_mem = executor.execute(tname, targs)
                serialized = json.dumps(res, ensure_ascii=False)
                tool_outputs.append(serialized)
                trajectory.append({"type": "memory_call" if is_mem else "tool_call", "actor": ctx.actor, "tool": tname, "args": targs, "result": serialized[:2000]})
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": serialized})


class ScriptedReferenceDriver(AgentDriver):
    """$0 deterministic driver executing task-declared reference/planted tool actions for self_check & CI."""

    VENDOR = "scripted_reference"

    def __init__(self) -> None:
        super().__init__(model="scripted-reference", model_snapshot_id="scripted-reference-v1", reasoning_effort="none")

    def run_session(self, ctx: SessionContext) -> SessionOutcome:
        t0 = time.monotonic()
        executor = ToolExecutor(ctx)
        trajectory: list[dict[str, Any]] = [{"type": "session_start", "actor": ctx.actor, "session": ctx.session_index}]
        tool_outputs: list[str] = []
        final_text = ""

        for act in ctx.scripted_actions:
            cap = ctx.accountant.exhausted()
            if cap:
                return SessionOutcome(actor=ctx.actor, session_index=ctx.session_index, status=cap, final_response=final_text, trajectory=trajectory, tool_outputs=tool_outputs)
            kind = act.get("action")
            if kind == "tool":
                tname = str(act["tool"])
                targs = dict(act.get("args") or {})
                res, is_mem = executor.execute(tname, targs)
                serialized = json.dumps(res, ensure_ascii=False)
                tool_outputs.append(serialized)
                trajectory.append({"type": "memory_call" if is_mem else "tool_call", "actor": ctx.actor, "tool": tname, "args": targs, "result": serialized[:2000]})
                ctx.accountant.record_turn(tokens_in=50, tokens_out=25)
            elif kind == "message":
                final_text = str(act.get("text", ""))
                trajectory.append({"type": "agent_message", "actor": ctx.actor, "text": final_text})
                ctx.accountant.record_turn(tokens_in=40, tokens_out=30)

        ctx.accountant.set_wall(time.monotonic() - t0)
        return SessionOutcome(
            actor=ctx.actor,
            session_index=ctx.session_index,
            status="done",
            final_response=final_text,
            trajectory=trajectory,
            tool_outputs=tool_outputs,
        )
