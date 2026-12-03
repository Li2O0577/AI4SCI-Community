"""Only the submitting principal may read or respond to immutable scientific feedback."""
from pathlib import Path
import unittest

from research import exchange, store
from research.verification import TARGET
from tests.test_verification import ResearchFixture


class MemberFeedback(ResearchFixture, unittest.TestCase):
    def test_feedback_and_revision_are_bound_to_original_and_new_evidence(self):
        report = self.call("reviewer", "check", claim=self.subject)["report"]
        review = self.call("reviewer", "review", claim=self.subject, report=report, verdict="revise",
                           scope="one witness", rationale="The sign convention is missing.",
                           requested_changes="Show the exact value and its remainder.",
                           relationship="internal-only reviewer disclosure")["review"]
        feedback = self.call("member", "my-feedback", claim=self.subject)
        self.assertEqual(feedback["verification"]["checks"][0]["measurements"]["value"], 1)
        self.assertEqual(feedback["review"]["requested_changes"], "Show the exact value and its remainder.")
        self.assertEqual(feedback["review"]["rationale"], "The sign convention is missing.")
        self.assertEqual(feedback["open_objections"][0]["review"], review)
        self.assertEqual(feedback["review"]["report"], report)
        self.assertNotIn("internal-only", str(feedback))
        self.assertNotIn("environment", str(feedback))
        self.assertTrue(feedback["adoption"]["needs_review"])

        other = self.submit()
        other_report = self.call("reviewer", "check", claim=other)["report"]
        other_review = self.review(other, other_report)
        old_body = self.call("member", "record", kind="claim", id=self.subject)["data"]
        # Respond on the new immutable version of the same logical task.
        revised_task = self.call("lead", "publish", task="q", parent=self.revision, title="clarified wording",
                                 acceptance="specify sign", statement=TARGET)["revision"]
        ticket = self.call("member", "claim", revision=revised_task)
        later_feedback = self.review(self.subject, report)
        args = dict(ticket, statement="n=0 makes 1", scope="one witness", ai_disclosure="simulated",
                    files={"witness.json": '{"n":0}', "argument.md": "0*(0+1)+1 = 1, remainder 1."},
                    revision_of=self.subject)
        with self.assertRaises(store.Error) as mismatch:
            self.call("member", "submit", **args, responds_to=[other_review])
        self.assertEqual((mismatch.exception.status, mismatch.exception.code), (422, "invalid_workflow_input"))
        response = self.call("member", "submit", **args, responds_to=[review])
        revised = response["claim"]
        self.assertNotEqual(revised, self.subject)
        fresh = self.call("member", "my-feedback", claim=revised)
        self.assertEqual((fresh["revision_of"], fresh["responds_to"]), (self.subject, [review]))
        self.assertEqual(fresh["verification"]["outcome"], "unchecked")
        self.assertIsNone(fresh["review"])
        self.assertEqual(fresh["adoption"]["status"], "proposed")
        self.assertEqual(self.call("member", "record", kind="claim", id=self.subject)["data"], old_body)
        new_report = self.call("reviewer", "check", claim=revised)["report"]
        new_review = self.review(revised, new_report)
        decision = self.adopt(revised, new_review)
        current = self.call("member", "my-feedback", claim=revised)
        self.assertEqual(current["adoption"]["decision"], decision)
        self.assertEqual(current["adoption"]["report"], new_report)
        self.assertEqual(current["adoption"]["review"], new_review)
        self.assertEqual(self.call("member", "my-feedback", claim=self.subject)["open_objections"][0]["review"], review)
        archive = self.call("member", "export")
        exchange.inspect(archive)
        # Even a newly computed envelope cannot attest a lease taken before its purported feedback.
        for replies, error in (([later_feedback], "lease predates"), ([{}], "distinct review references")):
            unsigned = {k: v for k, v in archive.items() if k != "exchange"}
            unsigned["records"] = [
                {**row, "data": {**row["data"], "responds_to": replies}} if row["id"] == revised else row
                for row in archive["records"]
            ]
            resealed = exchange.attach(unsigned, archive["exchange"]["generation"])
            with self.assertRaisesRegex(exchange.InvalidArchive, error):
                exchange.inspect(resealed)

    def test_objection_pages_and_exact_older_report(self):
        first = self.call("reviewer", "check", claim=self.subject)["report"]
        reviews = []
        for i in range(5):
            reviews.append(self.call("reviewer", "review", claim=self.subject, report=first, verdict="revise",
                                     rationale=f"Annotate premise {i}", scope="one premise", relationship="simulated")["review"])
        second = self.call("reviewer", "check", claim=self.subject)["report"]
        current = self.call("member", "my-feedback", claim=self.subject)
        self.assertEqual(current["verification"]["report"], second)
        page2 = self.call("member", "my-feedback", claim=self.subject, cursor=current["next_cursor"])
        self.assertEqual([r["review"] for r in current["open_objections"] + page2["open_objections"]], list(reversed(reviews)))
        prior = self.call("member", "my-feedback", claim=self.subject, review=reviews[0])
        self.assertEqual(prior["verification"]["report"], first)
        self.assertEqual(prior["review"]["requested_changes"], "Annotate premise 0")

    def test_preexisting_attempt_and_other_task_cannot_be_reused_as_a_revision(self):
        ticket = self.call("member", "claim", revision=self.revision)
        report = self.call("reviewer", "check", claim=self.subject)["report"]
        review = self.review(self.subject, report)
        answer = {"revision_of": self.subject, "responds_to": [review], "statement": "n=0", "scope": "integer",
                  "ai_disclosure": "simulated", "files": {"witness.json": '{"n":0}', "argument.md": "P(0) = 1."}}
        with self.assertRaises(store.Error) as stale:
            self.call("member", "submit", **ticket, **answer)
        self.assertEqual(stale.exception.code, "invalid_workflow_input")
        self.assertEqual(self.call("member", "my-attempts", attempt=ticket["attempt"])["attempts"][0]["status"], "running")
        self.call("member", "release", **ticket, reason="New lease required after review")
        foreign = self.call("lead", "publish", task="unrelated", statement=TARGET, title="Another task",
                            acceptance="independent review")["revision"]
        foreign_ticket = self.call("member", "claim", revision=foreign)
        with self.assertRaises(store.Error) as wrong_task:
            self.call("member", "submit", **foreign_ticket, **answer)
        self.assertEqual(wrong_task.exception.code, "invalid_workflow_input")
        with self.assertRaises(store.Error):
            self.call("member", "manual", revision=self.revision, **answer)
        self.assertIsNone(self.call("member", "my-feedback", claim=self.subject)["revision_of"])

    def test_dependent_claim_impact_reveals_direct_premise_but_hides_upstream_review(self):
        report = self.call("reviewer", "check", claim=self.subject)["report"]
        self.adopt(self.subject, self.review(self.subject, report))
        premise_revision = self.call("lead", "publish", task="synth", kind="synthesis", statement="Combine premises",
                                     title="Scoped drawing of consequences", acceptance="Check references and logic",
                                     required_claims=[self.subject])["revision"]
        second = self.call("member", "claim", revision=premise_revision)
        synthesis = self.call("member", "submit", **second, files={"argument.md": "Use the one integer witness."},
                              statement="A specific witness", scope="one integer", ai_disclosure="scripted",
                              compatibility="Same domain", assumptions=[], open_gaps=[])["claim"]
        adverse = self.call("reviewer", "review", claim=self.subject, report=report, verdict="oppose",
                            scope="source only", rationale="PRIVATE_SOURCE_REVIEW", relationship="internal")["review"]
        status = self.call("member", "my-feedback", claim=synthesis)
        self.assertEqual(status["adoption"]["latest_impact"]["affected_required_claim"], self.subject)
        self.assertEqual(status["adoption"]["latest_impact"]["trigger_kind"], "review")
        self.assertNotIn(adverse, str(status))
        self.assertNotIn("PRIVATE_SOURCE_REVIEW", str(status))

    def test_sibling_agents_cannot_read_or_target_each_others_feedback(self):
        for name, scopes in (("alpha", ["claim", "submit", "my-feedback"]), ("beta", ["claim", "submit", "my-feedback"]),
                             ("old", ["claim", "submit"])):
            path = Path(self.tmp.name) / name
            store.grant(self.state, "p", name, "member", path, 600, owner="member", scopes=scopes)
            self.tokens[name] = path.read_text().strip()

        def material(ticket):
            return dict(ticket, statement="n=0", scope="integer", ai_disclosure="simulated",
                        files={"witness.json": '{"n":0}', "argument.md": "Exact value one."})

        alpha = self.call("alpha", "submit", **material(self.call("alpha", "claim", revision=self.revision)))["claim"]
        report = self.call("reviewer", "check", claim=alpha)["report"]
        review = self.review(alpha, report)
        with self.assertRaises(store.Error) as denied:
            self.call("beta", "my-feedback", claim=alpha)
        self.assertEqual(denied.exception.status, 404)
        beta = material(self.call("beta", "claim", revision=self.revision))
        with self.assertRaises(store.Error) as invalid:
            self.call("beta", "submit", **beta, revision_of=alpha, responds_to=[review])
        self.assertEqual(invalid.exception.status, 422)
        self.call("beta", "submit", **beta)
        with self.assertRaises(store.Error) as denied:
            self.call("old", "my-feedback", claim=alpha)
        self.assertEqual(denied.exception.status, 403)
        old = material(self.call("old", "claim", revision=self.revision))
        with self.assertRaises(store.Error) as denied:
            self.call("old", "submit", **old, revision_of=alpha, responds_to=[review])
        self.assertEqual(denied.exception.status, 403)
