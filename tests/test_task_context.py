"""Verify direct research projections against the actual receipts captured by a lease."""
import secrets
import unittest
from unittest.mock import patch

from research import store
from tests import test_integration as fixtures


class TaskContextTests(unittest.TestCase):
    def setUp(self):
        self.lab = fixtures.SynthesisTests()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        self.call = self.lab.call
        self.rev = self.lab.task("source")
        self.submission = self.lab.submit(self.rev)
        self.claim = self.submission["claim"]
        self.decision, self.review = self.lab.adopt(self.claim)
        self.target = self.lab.task("combine", [self.claim])
        self.delegate("assistant", ["claim", "task-context"])
        self.delegate("sibling", ["task-context"])
        self.delegate("old", ["bundle", "claim"])

    def delegate(self, name, scopes):
        token = secrets.token_urlsafe(32)
        self.call("member", "delegate", agent=name, scopes=scopes, ttl_seconds=300,
                  token_sha256=store.digest(token.encode()))
        self.lab.tokens[name] = token

    def expect_error(self, code, fn, *args, **kwargs):
        with self.assertRaises(store.Error) as error:
            fn(*args, **kwargs)
        self.assertEqual(error.exception.code, code)

    def show(self, **body):
        return self.call("assistant", "task-context", **body)

    def test_exact_inputs_and_no_incidental_grants(self):
        preview = self.show(revision=self.target)
        self.assertEqual(preview["mode"], "preview")
        self.assertEqual(preview["material_inputs"], [])
        self.assertIsNone(preview["input_snapshot"])
        ticket = self.call("assistant", "claim", revision=self.target, expected_input_digest=preview["input_digest"])
        fixed = self.show(attempt=ticket["attempt"])
        snapshot = self.lab.export()[ticket["input_snapshot"]]["data"]
        for field in ("revision", "attempt", "input_digest", "input_snapshot"):
            self.assertEqual(ticket[field], fixed[field])
        self.assertEqual(fixed["input_digest"], store.digest(store.canonical(snapshot["inputs"])))
        self.assertEqual(fixed["scientific_premises"], preview["scientific_premises"])
        item, = fixed["scientific_premises"]
        ref, = snapshot["inputs"]["required_evidence"]
        for field in ("claim", "report", "review", "decision"):
            self.assertEqual(item[field]["id"], ref[field])
        self.assertEqual(item["claim"]["scope"], "Single supplied integer witness.")
        self.assertEqual(item["report"]["checks"][0]["outcome"], "pass")
        self.assertEqual(item["review"]["verdict"], "support")
        self.assertEqual(item["decision"]["decision"], "adopted")
        self.assertEqual(item["projection_sha256"], store.digest(store.canonical(
            {k: v for k, v in item.items() if k != "projection_sha256"})))
        serialized = store.canonical(item)
        for key in (b"witness.json", b"argument.md", b"same_owner", b"relationship", b"independence_declaration", b"environment", b"requester"):
            self.assertNotIn(key, serialized)
        self.expect_error("not_found", self.call, "sibling", "task-context", attempt=ticket["attempt"])
        self.expect_error("scope_denied", self.call, "old", "task-context", revision=self.target)
        self.expect_error("scope_denied", self.call, "assistant", "record", kind="manifest", id=self.submission["manifest"])
        self.expect_error("invalid_workflow_input", self.show, revision=self.target, claim=self.claim)
        self.expect_error("invalid_workflow_input", self.show, revision=self.target, offset=3)
        self.expect_error("unauthorized", store.dispatch, self.lab.state, self.lab.tokens["assistant"],
                          "other-project", "task-context", {"attempt":ticket["attempt"]})

    def test_changed_adoption_between_preview_and_claim_is_atomic(self):
        old = self.show(revision=self.target)
        new = self.call("integrator", "decide", claim=self.claim, review=self.review, decision="adopted",
                        previous=self.decision, rationale="Refined authorized adoption rationale.")["decision"]
        before = self.lab.export()
        self.expect_error("context_changed", self.call, "assistant", "claim", revision=self.target,
                          expected_input_digest=old["input_digest"])
        self.assertEqual(before, self.lab.export())
        current = self.show(revision=self.target)
        self.assertNotEqual(current["input_digest"], old["input_digest"])
        self.assertEqual(current["scientific_premises"][0]["decision"]["id"], new)
        lease = self.call("assistant", "claim", revision=self.target, expected_input_digest=current["input_digest"])
        self.assertEqual(self.show(attempt=lease["attempt"])["input_digest"], current["input_digest"])

    def test_live_objection_withdrawal_and_superseded_version_never_replace_fixed_inputs(self):
        lease = self.call("assistant", "claim", revision=self.target)
        before = self.show(attempt=lease["attempt"])
        self.call("reviewer", "review", claim=self.claim, report=before["scientific_premises"][0]["report"]["id"],
                  verdict="oppose", rationale="Check the stated scientific scope.", scope="One witness",
                  relationship="Simulation", independence="shared_control")
        frozen = self.show(attempt=lease["attempt"])
        self.assertTrue(frozen["status"]["needs_review"])
        self.assertEqual(frozen["status"]["dependency_cause"], "objection")
        self.assertEqual(before["scientific_premises"], frozen["scientific_premises"])
        self.expect_error("dependency_needs_review", self.show, revision=self.target)
        self.call("integrator", "withdraw", claim=self.claim, decision=self.decision, rationale="Withdraw for review.")
        withdrawn = self.show(attempt=lease["attempt"])
        self.assertEqual(withdrawn["status"]["dependency_cause"], "withdrawal")
        self.assertEqual(withdrawn["input_digest"], before["input_digest"])
        self.lab.task("combine", [self.claim], parent=self.target)
        self.assertTrue(self.show(attempt=lease["attempt"])["status"]["revision_superseded"])
        self.expect_error("superseded_revision", self.show, revision=self.target)

    def test_direct_premises_are_paged_and_an_explicit_material_is_separate(self):
        second = self.lab.submit(self.rev)
        self.lab.adopt(second["claim"])
        target = self.call("lead", "publish", task="mixed", title="Explicit material", statement="Join two inputs",
                           acceptance="Review the combined scope", kind="synthesis", required_claims=[self.claim, second["claim"]],
                           input_manifests=[{"revision":self.rev, "manifest":self.submission["manifest"]}])["revision"]
        with patch("research.task_context.PAGE_PREMISES", 1):
            first = self.show(revision=target)
            page2 = self.show(revision=target, offset=first["next_offset"])
        self.assertEqual(first["input_digest"], page2["input_digest"])
        self.assertEqual(first["next_offset"], 1)
        self.assertIsNone(page2["next_offset"])
        self.assertEqual([p["scientific_premises"][0]["claim"]["id"] for p in (first, page2)], [self.claim, second["claim"]])
        self.assertEqual(first["material_inputs"][0]["manifest"], self.submission["manifest"])
        self.assertNotIn("files", first["material_inputs"][0])
        with patch("research.task_context.MAX_PAGE_BYTES", 40):
            self.expect_error("context_too_large", self.show, revision=target)


    def test_transitive_blocker_does_not_expose_ancestor_and_erased_material_is_unavailable(self):
        b = self.lab.submit(self.target, synthesis=True)["claim"]
        self.lab.adopt(b)
        c = self.call("lead", "publish", task="indirect", title="Indirect synthesis", statement="Extend B",
                      acceptance="Review the combined scope", kind="synthesis", required_claims=[b],
                      input_manifests=[{"revision": self.rev, "manifest": self.submission["manifest"]}])["revision"]
        lease = self.call("assistant", "claim", revision=c)
        # A project tombstone blocks future reads even if the sealed bytes still exist.
        with store.transaction(self.lab.state) as (db, _):
            db.execute("INSERT INTO auth.tombstones VALUES(?,?,?)", ("demo", self.submission["manifest"], "private cause"))
        with self.assertRaises(store.Error) as denied:
            self.show(revision=c)
        self.assertEqual(denied.exception.code, "dependency_needs_review")
        self.assertNotIn(self.claim, str(denied.exception))
        fixed = self.show(attempt=lease["attempt"])
        self.assertEqual(fixed["material_inputs"][0]["status"], "input_unavailable")
        self.assertTrue(fixed["status"]["needs_review"])
        self.assertNotIn(self.claim.encode(), store.canonical(fixed))
        self.assertNotIn(b"private cause", store.canonical(fixed))
