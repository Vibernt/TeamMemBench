"""Optional HTTP front end for the docs workspace, for agents or systems that run in another process.

Standard library only, bound to 127.0.0.1, one lock around every call so concurrent agents see a strict order.

    POST /call   {"actor": "dana", "tool": "docs_edit", "args": {...}}  -> tool result (HTTP status mirrors it)
    GET  /state  -> export_state() (grader side; disable with expose_state=False)
    GET  /health -> {"ok": true, "state_hash": ...}

Run: python -m teammembench.docsws.server --seed seed.json --port 8765
"""

from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from typing import Any

from teammembench.docsws.core import Workspace
from teammembench.docsws.tools import dispatch


def make_server(ws: Workspace, host: str = "127.0.0.1", port: int = 0, *, expose_state: bool = True) -> ThreadingHTTPServer:
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_: Any) -> None:  # keep test output quiet
            return

        def _send(self, status: int, body: dict[str, Any]) -> None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            with lock:
                if self.path == "/health":
                    return self._send(200, {"ok": True, "state_hash": ws.state_hash()})
                if self.path == "/state" and expose_state:
                    return self._send(200, ws.export_state())
            self._send(404, {"ok": False, "error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/call":
                return self._send(404, {"ok": False, "error": "not_found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(length) or b"{}")
                actor, tool, args = str(req["actor"]), str(req["tool"]), dict(req.get("args") or {})
            except (ValueError, KeyError, TypeError) as exc:
                return self._send(400, {"ok": False, "error": "bad_request", "message": str(exc)})
            with lock:
                result = dispatch(ws, actor, tool, args)
            self._send(int(result.get("status", 200)), result)

    return ThreadingHTTPServer((host, port), Handler)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - thin CLI
    p = argparse.ArgumentParser(description="Serve a simulated docs workspace on localhost.")
    p.add_argument("--seed", help="JSON seed file (Workspace.from_seed format)")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--no-state", action="store_true", help="do not expose GET /state")
    ns = p.parse_args(argv)
    ws = Workspace.from_seed(json.load(open(ns.seed))) if ns.seed else Workspace()
    srv = make_server(ws, port=ns.port, expose_state=not ns.no_state)
    print(f"docs workspace on http://127.0.0.1:{srv.server_address[1]}")
    srv.serve_forever()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
