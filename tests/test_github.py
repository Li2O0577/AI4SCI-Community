"""Local fake GitHub transport. These tests never send external requests."""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from research import github as gh, github_compare, ops, store
from research.checker import TARGET


class FakeGitHub:
    def __init__(self):
        self.origin = {"id": 12, "full_name": "sample/lab", "private": False}
        self.head = "1" * 40
        self.base = "2" * 40
        self.merge_sha = None
        self.merged = False
        self.mergeable = None
        self.parents = [self.base, self.head]
        self.checks = []
        self.creates = 0
        self.drop_response = False
        self.uncertain = False
        self.files = {"witness.json": '{"n":0}', "argument.md": "0 yields 1."}

    def repo(self, path, data=None):
        if path == "":
            return {"id": 12}
        obj = {"title": "fixture", "updated_at": "2026-01-01T00:00:00Z", "state": "open"}
        if path == "/issues/1":
            return {**obj, "id": 1001, "number": 1}
        if path == "/pulls/2":
            return {
                **obj,
                "id": 1002,
                "number": 2,
                "head": {"repo": self.origin, "sha": self.head},
                "base": {"repo": {"id": 12}, "sha": self.base},
                "merged": self.merged,
                "mergeable": self.mergeable,
                "state": "closed" if self.merged else "open",
                "merge_commit_sha": self.merge_sha,
            }
        if path.startswith("/git/commits/"):
            assert self.merge_sha and path == "/git/commits/" + self.merge_sha
            return {
                "sha": self.merge_sha,
                "parents": [{"sha": sha} for sha in self.parents],
                "tree": {"sha": "6" * 40},
            }
        if path.startswith("/commits/"):
            return {"check_runs": self.checks}
        if path.startswith("/contents/"):
            name, ref = path.removeprefix("/contents/").split("?ref=")
            assert ref in (self.head, self.merge_sha)
            return {
                "path": name,
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(self.files[name].encode()).decode(),
            }
        if path == "/check-runs":
            self.creates += 1
            run = {**data, "id": 111, "app": {"id": 3}}
            if not self.uncertain:
                self.checks.append(run)
            if self.drop_response or self.uncertain:
                raise OSError("dropped response")
            return run
        raise AssertionError(path)


class GitHubTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "live"
        store.initialize(self.state, "GH local fixture")
        store.project_add(self.state, "lab")
        self.tokens = {}
        for role in ("lead", "member", "reviewer", "integrator"):
            f = self.root / (role + ".token")
            store.grant(self.state, "lab", role, role, f, 3600)
            self.tokens[role] = f.read_text().strip()
        self.webhook = self.root / "webhook"
        self.webhook.write_bytes(os.urandom(32).hex().encode())
        self.webhook.chmod(0o600)
        self.private = self.root / "private"
        self.private.touch(mode=0o600)
        self.configure()
        self.remote = FakeGitHub()

    def configure(self):
        gh.configure(self.state, "lab", "sample/lab", 12, 42, 3, self.private, self.webhook)

    def action(self, role, action, body):
        return store.dispatch(self.state, self.tokens[role], "lab", action, body, store.uid())

    def delivery(self, payload, delivery, signature=None):
        raw = store.canonical(payload)
        sig = signature or "sha256=" + hmac.new(self.webhook.read_bytes(), raw, hashlib.sha256).hexdigest()
        return gh.receive(
            self.state,
            {"X-Hub-Signature-256": sig, "X-GitHub-Event": "pull_request", "X-GitHub-Delivery": delivery},
            raw,
        )

    def prepared_report(self, project_check=True, task="test"):
        synced = gh.sync(self.state, [("issue", 1), ("pr", 2)], api=self.remote)
        self.assertFalse(synced["errors"])
        binding = self.action("lead", "github-bind", {"issue": 1, "pr": 2, "repository_id": 12})
        revision = self.action(
            "lead",
            "publish",
            {
                "task": task,
                "title": "demo",
                "kind": "counterexample",
                "demo": True,
                "acceptance": "witness",
                "statement": TARGET,
                "source": binding["source"],
            },
        )["revision"]
        ticket = self.action("member", "claim", {"revision": revision})
        claim = self.action(
            "member",
            "submit",
            {
                **ticket,
                "files": dict(self.remote.files),
                "statement": "n=0 refutes",
                "scope": "integer witness",
                "ai_disclosure": "Fixture",
            },
        )["claim"]
        report = self.action("reviewer", "check", {"claim": claim})
        self.assertEqual(report["outcome"], "pass")
        if not project_check:
            return report["report"]
        effect = self.action("integrator", "github-project-check", {"report": report["report"]})["effect"]
        self.assertEqual(
            effect, self.action("integrator", "github-project-check", {"report": report["report"]})["effect"]
        )
        self.assertEqual(self.remote.creates, 0)
        return effect

    def test_webhook_signature_allowlist_dedup_authoritative_reconciliation(self):
        event = {
            "installation": {"id": 42},
            "repository": {"id": 12},
            "action": "synchronize",
            "pull_request": {"number": 2, "head": {"sha": "3" * 40}},
        }
        for payload, sig in [(event, "invalid"), ({**event, "repository": {"id": 99}}, None)]:
            with self.assertRaises(store.Error):
                self.delivery(payload, "a", sig)
        self.assertEqual(self.delivery(event, "a")["state"], "pending")
        self.assertTrue(self.delivery(event, "a")["duplicate"])
        self.assertTrue(gh.sync(self.state, api=self.remote)["objects"])
        self.assertEqual(self.delivery(event, "a")["state"], "done")
        with self.assertRaises(store.Error):
            self.delivery({**event, "action": "opened"}, "a")
        # A different delivery id and old body is a signal to fetch current remote state.
        self.remote.head = "4" * 40
        self.delivery(event, "b")
        gh.sync(self.state, api=self.remote)
        status = self.action("member", "github-status", {})
        self.assertEqual(len(status["objects"]), 1)
        self.assertEqual(status["objects"][0]["snapshot"]["head_sha"], self.remote.head)
        self.assertEqual(len(status["deliveries"]), 2)

    def test_stale_versions_and_evidence_mismatch(self):
        key = self.prepared_report()
        self.remote.head = "3" * 40
        self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "stale")
        status = self.action("member", "github-status", {})
        self.assertEqual(status["bindings"][0]["freshness"], "stale")
        self.assertEqual(self.remote.creates, 0)

    def test_changed_evidence_bytes_block_remote_projection(self):
        key = self.prepared_report()
        self.remote.files["witness.json"] = '{"n":7}'
        self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "blocked")
        self.assertEqual(self.remote.creates, 0)

    def test_confirmation_after_lost_response_and_restore(self):
        key = self.prepared_report()
        snap = self.root / "backup"
        ops.backup(self.state, snap)
        self.remote.drop_response = True
        self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "unknown")
        authority = (self.state / "authority.path").read_text()
        self.state = self.root / "restored"
        ops.restore(snap, self.state, authority)
        self.configure()
        self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "confirmed")
        self.assertEqual(self.remote.creates, 1)

    def test_unknown_without_evidence_never_resends(self):
        key = self.prepared_report()
        self.remote.uncertain = True
        for _ in range(3):
            self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "unknown")
        self.assertEqual(self.remote.creates, 1)

    def test_failed_observation_and_erased_project_cannot_write(self):
        self.prepared_report()
        real_repo = self.remote.repo

        def failing(path, data=None):
            if path == "/pulls/2":
                raise gh.Error("github_http_404", "Gone", 502)
            return real_repo(path, data)

        self.remote.repo = failing
        self.assertTrue(gh.sync(self.state, api=self.remote)["errors"])
        self.assertEqual(self.action("member", "github-status", {})["bindings"][0]["freshness"], "unknown")
        with self.assertRaises(store.Error):
            self.action("lead", "github-bind", {"issue": 1, "pr": 2, "repository_id": 12})
        ops.erase(self.state, "lab", "lab")
        with self.assertRaises(store.Error):
            gh.sync(self.state, api=self.remote, publish=True)
        with self.assertRaises(store.Error):
            self.delivery(
                {
                    "installation": {"id": 42},
                    "repository": {"id": 12},
                    "action": "opened",
                    "pull_request": {"number": 2},
                },
                "after-erase",
            )
        with store.transaction(self.state) as (db, _):
            self.assertEqual(db.execute("SELECT COUNT(*) FROM github_inbox").fetchone()[0], 0)
        self.assertEqual(self.remote.creates, 0)

    def test_occupied_legacy_config_does_not_bind_another_project(self):
        store.project_add(self.state,"neighbor")
        previous = (self.state / "github.json").read_bytes()
        with self.assertRaises((store.Error, FileExistsError)):
            gh.configure(self.state, "neighbor", "sample/other", 99, 46, 3, self.private, self.webhook)
        with store.transaction(self.state) as (db, _):
            self.assertEqual([r["project"] for r in db.execute("SELECT project FROM auth.github_registry")], ["lab"])
        self.assertEqual((self.state / "github.json").read_bytes(), previous)

    def test_restored_configuration_requires_same_registry(self):
        snap = self.root / "before-config-change"
        ops.backup(self.state, snap)
        authority = (self.state / "authority.path").read_text()
        self.state = self.root / "restored-registry"
        ops.restore(snap, self.state, authority)
        with self.assertRaises(store.Error) as conflict:
            gh.configure(self.state, "lab", "sample/other", 99, 42, 3, self.private, self.webhook)
        self.assertEqual(conflict.exception.code, "github_installation_conflict")
        self.configure()

    def test_confirmed_after_backup_is_reconciled_before_resuming(self):
        key = self.prepared_report()
        snap = self.root / "backup"
        ops.backup(self.state, snap)
        sent = gh.sync(self.state, api=self.remote, publish=True)
        self.assertEqual(sent["effects"][key], "confirmed")
        status = self.action("member", "github-status", {})["effects"][0]
        self.assertEqual(status["native"]["status"], "completed")
        self.assertEqual(status["native"]["conclusion"], "success")
        authority = (self.state / "authority.path").read_text()
        self.state = self.root / "restored"
        ops.restore(snap, self.state, authority)
        self.configure()
        self.remote.checks.clear()  # A missing previously known Check Run is ambiguous.
        self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "unknown")
        self.assertEqual(self.remote.creates, 1)

    def test_http_webhook_routes_to_the_durable_inbox(self):
        import http.client
        import threading
        from research.server import make_server

        with make_server(self.state, "127.0.0.1", 0) as server:
            runner = threading.Thread(target=server.serve_forever, daemon=True)
            runner.start()
            try:
                raw = store.canonical(
                    {
                        "installation": {"id": 42},
                        "repository": {"id": 12},
                        "action": "opened",
                        "issue": {"number": 1},
                    }
                )
                sig = "sha256=" + hmac.new(self.webhook.read_bytes(), raw, hashlib.sha256).hexdigest()
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=2)
                connection.request(
                    "POST",
                    "/hooks/github",
                    raw,
                    {
                        "Content-Type": "application/json",
                        "X-Hub-Signature-256": sig,
                        "X-GitHub-Event": "issues",
                        "X-GitHub-Delivery": "http-demo",
                    },
                )
                response = connection.getresponse()
                self.assertEqual(response.status, 202)
                self.assertEqual(json.load(response)["state"], "pending")
                connection.close()
            finally:
                server.shutdown()
                runner.join()
        status = self.action("member", "github-status", {})
        self.assertEqual(status["deliveries"][0]["delivery"], "http-demo")

    def test_pending_projection_cannot_promote_a_suspended_checker(self):
        key = self.prepared_report()
        exported = self.action("member", "history", {})
        report = next(r for r in exported["records"] if r["kind"] == "report")
        self.action(
            "lead",
            "suspend-checker",
            {"sha256": report["data"]["checker_sha256"], "reason": "demonstration integrity review"},
        )
        self.assertEqual(gh.sync(self.state, api=self.remote, publish=True)["effects"][key], "blocked")
        self.assertEqual(self.remote.creates, 0)

    def test_member_cannot_bind_and_no_binding_from_unobserved_ids(self):
        payload = {"issue": 1, "pr": 2, "repository_id": 12}
        with self.assertRaises(store.Error) as denied:
            self.action("member", "github-bind", payload)
        self.assertEqual(denied.exception.status, 403)
        with self.assertRaises(store.Error) as missing:
            self.action("lead", "github-bind", payload)
        self.assertEqual(missing.exception.code, "github_observation_needed")
        self.assertEqual(self.action("member", "github-status", {})["effects"], [])

    def test_public_fork_is_read_only_and_private_or_deleted_heads_are_unavailable(self):
        self.remote.origin = {"id": 15, "full_name": "contributor/public-fork", "private": False}
        report = self.prepared_report(project_check=False)
        history = self.action("member", "history", {})
        source = next(r["data"] for r in history["records"] if r["kind"] == "source")
        self.assertEqual(
            (source["head_repo_id"], source["repository_id"], source["head_sha"]), (15, 12, self.remote.head)
        )
        self.assertEqual(source["source_mode"], "public_fork_read_only")
        with self.assertRaises(store.Error) as denied:
            self.action("integrator", "github-project-check", {"report": report})
        self.assertEqual(denied.exception.code, "fork_projection_disabled")
        self.assertEqual(self.action("member", "github-status", {})["effects"], [])
        for origin in ({"id": 15, "full_name": "contributor/private", "private": True}, None):
            self.remote.origin = origin
            self.assertTrue(gh.sync(self.state, api=self.remote, publish=True)["errors"])
        self.assertEqual(self.remote.creates, 0)

    def test_candidate_and_merged_content_comparisons_are_separate_immutable_receipts(self):
        report = self.prepared_report(project_check=False)
        measure = lambda target: github_compare.compare(self.state, report, target, api=self.remote)
        missing = measure("candidate")
        self.assertEqual(
            (missing["data"]["outcome"], missing["data"]["reason"]), ("unavailable", "no_ready_test_merge")
        )
        self.remote.merge_sha = "5" * 40
        self.remote.mergeable = True
        first = measure("candidate")
        self.assertEqual(first["data"]["outcome"], "equivalent")
        self.assertEqual(first["data"]["parents"], [self.remote.base, self.remote.head])
        self.assertEqual(
            first["data"]["files"]["witness.json"]["observed"],
            first["data"]["files"]["witness.json"]["archived"],
        )
        self.assertEqual(measure("candidate")["id"], first["id"])
        self.remote.parents = list(reversed(self.remote.parents))
        self.assertEqual(measure("candidate")["data"]["outcome"], "stale")
        self.remote.merged = True
        self.remote.parents = [
            self.remote.base
        ]  # Squash/rebase parentage cannot be inferred from the PR mode.
        after = measure("merged")
        self.assertFalse(after["data"]["exact_base_head_parents"])
        self.assertEqual(after["data"]["outcome"], "equivalent")
        self.remote.files["argument.md"] = "changed at merge"
        different = measure("merged")
        self.assertEqual(different["data"]["outcome"], "different")
        self.assertNotEqual(first["id"], different["id"])
        self.remote.base = "a" * 40
        self.assertEqual(measure("merged")["data"]["outcome"], "stale")
        records = self.action("member", "export", {})["records"]
        self.assertFalse(any(row["kind"] == "decision" for row in records))
        self.assertEqual(self.remote.creates, 0)

    def test_candidate_moves_during_file_reads(self):
        report = self.prepared_report(project_check=False)
        self.remote.merge_sha = "5" * 40
        self.remote.mergeable = True
        original = self.remote.repo

        def moving(path, data=None):
            item = original(path, data)
            if path.startswith("/contents/"):
                self.remote.head = "7" * 40
            return item

        self.remote.repo = moving
        receipt = github_compare.compare(self.state, report, "candidate", api=self.remote)
        self.assertEqual(receipt["data"]["outcome"], "stale")
        self.assertNotEqual(
            receipt["data"]["observed_pr"]["head_sha"], receipt["data"]["final_pr"]["head_sha"]
        )
        self.assertEqual(self.remote.creates, 0)

    def test_real_openssl_signs_jwt_with_ephemeral_key(self):
        subprocess.run(
            ["openssl", "genrsa", "-out", str(self.private), "2048"], capture_output=True, check=True
        )
        token = gh.AppAPI(gh.config(self.state)).jwt()
        header, claims, signature = token.split(".")
        self.assertEqual(json.loads(base64.urlsafe_b64decode(claims + "==="))["iss"], 3)
        pub = self.root / "pub.pem"
        sig = self.root / "sig"
        sig.write_bytes(base64.urlsafe_b64decode(signature + "==="))
        subprocess.run(
            ["openssl", "pkey", "-in", str(self.private), "-pubout", "-out", str(pub)],
            capture_output=True,
            check=True,
        )
        out = subprocess.run(
            ["openssl", "dgst", "-sha256", "-verify", str(pub), "-signature", str(sig)],
            input=(header + "." + claims).encode(),
            capture_output=True,
            check=True,
        )
        self.assertIn(b"Verified OK", out.stdout)
