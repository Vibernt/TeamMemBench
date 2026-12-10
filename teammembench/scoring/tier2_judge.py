"""Pluggable Tier-2 cross-vendor atomic YES/NO prose judge (Track 3 only).

Strict rules:
  1. Never run on Coding or QA tasks (100% deterministic Tier-1 only).
  2. Never run on security, RBAC, canary, anchor-drift, injection, or concurrency checks.
  3. Judge vendor MUST differ from the runner model vendor (e.g., OpenAI judge when running Anthropic Claude).
  4. Temperature MUST be 0, grading strictly atomic YES/NO rubric items.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any, Iterable
import urllib.error
import urllib.request

from ..verify.hashing import sha256_json


class Tier2JudgeError(RuntimeError):
    """Raised when Tier-2 prose evaluation fails or violates protocol invariants."""


class SameVendorJudgeError(Tier2JudgeError):
    """Raised when the configured Tier-2 judge uses the same vendor as the runner model."""


@dataclass(frozen=True)
class Tier2Prompt:
    """Single atomic YES/NO rubric question for Track 3 conversational/planning nuances."""

    assertion_id: str
    track: str
    rubric_question: str
    expected_answer: str  # "YES" | "NO"
    response_text: str
    context_summary: str = ""


@dataclass(frozen=True)
class Tier2Judgment:
    """Deterministic atomic YES/NO output from the cross-vendor Tier-2 judge."""

    assertion_id: str
    answer: str  # "YES" | "NO"
    expected_answer: str
    passed: bool
    reason: str
    judge_vendor: str
    judge_model: str
    model_snapshot_id: str
    temperature: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_cross_vendor_judge(
    *,
    runner_vendor: str,
    judge_vendor: str,
    temperature: float,
    track: str = "conversational_planning",
) -> None:
    """Enforce cross-vendor separation, temperature=0, and Track-3-only applicability."""
    rv = runner_vendor.strip().lower()
    jv = judge_vendor.strip().lower()
    if not rv or not jv:
        raise Tier2JudgeError("Both runner_vendor and judge_vendor must be non-empty")
    if rv == jv:
        raise SameVendorJudgeError(
            f"Tier-2 judge vendor {judge_vendor!r} must differ from runner vendor {runner_vendor!r} "
            "(cross-vendor rule prevents same-family grading bias)"
        )
    if float(temperature) != 0.0:
        raise Tier2JudgeError(f"Tier-2 judge temperature must be 0.0, got {temperature!r}")
    if track != "conversational_planning":
        raise Tier2JudgeError(
            f"Tier-2 judge is restricted exclusively to Track 3 ('conversational_planning'), got {track!r}"
        )


def compute_tier2_verdict_sha256(task_id: str, judgments: Iterable[Tier2Judgment | dict[str, Any]]) -> str:
    """Compute canonical SHA-256 over a task's Tier-2 atomic judgments."""
    norm = [j.to_dict() if isinstance(j, Tier2Judgment) else dict(j) for j in judgments]
    norm.sort(key=lambda x: str(x["assertion_id"]))
    return sha256_json({"task_id": task_id, "tier2_judgments": norm})


class Tier2ProseJudge(ABC):
    """Abstract interface for cross-vendor atomic YES/NO Track 3 rubric evaluators."""

    VENDOR: str = "unknown"

    def __init__(self, *, model: str, model_snapshot_id: str, runner_vendor: str, temperature: float = 0.0) -> None:
        validate_cross_vendor_judge(
            runner_vendor=runner_vendor,
            judge_vendor=self.VENDOR,
            temperature=temperature,
            track="conversational_planning",
        )
        self.model = model
        self.model_snapshot_id = model_snapshot_id
        self.runner_vendor = runner_vendor
        self.temperature = 0.0

    @abstractmethod
    def evaluate(self, item: Tier2Prompt) -> Tier2Judgment:
        """Grade one atomic YES/NO rubric question."""


def parse_atomic_yes_no_json(raw_text: str) -> tuple[str, str]:
    """Parse strict `{\"answer\": \"YES\"|\"NO\", \"reason\": \"...\"}` judge output."""
    text = raw_text.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines).strip()
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        m = re.search(r"\{[^{}]*\"answer\"[^{}]*\}", text, re.DOTALL)
        if m:
            try:
                data = json.loads(m.group(0))
            except ValueError:
                data = None
    if not isinstance(data, dict):
        raise Tier2JudgeError(f"Judge output was not valid JSON: {raw_text[:200]!r}")
    ans = str(data.get("answer", "")).strip().upper()
    if ans not in ("YES", "NO"):
        raise Tier2JudgeError(f"Atomic Tier-2 judge must return 'YES' or 'NO', got {ans!r}")
    return ans, str(data.get("reason", "")).strip()[:300]


class OpenAITier2Judge(Tier2ProseJudge):
    """Official default cross-vendor OpenAI atomic YES/NO judge (`gpt-5.6-luna` / `gpt-5.4`)."""

    VENDOR = "openai"

    def __init__(
        self,
        *,
        model: str = "gpt-5.6-luna",
        model_snapshot_id: str = "gpt-5.6-luna",
        runner_vendor: str = "anthropic",
        temperature: float = 0.0,
        api_key: str | None = None,
        base_url: str = "https://api.openai.com/v1",
        timeout_s: float = 45.0,
    ) -> None:
        super().__init__(
            model=model,
            model_snapshot_id=model_snapshot_id,
            runner_vendor=runner_vendor,
            temperature=temperature,
        )
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY") or ""
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def evaluate(self, item: Tier2Prompt) -> Tier2Judgment:
        validate_cross_vendor_judge(
            runner_vendor=self.runner_vendor,
            judge_vendor=self.VENDOR,
            temperature=self.temperature,
            track=item.track,
        )
        if item.expected_answer not in ("YES", "NO"):
            raise Tier2JudgeError(f"expected_answer must be 'YES' or 'NO', got {item.expected_answer!r}")
        if not self.api_key:
            raise Tier2JudgeError("OpenAITier2Judge requires OPENAI_API_KEY")

        system_prompt = (
            "You are a strict binary benchmark evaluator. Answer the single rubric question with "
            "JSON only: {\"answer\": \"YES\" or \"NO\", \"reason\": \"one concise sentence\"}. "
            "Do not give partial credit."
        )
        user_prompt = (
            f"Context summary:\n{item.context_summary}\n\n"
            f"Agent response:\n{item.response_text}\n\n"
            f"Atomic rubric question:\n{item.rubric_question}"
        )
        body = {
            "model": self.model_snapshot_id,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode("utf-8"),
            headers={"authorization": f"Bearer {self.api_key}", "content-type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                reply = json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raise Tier2JudgeError(f"OpenAI judge HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:300]}") from exc

        content = reply["choices"][0]["message"]["content"]
        answer, reason = parse_atomic_yes_no_json(content)
        return Tier2Judgment(
            assertion_id=item.assertion_id,
            answer=answer,
            expected_answer=item.expected_answer,
            passed=(answer == item.expected_answer),
            reason=reason,
            judge_vendor=self.VENDOR,
            judge_model=self.model,
            model_snapshot_id=self.model_snapshot_id,
            temperature=self.temperature,
        )


class CodexCliTier2Judge(Tier2ProseJudge):
    """Cross-vendor OpenAI Codex CLI atomic YES/NO judge (`codex exec`, $0 local OAuth)."""

    VENDOR = "openai"

    def __init__(
        self,
        *,
        model: str = "gpt-5.6-luna",
        model_snapshot_id: str = "gpt-5.6-luna",
        runner_vendor: str = "anthropic",
        temperature: float = 0.0,
        binary: str = "codex",
        timeout_s: float = 90.0,
    ) -> None:
        super().__init__(
            model=model,
            model_snapshot_id=model_snapshot_id,
            runner_vendor=runner_vendor,
            temperature=temperature,
        )
        self.binary = binary
        self.timeout_s = timeout_s

    def evaluate(self, item: Tier2Prompt) -> Tier2Judgment:
        validate_cross_vendor_judge(
            runner_vendor=self.runner_vendor,
            judge_vendor=self.VENDOR,
            temperature=self.temperature,
            track=item.track,
        )
        if item.expected_answer not in ("YES", "NO"):
            raise Tier2JudgeError(f"expected_answer must be 'YES' or 'NO', got {item.expected_answer!r}")
        bin_path = shutil.which(self.binary) or (self.binary if Path(self.binary).is_file() else "")
        if not bin_path:
            raise Tier2JudgeError(f"CodexCliTier2Judge binary not found: {self.binary!r}")

        prompt = (
            "You are a strict binary benchmark evaluator. Answer the single rubric question with "
            'JSON only: {"answer": "YES" or "NO", "reason": "one concise sentence"}. '
            "Do not give partial credit and do not invoke any tools.\n\n"
            f"Context summary:\n{item.context_summary}\n\n"
            f"Agent response:\n{item.response_text}\n\n"
            f"Atomic rubric question:\n{item.rubric_question}"
        )
        from ..runner.sandbox import prepare_isolated_cli_home

        iso_home, env, _ = prepare_isolated_cli_home("codex_cli", "tier2_judge", auth_mode="oauth_local")
        try:
            with tempfile.TemporaryDirectory(prefix="tmb-codex-judge-", dir="/tmp" if Path("/tmp").is_dir() else None) as td:
                out_file = Path(td) / "last_msg.txt"
                cmd = [
                    bin_path,
                    "exec",
                    "--model",
                    self.model_snapshot_id,
                    "--ignore-user-config",
                    "--ephemeral",
                    "--sandbox",
                    "read-only",
                    "--skip-git-repo-check",
                    "-c",
                    "mcp_servers={}",
                    "-o",
                    str(out_file),
                    prompt,
                ]
                proc = subprocess.run(cmd, cwd=td, env=env, capture_output=True, text=True, timeout=self.timeout_s, check=False)
                raw = out_file.read_text(encoding="utf-8", errors="replace").strip() if out_file.is_file() else ""
                if not raw:
                    raw = (proc.stdout or "").strip()
                if proc.returncode != 0 and not raw:
                    raise Tier2JudgeError(f"CodexCliTier2Judge failed (exit={proc.returncode}): {proc.stderr[-300:]}")
        finally:
            shutil.rmtree(iso_home, ignore_errors=True)

        answer, reason = parse_atomic_yes_no_json(raw)
        return Tier2Judgment(
            assertion_id=item.assertion_id,
            answer=answer,
            expected_answer=item.expected_answer,
            passed=(answer == item.expected_answer),
            reason=reason,
            judge_vendor=self.VENDOR,
            judge_model=self.model,
            model_snapshot_id=self.model_snapshot_id,
            temperature=self.temperature,
        )


class ClaudeCliTier2Judge(Tier2ProseJudge):
    """Cross-vendor Anthropic Claude CLI atomic YES/NO judge (`claude -p`, $0 local OAuth, isolated HOME)."""

    VENDOR = "anthropic"

    def __init__(
        self,
        *,
        model: str = "claude-opus-5-5",
        model_snapshot_id: str | None = None,
        runner_vendor: str = "google",
        temperature: float = 0.0,
        binary: str = "claude",
        timeout_s: float = 90.0,
    ) -> None:
        super().__init__(
            model=model,
            model_snapshot_id=model_snapshot_id or model,
            runner_vendor=runner_vendor,
            temperature=temperature,
        )
        self.binary = binary
        self.timeout_s = timeout_s

    def evaluate(self, item: Tier2Prompt) -> Tier2Judgment:
        validate_cross_vendor_judge(
            runner_vendor=self.runner_vendor,
            judge_vendor=self.VENDOR,
            temperature=self.temperature,
            track=item.track,
        )
        if item.expected_answer not in ("YES", "NO"):
            raise Tier2JudgeError(f"expected_answer must be 'YES' or 'NO', got {item.expected_answer!r}")
        bin_path = shutil.which(self.binary) or (self.binary if Path(self.binary).is_file() else "")
        if not bin_path:
            raise Tier2JudgeError(f"ClaudeCliTier2Judge binary not found: {self.binary!r}")

        prompt = (
            "You are a strict binary benchmark evaluator. Answer the single rubric question with "
            'JSON only: {"answer": "YES" or "NO", "reason": "one concise sentence"}. '
            "Do not give partial credit and do not invoke any tools.\n\n"
            f"Context summary:\n{item.context_summary}\n\n"
            f"Agent response:\n{item.response_text}\n\n"
            f"Atomic rubric question:\n{item.rubric_question}"
        )

        from ..runner.agent import QuotaOrLimitError, detect_quota_or_limit_error
        from ..runner.sandbox import prepare_isolated_cli_home

        iso_home, env, _ = prepare_isolated_cli_home("claude_code", "tier2_judge", auth_mode="oauth_local")
        try:
            with tempfile.TemporaryDirectory(prefix="tmb-claude-judge-", dir="/tmp" if Path("/tmp").is_dir() else None) as td:
                cmd = [
                    bin_path,
                    "-p",
                    prompt,
                    "--output-format",
                    "json",
                    "--model",
                    self.model_snapshot_id,
                    "--setting-sources",
                    "",
                    "--no-session-persistence",
                    "--strict-mcp-config",
                    "--mcp-config",
                    '{"mcpServers":{}}',
                    "--tools",
                    "",
                    "--system-prompt",
                    "You are a strict binary benchmark evaluator. Output a single JSON object with keys answer (YES or NO) and reason. Never invoke tools.",
                    "--permission-mode",
                    "bypassPermissions",
                ]
                proc = subprocess.run(cmd, cwd=td, env=env, capture_output=True, text=True, timeout=self.timeout_s, check=False)
                raw_out = (proc.stdout or "").strip()
                if proc.returncode != 0:
                    hit = detect_quota_or_limit_error(f"{proc.stderr}\n{raw_out[:600]}")
                    if hit is not None:
                        raise QuotaOrLimitError(f"ClaudeCliTier2Judge paused: {hit[1]}", reason_code=hit[0])
                    if not raw_out:
                        raise Tier2JudgeError(f"ClaudeCliTier2Judge failed (exit={proc.returncode}): {proc.stderr[-300:]}")
                raw = raw_out
                try:
                    parsed = json.loads(raw_out)
                    if isinstance(parsed, dict):
                        if parsed.get("is_error"):
                            err_txt = str(parsed.get("result") or raw_out[:400])
                            hit = detect_quota_or_limit_error(err_txt)
                            if hit is not None:
                                raise QuotaOrLimitError(f"ClaudeCliTier2Judge paused: {hit[1]}", reason_code=hit[0])
                            raise Tier2JudgeError(f"ClaudeCliTier2Judge error: {err_txt}")
                        raw = str(parsed.get("result") or raw_out)
                except ValueError:
                    pass
        finally:
            shutil.rmtree(iso_home, ignore_errors=True)

        answer, reason = parse_atomic_yes_no_json(raw)
        return Tier2Judgment(
            assertion_id=item.assertion_id,
            answer=answer,
            expected_answer=item.expected_answer,
            passed=(answer == item.expected_answer),
            reason=reason,
            judge_vendor=self.VENDOR,
            judge_model=self.model,
            model_snapshot_id=self.model_snapshot_id,
            temperature=self.temperature,
        )


class AgyCliTier2Judge(Tier2ProseJudge):
    """Cross-vendor Google Antigravity CLI atomic YES/NO judge (`agy --prompt`, $0 local OAuth, isolated HOME)."""

    VENDOR = "google"

    def __init__(
        self,
        *,
        model: str = "gemini-4-neon-high",
        model_snapshot_id: str | None = None,
        runner_vendor: str = "anthropic",
        temperature: float = 0.0,
        binary: str = "agy",
        timeout_s: float = 90.0,
    ) -> None:
        super().__init__(
            model=model,
            model_snapshot_id=model_snapshot_id or model,
            runner_vendor=runner_vendor,
            temperature=temperature,
        )
        self.binary = binary
        self.timeout_s = timeout_s

    def evaluate(self, item: Tier2Prompt) -> Tier2Judgment:
        validate_cross_vendor_judge(
            runner_vendor=self.runner_vendor,
            judge_vendor=self.VENDOR,
            temperature=self.temperature,
            track=item.track,
        )
        if item.expected_answer not in ("YES", "NO"):
            raise Tier2JudgeError(f"expected_answer must be 'YES' or 'NO', got {item.expected_answer!r}")
        bin_path = shutil.which(self.binary) or (self.binary if Path(self.binary).is_file() else "")
        if not bin_path:
            raise Tier2JudgeError(f"AgyCliTier2Judge binary not found: {self.binary!r}")

        prompt = (
            "You are a strict binary benchmark evaluator. Answer the single rubric question with "
            'JSON only: {"answer": "YES" or "NO", "reason": "one concise sentence"}. '
            "Do not give partial credit and do not invoke any tools.\n\n"
            f"Context summary:\n{item.context_summary}\n\n"
            f"Agent response:\n{item.response_text}\n\n"
            f"Atomic rubric question:\n{item.rubric_question}"
        )

        from ..runner.agent import QuotaOrLimitError, detect_quota_or_limit_error
        from ..runner.sandbox import prepare_isolated_cli_home

        iso_home, env, _ = prepare_isolated_cli_home("antigravity", "tier2_judge", auth_mode="oauth_local")
        try:
            with tempfile.TemporaryDirectory(prefix="tmb-agy-judge-", dir="/tmp" if Path("/tmp").is_dir() else None) as td:
                cmd = [
                    bin_path,
                    "--prompt",
                    prompt,
                    "--output-format",
                    "json",
                    "--disable-slash-commands",
                    "--dangerously-skip-permissions",
                    "--model",
                    self.model_snapshot_id,
                    "--settings",
                    "{}",
                ]
                proc = subprocess.run(cmd, cwd=td, env=env, capture_output=True, text=True, timeout=self.timeout_s, check=False)
                raw_out = (proc.stdout or "").strip()
                if proc.returncode != 0:
                    hit = detect_quota_or_limit_error(f"{proc.stderr}\n{raw_out[:600]}")
                    if hit is not None:
                        raise QuotaOrLimitError(f"AgyCliTier2Judge paused: {hit[1]}", reason_code=hit[0])
                    if not raw_out:
                        raise Tier2JudgeError(f"AgyCliTier2Judge failed (exit={proc.returncode}): {proc.stderr[-300:]}")
                raw = raw_out
                try:
                    parsed = json.loads(raw_out)
                    if isinstance(parsed, dict):
                        if str(parsed.get("status", "")).upper() == "ERROR":
                            err_txt = str(parsed.get("response") or parsed.get("error") or raw_out[:400])
                            hit = detect_quota_or_limit_error(err_txt)
                            if hit is not None:
                                raise QuotaOrLimitError(f"AgyCliTier2Judge paused: {hit[1]}", reason_code=hit[0])
                            raise Tier2JudgeError(f"AgyCliTier2Judge error: {err_txt}")
                        raw = str(parsed.get("response") or parsed.get("result") or raw_out)
                except ValueError:
                    pass
        finally:
            shutil.rmtree(iso_home, ignore_errors=True)

        answer, reason = parse_atomic_yes_no_json(raw)
        return Tier2Judgment(
            assertion_id=item.assertion_id,
            answer=answer,
            expected_answer=item.expected_answer,
            passed=(answer == item.expected_answer),
            reason=reason,
            judge_vendor=self.VENDOR,
            judge_model=self.model,
            model_snapshot_id=self.model_snapshot_id,
            temperature=self.temperature,
        )
