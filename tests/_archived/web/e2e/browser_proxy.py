"""Read-only static web/dist + transparent /api proxy for browser acceptance."""
from __future__ import annotations

import argparse
import http.client
import mimetypes
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    backend = "127.0.0.1"
    backend_port = 8000
    web_root = ROOT / "tests" / "web" / ".tmp" / "dist"

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)

    def _proxy(self):
        target = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in {"host", "connection", "accept-encoding"}}
        conn = http.client.HTTPConnection(self.backend, self.backend_port, timeout=130)
        try:
            conn.request(self.command, target.path + (("?" + target.query) if target.query else ""),
                         body=body, headers=headers)
            response = conn.getresponse()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() not in {"connection", "transfer-encoding", "server", "date"}:
                    self.send_header(key, value)
            self.end_headers()
            if "text/event-stream" in (response.getheader("Content-Type") or ""):
                while True:
                    block = response.read1(4096)
                    if not block:
                        break
                    self.wfile.write(block)
                    self.wfile.flush()
            else:
                data = response.read()
                if data:
                    self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()

    def _static(self):
        path = urlsplit(self.path).path.lstrip("/")
        target = (self.web_root / path).resolve()
        if self.web_root.resolve() not in target.parents and target != self.web_root.resolve():
            self.send_error(403)
            return
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file() and not Path(path).suffix:
            target = self.web_root / "index.html"
        if not target.is_file():
            self.send_error(404)
            return
        data = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._proxy() if urlsplit(self.path).path.startswith("/api/") else self._static()

    def do_POST(self):
        self._proxy()

    def do_DELETE(self):
        self._proxy()

    def do_OPTIONS(self):
        self._proxy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--backend", default="127.0.0.1")
    parser.add_argument("--backend-port", type=int, default=8000)
    parser.add_argument("--port", type=int, default=5173)
    parser.add_argument("--root", type=Path, default=Handler.web_root)
    args = parser.parse_args()
    Handler.backend = args.backend
    Handler.backend_port = args.backend_port
    Handler.web_root = args.root.resolve()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
