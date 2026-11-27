"""Runs the FastAPI app (uvicorn) and a tiny plain-HTTP server for downloading the root CA."""

from __future__ import annotations

import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import uvicorn
from fastapi import FastAPI

log = logging.getLogger(__name__)


class ApiServer:
    def __init__(self, app: FastAPI, host: str, port: int, certfile: Path | None, keyfile: Path | None):
        config = uvicorn.Config(
            app,
            host=host,
            port=port,
            ssl_certfile=str(certfile) if certfile else None,
            ssl_keyfile=str(keyfile) if keyfile else None,
            log_level="warning",
            ws_max_size=4 * 1024 * 1024,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="api", daemon=True)

    def start(self, timeout: float = 15.0) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout
        while not self.server.started and self.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not self.server.started:
            raise RuntimeError("API-сервер не запустился (порт занят?)")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


class CaServer:
    """Serves only /ca.crt (plain HTTP, so the phone can fetch it before trusting HTTPS)."""

    def __init__(self, host: str, port: int, ca_path: Path, app_url: str):
        ca_bytes = ca_path.read_bytes()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.split("?")[0] == "/ca.crt":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-x509-ca-cert")
                    self.send_header("Content-Disposition", 'attachment; filename="people-counter-ca.crt"')
                    self.send_header("Content-Length", str(len(ca_bytes)))
                    self.end_headers()
                    self.wfile.write(ca_bytes)
                else:
                    self.send_response(302)
                    self.send_header("Location", app_url)
                    self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                log.debug("ca-http: " + fmt, *args)

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, name="ca-http", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
