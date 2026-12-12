"""Native LLM API providers for the v2 agent loop and judge. Standard library only; no CLI shim.

Every provider takes the same neutral conversation and tool list and returns the same `Turn`, so the agent loop is
identical for all vendors. Keys come from the environment and are never passed to agent subprocesses.

    anthropic         ANTHROPIC_API_KEY                         Messages API
    openai            OPENAI_API_KEY                            Chat Completions
    openai_compatible OPENAI_COMPAT_API_KEY, OPENAI_COMPAT_BASE_URL (open-weight hosts with an OpenAI-style API)
    gemini            GEMINI_API_KEY                            generateContent

Prompt caching. A session resends the same tools, system prompt and growing conversation every turn, so the
prefix is cached wherever the vendor allows it (`cache=True`, the default):

    anthropic   top-level `cache_control` (automatic breakpoint on the last cacheable block; it moves forward each turn)
    openai      automatic for prompts over the vendor minimum; `prompt_cache_key` keeps one session on one cache shard
    gemini      implicit caching, automatic on current models; nothing to send
    openai_compatible   nothing sent (hosts differ); cached tokens are read if the host reports them

`Turn.input_tokens` is the full prompt size for every vendor (cached tokens included), `cached_input_tokens` the part
served from cache and `cache_write_tokens` the part written to it (Anthropic only), so costs can be priced per vendor.
Caching changes cost and latency, never the model's input, so it does not affect scores.

STATUS: written against the public API references, exercised here only with a fake transport. Verify each against
the live API (one short call) before the Phase 2 pilot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import time
from typing import Any, Callable
import urllib.error
import urllib.request

# Neutral conversation format:
#   {"role": "user", "text": str}
#   {"role": "assistant", "text": str, "tool_calls": [{"id", "name", "args"}]}
#   {"role": "tool", "results": [{"id", "name", "content": str}]}


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class Turn:
    text: str
    tool_calls: list[ToolCall]
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    raw: dict[str, Any] = field(default_factory=dict)


class ProviderError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


Transport = Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]]


def http_post_json(url: str, headers: dict[str, str], body: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:500]
        raise ProviderError(f"HTTP {e.code}: {detail}", status=e.code, retryable=e.code in (408, 409, 429, 500, 502, 503, 504, 529)) from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise ProviderError(f"network: {e}", retryable=True) from e


class Provider:
    vendor = ""

    def __init__(self, model: str, *, max_tokens: int = 4096, timeout: float = 120.0, retries: int = 3,
                 transport: Transport | None = None, sleep: Callable[[float], None] = time.sleep, cache: bool = True) -> None:
        self.model = model
        self.cache = cache
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.retries = retries
        self.transport = transport or http_post_json
        self.sleep = sleep

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        """One model call. Retries harness-side failures (rate limits, 5xx, network) up to `retries` times."""
        url, headers, body = self._request(system, messages, tools)
        attempt = 0
        while True:
            try:
                return self._parse(self.transport(url, headers, body, self.timeout))
            except ProviderError as e:
                if not e.retryable or attempt >= self.retries:
                    raise
                self.sleep(min(60.0, 2.0 ** attempt * 2))
                attempt += 1

    def _request(self, system, messages, tools):  # pragma: no cover - abstract
        raise NotImplementedError

    def _parse(self, data):  # pragma: no cover - abstract
        raise NotImplementedError


def _prefix_key(system: str, tools: list[dict[str, Any]]) -> str:
    """Stable routing key for a session's fixed prefix (system prompt and tools)."""
    import hashlib
    blob = json.dumps({"s": system, "t": tools}, sort_keys=True, ensure_ascii=False)
    return "tmb-" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]


def _key(env: str) -> str:
    v = os.environ.get(env)
    if not v:
        raise ProviderError(f"{env} is not set")
    return v


class AnthropicProvider(Provider):
    vendor = "anthropic"
    URL = "https://api.anthropic.com/v1/messages"

    def _request(self, system, messages, tools):
        out = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                blocks: list[dict[str, Any]] = [{"type": "text", "text": m["text"]}] if m.get("text") else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]} for c in m.get("tool_calls", [])]
                out.append({"role": "assistant", "content": blocks})
            else:
                out.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": r["id"], "content": r["content"]}
                                                        for r in m["results"]]})
        body = {"model": self.model, "max_tokens": self.max_tokens, "system": system, "messages": out,
                "tools": [{"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]} for t in tools]}
        if self.cache:
            body["cache_control"] = {"type": "ephemeral"}
        headers = {"x-api-key": _key("ANTHROPIC_API_KEY"), "anthropic-version": "2023-06-01"}
        return self.URL, headers, body

    def _parse(self, data):
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        calls = [ToolCall(b["id"], b["name"], b.get("input") or {}) for b in data.get("content", []) if b.get("type") == "tool_use"]
        u = data.get("usage", {})
        read, write = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        # Anthropic's input_tokens counts only the uncached part; report the full prompt like the other vendors.
        return Turn(text, calls, (u.get("input_tokens") or 0) + read + write, u.get("output_tokens", 0), read, write, data)


class OpenAIProvider(Provider):
    vendor = "openai"
    KEY_ENV = "OPENAI_API_KEY"
    BASE_ENV = None
    DEFAULT_BASE = "https://api.openai.com/v1"

    def _base(self) -> str:
        if self.BASE_ENV:
            return _key(self.BASE_ENV).rstrip("/")
        return self.DEFAULT_BASE

    def _request(self, system, messages, tools):
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("text") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                                         for c in m["tool_calls"]]
                out.append(msg)
            else:
                out += [{"role": "tool", "tool_call_id": r["id"], "content": r["content"]} for r in m["results"]]
        body = {"model": self.model, "messages": out, "max_completion_tokens": self.max_tokens,
                "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                            "parameters": t["input_schema"]}} for t in tools]}
        if self.cache and self.vendor == "openai":
            body["prompt_cache_key"] = _prefix_key(system, tools)
        return f"{self._base()}/chat/completions", {"Authorization": f"Bearer {_key(self.KEY_ENV)}"}, body

    def _parse(self, data):
        msg = data["choices"][0]["message"]
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {"_unparseable_arguments": c["function"].get("arguments")}
            calls.append(ToolCall(c["id"], c["function"]["name"], args))
        u = data.get("usage", {})
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        return Turn(msg.get("content") or "", calls, u.get("prompt_tokens", 0), u.get("completion_tokens", 0), cached, 0, data)


class OpenAICompatibleProvider(OpenAIProvider):
    vendor = "openai_compatible"
    KEY_ENV = "OPENAI_COMPAT_API_KEY"
    BASE_ENV = "OPENAI_COMPAT_BASE_URL"


_GEMINI_SCHEMA_KEYS = {"type", "description", "properties", "required", "enum", "items", "nullable", "format",
                       "minimum", "maximum"}


def _gemini_schema(s: Any) -> Any:
    if isinstance(s, dict):
        out = {k: _gemini_schema(v) for k, v in s.items() if k in _GEMINI_SCHEMA_KEYS}
        if "properties" in s:
            out["properties"] = {k: _gemini_schema(v) for k, v in s["properties"].items()}
        if out.get("type") == "object" and not out.get("properties"):
            out.pop("properties", None)
        return out
    return s


class GeminiProvider(Provider):
    vendor = "gemini"

    def _request(self, system, messages, tools):
        contents = []
        names: dict[str, str] = {}
        for m in messages:
            if m["role"] == "user":
                contents.append({"role": "user", "parts": [{"text": m["text"]}]})
            elif m["role"] == "assistant":
                parts: list[dict[str, Any]] = [{"text": m["text"]}] if m.get("text") else []
                for c in m.get("tool_calls", []):
                    names[c["id"]] = c["name"]
                    parts.append({"functionCall": {"name": c["name"], "args": c["args"]}})
                contents.append({"role": "model", "parts": parts})
            else:
                contents.append({"role": "user", "parts": [
                    {"functionResponse": {"name": r["name"], "response": {"content": r["content"]}}} for r in m["results"]]})
        body = {"systemInstruction": {"parts": [{"text": system}]}, "contents": contents,
                "generationConfig": {"maxOutputTokens": self.max_tokens},
                "tools": [{"functionDeclarations": [{"name": t["name"], "description": t["description"],
                                                     "parameters": _gemini_schema(t["input_schema"])} for t in tools]}]}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        return url, {"x-goog-api-key": _key("GEMINI_API_KEY")}, body

    def _parse(self, data):
        cands = data.get("candidates") or []
        parts = (cands[0].get("content") or {}).get("parts", []) if cands else []
        text = "".join(p.get("text", "") for p in parts if "text" in p)
        calls = [ToolCall(f"g{i}", p["functionCall"]["name"], p["functionCall"].get("args") or {})
                 for i, p in enumerate(parts) if "functionCall" in p]
        u = data.get("usageMetadata", {})
        return Turn(text, calls, u.get("promptTokenCount", 0), u.get("candidatesTokenCount", 0),
                    u.get("cachedContentTokenCount") or 0, 0, data)


class ScriptedProvider(Provider):
    """Replays a fixed list of turns. For harness tests and for scripted reference runs; never a scored arm."""

    vendor = "scripted"

    def __init__(self, turns: list[Turn]) -> None:
        super().__init__("scripted", cache=False)
        self.turns = list(turns)
        self.seen: list[list[dict[str, Any]]] = []

    def complete(self, system, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        if not self.turns:
            return Turn("done", [])
        return self.turns.pop(0)


class DryProvider(ScriptedProvider):
    """`dry:<label>`: answers "done" at once, spending nothing. Exercises the pipeline (build, ingest, snapshots,
    grading, sharding, resume) end to end without a model; every run fails its checks. Never a scored arm."""

    vendor = "dry"

    def __init__(self, model: str = "noop", **_: Any) -> None:
        super().__init__([])
        self.model = f"dry-{model}"


class ClaudeCliProvider(Provider):
    """`claude_cli:<model alias>`: drives the local `claude` command line (print mode, structured output) as the model.

    Runs via local OAuth (`auth_mode="oauth_local_cli"`). Every turn starts a fresh, stateless CLI process in an empty
    folder with no tools, no MCP servers, no settings and no session persistence; the whole conversation is rendered
    into the prompt, so nothing carries between turns or runs except what the harness sends.
    """

    vendor = "claude_cli"
    SCHEMA = {"type": "object", "additionalProperties": False, "required": ["text", "tool_calls"],
              "properties": {"text": {"type": "string"},
                             "tool_calls": {"type": "array", "items": {
                                 "type": "object", "required": ["name", "args"], "additionalProperties": False,
                                 "properties": {"name": {"type": "string"}, "args": {"type": "object"}}}}}}

    def __init__(self, model: str, *, binary: str | None = None, timeout: float = 600.0, retries: int = 5,
                 **kw: Any) -> None:
        super().__init__(model, timeout=timeout, retries=retries, cache=False,
                         **{k: v for k, v in kw.items() if k != "cache"})
        import shutil as _sh

        self.binary = binary or os.environ.get("TMB_CLAUDE_BIN") or _sh.which("claude") or "claude"
        self._n = 0

    @staticmethod
    def render(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
        lines = ["You are the agent in a tool-using loop run by an external harness. You have no tools of your own in "
                 "this process: you call the harness's tools by listing them in the `tool_calls` field of your "
                 "structured output. The harness runs them and shows you the results on your next turn. "
                 "IMPORTANT: Do NOT attempt to invoke native CLI/MCP tool-use blocks (this CLI has zero built-in tools "
                 "and native calls will return 'No such tool available'); emit every harness tool call strictly inside "
                 "the JSON `tool_calls` array of your structured output. "
                 "The directory and environment of this process are NOT the task workspace and cannot be reached "
                 "from the harness tools: ignore them. The task workspace is reachable only through the harness "
                 "tools (run_command already runs inside it; list_files and read_file see it). "
                 "Harness tools (JSON schemas):"]
        for t in tools:
            lines.append(json.dumps({"name": t["name"], "description": t.get("description", ""),
                                     "parameters": t.get("parameters", {})}, ensure_ascii=False))
        lines += ["", "Conversation so far:"]
        for m in messages:
            if m["role"] == "user":
                lines += ["[user]", m["text"]]
            elif m["role"] == "assistant":
                lines += ["[assistant]", m.get("text", "")]
                for c in m.get("tool_calls", []):
                    lines.append("[assistant tool call] " + json.dumps({"id": c["id"], "name": c["name"],
                                                                        "args": c["args"]}, ensure_ascii=False))
            elif m["role"] == "tool":
                for r in m["results"]:
                    lines += [f"[tool result {r['id']} {r['name']}]", str(r["content"])]
        lines += ["", "Give your next assistant turn as the structured output: `text` is what you say; `tool_calls` "
                  "lists the harness tools to call now with their arguments (empty only when you are finished). Do not "
                  "try to call them any other way."]
        return "\n".join(lines)

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        import subprocess
        import tempfile

        prompt = self.render(messages, tools)
        model_args = [] if self.model in ("", "default") else ["--model", self.model]  # default: the CLI's own model
        cmd = [self.binary, "-p", "--output-format", "json", *model_args, "--system-prompt", system,
               "--tools", "", "--strict-mcp-config", "--setting-sources", "", "--no-session-persistence",
               "--json-schema", json.dumps(self.SCHEMA)]
        # one stable, empty directory per provider: a new random path every turn made the model chase it
        if getattr(self, "_cwd", None) is None or not os.path.isdir(self._cwd):
            self._cwd = tempfile.mkdtemp(prefix="tmb-cli-not-the-task-workspace-")
        attempt = 0
        while True:
            try:
                proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=self._cwd,
                                      timeout=self.timeout)
                if proc.returncode != 0:
                    msg = (proc.stderr or proc.stdout)[-400:]
                    from teammembench.v2.engine_shim import is_fatal_auth_error

                    raise ProviderError(f"claude cli exit {proc.returncode}: {msg}",
                                        retryable=not is_fatal_auth_error(msg))
                data = json.loads(proc.stdout)
                if data.get("is_error"):
                    msg = str(data.get("result"))[:400]
                    from teammembench.v2.engine_shim import is_fatal_auth_error

                    raise ProviderError(f"claude cli error: {msg}", retryable=not is_fatal_auth_error(msg))
                return self._parse(data)
            except (subprocess.TimeoutExpired, ValueError) as e:
                err = ProviderError(f"claude cli: {type(e).__name__}: {e}", retryable=True)
                if attempt >= self.retries:
                    raise err from e
            except ProviderError as e:
                if not e.retryable or attempt >= self.retries:
                    raise
            self.sleep(min(60.0, 2.0 ** attempt * 3))
            attempt += 1

    def _parse(self, data: dict[str, Any]) -> Turn:
        out = data.get("structured_output")
        if not isinstance(out, dict):
            try:
                out = json.loads(data.get("result") or "{}")
            except ValueError:
                out = {"text": str(data.get("result") or ""), "tool_calls": []}
        calls = []
        for c in out.get("tool_calls") or []:
            self._n += 1
            calls.append(ToolCall(f"cli{self._n}", str(c.get("name", "")), c.get("args") or {}))
        u = data.get("usage") or {}
        read, write = int(u.get("cache_read_input_tokens", 0)), int(u.get("cache_creation_input_tokens", 0))
        return Turn(text=str(out.get("text") or ""), tool_calls=calls,
                    input_tokens=int(u.get("input_tokens", 0)) + read + write, output_tokens=int(u.get("output_tokens", 0)),
                    cached_input_tokens=read, cache_write_tokens=write,
                    raw={"total_cost_usd": data.get("total_cost_usd"), "test_only": True,
                         "auth_mode": "oauth_local_cli"})


class AgyCliProvider(Provider):
    """`agy_cli:<model>`: drives the local `agy` CLI (`--print --output-format json`) via local OAuth.

    Distinct vendor (`agy_cli`) from `claude_cli`, allowing true cross-vendor judging (D3) with zero paid API keys.
    Every turn runs statelessly in an empty temp directory with `--disable-slash-commands` and `--settings '{}'`.
    """

    vendor = "agy_cli"
    SCHEMA = ClaudeCliProvider.SCHEMA
    _launch_lock = __import__("threading").Lock()
    _last_launch = 0.0
    _launch_stagger_s = 0.4

    def __init__(self, model: str, *, binary: str | None = None, timeout: float = 600.0, retries: int = 5,
                 **kw: Any) -> None:
        super().__init__(model, timeout=timeout, retries=retries, cache=False,
                         **{k: v for k, v in kw.items() if k != "cache"})
        import shutil as _sh

        self.binary = binary or os.environ.get("TMB_AGY_BIN") or _sh.which("agy") or "agy"
        self._n = 0

    @classmethod
    def _stagger(cls) -> None:
        with cls._launch_lock:
            now = time.monotonic()
            gap = now - cls._last_launch
            if gap < cls._launch_stagger_s:
                time.sleep(cls._launch_stagger_s - gap)
            cls._last_launch = time.monotonic()

    @staticmethod
    def render_plain(system: str, messages: list[dict[str, Any]]) -> str:
        lines: list[str] = []
        if system:
            lines += ["[system]", system, ""]
        for m in messages:
            if m["role"] == "user":
                lines += ["[user]", m["text"]]
            elif m["role"] == "assistant":
                lines += ["[assistant]", m.get("text", "")]
        return "\n".join(lines)

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        import subprocess
        import tempfile

        use_schema = bool(tools)
        if use_schema:
            prompt = (f"[system]\n{system}\n\n" if system else "") + ClaudeCliProvider.render(messages, tools)
        else:
            prompt = self.render_plain(system, messages)
        model_args = [] if self.model in ("", "default") else ["--model", self.model]
        cmd = [self.binary, "--prompt", prompt, "--output-format", "json", *model_args,
               "--disable-slash-commands", "--dangerously-skip-permissions", "--settings", "{}"]
        if use_schema:
            cmd += ["--json-schema", json.dumps(self.SCHEMA)]
        if getattr(self, "_cwd", None) is None or not os.path.isdir(self._cwd):
            self._cwd = tempfile.mkdtemp(prefix="tmb-agy-not-the-task-workspace-")
        attempt = 0
        while True:
            try:
                self._stagger()
                proc = subprocess.run(cmd, capture_output=True, text=True, cwd=self._cwd, timeout=self.timeout)
                if proc.returncode != 0:
                    msg = (proc.stderr or proc.stdout)[-400:]
                    from teammembench.v2.engine_shim import is_fatal_auth_error

                    raise ProviderError(f"agy cli exit {proc.returncode}: {msg}",
                                        retryable=not is_fatal_auth_error(msg))
                data = json.loads(proc.stdout)
                if str(data.get("status", "")).upper() == "ERROR" or data.get("is_error"):
                    err_txt = str(data.get("response") or data.get("error") or data.get("result") or "")[:400]
                    from teammembench.v2.engine_shim import is_fatal_auth_error

                    raise ProviderError(f"agy cli error: {err_txt}", retryable=not is_fatal_auth_error(err_txt))
                return self._parse(data, use_schema=use_schema)
            except (subprocess.TimeoutExpired, ValueError) as e:
                err = ProviderError(f"agy cli: {type(e).__name__}: {e}", retryable=True)
                if attempt >= self.retries:
                    raise err from e
            except ProviderError as e:
                if not e.retryable or attempt >= self.retries:
                    raise
            self.sleep(min(60.0, 2.0 ** attempt * 3))
            attempt += 1

    def _parse(self, data: dict[str, Any], *, use_schema: bool) -> Turn:
        u = data.get("usage") or {}
        read = int(u.get("cache_read_tokens", u.get("cache_read_input_tokens", 0)) or 0)
        uncached = int(u.get("input_tokens", 0) or 0)
        tin = uncached + read
        tout = int(u.get("output_tokens", 0) or 0) + int(u.get("thinking_tokens", 0) or 0)
        if not use_schema:
            text = str(data.get("response") or data.get("result") or "")
            return Turn(text=text, tool_calls=[], input_tokens=tin, output_tokens=tout, cached_input_tokens=read,
                        raw={"auth_mode": "oauth_local_cli", "duration_seconds": data.get("duration_seconds")})
        out = data.get("structured_output")
        if not isinstance(out, dict):
            raw_text = str(data.get("response") or data.get("result") or "{}")
            try:
                out = json.loads(raw_text)
            except ValueError:
                out = {"text": raw_text, "tool_calls": []}
        calls = []
        for c in out.get("tool_calls") or []:
            self._n += 1
            calls.append(ToolCall(f"agy{self._n}", str(c.get("name", "")), c.get("args") or {}))
        return Turn(text=str(out.get("text") or ""), tool_calls=calls, input_tokens=tin, output_tokens=tout,
                    cached_input_tokens=read,
                    raw={"auth_mode": "oauth_local_cli", "duration_seconds": data.get("duration_seconds")})


TEST_ONLY_VENDORS = ("dry", "scripted", "claude_cli", "agy_cli")

PROVIDERS = {"claude_cli": ClaudeCliProvider, "agy_cli": AgyCliProvider, "dry": DryProvider,
             "anthropic": AnthropicProvider, "openai": OpenAIProvider, "openai_compatible": OpenAICompatibleProvider,
             "gemini": GeminiProvider}


def make_provider(spec: str, **kw: Any) -> Provider:
    """`vendor:model`, for example `anthropic:<model-id>` or `openai_compatible:<model-id>`."""
    vendor, _, model = spec.partition(":")
    if vendor not in PROVIDERS or not model:
        raise ValueError(f"provider spec must be one of {sorted(PROVIDERS)} followed by :model, got {spec!r}")
    return PROVIDERS[vendor](model, **kw)
