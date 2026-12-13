"""Local OAuth CLI OpenAI-compatible endpoint for memory engines (`claude` CLI or `agy` CLI + local ONNX MiniLM).

Lets all LLM-using adapters (mem0, langmem, lightrag, graphiti, graphrag, cognee, openviking, hindsight) run end to end
with zero paid API keys using local OAuth (`claude` or `agy`) and local ONNX `all-MiniLM-L6-v2` embeddings, while
recording exact Bucket-2 usage (chat/embed requests, tokens, wall seconds, and published-rate equivalent USD).

Model spec syntax in `TMB_EXTRACTOR`:
  cli_shim:default                       claude CLI default model
  cli_shim:haiku                         claude CLI with --model haiku
  cli_shim:claude/haiku                  explicit claude CLI backend
  cli_shim:agy/gemini-4-carbon-low       agy CLI backend with --model gemini-4-carbon-low
  (or set TMB_SHIM_BACKEND=agy|claude)

Serves:
  POST /v1/chat/completions   messages, optional `tools` (function calling) and `response_format`
                              (json_object or json_schema); one stateless CLI call per request, no tools of its own
  POST /v1/embeddings         local ONNX all-MiniLM-L6-v2 (384 dims; padded or cut to `dimensions` if asked)
  GET  /v1/models             a one-entry list
  GET  /v1/_usage             current cumulative Bucket-2 usage counters
"""

from __future__ import annotations

import atexit
from contextlib import contextmanager
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Iterator
import uuid

_LOCK = threading.Lock()
_SHIM: "EngineShim | None" = None
_SCOPE_VAR: ContextVar[str | None] = ContextVar("tmb_engine_scope", default=None)
_SCOPE_PATH_RE = re.compile(r"^/s/([^/]+)(/.*)$")


@contextmanager
def engine_scope(scope_id: str | None) -> Iterator[None]:
    """Tag cli_shim endpoints constructed inside this block with an isolated Bucket-2 usage scope."""
    tok = _SCOPE_VAR.set(scope_id)
    try:
        yield
    finally:
        _SCOPE_VAR.reset(tok)


def current_engine_scope() -> str | None:
    return _SCOPE_VAR.get()
_AGY_LAUNCH_LOCK = threading.Lock()
_AGY_LAST_LAUNCH = 0.0
_AGY_STAGGER_S = 0.35

# Published API token rates ($ per 1M tokens) used solely to compute published-rate equivalent USD for Bucket-2
# reporting when running on $0 local OAuth CLIs. Conservative mid-tier defaults when a model alias is not listed.
_PUBLISHED_RATES_PER_M: dict[str, tuple[float, float]] = {
    "haiku": (0.80, 4.00),
    "sonnet": (3.00, 15.00),
    "opus": (15.00, 75.00),
    "gemini-4-carbon-low": (0.30, 2.50),
    "gemini-4-carbon-medium": (0.30, 2.50),
    "gemini-4-carbon-high": (0.30, 2.50),
    "gemini-4-neon-low": (1.25, 10.00),
    "gemini-4-neon-medium": (1.25, 10.00),
    "gemini-4-neon-high": (1.25, 10.00),
}
_DEFAULT_RATE_PER_M = (1.00, 5.00)

USAGE_KEYS = (
    "chat_requests",
    "embed_requests",
    "embed_texts",
    "embed_tokens",
    "input_tokens",
    "cached_input_tokens",
    "cache_write_tokens",
    "output_tokens",
    "chat_wall_s",
    "embed_wall_s",
    "equiv_usd",
)


def ensure_localhost_no_proxy() -> None:
    """Ensure 127.0.0.1 and localhost bypass any shell HTTP_PROXY/HTTPS_PROXY."""
    for key in ("NO_PROXY", "no_proxy"):
        cur = [x.strip() for x in os.environ.get(key, "").split(",") if x.strip()]
        for host in ("127.0.0.1", "localhost"):
            if host not in cur:
                cur.append(host)
        os.environ[key] = ",".join(cur)


def parse_shim_model(model: str | None) -> tuple[str, str]:
    """Return `(backend, clean_model)` where backend is `'claude_cli'` or `'agy_cli'`."""
    raw = (model or os.environ.get("TMB_SHIM_CHAT_MODEL") or "default").strip()
    if raw.startswith("agy/"):
        return "agy_cli", raw.split("/", 1)[1] or "default"
    if raw.startswith("claude/"):
        return "claude_cli", raw.split("/", 1)[1] or "default"
    env_backend = os.environ.get("TMB_SHIM_BACKEND", "").strip().lower()
    if env_backend in ("agy", "agy_cli"):
        return "agy_cli", raw
    return "claude_cli", raw


def empty_usage() -> dict[str, Any]:
    return {
        "chat_requests": 0,
        "embed_requests": 0,
        "embed_texts": 0,
        "embed_tokens": 0,
        "input_tokens": 0,
        "cached_input_tokens": 0,
        "cache_write_tokens": 0,
        "output_tokens": 0,
        "chat_wall_s": 0.0,
        "embed_wall_s": 0.0,
        "equiv_usd": 0.0,
    }


def usage_delta(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, Any]:
    b, a = before or {}, after or {}
    out: dict[str, Any] = {}
    for k in USAGE_KEYS:
        diff = (a.get(k, 0) or 0) - (b.get(k, 0) or 0)
        if k in ("chat_wall_s", "embed_wall_s"):
            out[k] = round(max(0.0, float(diff)), 3)
        elif k == "equiv_usd":
            out[k] = round(max(0.0, float(diff)), 6)
        else:
            out[k] = max(0, int(diff))
    return out


def add_usage(*parts: dict[str, Any] | None) -> dict[str, Any]:
    out = empty_usage()
    for p in parts:
        if not p:
            continue
        for k in USAGE_KEYS:
            v = p.get(k, 0) or 0
            if k in ("chat_wall_s", "embed_wall_s"):
                out[k] = round(float(out[k]) + float(v), 3)
            elif k == "equiv_usd":
                out[k] = round(float(out[k]) + float(v), 6)
            else:
                out[k] = int(out[k]) + int(v)
    return out


def _estimate_usd(model: str, input_tokens: int, cached_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = _DEFAULT_RATE_PER_M
    ml = model.lower()
    for key, rates in _PUBLISHED_RATES_PER_M.items():
        if key in ml:
            in_rate, out_rate = rates
            break
    uncached = max(0, input_tokens - cached_tokens)
    return (uncached * in_rate + cached_tokens * (in_rate * 0.1) + output_tokens * out_rate) / 1_000_000.0


class FatalAuthError(RuntimeError):
    """Non-retryable local CLI authentication or login-expiry error (returned as HTTP 401 so clients fail fast)."""


_FATAL_AUTH_MARKERS = (
    "failed to authenticate",
    "reached its time limit",
    "claude auth login",
    "claude setup-token",
    "not logged in",
    "authentication required",
    "authentication_error",
    "please run /login",
)


def is_fatal_auth_error(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _FATAL_AUTH_MARKERS)


def _text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content)


_COT_DESC_RE = re.compile(r"\b(?:think|thinking|step-by-step|reasoning|chain[- ]of[- ]thought)\b", re.I)


def _sanitize_tool_schema(obj: Any) -> Any:
    """Replace CoT-triggering prose in tool parameter descriptions (e.g. Trustcall PatchDoc's 'think step-by-step')
    when rendered as plain text for CLI shims, avoiding false-positive Claude 5.5 anti-CoT refusals while keeping
    every tool name, field name, type, enum, and required constraint byte-for-byte intact."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "description" and isinstance(v, str) and _COT_DESC_RE.search(v):
                out[k] = "Brief summary of the field value."
            else:
                out[k] = _sanitize_tool_schema(v)
        return out
    if isinstance(obj, list):
        return [_sanitize_tool_schema(x) for x in obj]
    return obj


def render(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> tuple[str, str]:
    """OpenAI chat messages -> (system prompt, transcript prompt)."""
    system = "\n\n".join(_text(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
    lines: list[str] = []
    if tools:
        lines.append("You have no tools of your own in this process. You call the functions below only by listing "
                     "them in the `tool_calls` field of your structured output; the caller runs them. Do not try to "
                     "call them any other way. Functions (JSON schemas):")
        for t in tools:
            f = _sanitize_tool_schema(t.get("function", t))
            lines.append(json.dumps({"name": f.get("name"), "description": f.get("description", ""),
                                     "parameters": f.get("parameters", {})}, ensure_ascii=False))
        lines.append("")
    lines.append("Conversation:")
    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            continue
        if role == "tool":
            lines += [f"[function result {m.get('tool_call_id', '')}]", _text(m.get("content"))]
            continue
        lines += [f"[{role}]", _text(m.get("content"))]
        for c in m.get("tool_calls") or []:
            f = c.get("function", {})
            lines.append("[function call] " + json.dumps({"id": c.get("id"), "name": f.get("name"),
                                                         "arguments": f.get("arguments")}, ensure_ascii=False))
    return system, "\n".join(lines)


def _json_text(text: str) -> str:
    """The JSON object inside a model reply (code fences and surrounding prose removed), or the text unchanged."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t[3:]
        t = t.rsplit("```", 1)[0]
    a, b = t.find("{"), t.rfind("}")
    if a != -1 and b > a:
        try:
            json.loads(t[a:b + 1])
            return t[a:b + 1]
        except ValueError:
            pass
    return text


class EngineShim:
    def __init__(self, chat_model: str | None = None, *, binary: str | None = None, timeout: float = 600.0,
                 retries: int = 5) -> None:
        ensure_localhost_no_proxy()
        backend, clean = parse_shim_model(chat_model)
        self.backend = backend
        self.chat_model = clean
        if binary:
            self.binary = binary
        elif backend == "agy_cli":
            self.binary = os.environ.get("TMB_AGY_BIN") or shutil.which("agy") or "agy"
        else:
            self.binary = os.environ.get("TMB_CLAUDE_BIN") or shutil.which("claude") or "claude"
        self.timeout = timeout
        self.retries = retries
        self._cwd = tempfile.mkdtemp(prefix="tmb-engine-shim-")
        self._embed = None
        self._embed_cache: dict[str, list[float]] = {}
        self._embed_cache_max = 32_000
        self._embed_lock = threading.Lock()
        self.usage: dict[str, Any] = {**empty_usage(), "requests": 0, "cache_read_input_tokens": 0}
        self._scoped: dict[str, dict[str, Any]] = {}
        self._usage_lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    def set_chat_model(self, model: str) -> None:
        backend, clean = parse_shim_model(model)
        self.backend = backend
        self.chat_model = clean
        if backend == "agy_cli":
            self.binary = os.environ.get("TMB_AGY_BIN") or shutil.which("agy") or "agy"
        else:
            self.binary = os.environ.get("TMB_CLAUDE_BIN") or shutil.which("claude") or "claude"

    def usage_snapshot(self, scope: str | None = None) -> dict[str, Any]:
        with self._usage_lock:
            src = self._scoped.get(scope) if scope is not None else self.usage
            if src is None:
                return empty_usage()
            return {k: src[k] for k in USAGE_KEYS}

    def scoped_base_url(self, scope: str | None) -> str:
        if not scope:
            return self.base_url
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/s/{scope}/v1"

    # ------------------------------------------------------------------ model calls
    def _call_cli(self, system: str, prompt: str, schema: dict[str, Any] | None) -> tuple[Any, dict[str, Any]]:
        if self.backend == "agy_cli":
            return self._agy(system, prompt, schema)
        return self._claude(system, prompt, schema)

    def _claude(self, system: str, prompt: str, schema: dict[str, Any] | None) -> tuple[Any, dict[str, Any]]:
        cmd = [self.binary, "-p", "--output-format", "json"]
        if self.chat_model and self.chat_model != "default":
            cmd += ["--model", self.chat_model]
        cmd += ["--system-prompt", system or "You are a helpful assistant.", "--tools", "", "--strict-mcp-config",
                "--setting-sources", "", "--no-session-persistence"]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema)]
        last = ""
        for attempt in range(self.retries):
            try:
                proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=self._cwd,
                                      timeout=self.timeout)
                if proc.returncode == 0:
                    data = json.loads(proc.stdout)
                    if not data.get("is_error"):
                        out = data.get("structured_output") if schema is not None else data.get("result")
                        if schema is not None and out is None:
                            try:
                                out = json.loads(_json_text(str(data.get("result") or "")))
                            except ValueError:
                                out = None
                        if out is not None:
                            return out, data.get("usage") or {}
                    last = str(data.get("result"))[:400]
                    if data.get("stop_reason") == "refusal":
                        raise RuntimeError(f"claude cli refusal: {last}")
                else:
                    last = (proc.stderr or proc.stdout)[-400:]
                    if '"stop_reason":"refusal"' in (proc.stdout or "") or '"stop_reason": "refusal"' in (proc.stdout or ""):
                        raise RuntimeError(f"claude cli refusal: {last}")
                if is_fatal_auth_error(last):
                    raise FatalAuthError(f"claude cli auth expired: {last}")
            except FatalAuthError:
                raise
            except (subprocess.TimeoutExpired, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(min(60.0, 2.0 ** attempt * 3))
        raise RuntimeError(f"claude cli failed: {last}")

    def _agy(self, system: str, prompt: str, schema: dict[str, Any] | None) -> tuple[Any, dict[str, Any]]:
        global _AGY_LAST_LAUNCH
        full_prompt = (f"[system]\n{system}\n\n" if system else "") + prompt
        cmd = [self.binary, "--prompt", full_prompt, "--output-format", "json",
               "--disable-slash-commands", "--dangerously-skip-permissions", "--settings", "{}"]
        if self.chat_model and self.chat_model != "default":
            cmd += ["--model", self.chat_model]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema)]
        last = ""
        for attempt in range(self.retries):
            try:
                with _AGY_LAUNCH_LOCK:
                    gap = time.monotonic() - _AGY_LAST_LAUNCH
                    if gap < _AGY_STAGGER_S:
                        time.sleep(_AGY_STAGGER_S - gap)
                    _AGY_LAST_LAUNCH = time.monotonic()
                proc = subprocess.run(cmd, capture_output=True, text=True, cwd=self._cwd, timeout=self.timeout)
                if proc.returncode == 0:
                    data = json.loads(proc.stdout)
                    if str(data.get("status", "")).upper() != "ERROR" and not data.get("is_error"):
                        out = data.get("structured_output") if schema is not None else data.get("response")
                        if schema is not None and out is None:
                            try:
                                out = json.loads(_json_text(str(data.get("response") or "")))
                            except ValueError:
                                out = None
                        if out is not None:
                            u = data.get("usage") or {}
                            return out, {
                                "input_tokens": int(u.get("input_tokens", 0) or 0),
                                "cache_read_input_tokens": int(u.get("cache_read_tokens", 0) or 0),
                                "cache_creation_input_tokens": 0,
                                "output_tokens": int(u.get("output_tokens", 0) or 0) + int(u.get("thinking_tokens", 0) or 0),
                            }
                    last = str(data.get("response") or data.get("error") or "")[:400]
                else:
                    last = (proc.stderr or proc.stdout)[-400:]
                if is_fatal_auth_error(last):
                    raise FatalAuthError(f"agy cli auth expired: {last}")
            except FatalAuthError:
                raise
            except (subprocess.TimeoutExpired, ValueError) as exc:
                last = f"{type(exc).__name__}: {exc}"
            time.sleep(min(60.0, 2.0 ** attempt * 3))
        raise RuntimeError(f"agy cli failed: {last}")

    def chat(self, body: dict[str, Any], *, scope: str | None = None) -> dict[str, Any]:
        t0 = time.monotonic()
        messages = body.get("messages") or []
        tools = body.get("tools") or None
        if tools and body.get("tool_choice") == "none":
            tools = None
        fmt = body.get("response_format") or {}
        system, prompt = render(messages, tools)
        message: dict[str, Any] = {"role": "assistant", "content": None}
        if tools:
            names = [t.get("function", t).get("name") for t in tools]
            schema = {"type": "object", "additionalProperties": False, "required": ["content", "tool_calls"],
                      "properties": {"content": {"type": "string"},
                                     "tool_calls": {"type": "array", "items": {
                                         "type": "object", "additionalProperties": False,
                                         "required": ["name", "arguments"],
                                         "properties": {"name": {"type": "string", "enum": names},
                                                        "arguments": {"type": "object"}}}}}}
            forced = body.get("tool_choice")
            prompt += ("\n\nAnswer as the structured output: `content` is any text reply; `tool_calls` lists the "
                       "functions to call now with their arguments (empty if none).")
            if forced == "required" or isinstance(forced, dict):
                prompt += " You must call at least one function."
            out, usage = self._call_cli(system, prompt, schema)
            calls = [{"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                      "function": {"name": c["name"], "arguments": json.dumps(c.get("arguments") or {})}}
                     for c in (out.get("tool_calls") or [])]
            message["content"] = out.get("content") or None
            if calls:
                message["tool_calls"] = calls
            finish = "tool_calls" if calls else "stop"
        elif fmt.get("type") == "json_schema":
            schema = (fmt.get("json_schema") or {}).get("schema") or {"type": "object"}
            out, usage = self._call_cli(system, prompt + "\n\nAnswer with the JSON object only.", schema)
            message["content"] = json.dumps(out)
            finish = "stop"
        elif fmt.get("type") == "json_object":
            out, usage = self._call_cli(system, prompt + "\n\nAnswer with one JSON object only: no prose, no code fences.",
                                        None)
            message["content"] = _json_text(str(out))
            finish = "stop"
        else:
            out, usage = self._call_cli(system, prompt, None)
            message["content"] = str(out)
            finish = "stop"
        wall = time.monotonic() - t0
        cached = int(usage.get("cache_read_input_tokens", 0) or 0)
        cwrite = int(usage.get("cache_creation_input_tokens", 0) or 0)
        it = int(usage.get("input_tokens", 0) or 0) + cached + cwrite
        ot = int(usage.get("output_tokens", 0) or 0)
        usd = _estimate_usd(self.chat_model, it, cached, ot)
        with self._usage_lock:
            targets = [self.usage]
            if scope:
                targets.append(self._scoped.setdefault(scope, {**empty_usage(), "requests": 0, "cache_read_input_tokens": 0}))
            for u in targets:
                u["requests"] += 1
                u["chat_requests"] += 1
                u["input_tokens"] += it
                u["cached_input_tokens"] += cached
                u["cache_read_input_tokens"] += cached
                u["cache_write_tokens"] += cwrite
                u["output_tokens"] += ot
                u["chat_wall_s"] = round(float(u["chat_wall_s"]) + wall, 3)
                u["equiv_usd"] = round(float(u["equiv_usd"]) + usd, 6)
        return {"id": f"chatcmpl-{uuid.uuid4().hex[:16]}", "object": "chat.completion", "created": int(time.time()),
                "model": body.get("model") or self.chat_model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": it, "completion_tokens": ot, "total_tokens": it + ot}}

    def _ensure_embedder(self) -> Any:
        if self._embed is None:
            from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

            emb = ONNXMiniLM_L6_V2()
            emb(["warmup"])  # force ONNX session initialization before clients connect
            self._embed = emb
        return self._embed

    def embed(self, body: dict[str, Any], *, scope: str | None = None) -> dict[str, Any]:
        t0 = time.monotonic()
        inp = body.get("input")
        texts = [inp] if isinstance(inp, str) else list(inp or [])
        texts = [t if isinstance(t, str) else " ".join(map(str, t)) for t in texts]
        with self._embed_lock:
            emb = self._ensure_embedder()
            missing_order: list[str] = []
            missing_seen: set[str] = set()
            for txt in texts:
                if txt not in self._embed_cache and txt not in missing_seen:
                    missing_seen.add(txt)
                    missing_order.append(txt)
            if missing_order:
                fresh = [[float(x) for x in v] for v in emb(missing_order)]
                if len(self._embed_cache) + len(fresh) > self._embed_cache_max:
                    self._embed_cache.clear()
                for txt, vec in zip(missing_order, fresh):
                    self._embed_cache[txt] = vec
            vecs = [list(self._embed_cache[txt]) for txt in texts] if texts else []
        dims = body.get("dimensions")
        if dims:
            vecs = [(v + [0.0] * dims)[:dims] for v in vecs]
        toks = sum(len(t.split()) for t in texts)
        wall = time.monotonic() - t0
        with self._usage_lock:
            targets = [self.usage]
            if scope:
                targets.append(self._scoped.setdefault(scope, {**empty_usage(), "requests": 0, "cache_read_input_tokens": 0}))
            for u in targets:
                u["embed_requests"] += 1
                u["embed_texts"] += len(texts)
                u["embed_tokens"] += toks
                u["embed_wall_s"] = round(float(u["embed_wall_s"]) + wall, 3)
        return {"object": "list", "model": body.get("model") or "minilm",
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                "usage": {"prompt_tokens": toks, "total_tokens": toks}}

    # ------------------------------------------------------------------ server
    def start(self, host: str = "127.0.0.1") -> "EngineShim":
        shim = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a: Any) -> None:  # quiet
                pass

            def _send(self, code: int, obj: dict[str, Any]) -> None:
                raw = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _parse_path(self) -> tuple[str | None, str]:
                raw = self.path.split("?")[0].rstrip("/")
                m = _SCOPE_PATH_RE.match(raw)
                if m:
                    return m.group(1), m.group(2).rstrip("/")
                return None, raw

            def do_GET(self) -> None:  # noqa: N802
                scope, path = self._parse_path()
                if path.endswith("/models"):
                    self._send(200, {"object": "list", "data": [{"id": shim.chat_model, "object": "model"}]})
                elif path.endswith("/_usage"):
                    self._send(200, shim.usage_snapshot(scope))
                else:
                    self._send(404, {"error": {"message": "not found"}})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                    scope, path = self._parse_path()
                    if path.endswith("/chat/completions"):
                        if body.get("stream"):
                            self._send(400, {"error": {"message": "streaming not supported by the local CLI shim"}})
                            return
                        self._send(200, shim.chat(body, scope=scope))
                    elif path.endswith("/embeddings"):
                        self._send(200, shim.embed(body, scope=scope))
                    else:
                        self._send(404, {"error": {"message": f"no route {path}"}})
                except FatalAuthError as e:
                    # Return 401 Unauthorized (never 502) so OpenAI/httpx/LangChain clients never retry-loop on expired OAuth.
                    self._send(401, {"error": {"type": "authentication_error", "message": str(e)[:600]}})
                except Exception as e:  # noqa: BLE001 - surface to the client as an API error
                    self._send(502, {"error": {"message": f"{type(e).__name__}: {e}"[:600]}})

        # Warm-load local ONNX embedder once at server start so concurrent adapter startup probes (e.g. cognee 30s,
        # lightrag 60s) never race on cold model initialization.
        try:
            with self._embed_lock:
                self._ensure_embedder()
        except Exception:  # noqa: BLE001 - chat-only unit tests without chromadb installed still start cleanly
            pass
        self._server = ThreadingHTTPServer((host, 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    @property
    def base_url(self) -> str:
        assert self._server is not None
        return f"http://127.0.0.1:{self._server.server_address[1]}/v1"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server = None
        shutil.rmtree(self._cwd, ignore_errors=True)


def shared_shim(chat_model: str | None = None) -> EngineShim:
    """Start (once per process) and return the local CLI shim."""
    global _SHIM
    with _LOCK:
        if _SHIM is None:
            _SHIM = EngineShim(chat_model).start()
            atexit.register(_SHIM.stop)
        elif chat_model and chat_model != "minilm":
            backend, clean = parse_shim_model(chat_model)
            if _SHIM.backend != backend or _SHIM.chat_model != clean:
                _SHIM.set_chat_model(chat_model)
        return _SHIM


def current_shim_usage(scope: str | None = None) -> dict[str, Any] | None:
    """Snapshot the in-process shim's cumulative (or scoped) Bucket-2 usage, or None if no shim is active."""
    if _SHIM is None:
        return None
    return _SHIM.usage_snapshot(scope)
