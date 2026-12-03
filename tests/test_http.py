"""HTTP boundary and actual scoped database operations; no external services."""

import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from research import client, server, store


class TransportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        store.initialize(self.state, "Transport demonstration")
        store.project_add(self.state, "demo")
        keyfile = self.state / "reader.token"
        store.grant(self.state, "demo", "reader", "observer", keyfile, ttl=3600)
        self.token = keyfile.read_text().strip()
        self.http = server.make_server(self.state, "127.0.0.1", 0)
        runner = threading.Thread(target=self.http.serve_forever, daemon=True)
        runner.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(runner.join)
        self.addCleanup(self.http.shutdown)
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def request(self, path, data=None, **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=4)
        try:
            conn.request("GET" if data is None else "POST", path, data, headers)
            res = conn.getresponse()
            return res.status, res.read(), dict(res.getheaders())
        finally:
            conn.close()

    def test_routes_and_scoped_authorization(self):
        self.assertEqual(client.call(self.url, self.token, "demo", "history")["records"], [])
        for project, action, status in [("other", "history", 401), ("demo", "publish", 403)]:
            with self.assertRaises(client.ApiError) as ctx:
                client.call(self.url, self.token, project, action)
            self.assertEqual(ctx.exception.status, status)
        self.assertEqual(self.request("/ready")[:2], (200, b'{"ready": true}'))
        self.assertEqual(self.request("/live")[:2], (200, b'{"live": true}'))
        status, html, hdr = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn(b'lang="zh-CN"', html)
        self.assertEqual(hdr["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", hdr["Content-Security-Policy"])
        self.assertEqual(self.request("/style.css")[0], 200)
        self.assertEqual(self.request("/app.js")[0], 200)
        self.assertNotIn(self.token.encode(), html)

    def test_reject_ambiguous_json_and_invalid_transports(self):
        path = "/v1/p/demo/history"
        headers = {"Content-Type": "application/json", "Authorization": "Bearer " + self.token}
        for data in [b'{"a":0,"a":1}', b"{", b"[]", b'{"a":NaN}', b'{"a":1e400}', b'{"a":"\\ud800"}']:
            self.assertEqual(self.request(path, data, **headers)[0], 400)
        self.assertEqual(self.request(path, b"{}", **{"Content-Type": "application/json"})[0], 401)
        self.assertEqual(self.request(path, b"{}", **{**headers, "Content-Type": "text/plain"})[0], 415)
        with self.assertRaises(ValueError):
            server.make_server(self.state, "0.0.0.0", 0)
        with self.assertRaises(ValueError):
            client.call("http://example.invalid", self.token, "demo", "history")
