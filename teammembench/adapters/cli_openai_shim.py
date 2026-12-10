"""Localhost OpenAI-compatible `/v1/chat/completions` + `/v1/embeddings` shim ($0 local OAuth + ONNX fastembed).

Allows open-source memory engines (`mem0_oss`, `graphiti`, `cognee`, `lightrag`, `graphrag`, `hindsight`,
`letta`, `openviking`, `claude_mem`) to run 100% locally with ZERO OpenAI API keys and ZERO Ollama:
- `/v1/chat/completions` dispatches to isolated local `claude` CLI (`claude-haiku-5-5`, `0o700` auth-only `/tmp`
  HOME, `--setting-sources "" --strict-mcp-config --mcp-config '{"mcpServers":{}}' --tools ""`), metering exact
  `input_tokens`, `cached_tokens`, and `output_tokens` into Bucket-2 (`memory_internal_llm_usd`) at published
  Haiku API rates and flagging `QuotaOrLimitError` (`exit 75` auto-pause) on any OAuth rate limit.
- `/v1/embeddings` runs local ONNX `fastembed` (`BAAI/bge-small-en-v1.5`, ~2ms CPU, $0).
"""

from __future__ import annotations

import atexit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any
import uuid

from ..runner.agent import QuotaOrLimitError, detect_quota_or_limit_error
from ..runner.caps import estimate_published_agent_cost_usd
from ..runner.sandbox import prepare_isolated_cli_home

DEFAULT_SHIM_CLAUDE_MODEL = "claude-haiku-5-5"
DEFAULT_SHIM_EMBED_MODEL = "BAAI/bge-small-en-v1.5"

_EMBEDDER_CACHE: dict[str, Any] = {}
_EMBEDDER_LOCK = threading.Lock()


def _get_fastembed(model_name: str = DEFAULT_SHIM_EMBED_MODEL) -> Any:
    try:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("LocalCliOpenAIShim requires `fastembed` (`pip install fastembed`)") from exc
    with _EMBEDDER_LOCK:
        emb = _EMBEDDER_CACHE.get(model_name)
        if emb is None:
            emb = TextEmbedding(model_name=model_name)
            _EMBEDDER_CACHE[model_name] = emb
    return emb


def _fit_dimensions(vec: list[float], target_dims: int | None) -> list[float]:
    if not target_dims or target_dims <= 0 or len(vec) == target_dims:
        return vec
    if len(vec) > target_dims:
        out = vec[:target_dims]
    else:
        out = vec + [0.0] * (target_dims - len(vec))
    norm = math.sqrt(sum(x * x for x in out))
    if norm > 0.0:
        out = [x / norm for x in out]
    return out


def _strip_json_fences(text: str) -> str:
    s = text.strip()
    m = re.match(r"^```(?:json)?\s*\n(.*?)\n```\s*$", s, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return s


def _messages_to_prompt(
    messages: list[dict[str, Any]],
    *,
    response_format: dict[str, Any] | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Convert OpenAI chat `messages` into `(system_prompt, user_prompt)` for isolated Claude CLI."""
    sys_parts: list[str] = []
    conv_parts: list[str] = []
    for msg in messages:
        role = str(msg.get("role") or "user").lower()
        raw_content = msg.get("content")
        if isinstance(raw_content, list):
            chunks = []
            for item in raw_content:
                if isinstance(item, dict) and item.get("type") == "text":
                    chunks.append(str(item.get("text") or ""))
                elif isinstance(item, str):
                    chunks.append(item)
            content = "\n".join(chunks)
        else:
            content = str(raw_content or "")
        if role == "system":
            if content.strip():
                sys_parts.append(content.strip())
        elif role == "assistant":
            conv_parts.append(f"Assistant:\n{content}")
        elif role == "tool":
            conv_parts.append(f"Tool result:\n{content}")
        else:
            conv_parts.append(f"User:\n{content}")

    rf_type = str((response_format or {}).get("type") or "").lower()
    if rf_type in ("json_object", "json_schema"):
        schema_hint = ""
        if rf_type == "json_schema":
            js = (response_format or {}).get("json_schema") or {}
            if js:
                schema_hint = f"\nConform strictly to this JSON schema:\n{json.dumps(js, ensure_ascii=False)}"
        sys_parts.append(
            "CRITICAL OUTPUT FORMAT: Respond with a single valid JSON object ONLY. "
            "No prose, no markdown fences, no commentary outside the JSON." + schema_hint
        )

    if tools:
        tool_specs = [t.get("function") or t for t in tools if isinstance(t, dict)]
        sys_parts.append(
            "TOOLS AVAILABLE: If calling a tool, respond ONLY with JSON of the form "
            '{"tool_calls":[{"name":"<fn_name>","arguments":{...}}]}. '
            f"Available functions: {json.dumps(tool_specs, ensure_ascii=False)}"
        )

    system_prompt = "\n\n".join(sys_parts).strip()
    user_prompt = "\n\n".join(conv_parts).strip() or "Respond concisely."
    return system_prompt, user_prompt


class LocalCliOpenAIShim:
    """Thread-safe localhost OpenAI-compatible HTTP server backed by isolated `claude-haiku-5-5` + `fastembed`."""

    def __init__(
        self,
        *,
        claude_model: str = DEFAULT_SHIM_CLAUDE_MODEL,
        embed_model: str = DEFAULT_SHIM_EMBED_MODEL,
        claude_bin: str = "claude",
        bind_host: str = "127.0.0.1",
        port: int = 0,
        timeout_s: float = 90.0,
        max_concurrent_llm: int = 4,
    ) -> None:
        self.claude_model = claude_model
        self.embed_model = embed_model
        self.claude_bin = shutil.which(claude_bin) or claude_bin
        self.bind_host = bind_host
        self.requested_port = port
        self.timeout_s = timeout_s
        self._llm_sem = threading.Semaphore(max(1, int(max_concurrent_llm)))

        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._iso_home: Path | None = None
        self._iso_env: dict[str, str] = {}
        self.base_url: str = ""
        self.last_quota_error: QuotaOrLimitError | None = None

        # Cumulative & drainable Bucket-2 telemetry
        self._usage_totals: dict[str, Any] = {
            "calls": 0,
            "embed_calls": 0,
            "tokens_in": 0,
            "tokens_cache": 0,
            "tokens_out": 0,
            "internal_llm_usd": 0.0,
        }
        self._usage_drained: dict[str, Any] = dict(self._usage_totals)

    def start(self) -> str:
        if self._server is not None:
            return self.base_url
        iso_home, env, _ = prepare_isolated_cli_home("claude_code", "mem_extractor", auth_mode="oauth_local")
        self._iso_home = iso_home
        self._iso_env = env

        shim = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, obj: dict[str, Any]) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.send_header("connection", "close")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0].rstrip("/")
                if path in ("/v1/models", "/models", "/health", ""):
                    now = int(time.time())
                    models = [
                        {"id": shim.claude_model, "object": "model", "created": now, "owned_by": "local-cli-shim"},
                        {"id": "gpt-4o-mini", "object": "model", "created": now, "owned_by": "local-cli-shim"},
                        {"id": "gpt-4.1-mini", "object": "model", "created": now, "owned_by": "local-cli-shim"},
                        {"id": "text-embedding-3-small", "object": "model", "created": now, "owned_by": "local-fastembed"},
                        {"id": shim.embed_model, "object": "model", "created": now, "owned_by": "local-fastembed"},
                    ]
                    self._send_json(200, {"object": "list", "data": models})
                    return
                self._send_json(404, {"error": {"message": f"Unknown path: {self.path}"}})

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except ValueError as exc:
                    self._send_json(400, {"error": {"message": f"Invalid JSON: {exc}"}})
                    return

                path = self.path.split("?", 1)[0].rstrip("/")
                if path in ("/v1/embeddings", "/embeddings"):
                    status, resp = shim._handle_embeddings(payload)
                    self._send_json(status, resp)
                    return
                if path in ("/v1/chat/completions", "/chat/completions"):
                    status, resp = shim._handle_chat_completions(payload)
                    self._send_json(status, resp)
                    return
                self._send_json(404, {"error": {"message": f"Unknown endpoint: {self.path}"}})

        self._server = ThreadingHTTPServer((self.bind_host, self.requested_port), _Handler)
        port = self._server.server_address[1]
        host_for_url = "127.0.0.1" if self.bind_host in ("0.0.0.0", "") else self.bind_host
        self.base_url = f"http://{host_for_url}:{port}/v1"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
        if self._iso_home is not None:
            shutil.rmtree(self._iso_home, ignore_errors=True)
            self._iso_home = None

    def _handle_embeddings(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        inp = payload.get("input")
        if isinstance(inp, str):
            texts = [inp]
        elif isinstance(inp, list):
            if inp and isinstance(inp[0], int):
                texts = [" ".join(str(x) for x in inp)]
            else:
                texts = [str(x) if not isinstance(x, list) else " ".join(str(y) for y in x) for x in inp]
        else:
            texts = [str(inp or "")]

        target_dims = payload.get("dimensions")
        if target_dims is not None:
            try:
                target_dims = int(target_dims)
            except (TypeError, ValueError):
                target_dims = None

        emb = _get_fastembed(self.embed_model)
        vecs = [_fit_dimensions([float(x) for x in v], target_dims) for v in emb.embed(texts)]
        tok_est = sum(max(1, len(t) // 4) for t in texts)
        with self._lock:
            self._usage_totals["embed_calls"] += 1

        data = [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)]
        return 200, {
            "object": "list",
            "data": data,
            "model": str(payload.get("model") or self.embed_model),
            "usage": {"prompt_tokens": tok_est, "total_tokens": tok_est},
        }

    def _handle_chat_completions(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        messages = payload.get("messages") or []
        response_format = payload.get("response_format") if isinstance(payload.get("response_format"), dict) else None
        tools = payload.get("tools") if isinstance(payload.get("tools"), list) else None
        system_prompt, user_prompt = _messages_to_prompt(messages, response_format=response_format, tools=tools)

        base_sys = (
            "You are a stateless LLM completion API endpoint. "
            "Never invoke tools, skills, or shell commands. Return ONLY the direct completion requested."
        )
        full_sys = f"{base_sys}\n\n{system_prompt}" if system_prompt else base_sys
        cmd = [
            self.claude_bin,
            "-p",
            user_prompt,
            "--output-format",
            "json",
            "--model",
            self.claude_model,
            "--setting-sources",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--tools",
            "",
            "--permission-mode",
            "bypassPermissions",
            "--system-prompt",
            full_sys,
        ]

        with self._llm_sem:
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(self._iso_home) if self._iso_home else "/tmp",
                    env=self._iso_env,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_s,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return 504, {"error": {"message": "Local Claude Haiku extractor timed out", "type": "timeout"}}

        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            hit = detect_quota_or_limit_error(f"{proc.stderr}\n{raw_out[:600]}")
            if hit is not None:
                with self._lock:
                    self.last_quota_error = QuotaOrLimitError(f"Local Haiku shim paused: {hit[1]}", reason_code=hit[0])
                return 429, {"error": {"message": hit[1], "type": "rate_limit_error", "code": hit[0]}}
            return 502, {"error": {"message": (proc.stderr or raw_out or f"exit={proc.returncode}")[:400]}}

        content = raw_out
        tok_in = 0
        tok_cache = 0
        tok_out = 0
        try:
            obj = json.loads(raw_out)
            if isinstance(obj, dict):
                if obj.get("is_error"):
                    err_txt = str(obj.get("result") or raw_out[:400])
                    hit = detect_quota_or_limit_error(err_txt)
                    if hit is not None:
                        with self._lock:
                            self.last_quota_error = QuotaOrLimitError(f"Local Haiku shim paused: {hit[1]}", reason_code=hit[0])
                        return 429, {"error": {"message": hit[1], "type": "rate_limit_error", "code": hit[0]}}
                    return 502, {"error": {"message": err_txt}}
                content = str(obj.get("result") or "")
                u = obj.get("usage") or {}
                tok_in = int(u.get("input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
                tok_cache = int(u.get("cache_read_input_tokens") or 0)
                tok_out = int(u.get("output_tokens") or 0)
        except ValueError:
            pass

        call_usd = estimate_published_agent_cost_usd(self.claude_model, tok_in, tok_cache, tok_out)
        with self._lock:
            self._usage_totals["calls"] += 1
            self._usage_totals["tokens_in"] += tok_in
            self._usage_totals["tokens_cache"] += tok_cache
            self._usage_totals["tokens_out"] += tok_out
            self._usage_totals["internal_llm_usd"] = round(self._usage_totals["internal_llm_usd"] + call_usd, 8)

        rf_type = str((response_format or {}).get("type") or "").lower()
        if rf_type in ("json_object", "json_schema"):
            content = _strip_json_fences(content)

        msg_obj: dict[str, Any] = {"role": "assistant", "content": content}
        finish_reason = "stop"
        if tools:
            cleaned = _strip_json_fences(content)
            try:
                parsed_tc = json.loads(cleaned)
                if isinstance(parsed_tc, dict) and isinstance(parsed_tc.get("tool_calls"), list):
                    oai_calls = []
                    for tc in parsed_tc["tool_calls"]:
                        if isinstance(tc, dict) and tc.get("name"):
                            args_val = tc.get("arguments", {})
                            args_str = args_val if isinstance(args_val, str) else json.dumps(args_val, ensure_ascii=False)
                            oai_calls.append(
                                {
                                    "id": f"call_{uuid.uuid4().hex[:12]}",
                                    "type": "function",
                                    "function": {"name": str(tc["name"]), "arguments": args_str},
                                }
                            )
                    if oai_calls:
                        msg_obj = {"role": "assistant", "content": None, "tool_calls": oai_calls}
                        finish_reason = "tool_calls"
            except ValueError:
                pass

        return 200, {
            "id": f"chatcmpl-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": str(payload.get("model") or self.claude_model),
            "choices": [{"index": 0, "message": msg_obj, "finish_reason": finish_reason}],
            "usage": {
                "prompt_tokens": tok_in + tok_cache,
                "completion_tokens": tok_out,
                "total_tokens": tok_in + tok_cache + tok_out,
                "prompt_tokens_details": {"cached_tokens": tok_cache},
            },
        }

    def snapshot_usage(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._usage_totals)

    def drain_usage(self) -> dict[str, Any]:
        """Return incremental Bucket-2 usage since the last `drain_usage()` call."""
        with self._lock:
            delta = {
                "calls": self._usage_totals["calls"] - self._usage_drained["calls"],
                "embed_calls": self._usage_totals["embed_calls"] - self._usage_drained["embed_calls"],
                "tokens_in": self._usage_totals["tokens_in"] - self._usage_drained["tokens_in"],
                "tokens_cache": self._usage_totals["tokens_cache"] - self._usage_drained["tokens_cache"],
                "tokens_out": self._usage_totals["tokens_out"] - self._usage_drained["tokens_out"],
                "internal_llm_usd": round(
                    self._usage_totals["internal_llm_usd"] - self._usage_drained["internal_llm_usd"], 8
                ),
            }
            delta["internal_tokens"] = delta["tokens_in"] + delta["tokens_cache"] + delta["tokens_out"]
            self._usage_drained = dict(self._usage_totals)
            return delta

    def pop_quota_error(self) -> QuotaOrLimitError | None:
        with self._lock:
            err = self.last_quota_error
            self.last_quota_error = None
            return err


_GLOBAL_SHIM: LocalCliOpenAIShim | None = None
_GLOBAL_SHIM_LOCK = threading.Lock()


def get_local_cli_shim(*, bind_host: str = "127.0.0.1") -> LocalCliOpenAIShim:
    """Start (once per process) and return the shared localhost Claude Haiku + fastembed OpenAI shim."""
    global _GLOBAL_SHIM
    with _GLOBAL_SHIM_LOCK:
        if _GLOBAL_SHIM is None:
            model = os.environ.get("TEAMMEMBENCH_SHIM_CLAUDE_MODEL", DEFAULT_SHIM_CLAUDE_MODEL)
            embed = os.environ.get("TEAMMEMBENCH_SHIM_EMBED_MODEL", DEFAULT_SHIM_EMBED_MODEL)
            shim = LocalCliOpenAIShim(claude_model=model, embed_model=embed, bind_host=bind_host)
            shim.start()
            atexit.register(shim.stop)
            _GLOBAL_SHIM = shim
        return _GLOBAL_SHIM


def local_cli_shim_enabled() -> bool:
    """Return True if local Claude CLI OpenAI shim mode is enabled via env var."""
    val = os.environ.get("TEAMMEMBENCH_USE_CLI_LLM_SHIM", "").strip().lower()
    return val in ("1", "true", "yes", "on") or bool(os.environ.get("TEAMMEMBENCH_LOCAL_LLM_URL"))


def resolve_local_shim_endpoint() -> tuple[str, str]:
    """Return `(base_url, dummy_api_key)` from explicit `TEAMMEMBENCH_LOCAL_LLM_URL` or auto-started shim."""
    explicit = os.environ.get("TEAMMEMBENCH_LOCAL_LLM_URL", "").strip()
    if explicit:
        return explicit.rstrip("/"), os.environ.get("TEAMMEMBENCH_LOCAL_LLM_KEY", "sk-local-cli-shim")
    shim = get_local_cli_shim()
    return shim.base_url, "sk-local-cli-shim"


def drain_global_shim_usage() -> dict[str, Any]:
    """Drain incremental Bucket-2 usage from the shared process shim if running (or empty dict)."""
    with _GLOBAL_SHIM_LOCK:
        if _GLOBAL_SHIM is None:
            return {}
        return _GLOBAL_SHIM.drain_usage()


def check_global_shim_quota_error() -> None:
    """Raise `QuotaOrLimitError` if the shared local Haiku shim hit an OAuth rate limit."""
    with _GLOBAL_SHIM_LOCK:
        if _GLOBAL_SHIM is None:
            return
        err = _GLOBAL_SHIM.pop_quota_error()
        if err is not None:
            raise err
