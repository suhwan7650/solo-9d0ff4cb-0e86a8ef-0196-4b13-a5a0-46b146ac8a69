"""Zero-dependency HTTP service exposing ``POST /read-line``.

Run locally::

    python3 app.py                      # binds 0.0.0.0:8000
    READ_LINE_PORT=8080 python3 app.py

Or via Docker Compose (see ``docker-compose.yml``).
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict
from urllib.parse import urlparse

from . import scenarios
from .analysis import analyze
from .defect_analysis import analyze_defect
from .defect_engine import defect_verilog_engine, simulate_defect_request
from .defect_protocol import parse_defect_payload
from .defect_scenarios import list_defect_scenarios, build_defect_scenario
from .engine import find_iverilog, simulate_request, verilog_engine
from .protocol import ProtocolError, parse_payload
from .webui import INDEX_HTML
from .defect_webui import DEFECT_INDEX_HTML

MAX_BODY_BYTES = 8 * 1024 * 1024


def build_response(body: Any) -> Dict[str, Any]:
    norm = parse_payload(body)
    result = simulate_request(norm)
    analysis = analyze(norm, result.trace)

    events = list(result.trace.events)
    # Attach analyzer-derived pulse events when the engine did not carry them
    # (Verilog backend attaches the Python twin's events already).
    return {
        "ok": bool(analysis["ok"]),
        "service": "read-line-inspection",
        "module": "read_line",
        "engine": result.engine,
        "beats": len(norm.main_clk),
        "main_clk": norm.main_clk,
        "backup_clk": norm.backup_clk,
        "read_req": norm.read_req,
        "shift_clk": result.trace.shift_clk,
        "line_done": result.trace.line_done,
        "events": events,
        "analysis": analysis,
        "warnings": list(dict.fromkeys(list(norm.warnings) + list(result.warnings))),
    }


def build_defect_response(body: Any) -> Dict[str, Any]:
    norm = parse_defect_payload(body)
    result = simulate_defect_request(norm)
    trace = result.trace
    analysis = analyze_defect(norm, trace)

    rst_col = norm.reset if norm.reset is not None else [
        1 if i == 0 else 0 for i in range(len(norm.main_clk))
    ]
    return {
        "ok": bool(analysis["ok"]),
        "service": "defect-uart-inspection",
        "module": "defect_uart",
        "engine": result.engine,
        "threshold": norm.threshold,
        "beats": len(norm.main_clk),
        "main_clk": norm.main_clk,
        "backup_clk": norm.backup_clk,
        "line_req": norm.line_req,
        "pixels": norm.pixels,
        "cts": norm.cts,
        "reset": rst_col,
        "ready": trace.ready,
        "shift_clk": trace.shift_clk,
        "line_done": trace.line_done,
        "tx": trace.tx,
        "buffer_count": trace.buffer_count,
        "tx_bytes": list(trace.tx_bytes),
        # Short alias for inspector clients that refer to the emitted bytes
        # simply as "bytes"; identical to tx_bytes (complete decoded frames).
        "bytes": list(trace.tx_bytes),
        "tx_bytes_hex": [f"{b:02x}" for b in trace.tx_bytes],
        "frames": trace.frames,
        "lines": analysis["lines"],
        "events": list(trace.events),
        "analysis": analysis,
        "warnings": list(dict.fromkeys(list(norm.warnings) + list(result.warnings))),
    }


class ReadLineHandler(BaseHTTPRequestHandler):
    server_version = "ReadLineInspection/1.0"

    # Silence default noisy logging; keep a concise line.
    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write(
            "[read-line] %s - %s\n" % (self.address_string(), fmt % args)
        )

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(data)

    def _send_html(self, status: int, html: str) -> None:
        data = html.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send_html(200, INDEX_HTML)
            return
        if path in ("/defect", "/defect.html", "/defect-uart-page"):
            self._send_html(200, DEFECT_INDEX_HTML)
            return
        if path in ("/healthz", "/health"):
            exe, vvp = find_iverilog()
            self._send_json(200, {
                "status": "ok",
                "service": "read-line-inspection",
                "engine_pref_env": os.environ.get("READ_LINE_ENGINE", "auto"),
                "verilog_available": bool(verilog_engine.available),
                "defect_verilog_available": bool(defect_verilog_engine.available),
                "iverilog": exe,
                "vvp": vvp,
            })
            return
        if path == "/examples":
            self._send_json(200, {"scenarios": scenarios.list_scenarios()})
            return
        if path.startswith("/examples/"):
            name = path.split("/examples/", 1)[1].strip("/")
            try:
                sc = scenarios.build_scenario(name)
            except KeyError:
                self._send_json(404, {"error": {"message": f"unknown scenario {name!r}",
                                                 "status": 404}})
                return
            self._send_json(200, {
                "scenario": sc.name,
                "description": sc.description,
                "main_clk": sc.main_clk,
                "backup_clk": sc.backup_clk,
                "read_req": sc.read_req,
            })
            return
        if path == "/defect-examples":
            self._send_json(200, {"scenarios": list_defect_scenarios()})
            return
        if path.startswith("/defect-examples/"):
            name = path.split("/defect-examples/", 1)[1].strip("/")
            try:
                sc = build_defect_scenario(name)
            except KeyError:
                self._send_json(404, {"error": {"message": f"unknown defect scenario {name!r}",
                                                 "status": 404}})
                return
            self._send_json(200, {
                "scenario": sc.name,
                "description": sc.description,
                "threshold": sc.threshold,
                "main_clk": sc.main_clk,
                "backup_clk": sc.backup_clk,
                "line_req": sc.line_req,
                "pixels": sc.pixels,
                "cts": sc.cts,
                "meta": sc.meta,
            })
            return
        self._send_json(404, {"error": {"message": f"no route for GET {path}", "status": 404}})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/read-line", "/read_line"):
            builder = build_response
        elif path in ("/defect-uart", "/defect_uart", "/defect"):
            builder = build_defect_response
        else:
            self._send_json(404, {"error": {"message": f"no route for POST {path}", "status": 404}})
            return

        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            length = 0
        if length <= 0:
            self._send_json(400, {"error": {"message": "empty request body", "status": 400}})
            return
        if length > MAX_BODY_BYTES:
            self._send_json(413, {"error": {
                "message": f"body too large: {length} > {MAX_BODY_BYTES} bytes", "status": 413}})
            return

        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": {"message": f"invalid JSON: {exc}", "status": 400}})
            return

        try:
            response = builder(body)
        except ProtocolError as exc:
            self._send_json(exc.status, {"error": {"message": str(exc), "status": exc.status}})
            return
        except Exception as exc:  # pragma: no cover - defensive service boundary
            traceback.print_exc()
            self._send_json(500, {"error": {
                "message": f"simulation failed: {exc}", "status": 500}})
            return

        self._send_json(200, response)


def create_server(host: str | None = None, port: int | None = None) -> ThreadingHTTPServer:
    host = host or os.environ.get("READ_LINE_HOST", "0.0.0.0")
    port = port if port is not None else int(os.environ.get("READ_LINE_PORT", "8000"))
    server = ThreadingHTTPServer((host, port), ReadLineHandler)
    server.daemon_threads = True
    return server


def main() -> None:
    server = create_server()
    exe, vvp = find_iverilog()
    print(f"[read-line] listening on http://{server.server_address[0]}:{server.server_address[1]}")
    print("[read-line]   POST /read-line   (single 8-pixel line, rtl/read_line.v)")
    print("[read-line]   POST /defect-uart (continuous scan + UART, rtl/defect_uart.v)")
    print(f"[read-line] iverilog: {exe or 'not found'}  vvp: {vvp or 'not found'}")
    print(f"[read-line] engine env READ_LINE_ENGINE="
          f"{os.environ.get('READ_LINE_ENGINE', 'auto')}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[read-line] shutting down")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
