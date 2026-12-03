"""Compare read-only admission observations with real lease transactions and scoped follow-up reads."""
from concurrent.futures import ThreadPoolExecutor
import secrets
import threading
import unittest
from unittest.mock import patch

from research import store
from tests import test_integration as fixtures


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        self.lab = fixtures.SynthesisTests()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        self.call = self.lab.call
        self.rev = self.lab.task("source")

    def observe(self, revision, expected):
        detail = self.call("member", "bundle", revision=revision)["claimability"]
        page = self.call("member", "tasks")
        listing = next((r for r in page["tasks"] if r["id"] == revision), None)
        if listing:
            self.assertEqual(listing["claimability"], detail)
        self.assertEqual([r["code"] for r in detail["reasons"]], expected)
        self.assertEqual(detail["claimable"], not expected)
        if expected:
            with self.assertRaises(store.Error) as denied:
                self.call("member", "claim", revision=revision)
            self.assertEqual(denied.exception.code, expected[0])
        return detail

    def test_slot_race_budget_coordination_supersession_and_existing_lease(self):
        path = self.lab.state.parent/"admin-creds"
        store.grant(self.lab.state, "demo", "admin", "admin", path, 3600)
        self.lab.tokens["admin"] = path.read_text().strip()
        self.call("admin", "budget-set", cap=4096)
        other = self.lab.task("neighbor")
        self.observe(self.rev, [])
        barrier = threading.Barrier(2)

        def contend(_):
            self.assertTrue(self.call("member", "bundle", revision=self.rev)["claimability"]["claimable"])
            barrier.wait(3)
            try:
                return self.call("member", "claim", revision=self.rev)
            except store.Error as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(contend, (1, 2)))
        self.assertIn("slot_busy", results)
        ticket = next(r for r in results if isinstance(r, dict))
        self.observe(self.rev, ["slot_busy", "budget_exhausted"])
        self.observe(other, ["budget_exhausted"])
        oldest = self.call("member", "tasks", limit=1)
        newest = self.call("member", "tasks", limit=1, cursor=oldest["next_cursor"])
        self.assertEqual({oldest["tasks"][0]["id"], newest["tasks"][0]["id"]}, {self.rev, other})
        self.assertIsNone(newest["next_cursor"])
        # The display projects expiry from the clock; a read must not reap the record.
        with patch("research.store.time.time", return_value=ticket["expires_at"] + 1):
            self.assertTrue(self.call("member", "bundle", revision=self.rev)["claimability"]["claimable"])
            self.assertEqual(self.call("member", "my-attempts", attempt=ticket["attempt"])["attempts"][0]["status"], "expired")
        replacement = self.lab.task("source", parent=self.rev)
        self.observe(self.rev, ["superseded_revision", "slot_busy", "budget_exhausted"])
        self.call("member", "release", **ticket, reason="Complete the handoff of a superseded task")
        self.observe(replacement, [])
        self.call("lead", "task-state", revision=replacement, state="closed", reason="Stop new work")
        self.observe(replacement, ["task_unavailable"])

    def test_transitive_objection_and_withdrawal_reasons(self):
        a = self.lab.submit(self.rev)["claim"]
        decision, _ = self.lab.adopt(a)
        rb = self.lab.task("B", [a])
        b = self.lab.submit(rb, synthesis=True)["claim"]
        self.lab.adopt(b)
        rc = self.lab.task("C", [b])
        self.observe(rc, [])
        report = self.call("reviewer", "check", claim=a)["report"]
        adverse = self.call("reviewer", "review", claim=a, report=report, verdict="oppose", rationale="Review the premise",
                            scope="One witness", relationship="Single simulated operator", independence="shared_control")["review"]
        for revision in (rb, rc):
            reason = self.observe(revision, ["dependency_needs_review"])["reasons"][0]
            self.assertEqual((reason["cause"], reason["source_claim"]), ("objection", a))
            self.assertIn(adverse, reason["cause_records"])
        self.call("integrator", "withdraw", claim=a, decision=decision, rationale="Recheck the upstream evidence")
        for revision in (rb, rc):
            self.assertEqual(self.observe(revision, ["dependency_needs_review"])["reasons"][0]["cause"], "withdrawal")

    def test_agent_scopes_and_owner_actor_isolation(self):
        scopes = ["tasks", "claim", "my-attempts", "my-result", "submit"]
        for actor, grants in [("helper", scopes), ("sibling", scopes), ("discovery-only", ["tasks"])]:
            token = secrets.token_urlsafe(32)
            self.call("member", "delegate", agent=actor, scopes=grants, ttl_seconds=300,
                      token_sha256=store.digest(token.encode()))
            self.lab.tokens[actor] = token
        self.assertEqual(self.call("discovery-only", "tasks")["tasks"][0]["id"], self.rev)
        for action in ("claim", "bundle", "record", "history", "queue", "my-result"):
            with self.assertRaises(store.Error) as denied:
                self.call("discovery-only", action, revision=self.rev)
            self.assertEqual(denied.exception.code, "scope_denied")
        owned = self.call("helper", "claim", revision=self.rev)
        self.assertEqual(self.call("helper", "my-attempts")["attempts"][0]["status"], "running")
        submitted = self.call("helper", "submit", **owned, files={"argument.md":"zero","witness.json":'{"n":0}'},
                              statement="Zero is a counterexample", scope="Integer zero", ai_disclosure="Simulation.")
        claim = submitted["claim"]
        self.assertEqual(self.call("helper", "my-result", claim=claim)["verification"]["outcome"], "unchecked")
        self.lab.adopt(claim)
        own_result = self.call("helper", "my-result", claim=claim)
        self.assertEqual((own_result["verification"]["outcome"], own_result["review"]["verdict"],
                          own_result["adoption"]["status"]), ("pass", "support", "adopted"))
        self.assertEqual(own_result["github"], {"binding": None, "check_projection": None})
        self.assertEqual(self.call("helper", "my-attempts", attempt=owned["attempt"])["attempts"][0]["claims"], [claim])
        self.assertEqual(self.call("sibling", "my-attempts")["attempts"], [])
        for action, body in [("my-result", {"claim": claim}), ("my-attempts", {"attempt": owned["attempt"]})]:
            with self.assertRaises(store.Error) as hidden:
                self.call("sibling", action, **body)
            self.assertEqual((hidden.exception.code, hidden.exception.status), ("not_found", 404))
        with self.assertRaises(store.Error) as cross:
            store.dispatch(self.lab.state, self.lab.tokens["helper"], "other", "my-result", {"claim":claim})
        self.assertEqual(cross.exception.code, "unauthorized")
        self.call("member", "undelegate", agent="helper")
        with self.assertRaises(store.Error) as revoked:
            self.call("helper", "my-result", claim=claim)
        self.assertEqual(revoked.exception.status, 401)
