"""Per-session localhost Streamable HTTP MCP bridge exposing MemoryBackend tools to native CLI harnesses.

Allows native coding-agent CLIs (e.g., Claude Code via `--strict-mcp-config`) to invoke the
exact vendor-neutral `MemoryBackend` tools (`memory_recall`, `memory_remember`, `memory_revise`,
`memory_retire`, `report_anchor_drift`, `coord_claim`, `coord_release`, `coord_status`) over
127.0.0.1 while recording every call and output into the session's tamper-evident trajectory.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any

from .agent import STANDARD_TOOLS, SessionContext, ToolExecutor

MEMORY_TOOL_NAMES = frozenset(
    {
        "memory_recall",
        "memory_remember",
        "memory_revise",
        "memory_retire",
        "report_anchor_drift",
        "coord_claim",
        "coord_release",
        "coord_status",
    }
)


def _mcp_tool_defs() -> list[dict[str, Any]]:
    defs: list[dict[str, Any]] = []
    for t in STANDARD_TOOLS:
        if t["name"] in MEMORY_TOOL_NAMES:
            defs.append(
                {
                    "name": t["name"],
                    "description": t["description"],
                    "inputSchema": t["input_schema"],
                }
            )
    return defs


class LocalMemoryMcpBridge:
    """Ephemeral localhost JSON-RPC 2.0 MCP server wrapping one SessionContext's ToolExecutor."""

    def __init__(self, ctx: SessionContext) -> None:
        self.ctx = ctx
        self.executor = ToolExecutor(ctx)
        self.trajectory: list[dict[str, Any]] = []
        self.tool_outputs: list[str] = []
        self._lock = threading.Lock()
        self._tool_defs = _mcp_tool_defs()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.url: str = ""

    def _handle_rpc(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        method = str(payload.get("method") or "")
        rpc_id = payload.get("id")
        params = payload.get("params") or {}

        if method == "notifications/initialized" or method.startswith("notifications/"):
            return 202, None

        if method == "initialize":
            proto = str(params.get("protocolVersion") or "2025-03-26")
            return 200, {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "teammembench-memory", "version": "1.0.0"},
                },
            }

        if method == "ping":
            return 200, {"jsonrpc": "2.0", "id": rpc_id, "result": {}}

        if method == "tools/list":
            return 200, {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": self._tool_defs}}

        if method == "tools/call":
            tname = str(params.get("name") or "")
            targs = dict(params.get("arguments") or {})
            if tname not in MEMORY_TOOL_NAMES:
                return 200, {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": f"unknown memory tool: {tname}"})}],
                        "isError": True,
                    },
                }
            res, is_mem = self.executor.execute(tname, targs)
            serialized = json.dumps(res, ensure_ascii=False)
            with self._lock:
                self.tool_outputs.append(serialized)
                self.trajectory.append(
                    {
                        "type": "memory_call" if is_mem else "tool_call",
                        "actor": self.ctx.actor,
                        "tool": tname,
                        "args": targs,
                        "result": serialized[:2000],
                    }
                )
            return 200, {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": serialized}],
                    "isError": False,
                },
            }

        return 200, {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def start(self) -> str:
        bridge = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length") or "0")
                raw = self.rfile.read(length) if length > 0 else b"{}"
                try:
                    payload = json.loads(raw.decode("utf-8"))
                except ValueError:
                    self.send_response(400)
                    self.end_headers()
                    return

                if isinstance(payload, list):
                    replies = []
                    for item in payload:
                        _, rep = bridge._handle_rpc(item)
                        if rep is not None:
                            replies.append(rep)
                    body = json.dumps(replies).encode("utf-8")
                    self.send_response(200)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return

                status, rep = bridge._handle_rpc(payload)
                if rep is None:
                    self.send_response(status)
                    self.end_headers()
                    return
                body = json.dumps(rep).encode("utf-8")
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                self.send_response(405)
                self.end_headers()

            def do_DELETE(self) -> None:  # noqa: N802
                self.send_response(204)
                self.end_headers()

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{port}/mcp"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self.url

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=3.0)
            self._thread = None
