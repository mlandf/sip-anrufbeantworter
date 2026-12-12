"""HTTP API smoke tests against a real uvicorn server on 127.0.0.1."""
from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from unittest import mock

import uvicorn

from tests.base import DbTestCase, client
from tests.fakes import wait_for

from app.main import app


class ApiTest(DbTestCase):
    def setUp(self) -> None:
        super().setUp()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.base = f"http://127.0.0.1:{port}"
        patcher = mock.patch.object(client, "_start_ip_watcher")
        patcher.start()
        self.addCleanup(patcher.stop)
        client._statuses.clear()
        server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 10)
        self.addCleanup(setattr, server, "should_exit", True)
        self.assertTrue(wait_for(lambda: server.started))

    def request(self, path: str, method: str = "GET", body: dict | None = None) -> tuple:
        req = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_health_is_503_without_registered_line(self) -> None:
        code, body = self.request("/health")
        self.assertEqual((code, body["status"]), (503, "down"))

    def test_line_crud(self) -> None:
        code, line = self.request("/api/lines", "POST", {"name": "A", "enabled": False})
        self.assertEqual(code, 200)
        code, line = self.request(f"/api/lines/{line['id']}", "PUT", {"ring_timeout": 3})
        self.assertEqual((line["name"], line["ring_timeout"]), ("A", 3))
        self.assertEqual(self.request(f"/api/lines/{line['id']}", "DELETE")[0], 200)
        self.assertEqual(self.request(f"/api/lines/{line['id']}")[0], 404)

    def test_missing_call_is_404(self) -> None:
        self.assertEqual(self.request("/api/calls/999", "DELETE")[0], 404)
