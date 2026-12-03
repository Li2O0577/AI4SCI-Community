"""End-to-end transaction, identity rotation and response-loss regressions."""
import concurrent.futures
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research import store
from research.verification import TARGET


class BoundaryTest(unittest.TestCase):
    def setUp(self):
        self.workspace = tempfile.TemporaryDirectory()
        self.addCleanup(self.workspace.cleanup)
        self.base = Path(self.workspace.name)
        self.state = self.base / "instance"
        store.initialize(self.state, "Boundary regression fixtures", self.base / "authority.db")
        store.project_add(self.state, "research")
        self.lead = self.grant("lead", "lead")
        self.member = self.grant("member", "member")
        self.contract = {"task": "counterexample", "kind": "counterexample", "title": "Fixture",
                         "statement": TARGET, "acceptance": "One integer witness and an argument.",
                         "demo": True}
        self.revision = self.call(self.lead, "publish", self.contract, "publish")["revision"]

    def grant(self, actor, role):
        target = self.base / store.uid()
        store.grant(self.state, "research", actor, role, target, 3600)
        return target.read_text().strip()

    def call(self, token, action, data=None, key=None):
        return store.dispatch(self.state, token, "research", action, data or {}, key or store.uid())

    def test_one_hundred_submit_replays_after_response_loss(self):
        ticket = self.call(self.member, "claim", {"revision": self.revision})
        files = {"witness.json": '{"n":0}', "argument.md": "0*(0+1)+1 = 1."}
        data = dict(ticket, files=files, statement="0 is a witness.", scope="This target.",
                    ai_disclosure="Synthetic regression fixture.")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as workers:
            replies = list(workers.map(lambda _: self.call(self.member, "submit", data, "sealed-1"), range(100)))
        self.assertTrue(all(reply == replies[0] for reply in replies))
        exported = self.call(self.member, "export")
        for kind in ("claim", "contribution", "manifest"):
            self.assertEqual(sum(row["kind"] == kind for row in exported["records"]), 1)
        budget = exported["modules"]["workflow"]["evidence_budget"]
        self.assertEqual((budget["reserved"], budget["settled"]), (0, sum(len(x.encode()) for x in files.values())))
        actions = [row["action"] for row in exported["audit"]]
        self.assertEqual(actions.count("request.submit"), 1)
        with self.assertRaises(store.Error) as conflict:
            self.call(self.member, "submit", dict(data, scope="different scope"), "sealed-1")
        self.assertEqual(conflict.exception.code, "idempotency_conflict")

    def test_role_and_owner_are_rechecked_before_returning_an_old_response(self):
        body = {"revision": self.revision}
        secret = store.uid() + store.uid()
        self.call(self.member, "delegate", {"agent": "assistant", "token_sha256": store.digest(secret.encode()),
                  "scopes": ["claim"], "ttl_seconds": 120})
        ticket = self.call(secret, "claim", body, "lease")
        record = next(row for row in self.call(self.member, "history")["records"] if row["id"] == ticket["attempt"])
        self.assertEqual((record["actor"], record["owner"]), ("assistant", "member"))
        self.grant("member", "observer")
        with self.assertRaises(store.Error) as owner_changed:
            self.call(secret, "claim", body, "lease")
        self.assertIn(owner_changed.exception.status, (401, 403))
        lead_observer = self.grant("lead", "observer")
        with self.assertRaises(store.Error) as role_changed:
            self.call(lead_observer, "publish", self.contract, "publish")
        self.assertEqual(role_changed.exception.status, 403)

    def test_auth_and_business_changes_rollback_together_after_lost_audit_write(self):
        secret = store.uid() + store.uid()
        grant = {"agent": "assistant", "token_sha256": store.digest(secret.encode()),
                 "scopes": ["bundle"], "ttl_seconds": 120}
        with patch.object(store.Context, "audit", side_effect=RuntimeError("synthetic write interruption")):
            with self.assertRaises(RuntimeError):
                self.call(self.member, "delegate", grant, "grant")
        with self.assertRaises(store.Error) as no_grant:
            self.call(secret, "bundle", {"revision": self.revision})
        self.assertEqual(no_grant.exception.status, 401)
        self.assertEqual(self.call(self.member, "delegations")["agents"], [])
        self.call(self.member, "delegate", grant, "grant")
        self.assertEqual(self.call(secret, "bundle", {"revision": self.revision})["id"], self.revision)
        with store.transaction(self.state) as (db, _):
            self.assertEqual(db.execute("SELECT count(*) FROM auth.security_events WHERE action='delegate'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='delegate'").fetchone()[0], 1)

    def test_export_distinguishes_current_and_historical_access_without_credentials(self):
        import json
        import time
        from research import ops

        revoked = self.grant("former", "observer")
        store.revoke(self.state, "research", "former")
        with patch("research.store.time.time", return_value=int(time.time()) - 7200):
            self.grant("visitor", "observer")
        self.call(self.member, "delegate", {"agent": "assistant", "token_sha256": store.digest(b"fixture-secret"),
                  "scopes": ["bundle"], "ttl_seconds": 120})
        self.grant("member", "observer")
        store.project_add(self.state, "other")
        store.grant(self.state, "other", "private-name", "lead", self.base / "private-token", 300)
        directory = self.call(self.lead, "export")["modules"]["delegation"]
        states = {r["actor"]: (r["credential_state"], r["enabled"]) for r in directory["principals"]}
        self.assertEqual(states["lead"], ("active", True))
        self.assertEqual(states["former"], ("revoked", False))
        self.assertEqual(states["visitor"], ("expired", False))
        self.assertEqual(states["assistant"], ("owner_inactive", False))
        self.assertTrue(any(e["action"] == "revoke" and e["subject"] == "former"
                            for e in directory["security_events"]))
        for private in ("private-name", self.lead, revoked, store.digest(revoked.encode()), "token_hash"):
            self.assertNotIn(private, json.dumps(directory))
        snapshot = self.base / "backup"
        ops.backup(self.state, snapshot)
        restored = self.base / "restored"
        ops.restore(snapshot, restored, self.base / "authority.db")
        self.state = restored
        reader = self.grant("inspector", "observer")
        recovered = self.call(reader, "export")["modules"]["delegation"]
        states = {r["actor"]: r["credential_state"] for r in recovered["principals"]}
        self.assertEqual(states["lead"], "previous_generation")
        self.assertEqual(states["former"], "revoked")
        self.assertEqual(states["inspector"], "active")
