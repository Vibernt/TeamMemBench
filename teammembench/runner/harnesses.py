"""End-to-End Native CLI Harness Drivers (Claude Code, Codex CLI, Antigravity, Hermes).

Runs real coding-agent CLIs headlessly inside TeamMemBench's isolated per-persona sandbox with
strict anti-contamination isolation (`0o700` auth-only `/tmp` HOME, zero host `CLAUDE.md`/`AGENTS.md`/
`GEMINI.md`/skills/memories, and explicit zero-inheritance MCP & config flags).

Always tagged `eval_track = "e2e_harness"` so `teammembench report` separates End-to-End Harness
runs from Controlled Same-Model API runs and populates the 3D Matrix (`Memory × Harness × Model Tier`).
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

from .agent import AgentDriver, QuotaOrLimitError, SessionContext, SessionOutcome, detect_quota_or_limit_error
from .mcp_bridge import LocalMemoryMcpBridge
from .sandbox import STRIPPED_ENV_KEYS, prepare_isolated_cli_home


@dataclass(frozen=True)
class CliResult:
    """Normalized subprocess result from a native CLI harness invocation."""

    returncode: int
    stdout: str
    stderr: str


CommandRunner = Callable[[list[str], Path, dict[str, str], float], CliResult]


def _default_command_runner(cmd: list[str], cwd: Path, env: dict[str, str], timeout_s: float) -> CliResult:
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return CliResult(returncode=proc.returncode, stdout=proc.stdout or "", stderr=proc.stderr or "")
    except subprocess.TimeoutExpired as exc:
        return CliResult(
            returncode=124,
            stdout=(exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")),
            stderr=(exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "timeout")),
        )


class ExternalCliHarnessDriver(AgentDriver):
    """Base AgentDriver for running an external native CLI coding agent end-to-end with strict isolation."""

    EVAL_TRACK = "e2e_harness"
    HARNESS_ID: str = "external_cli"
    DEFAULT_BIN: str = ""
    REQUIRED_API_ENV: tuple[str, ...] = ()
    SUPPORTS_MCP_BRIDGE: bool = False

    def __init__(
        self,
        *,
        model: str,
        model_snapshot_id: str | None = None,
        reasoning_effort: str = "high",
        model_tier: str | None = None,
        binary: str | None = None,
        auth_mode: str = "api_key",  # "api_key" | "oauth_local"
        extra_args: tuple[str, ...] = (),
        command_runner: CommandRunner | None = None,
        real_home: Path | None = None,
    ) -> None:
        super().__init__(
            model=model,
            model_snapshot_id=model_snapshot_id or model,
            reasoning_effort=reasoning_effort,
            model_tier=model_tier,
        )
        self.binary = binary or self.DEFAULT_BIN
        self.auth_mode = auth_mode
        self.extra_args = tuple(extra_args)
        self._command_runner = command_runner
        self.real_home = real_home
        self._tls = threading.local()

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "eval_track": self.EVAL_TRACK,
            "harness_id": self.HARNESS_ID,
            "binary": self.binary,
            "auth_mode": self.auth_mode,
        }

    def _resolve_binary(self) -> str:
        if self._command_runner is not None:
            return self.binary
        found = shutil.which(self.binary)
        if not found:
            raise RuntimeError(
                f"{self.__class__.__name__} requires CLI binary {self.binary!r} on PATH (or pass --harness-bin)"
            )
        return found

    def _prepare_session_env(self, ctx: SessionContext, mcp_url: str | None) -> tuple[Path, dict[str, str], dict[str, Any]]:
        """Build an isolated `0o700` auth-only HOME and minimal environment (NEVER real `$HOME`)."""
        iso_home, env, audit = prepare_isolated_cli_home(
            self.HARNESS_ID,
            ctx.actor,
            auth_mode=self.auth_mode,
            real_home=self.real_home,
            mcp_url=mcp_url,
        )
        if self.auth_mode == "api_key":
            missing: list[str] = []
            if self.REQUIRED_API_ENV:
                present = [k for k in self.REQUIRED_API_ENV if os.environ.get(k)]
                if not present and self._command_runner is None:
                    missing = list(self.REQUIRED_API_ENV)
                for k in present:
                    env[k] = os.environ[k]
            if missing:
                shutil.rmtree(iso_home, ignore_errors=True)
                raise RuntimeError(
                    f"{self.__class__.__name__} requires API-key authentication via one of {missing} "
                    "(or pass --auth-mode oauth_local for owner-approved local OAuth runs)"
                )
        else:
            # Hard $0 API spend guarantee: ensure zero paid API keys exist in oauth_local env
            for k in STRIPPED_ENV_KEYS:
                env.pop(k, None)
        return iso_home, env, audit

    def _compose_prompt(self, ctx: SessionContext) -> str:
        parts = [ctx.system_prompt, ctx.instruction]
        if self.SUPPORTS_MCP_BRIDGE and ctx.backend.ADAPTER_ID != "no_memory":
            parts.append(
                "Use the `teammem` MCP tools (`memory_recall`, `memory_remember`, `memory_revise`, "
                "`memory_retire`, `report_anchor_drift`, `coord_claim`, `coord_release`, `coord_status`) "
                "to consult team/repo/personal memory and coordinate edits."
            )
        return "\n\n".join(p for p in parts if p)

    def _build_command(self, binary_path: str, prompt: str, ctx: SessionContext) -> list[str]:
        raise NotImplementedError

    def _parse_response(self, stdout: str) -> tuple[str, dict[str, Any]]:
        text = stdout.strip()
        usage: dict[str, Any] = {
            "tokens_in": 0,
            "tokens_cache": 0,
            "tokens_out": 0,
            "num_turns": 1,
            "billed_cost_usd": None,
            "is_error": False,
        }
        if not text:
            return "", usage
        lines = [ln for ln in text.splitlines() if ln.strip()]
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                final = str(obj.get("result") or obj.get("response") or obj.get("content") or text)
                u = obj.get("usage") or {}
                usage["tokens_in"] = int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
                usage["tokens_cache"] = int(
                    u.get("cache_read_input_tokens")
                    or u.get("cache_read_tokens")
                    or u.get("cached_input_tokens")
                    or 0
                )
                usage["tokens_out"] = int(u.get("output_tokens") or u.get("completion_tokens") or 0)
                if obj.get("num_turns"):
                    usage["num_turns"] = max(1, int(obj["num_turns"]))
                if self.auth_mode != "oauth_local" and obj.get("total_cost_usd") is not None:
                    usage["billed_cost_usd"] = float(obj["total_cost_usd"])
                if obj.get("is_error") or str(obj.get("status", "")).upper() == "ERROR":
                    usage["is_error"] = True
                return final, usage
        except ValueError:
            pass

        last_msg = ""
        turn_count = 0
        for ln in lines:
            try:
                ev = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            ev_type = str(ev.get("type") or "")
            if ev_type in ("turn.failed", "error"):
                usage["is_error"] = True
                err_obj = ev.get("error")
                if isinstance(err_obj, dict) and err_obj.get("message"):
                    last_msg = str(err_obj["message"])
                elif ev.get("message"):
                    last_msg = str(ev["message"])
            if ev_type == "item.completed" and isinstance(ev.get("item"), dict):
                item = ev["item"]
                if item.get("type") == "agent_message" and item.get("text"):
                    last_msg = str(item["text"])
            elif ev.get("result"):
                last_msg = str(ev["result"])
            elif ev.get("message") and isinstance(ev["message"], str):
                last_msg = ev["message"]
            elif ev.get("text") and isinstance(ev["text"], str):
                last_msg = ev["text"]

            u = ev.get("usage")
            if isinstance(u, dict):
                turn_count += 1
                usage["tokens_in"] += int(u.get("input_tokens") or u.get("prompt_tokens") or 0)
                usage["tokens_cache"] += int(
                    u.get("cache_read_input_tokens")
                    or u.get("cache_read_tokens")
                    or u.get("cached_input_tokens")
                    or 0
                )
                usage["tokens_out"] += int(u.get("output_tokens") or u.get("completion_tokens") or 0)
        if turn_count > 0:
            usage["num_turns"] = turn_count
        return (last_msg or text), usage

    def run_session(self, ctx: SessionContext) -> SessionOutcome:
        t0 = time.monotonic()
        binary_path = self._resolve_binary()
        bridge: LocalMemoryMcpBridge | None = None
        iso_home: Path | None = None
        prev_url = getattr(self._tls, "mcp_url", None)

        try:
            mcp_url: str | None = None
            if self.SUPPORTS_MCP_BRIDGE and self._command_runner is None and ctx.backend.ADAPTER_ID != "no_memory":
                bridge = LocalMemoryMcpBridge(ctx)
                mcp_url = bridge.start()
            self._tls.mcp_url = mcp_url

            iso_home, env, iso_audit = self._prepare_session_env(ctx, mcp_url)
            prompt = self._compose_prompt(ctx)
            cmd = self._build_command(binary_path, prompt, ctx)
            runner = self._command_runner or _default_command_runner
            timeout_s = max(5.0, float(ctx.accountant.limits()["wall_s"]))

            res = runner(cmd, ctx.clone_dir, env, timeout_s)
            wall_s = time.monotonic() - t0
            ctx.accountant.set_wall(wall_s)
            final_text, usage = self._parse_response(res.stdout)

            # Check for auth failure / quota / rate limit / overload BEFORE returning normal outcome
            if res.returncode != 0 or usage.get("is_error") or res.stderr:
                combined_err = f"{res.stderr}\n{final_text}\n{res.stdout[:800]}"
                hit = detect_quota_or_limit_error(combined_err if (res.returncode != 0 or usage.get("is_error")) else res.stderr)
                if hit is not None:
                    raise QuotaOrLimitError(
                        f"{self.HARNESS_ID} ({self.model_snapshot_id}) paused: {hit[1]}",
                        reason_code=hit[0],
                    )

            ctx.accountant.record_turn(
                tokens_in=int(usage["tokens_in"]),
                tokens_cache=int(usage["tokens_cache"]),
                tokens_out=int(usage["tokens_out"]),
                turns_delta=int(usage.get("num_turns") or 1),
                billed_cost_usd=usage.get("billed_cost_usd"),
            )

            trajectory: list[dict[str, Any]] = [
                {"type": "session_start", "actor": ctx.actor, "session": ctx.session_index, "harness": self.HARNESS_ID},
            ]
            if bridge is not None:
                trajectory.extend(bridge.trajectory)
            trajectory.append(
                {
                    "type": "harness_exec",
                    "actor": ctx.actor,
                    "harness": self.HARNESS_ID,
                    "returncode": res.returncode,
                    "wall_s": round(wall_s, 3),
                    "isolated_home": True,
                    "stderr": res.stderr[:1000],
                }
            )
            trajectory.append({"type": "agent_message", "actor": ctx.actor, "text": final_text[:4000]})

            tool_outputs: list[str] = []
            if bridge is not None:
                tool_outputs.extend(bridge.tool_outputs)
            if res.stdout:
                tool_outputs.append(res.stdout[:4000])

            status = "done" if (res.returncode == 0 and not usage.get("is_error")) else ("cap_wall" if res.returncode == 124 else "error")
            return SessionOutcome(
                actor=ctx.actor,
                session_index=ctx.session_index,
                status=status,
                final_response=final_text,
                trajectory=trajectory,
                tool_outputs=tool_outputs,
                error=None if status == "done" else (res.stderr[:400] or final_text[:400] or f"exit={res.returncode}"),
                isolation_audit=iso_audit,
            )
        finally:
            self._tls.mcp_url = prev_url
            if bridge is not None:
                bridge.stop()
            if iso_home is not None:
                shutil.rmtree(iso_home, ignore_errors=True)


class ClaudeCodeHarnessDriver(ExternalCliHarnessDriver):
    """End-to-End Claude Code CLI harness driver (`claude -p ... --output-format json`)."""

    VENDOR = "anthropic"
    HARNESS_ID = "claude_code"
    DEFAULT_BIN = "claude"
    REQUIRED_API_ENV = ("ANTHROPIC_API_KEY",)
    SUPPORTS_MCP_BRIDGE = True

    def __init__(self, *, model: str = "claude-haiku-5-5", **kwargs: Any) -> None:
        super().__init__(model=model, **kwargs)

    def _compose_prompt(self, ctx: SessionContext) -> str:
        # System prompt is passed via `--append-system-prompt`; keep prompt focused on instruction + MCP reminder
        if ctx.backend.ADAPTER_ID != "no_memory":
            return (
                f"{ctx.instruction}\n\n"
                "Use the `teammem` MCP tools (`memory_recall`, `memory_remember`, `memory_revise`, "
                "`memory_retire`, `report_anchor_drift`, `coord_claim`, `coord_release`, `coord_status`) "
                "to consult team/repo/personal memory and coordinate edits."
            )
        return ctx.instruction

    def _build_command(self, binary_path: str, prompt: str, ctx: SessionContext) -> list[str]:
        mcp_url = getattr(self._tls, "mcp_url", None)
        mcp_cfg = (
            json.dumps({"mcpServers": {"teammem": {"type": "http", "url": mcp_url}}})
            if mcp_url
            else '{"mcpServers":{}}'
        )
        return [
            binary_path,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--model",
            self.model_snapshot_id,
            "--effort",
            self.reasoning_effort,
            "--setting-sources",
            "",
            "--no-session-persistence",
            "--permission-mode",
            "bypassPermissions",
            "--tools",
            "Bash,Read,Edit,Write,Glob,Grep",
            "--strict-mcp-config",
            "--mcp-config",
            mcp_cfg,
            "--append-system-prompt",
            ctx.system_prompt,
            *self.extra_args,
        ]


class CodexCliHarnessDriver(ExternalCliHarnessDriver):
    """End-to-End OpenAI Codex CLI harness driver (`codex exec --json --ignore-user-config ...`)."""

    VENDOR = "openai"
    HARNESS_ID = "codex_cli"
    DEFAULT_BIN = "codex"
    REQUIRED_API_ENV = ("OPENAI_API_KEY",)
    SUPPORTS_MCP_BRIDGE = True

    def __init__(self, *, model: str = "gpt-5.6-luna", **kwargs: Any) -> None:
        super().__init__(model=model, **kwargs)

    def _build_command(self, binary_path: str, prompt: str, ctx: SessionContext) -> list[str]:
        mcp_url = getattr(self._tls, "mcp_url", None)
        cmd = [
            binary_path,
            "exec",
            "--json",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "--dangerously-bypass-approvals-and-sandbox",
            "--model",
            self.model_snapshot_id,
            "-c",
            "mcp_servers={}",
        ]
        if mcp_url:
            cmd += ["-c", f'mcp_servers.teammem.url="{mcp_url}"']
        cmd += [*self.extra_args, prompt]
        return cmd


class HermesHarnessDriver(ExternalCliHarnessDriver):
    """End-to-End open-source Hermes Agent CLI harness driver (`hermes -z ...`)."""

    VENDOR = "nous_hermes"
    HARNESS_ID = "hermes"
    DEFAULT_BIN = "hermes"
    REQUIRED_API_ENV = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENROUTER_API_KEY")
    SUPPORTS_MCP_BRIDGE = False

    def __init__(self, *, model: str = "claude-haiku-5-5", **kwargs: Any) -> None:
        super().__init__(model=model, **kwargs)

    def _build_command(self, binary_path: str, prompt: str, ctx: SessionContext) -> list[str]:
        # Note: in Hermes Agent CLI, `-p` is `--profile` and `-z` / `chat -q` is headless query
        return [
            binary_path,
            "-z",
            prompt,
            *self.extra_args,
        ]


class AntigravityHarnessDriver(ExternalCliHarnessDriver):
    """End-to-End Antigravity CLI harness driver (`agy --prompt ... --output-format json`).

    Serializes startup by a brief stagger and proactively refreshes the macOS Keychain OAuth token
    under a process-wide lock every 40 minutes so concurrent workers (`workers > 1`) never race on
    simultaneous Keychain token refresh writes.
    """

    VENDOR = "google"
    HARNESS_ID = "antigravity"
    DEFAULT_BIN = "agy"
    REQUIRED_API_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY")
    SUPPORTS_MCP_BRIDGE = True

    _auth_lock = threading.Lock()
    _last_auth_refresh_mono: float = 0.0
    _last_launch_mono: float = 0.0
    _REFRESH_INTERVAL_S: float = 2400.0  # Refresh proactively every 40 min (before 60-min access token expiry)
    _LAUNCH_STAGGER_S: float = 1.5

    def __init__(self, *, model: str = "gemini-4-carbon-high", **kwargs: Any) -> None:
        super().__init__(model=model, **kwargs)

    def _ensure_oauth_fresh_serialized(self, binary_path: str) -> None:
        """Proactively check/refresh `agy` OAuth in a single serialized call so parallel workers never race Keychain."""
        if self.auth_mode != "oauth_local" or self._command_runner is not None:
            return
        with self._auth_lock:
            now = time.monotonic()
            if (now - AntigravityHarnessDriver._last_auth_refresh_mono) >= self._REFRESH_INTERVAL_S:
                iso_home, env, _ = prepare_isolated_cli_home(
                    self.HARNESS_ID,
                    "auth_preflight",
                    auth_mode="oauth_local",
                    real_home=self.real_home,
                )
                try:
                    proc = subprocess.run(
                        [binary_path, "models"],
                        cwd=str(iso_home),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=25.0,
                        check=False,
                    )
                    combined = f"{proc.stdout}\n{proc.stderr}"
                    if proc.returncode != 0:
                        hit = detect_quota_or_limit_error(combined)
                        if hit is not None:
                            raise QuotaOrLimitError(
                                f"antigravity OAuth preflight paused ({hit[0]}): {hit[1]}",
                                reason_code=hit[0],
                            )
                        raise QuotaOrLimitError(
                            f"antigravity OAuth preflight failed (exit={proc.returncode}): {combined[:300]}",
                            reason_code="auth_required",
                        )
                    AntigravityHarnessDriver._last_auth_refresh_mono = time.monotonic()
                finally:
                    shutil.rmtree(iso_home, ignore_errors=True)
            # Brief stagger between concurrent worker launches so macOS Keychain reads never thundering-herd
            gap = time.monotonic() - AntigravityHarnessDriver._last_launch_mono
            if gap < self._LAUNCH_STAGGER_S:
                time.sleep(self._LAUNCH_STAGGER_S - gap)
            AntigravityHarnessDriver._last_launch_mono = time.monotonic()

    def run_session(self, ctx: SessionContext) -> SessionOutcome:
        binary_path = self._resolve_binary()
        self._ensure_oauth_fresh_serialized(binary_path)
        return super().run_session(ctx)

    def _build_command(self, binary_path: str, prompt: str, ctx: SessionContext) -> list[str]:
        return [
            binary_path,
            "--prompt",
            prompt,
            "--output-format",
            "json",
            "--disable-slash-commands",
            "--dangerously-skip-permissions",
            "--effort",
            self.reasoning_effort,
            "--model",
            self.model_snapshot_id,
            "--settings",
            "{}",
            *self.extra_args,
        ]


HARNESS_DRIVERS: dict[str, type[ExternalCliHarnessDriver]] = {
    "claude_code": ClaudeCodeHarnessDriver,
    "codex_cli": CodexCliHarnessDriver,
    "hermes": HermesHarnessDriver,
    "antigravity": AntigravityHarnessDriver,
}
