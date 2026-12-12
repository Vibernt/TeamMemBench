"""TEST ONLY: an OpenAI-compatible endpoint for memory engines, backed by the local Claude CLI and local embeddings.

It lets the LLM-using adapters (mem0, langmem, lightrag, ...) run end to end on a machine with a Claude login and no
API keys. It is never used for scored runs: the preregistration forbids a CLI shim, and `EngineConfig.describe()`
marks any run that used it `test_only`.

Serves:
  POST /v1/chat/completions   messages, optional `tools` (function calling) and `response_format`
                              (json_object or json_schema); one stateless `claude -p` call per request, no tools of
                              its own, no MCP, no settings, run in an empty folder
  POST /v1/embeddings         local ONNX all-MiniLM-L6-v2 (384 dims; padded or cut to `dimensions` if asked)
  GET  /v1/models             a one-entry list
"""

from __future__ import annotations

import atexit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any
import uuid

_LOCK = threading.Lock()
_SHIM: "EngineShim | None" = None


def _text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return str(content)


def render(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> tuple[str, str]:
    """OpenAI chat messages -> (system prompt, transcript prompt)."""
    system = "\n\n".join(_text(m.get("content")) for m in messages if m.get("role") in ("system", "developer"))
    lines: list[str] = []
    if tools:
        lines.append("You have no tools of your own in this process. You call the functions below only by listing "
                     "them in the `tool_calls` field of your structured output; the caller runs them. Do not try to "
                     "call them any other way. Functions (JSON schemas):")
        for t in tools:
            f = t.get("function", t)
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
    def __init__(self, chat_model: str | None = None, *, binary: str | None = None, timeout: float = 300.0) -> None:
        # None or "default": the CLI's own default model (TMB_SHIM_CHAT_MODEL overrides)
        self.chat_model = chat_model or os.environ.get("TMB_SHIM_CHAT_MODEL") or "default"
        self.binary = binary or shutil.which("claude") or "claude"
        self.timeout = timeout
        self._cwd = tempfile.mkdtemp(prefix="tmb-engine-shim-")
        self._embed = None
        self._embed_lock = threading.Lock()
        self.usage = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0}
        self._usage_lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None

    # ------------------------------------------------------------------ model calls
    def _claude(self, system: str, prompt: str, schema: dict[str, Any] | None) -> tuple[Any, dict[str, Any]]:
        cmd = [self.binary, "-p", "--output-format", "json"]
        if self.chat_model and self.chat_model != "default":
            cmd += ["--model", self.chat_model]
        cmd += ["--system-prompt", system or "You are a helpful assistant.", "--tools", "", "--strict-mcp-config",
               "--setting-sources", "", "--no-session-persistence"]
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema)]
        last = ""
        for attempt in range(3):
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=self._cwd, timeout=self.timeout)
            if proc.returncode == 0:
                data = json.loads(proc.stdout)
                if not data.get("is_error"):
                    out = data.get("structured_output") if schema is not None else data.get("result")
                    if schema is not None and out is None:  # model answered in text; try to parse it
                        try:
                            out = json.loads(str(data.get("result") or "").strip().strip("`").removeprefix("json"))
                        except ValueError:
                            out = None
                    if out is not None:
                        return out, data.get("usage") or {}
                last = str(data.get("result"))[:400]
            else:
                last = (proc.stderr or proc.stdout)[-400:]
            time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"claude cli failed: {last}")

    def chat(self, body: dict[str, Any]) -> dict[str, Any]:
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
            out, usage = self._claude(system, prompt, schema)
            calls = [{"id": f"call_{uuid.uuid4().hex[:12]}", "type": "function",
                      "function": {"name": c["name"], "arguments": json.dumps(c.get("arguments") or {})}}
                     for c in (out.get("tool_calls") or [])]
            message["content"] = out.get("content") or None
            if calls:
                message["tool_calls"] = calls
            finish = "tool_calls" if calls else "stop"
        elif fmt.get("type") == "json_schema":
            schema = (fmt.get("json_schema") or {}).get("schema") or {"type": "object"}
            out, usage = self._claude(system, prompt + "\n\nAnswer with the JSON object only.", schema)
            message["content"] = json.dumps(out)
            finish = "stop"
        elif fmt.get("type") == "json_object":
            out, usage = self._claude(system, prompt + "\n\nAnswer with one JSON object only: no prose, no code fences.",
                                      None)
            message["content"] = _json_text(str(out))
            finish = "stop"
        else:
            out, usage = self._claude(system, prompt, None)
            message["content"] = str(out)
            finish = "stop"
        it = int(usage.get("input_tokens", 0)) + int(usage.get("cache_read_input_tokens", 0)) \
            + int(usage.get("cache_creation_input_tokens", 0))
        ot = int(usage.get("output_tokens", 0))
        with self._usage_lock:
            self.usage["requests"] += 1
            self.usage["input_tokens"] += it
            self.usage["output_tokens"] += ot
            self.usage["cache_read_input_tokens"] += int(usage.get("cache_read_input_tokens", 0))
        return {"id": f"chatcmpl-{uuid.uuid4().hex[:16]}", "object": "chat.completion", "created": int(time.time()),
                "model": body.get("model") or self.chat_model,
                "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": it, "completion_tokens": ot, "total_tokens": it + ot}}

    def embed(self, body: dict[str, Any]) -> dict[str, Any]:
        inp = body.get("input")
        texts = [inp] if isinstance(inp, str) else list(inp or [])
        texts = [t if isinstance(t, str) else " ".join(map(str, t)) for t in texts]
        with self._embed_lock:
            if self._embed is None:
                from chromadb.utils.embedding_functions import ONNXMiniLM_L6_V2

                self._embed = ONNXMiniLM_L6_V2()
            vecs = [[float(x) for x in v] for v in self._embed(texts)] if texts else []
        dims = body.get("dimensions")
        if dims:
            vecs = [(v + [0.0] * dims)[:dims] for v in vecs]
        return {"object": "list", "model": body.get("model") or "minilm",
                "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                "usage": {"prompt_tokens": sum(len(t.split()) for t in texts), "total_tokens": sum(len(t.split()) for t in texts)}}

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

            def do_GET(self) -> None:  # noqa: N802
                if self.path.rstrip("/").endswith("/models"):
                    self._send(200, {"object": "list", "data": [{"id": shim.chat_model, "object": "model"}]})
                else:
                    self._send(404, {"error": {"message": "not found"}})

            def do_POST(self) -> None:  # noqa: N802
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                    path = self.path.split("?")[0].rstrip("/")
                    if path.endswith("/chat/completions"):
                        if body.get("stream"):
                            self._send(400, {"error": {"message": "streaming not supported by the test shim"}})
                            return
                        self._send(200, shim.chat(body))
                    elif path.endswith("/embeddings"):
                        self._send(200, shim.embed(body))
                    else:
                        self._send(404, {"error": {"message": f"no route {path}"}})
                except Exception as e:  # noqa: BLE001 - surface to the client as an API error
                    self._send(502, {"error": {"message": f"{type(e).__name__}: {e}"[:600]}})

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
    """Start (once per process) and return the test-only shim."""
    global _SHIM
    with _LOCK:
        if _SHIM is None:
            _SHIM = EngineShim(chat_model).start()
            atexit.register(_SHIM.stop)
        elif chat_model and _SHIM.chat_model != chat_model and chat_model != "minilm":
            _SHIM.chat_model = chat_model
        return _SHIM
