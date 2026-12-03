"""A support vote cannot erase a substantive objection or silently reactivate a dependency."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
import unittest

from research import exchange, store
from tests import test_integration


class ConflictTests(unittest.TestCase):
    setUp = test_integration.SynthesisTests.setUp
    call = test_integration.SynthesisTests.call
    task = test_integration.SynthesisTests.task
    submit = test_integration.SynthesisTests.submit
    adopt = test_integration.SynthesisTests.adopt
    export = test_integration.SynthesisTests.export
    check_and_review = test_integration.SynthesisTests.check_and_review

    def build(self):
        self.revisions, self.claims, self.decisions, self.reviews = [], [], [], []
        for name in ("A", "B", "C"):
            revision = self.task(name, self.claims[-1:])
            claim = self.submit(revision, synthesis=bool(self.claims))["claim"]
            decision, review = self.adopt(claim)
            self.revisions.append(revision)
            self.claims.append(claim)
            self.decisions.append(decision)
            self.reviews.append(review)
        self.ticket = self.call("member", "claim", revision=self.revisions[-1])
        self.before = self.export()
        self.report = self.before[self.reviews[0]]["data"]["report"]

    def opinion(self, verdict):
        return self.call("reviewer", "review", claim=self.claims[0], report=self.report,
                         verdict=verdict, scope="Integer witness at zero",
                         relationship="Shared test control", independence="shared_control",
                         rationale=f"Scoped review opinion: {verdict}")["review"]

    def states(self):
        return {r["claim"]: r for r in self.call("reviewer", "queue")["items"]}

    def impacts(self, trigger):
        rows = self.call("integrator", "impacts")["impacts"]
        return {r["data"]["target"]: r for r in rows if r["data"]["trigger"] == trigger}

    def blocked(self, code, role, action, **body):
        with self.assertRaises(store.Error) as err:
            self.call(role, action, **body)
        self.assertEqual((err.exception.status, err.exception.code), (409, code))

    def test_conflict_propagation_and_scoped_recovery(self):
        self.build()
        a, b, c = self.claims
        objection = self.opinion("oppose")
        states = self.states()
        self.assertEqual([states[k]["adoption"] for k in (a,b,c)], ["needs_review"] * 3)
        impact = self.impacts(objection)
        self.assertEqual(impact[c]["data"]["path"], [a,b,c])
        attempt = self.ticket["attempt"]
        self.assertEqual(impact[attempt]["data"]["path"], [a,b,attempt])
        ping = self.call("member", "heartbeat", **self.ticket)
        self.assertTrue(ping["needs_review"])
        self.assertIn(impact[attempt]["id"], ping["impacts"])
        self.blocked("dependency_needs_review", "member", "claim", revision=self.revisions[1])
        newer = self.opinion("support")
        self.blocked("stale_evidence", "integrator", "decide", claim=a, previous=self.decisions[0],
                     decision="adopted", review=self.reviews[0], rationale="Old evidence.")
        self.blocked("revision_requires_correction", "integrator", "decide", claim=a,
                     previous=self.decisions[0], decision="adopted", review=newer, rationale="New support.")
        disposition = dict(objection=objection, previous_decision=self.decisions[0], review=newer,
                           report=self.report, outcome="dismissed", rationale="Checked that the objection uses a different domain.")
        self.blocked("decision_conflict", "integrator", "resolve-objection",
                     **{**disposition,"previous_decision":None})
        self.call("integrator", "resolve-objection", **disposition)
        self.blocked("already_resolved", "integrator", "resolve-objection", **disposition)
        states = self.states()
        self.assertEqual([states[k]["adoption"] for k in (a,b,c)], ["adopted","needs_review","needs_review"])
        for i in (1,2):
            subject = self.claims[i]
            self.call("integrator", "reassess", impact=impact[subject]["id"], previous=None,
                      previous_decision=self.decisions[i], review=self.reviews[i], disposition="reaffirmed",
                      rationale="Rechecked the unchanged necessary premise and scope.")
        self.assertEqual([v["adoption"] for v in self.states().values()], ["adopted"]*3)
        self.assertFalse(self.call("member", "heartbeat", **self.ticket)["needs_review"])
        self.call("member", "claim", revision=self.revisions[1])
        final = self.export()
        for k in [*self.reviews, *self.decisions, self.report, self.ticket["input_snapshot"], attempt]:
            self.assertEqual(self.before[k], final[k])
        exchange.inspect(self.call("reviewer", "export"))

    def test_independent_review_contract_also_governs_restoring_adopted_sources(self):
        def subject(name, deps):
            rev = self.call("lead","publish",task=name,title=name,statement="Evaluate receipt",
                            acceptance="Independent review",required_claims=deps,contract={
                               "review_rules":"independent","outputs":[{"path":"note.md","format":"markdown"}]})["revision"]
            ticket = self.call("member","claim",revision=rev)
            return self.call("member","submit",**ticket,statement="Result",scope="sample",
                             ai_disclosure="fixture",files={"note.md":name})["claim"]
        def review(claim, verdict, independence, report=None):
            return self.call("reviewer","review",claim=claim,verdict=verdict,scope="trial",rationale="Checked",
                             relationship="trial",independence=independence,**({"report":report} if report else {}))["review"]
        def approve(claim):
            r = review(claim,"support","independent")
            return self.call("integrator","decide",claim=claim,review=r,decision="adopted",rationale="Trial")["decision"]
        source = subject("evidence",[])
        decision = approve(source)
        child = subject("dependent",[source])
        child_decision = approve(child)
        objection = review(source,"oppose","independent")
        parent_report = self.export()[objection]["data"]["report"]
        partial = review(source,"support","shared_control",parent_report)
        resolution = dict(objection=objection,previous_decision=decision,review=partial,report=parent_report,
                          outcome="dismissed",rationale="Reviewed test evidence")
        self.blocked("independence_required","integrator","resolve-objection",**resolution)
        self.assertEqual(self.states()[source]["adoption"],"needs_review")
        # A pre-upgrade resolution remains a historical record. Re-evaluate its
        # frozen supporting review and allow an explicit, compliant correction.
        with patch("research.integration.acceptable_recovery_review",return_value=True):
            legacy = self.call("integrator","resolve-objection",**resolution)["resolution"]
        self.assertIn(objection,self.states()[source]["open_objections"])
        held, = self.call("member","my-feedback",claim=source)["open_objections"]
        self.assertFalse(held["resolution"]["effective"])
        adequate = review(source,"support","independent",parent_report)
        resolved = self.call("integrator","resolve-objection",**{**resolution,"review":adequate})["resolution"]
        self.assertEqual(self.states()[source]["adoption"],"adopted")
        impact = self.impacts(objection)[child]["id"]
        child_ref = review(child,"support","shared_control")
        args = dict(impact=impact,disposition="reaffirmed",previous=None,previous_decision=child_decision,
                    review=child_ref,rationale="Source corrected")
        self.blocked("independence_required","integrator","reassess",**args)
        self.assertEqual(self.states()[child]["adoption"],"needs_review")
        with patch("research.integration.acceptable_recovery_review",return_value=True):
            legacy_reaffirmation = self.call("integrator","reassess",**args)["reassessment"]
        self.assertEqual(self.states()[child]["adoption"],"needs_review")
        fresh = review(child,"support","independent")
        self.call("integrator","reassess",**{**args,"review":fresh,"previous":legacy_reaffirmation})
        self.assertEqual(self.states()[child]["adoption"],"adopted")
        records = self.export()
        self.assertEqual((records[legacy]["data"]["review"],records[resolved]["data"]["review"]),(partial,adequate))
        self.assertEqual(records[resolved]["data"]["previous_resolution"],legacy)
        self.assertEqual(exchange.inspect(self.call("reviewer","export"))["integrity"],"verified")

    def test_later_support_cannot_bypass_objection(self):
        self.build()
        self.opinion("oppose")
        newer = self.opinion("support")
        self.blocked("revision_requires_correction", "integrator", "decide", claim=self.claims[0],
                     previous=self.decisions[0], review=newer, decision="adopted", rationale="New support.")

    def test_concurrent_objections_have_separate_dispositions(self):
        self.build()
        with ThreadPoolExecutor(max_workers=2) as pool:
            adverse = list(pool.map(self.opinion, ("oppose", "revise")))
        a = self.claims[0]
        support = self.opinion("support")
        self.assertCountEqual(self.states()[a]["open_objections"], adverse)
        self.call("integrator", "resolve-objection", objection=adverse[0], previous_decision=self.decisions[0],
                  review=support, report=self.report, outcome="dismissed", rationale="Scoped disposition.")
        self.assertEqual(self.states()[a]["open_objections"], [adverse[1]])
        self.assertEqual(self.states()[a]["adoption"], "needs_review")

    def test_fixed_synthesis_before_upgrade_runs_and_exports_original_source(self):
        from research import workflow
        a = self.submit(self.task("premise"))["claim"]
        a_decision, a_review = self.adopt(a)
        digest = workflow.synthesis_digest
        with patch.object(workflow, "synthesis_digest", lambda plan: digest(plan, "synthesis_legacy.py")):
            revision = self.task("old-synthesis", [a])
        b = self.submit(revision, synthesis=True)["claim"]
        self.adopt(b)
        exported = self.call("lead", "export")
        exchange.inspect(exported)
        entry = next(e for e in exported["exchange"]["checker_catalog"].values() if e["kind"] == "synthesis")
        self.assertEqual(entry["source_sha256"], "2436e650b454d78f2fbe93f981bd1e614fc9af422eab016122becadaf7902316")
        self.assertEqual(entry["status"], "included")
        self.claims = [a]
        self.report = self.export()[a_review]["data"]["report"]
        objection, support = self.opinion("oppose"), self.opinion("support")
        self.call("integrator", "resolve-objection", objection=objection, previous_decision=a_decision,
                  review=support, report=self.report, outcome="dismissed", rationale="Reviewed the pinned domain.")
        self.assertEqual(self.call("reviewer", "check", claim=b)["outcome"], "inconclusive")
        successor = self.task("old-synthesis", [a], parent=revision)
        corrected = self.submit(successor, synthesis=True)["claim"]
        self.adopt(corrected)

    def test_unmaterialized_legacy_objection_and_explicit_revision_path(self):
        self.build()
        a, b, c = self.claims
        # Model a persisted pre-hardening review with no impact records.
        with patch("research.integration.propagate", return_value=[]):
            adverse = self.opinion("revise")
        self.assertEqual(self.states()[c]["adoption"], "needs_review")
        self.assertTrue(self.call("member", "heartbeat", **self.ticket)["needs_review"])
        disposition = dict(objection=adverse, previous_decision=self.decisions[0], review=adverse,
                           report=self.report, outcome="requires_revision", rationale="Definitions need correction.")
        with self.assertRaises(store.Error) as denied:
            self.call("reviewer", "resolve-objection", **disposition)
        self.assertEqual(denied.exception.status, 403)
        self.call("integrator", "resolve-objection", **disposition)
        self.assertEqual(self.impacts(adverse)[c]["data"]["path"], [a,b,c])
        self.opinion("support")
        self.assertEqual(self.states()[a]["adoption"], "needs_review")
        self.blocked("dependency_needs_review", "member", "claim", revision=self.revisions[1])

    def test_conflicting_math_results_remain_visible_and_hold_fixed_source(self):
        self.build()
        a,b,c = self.claims
        # Inject trusted-worker output at the computation boundary, never as an HTTP claim.
        for outcome in ("infra_error","inconclusive","fail"):
            with patch("research.verification.run_checker", return_value={"outcome": outcome,"reason": "test_fault"}):
                later = self.call("reviewer", "check", claim=a)
            self.assertEqual(self.states()[a]["adoption"], "needs_review" if outcome == "fail" else "adopted")
        records = self.export()
        conflict = next(r for r in records.values() if r["kind"] == "report_conflict")
        self.assertEqual(conflict["data"]["report"], later["report"])
        self.assertEqual(conflict["data"]["opposing_report"], self.report)
        self.assertEqual(self.impacts(conflict["id"])[c]["data"]["path"], [a,b,c])
        exchange.inspect(self.call("lead","export"))

    def test_legacy_math_disagreement_blocks_adoption_without_rewriting_reports(self):
        self.build()
        a, b, c = self.claims
        with patch("research.integration.compare_math_reports"), patch("research.verification.run_checker",
                return_value={"outcome": "fail", "reason": "injected_legacy_disagreement"}):
            later = self.call("reviewer", "check", claim=a)["report"]
        states = self.states()
        self.assertEqual([states[k]["adoption"] for k in (a,b,c)], ["needs_review"]*3)
        self.assertCountEqual(states[a]["conflicting_reports"], [self.report,later])
        self.blocked("dependency_needs_review", "member", "claim", revision=self.revisions[1])
        self.assertTrue(self.call("member", "heartbeat", **self.ticket)["needs_review"])
        self.assertEqual(self.before[self.report], self.export()[self.report])

    def test_missing_manifest_blocks_previously_adopted_claim(self):
        self.build()
        a,b,c = self.claims
        # Simulate damaged persistent state. There is no API for deleting a record.
        with store.transaction(self.state) as (db, _):
            db.execute("DELETE FROM records WHERE project=? AND id=?", ("demo", self.before[a]["data"]["manifest"]))
        states = self.states()
        self.assertTrue(states[a]["unavailable_evidence"])
        self.assertEqual([states[k]["adoption"] for k in (a,b,c)], ["needs_review"]*3)
        self.blocked("dependency_needs_review", "member", "claim", revision=self.revisions[1])

    def test_adoption_loss_propagates_withdrawal_paths(self):
        for disposition in ("deferred","rejected"):
            with self.subTest(disposition=disposition):
                if disposition == "rejected":
                    self.setUp()
                self.build()
                a,b,c = self.claims
                result = self.call("integrator", "decide", claim=a, previous=self.decisions[0],
                                   review=self.reviews[0], decision=disposition, rationale="New scoped disposition.")
                affected = self.impacts(result["decision"])
                self.assertEqual(set(affected), {b,c,self.ticket["attempt"]})
                self.assertEqual(affected[c]["data"]["path"], [a,b,c])
                self.assertEqual(self.states()[a]["adoption"], disposition)
                self.assertTrue(self.call("member","heartbeat",**self.ticket)["needs_review"])
                self.blocked("decision_conflict", "integrator", "decide", claim=a, previous=self.decisions[0],
                             review=self.reviews[0], decision="adopted", rationale="Stale decision.")
