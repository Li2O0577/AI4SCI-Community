"""Exercise withdrawal and correction with real project credentials and stored evidence."""
import tempfile
import unittest
from pathlib import Path

from research import store
from research.verification import TARGET


class SynthesisTests(unittest.TestCase):
    def setUp(self):
        self.area = tempfile.TemporaryDirectory()
        self.addCleanup(self.area.cleanup)
        self.state = Path(self.area.name) / "state"
        store.initialize(self.state, "Teaching community")
        store.project_add(self.state, "demo")
        self.tokens = {}
        for role in ("lead", "member", "reviewer", "integrator"):
            token_path = self.state.parent / role
            store.grant(self.state, "demo", role, role, token_path, 3600)
            self.tokens[role] = token_path.read_text().strip()

    def call(self, role, action, **body):
        return store.dispatch(self.state, self.tokens[role], "demo", action, body, store.uid())

    def task(self, task, dependencies=(), parent=None):
        return self.call("lead", "publish", task=task, kind="synthesis" if dependencies else "counterexample",
                         title=f"Demonstration: {task}", parent=parent, demo=True,
                         statement="Relate the named claims to the proposed argument." if dependencies else TARGET,
                         acceptance="Use exact inputs and obtain scoped human semantic review.",
                         required_claims=list(dependencies), reserve_bytes=4096)["revision"]

    def submit(self, revision, synthesis=False, gaps=()):
        ticket = self.call("member", "claim", revision=revision)
        files = {"argument.md": "The supplied witness refutes the integer predicate at n=0."}
        if not synthesis:
            files["witness.json"] = '{"n":0}'
        return self.call("member", "submit", **ticket, files=files,
                         statement="The offered predicate does not hold at n=0.",
                         scope="Single supplied integer witness.", ai_disclosure="Scripted teaching record.",
                         compatibility="The definitions of integer and even agree in all cited inputs.",
                         assumptions=["ordinary integers"], open_gaps=list(gaps))

    def check_and_review(self, claim):
        checked = self.call("reviewer", "check", claim=claim)
        review = self.call("reviewer", "review", claim=claim, report=checked["report"], verdict="support",
                           rationale="Reviewed the exact statement and domain in this demonstration.",
                           scope="Chosen integer", relationship="One test process controls all identities.",
                           independence="shared_control")
        return checked, review["review"]

    def adopt(self, claim):
        checked, review = self.check_and_review(claim)
        self.assertEqual(checked["outcome"], "pass")
        decision = self.call("integrator", "decide", claim=claim, review=review, decision="adopted",
                             rationale="Scoped teaching adoption.")
        return decision["decision"], review

    def export(self):
        return {r["id"]: r for r in self.call("lead", "export")["records"]}

    def test_three_level_withdrawal_and_replacement(self):
        rev_a = self.task("A")
        a = self.submit(rev_a)["claim"]
        a_decision, _ = self.adopt(a)
        rev_b = self.task("B", [a])
        b = self.submit(rev_b, synthesis=True)["claim"]
        b_decision, _ = self.adopt(b)
        rev_c = self.task("C", [b])
        c = self.submit(rev_c, synthesis=True)["claim"]
        c_decision, review_c = self.adopt(c)
        in_flight = self.call("member", "claim", revision=rev_c)
        saved = self.export()
        receipt = saved[saved[c]["data"]["input_snapshot"]]["data"]["inputs"]["required_evidence"][0]
        self.assertEqual((receipt["claim"], receipt["decision"]), (b, b_decision))
        with self.assertRaises(store.Error):
            self.call("member", "withdraw", claim=a, decision=a_decision, rationale="Unauthorized.")
        withdrawn = self.call("integrator", "withdraw", claim=a, decision=a_decision,
                              rationale="Upstream input needs correction in this demonstration.")
        after = self.export()
        affected = {after[i]["data"]["target"]: after[i] for i in withdrawn["impacts"]}
        self.assertEqual(affected[c]["data"]["path"], [a, b, c])
        self.assertEqual(affected[in_flight["attempt"]]["data"]["path"], [a, b, in_flight["attempt"]])
        for key in (a_decision, b_decision, c_decision):
            self.assertEqual(after[key], saved[key])
        projected = {row["claim"]: row for row in self.call("reviewer", "queue")["items"]}
        self.assertEqual(projected[a]["adoption"], "adoption_retracted")
        self.assertEqual(projected[c]["adoption"], "needs_review")
        with self.assertRaises(store.Error) as rejected:
            self.call("integrator", "decide", claim=c, review=review_c, previous=c_decision,
                      decision="adopted", rationale="Attempted re-adoption using a withdrawn premise.")
        self.assertEqual(rejected.exception.code, "dependency_needs_review")
        with self.assertRaises(store.Error) as rejected:
            self.call("member", "claim", revision=rev_b)
        self.assertEqual(rejected.exception.code, "dependency_needs_review")

        new_a = self.submit(rev_a)["claim"]
        self.adopt(new_a)
        corrected_b = self.task("B", [new_a], parent=rev_b)
        next_b = self.submit(corrected_b, synthesis=True)["claim"]
        self.adopt(next_b)
        resolved = self.call("integrator", "reassess", impact=affected[b]["id"],
                             disposition="superseded", replacement=next_b,
                             rationale="A fresh review cites the replacement input and its decision.")
        final = self.export()
        self.assertEqual(final[resolved["reassessment"]]["data"]["replacement"], next_b)
        self.assertEqual(final[c_decision], saved[c_decision])
        projected = {row["claim"]: row for row in self.call("reviewer", "queue")["items"]}
        self.assertEqual(projected[c]["adoption"], "needs_review")
        self.assertEqual(projected[next_b]["adoption"], "adopted")

    def test_open_gaps_and_attribution_annotations(self):
        a = self.submit(self.task("A"))["claim"]
        self.adopt(a)
        submitted = self.submit(self.task("S", [a]), synthesis=True, gaps=["Scope mismatch remains unresolved."])
        c = submitted["claim"]
        checked, review = self.check_and_review(c)
        self.assertEqual(checked["outcome"], "inconclusive")
        with self.assertRaises(store.Error):
            self.call("integrator", "decide", claim=c, review=review, decision="adopted", rationale="Not enough.")
        subject = submitted["contribution"]
        first = self.call("reviewer", "attribution-dispute", kind="contribution", subject=subject,
                          requested_credit="Additional explanation by the reviewer",
                          rationale="Preserve an explicit credit annotation.")
        self.call("integrator", "attribution-resolve", dispute=first["dispute"], outcome="confirmed",
                  rationale="Compared the original argument and review.")
        ledger = self.call("member", "ledger")
        entry = next(e for e in ledger["entries"] if e["subject"] == subject)
        self.assertEqual((entry["role"], entry["owner"]), ("synthesis", "member"))
        self.assertEqual(ledger["resolutions"][0]["data"]["subject"], subject)
