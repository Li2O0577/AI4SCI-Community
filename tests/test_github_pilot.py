"""Offline, seven-gate GitHub pilot. All outbound provider calls terminate in a test fixture."""
import base64
import hashlib
import hmac
import http.client
import json
import secrets
import ssl
import subprocess
import threading
import unittest

from research import github, github_compare, ops, store
from research.server import make_server
from tests import test_github as fixtures


class InstallationFixture:
    """Emulate token grants and repository authorization at AppAPI's HTTP boundary."""
    def __init__(self, repository):
        self.repository = repository
        self.permissions = {}
        self.revoked = False

    def request(self, path, token, data=None):
        if self.revoked:
            raise github.Error("github_http_403", "Installation disabled in local fixture.", 502)
        if path == "/app/installations/42/access_tokens":
            claims = json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "==="))
            rights = data["permissions"]
            if (claims["iss"] != 3 or data["repository_ids"] != [12] or
                    rights != {"issues": "read", "pull_requests": "read", "checks": rights["checks"],
                               "contents": "read", "metadata": "read"} or rights["checks"] not in {"read","write"}):
                raise AssertionError("Unexpected repository, app or permissions")
            grant = secrets.token_hex(24)
            self.permissions[grant] = rights["checks"]
            return {"token": grant}
        prefix = "/repos/sample/lab"
        if token not in self.permissions or (path != prefix and not path.startswith(prefix + "/")):
            raise AssertionError("Unscoped attempt in fixture")
        if data is not None and (path != prefix + "/check-runs" or self.permissions[token] != "write"):
            raise AssertionError("Unexpected provider write")
        return self.repository.repo(path[len(prefix):], data)

    def client(self, state, write=False):
        client = github.AppAPI(github.config(state), allow_checks_write=write)
        client.request = self.request
        return client


def tls_post(state, cert, key, body, signature):
    """Each call opens a fresh TLS listener over the same durable state."""
    with make_server(state, "127.0.0.1", 0) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        conn = http.client.HTTPSConnection("127.0.0.1", server.server_port,
                                          context=ssl.create_default_context(cafile=str(cert)), timeout=3)
        try:
            conn.request("POST", "/hooks/github", body, {"Content-Type": "application/json",
                         "X-Hub-Signature-256": signature, "X-GitHub-Event": "issues",
                         "X-GitHub-Delivery": "local-pilot-1"})
            response = conn.getresponse()
            return response.status, json.load(response)
        finally:
            conn.close()
            server.shutdown()
            thread.join()


class GithubPilot(unittest.TestCase):
    def setUp(self):
        self.lab = fixtures.GitHubTest()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()

    def test_offline_seven_gate_rehearsal(self):
        lab = self.lab
        cert = lab.root / "callback.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", str(lab.private), "-out", str(cert)], check=True, capture_output=True)
        provider = InstallationFixture(lab.remote)
        reader = provider.client(lab.state)
        read = github.sync(lab.state, [("issue", 1), ("pr", 2)], api=reader)
        self.assertEqual(read["objects"], [{"kind": "issue", "number": 1}, {"kind": "pr", "number": 2}])
        self.assertEqual(set(provider.permissions.values()), {"read"})

        raw = store.canonical({"installation": {"id": 42}, "repository": {"id": 12},
                               "action": "opened", "issue": {"number": 1}})
        sig = "sha256=" + hmac.new(lab.webhook.read_bytes(), raw, hashlib.sha256).hexdigest()
        self.assertEqual(tls_post(lab.state, cert, lab.private, raw, "invalid")[0], 403)
        for duplicate in (False, True):
            code, receipt = tls_post(lab.state, cert, lab.private, raw, sig)
            self.assertEqual((code, receipt["duplicate"]), (202, duplicate))
        self.assertEqual(github.backlog(lab.state)["delivery_counts"], {"pending": 1})
        self.assertFalse(github.sync(lab.state, api=reader)["errors"])
        self.assertEqual(github.backlog(lab.state)["delivery_counts"], {"done": 1})

        keys = [lab.prepared_report(task="gate-" + str(i)) for i in range(4)]
        effects = lab.action("member", "github-status", {})["effects"]
        chosen = next(row for row in effects if row["key"] == keys[0])
        pinned = lab.remote.head
        snapshot = lab.root / "pre-send"
        ops.backup(lab.state, snapshot)
        writer = provider.client(lab.state, write=True)

        def send(key, head=pinned):
            result = github.sync(lab.state, publish=True, api=writer, effect=key, expected_head=head)
            self.assertEqual(result["errors"], [])
            return result["effects"][key]

        with self.assertRaisesRegex(store.Error, "No matching projection"):
            send(keys[0], head="e" * 40)
        lab.remote.drop_response = True
        self.assertEqual(send(keys[0]), "unknown")
        self.assertEqual(lab.remote.creates, 1)
        self.assertEqual(lab.remote.checks[0]["head_sha"], pinned)
        self.assertEqual(github.backlog(lab.state)["effect_counts"], {"planned": 3, "unknown": 1})

        lab.remote.head = "3" * 40
        self.assertEqual(send(keys[1]), "stale")
        lab.remote.head = pinned
        original_base = lab.remote.base
        lab.remote.base = "4" * 40
        self.assertEqual(send(keys[2]), "stale")
        lab.remote.base = original_base
        original = lab.remote.files["argument.md"]
        lab.remote.files["argument.md"] = "different at pinned SHA in fixture"
        self.assertEqual(send(keys[3]), "blocked")
        lab.remote.files["argument.md"] = original

        self.assertEqual(github.sync(lab.state, api=reader, effect=keys[0],
                                     expected_head=pinned)["effects"][keys[0]], "confirmed")
        self.assertEqual(send(keys[0]), "confirmed")
        self.assertEqual(lab.remote.creates, 1)
        lab.remote.mergeable = True
        lab.remote.merge_sha = "5" * 40
        candidate = github_compare.compare(lab.state, chosen["report"], "candidate", api=reader)
        self.assertEqual(candidate["data"]["outcome"], "equivalent")
        lab.remote.merge_sha = "6" * 40
        lab.remote.merged = True
        lab.remote.files["argument.md"] = "merge-time edit"
        merged = github_compare.compare(lab.state, chosen["report"], "merged", api=reader)
        self.assertEqual(merged["data"]["outcome"], "different")
        self.assertNotEqual(candidate["data"]["commit"], merged["data"]["commit"])

        old = lab.state
        authority = (lab.state / "authority.path").read_text()
        lab.state = lab.root / "restored"
        ops.restore(snapshot, lab.state, authority)
        self.assertFalse(store.ready(old))
        lab.configure()
        self.assertEqual(github.backlog(lab.state)["effect_counts"]["unknown"], 1)
        provider.revoked = True
        denied = github.sync(lab.state, api=provider.client(lab.state))
        self.assertTrue(denied["errors"])
        self.assertEqual({entry["reason"] for entry in denied["errors"]}, {"github_http_403"})
        provider.revoked = False
        resumed = github.sync(lab.state, api=provider.client(lab.state))
        self.assertEqual(resumed["errors"], [])
        self.assertEqual(resumed["effects"][keys[0]], "confirmed")
        self.assertEqual(lab.remote.creates, 1)

    def test_duplicate_matching_remote_ids_remain_ambiguous(self):
        lab = self.lab
        key = lab.prepared_report()
        lab.remote.drop_response = True
        github.sync(lab.state, publish=True, api=lab.remote)
        lab.remote.checks.append({**lab.remote.checks[0], "id": 222})
        result = github.sync(lab.state, publish=True, api=lab.remote)
        self.assertEqual(result["errors"], [{"effect": key, "reason": "github_check_ambiguous"}])
        self.assertEqual(github.backlog(lab.state)["effect_counts"], {"unknown": 1})
        self.assertEqual(lab.remote.creates, 1)
