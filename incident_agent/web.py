"""Small loopback browser UI with typed, same-origin API traffic."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit

from .store import StateError
from .workflow import Investigator


HTML = Path(__file__).with_name("index.html")


def handler_class(investigator: Investigator, engine: str) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        @property
        def origin(self) -> str:
            return f"http://127.0.0.1:{self.server.server_port}"

        def write_response(self, status: int, content_type: str, payload: bytes):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def send_json(self, status: int, payload):
            self.write_response(status, "application/json; charset=utf-8", json.dumps(payload).encode())

        def check_origin(self) -> bool:
            requested_origin = self.headers.get("Origin")
            expected_host = urlsplit(self.origin).netloc
            if self.headers.get("Host") != expected_host or requested_origin not in {None, self.origin}:
                self.send_json(403, {"error": "Open this page from the displayed loopback address."})
                return False
            return True

        def do_GET(self):
            if not self.check_origin():
                return
            path = urlsplit(self.path).path
            if path == "/":
                self.write_response(200, "text/html; charset=utf-8", HTML.read_bytes())
                return
            try:
                if path == "/api/scenarios":
                    runs = [investigator.tools.get_pipeline_run(run_id)[0] for run_id in investigator.tools.runs]
                    self.send_json(200, {"runs": runs, "engine": engine})
                elif path.startswith("/api/incidents/"):
                    parts = path.split("/")
                    if len(parts) == 4 and parts[3]:
                        self.send_json(200, investigator.store.get(parts[3]))
                    elif len(parts) == 5 and parts[4] == "report":
                        self.send_json(200, investigator.store.report(parts[3]))
                    else:
                        self.send_json(404, {"error": "Page not found."})
                else:
                    self.send_json(404, {"error": "Page not found."})
            except StateError as error:
                self.send_json(404, {"error": str(error)})
            except sqlite3.Error:
                self.send_json(503, {"error": "The local incident store is busy. Reload and try again."})

        def do_POST(self):
            if not self.check_origin():
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "Use JSON for incident requests."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError("Invalid request length.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict) or not all(isinstance(value, str) for value in data.values()):
                    raise ValueError("Use text values for incident fields.")
                path = urlsplit(self.path).path
                if path == "/api/investigations":
                    self.send_json(201, investigator.investigate(data["lookup"], engine=engine, planner=data.get("planner", "rules")))
                elif path == "/api/reviews":
                    self.send_json(200, investigator.review(data["incident_id"], data["decision"], data["digest"], data["reviewer"]))
                else:
                    self.send_json(404, {"error": "Page not found."})
            except (KeyError, ValueError):
                self.send_json(400, {"error": "Check the required incident fields."})
            except StateError as error:
                self.send_json(409, {"error": str(error)})
            except sqlite3.Error:
                self.send_json(503, {"error": "The local incident store is busy. Reload and try again."})

    return Handler


def create_server(investigator: Investigator, engine: str, port: int) -> ThreadingHTTPServer:
    if engine == "langgraph":
        investigator.validate_graph()
    return ThreadingHTTPServer(("127.0.0.1", port), handler_class(investigator, engine))


def serve(investigator: Investigator, engine: str, port: int):
    with create_server(investigator, engine, port) as server:
        print(f"Open http://127.0.0.1:{server.server_port} in your browser. Using {engine}.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return
