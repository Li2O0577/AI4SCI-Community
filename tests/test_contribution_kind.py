"""Credit for submitted work cannot confer a reviewer role or a verification outcome."""
import tempfile
import unittest
from pathlib import Path

from research import store
from research.checker import TARGET
from research.contributions import declared_kind, kind_for


class ContributionKinds(unittest.TestCase):
    def test_ledger_display_preserves_pr2_synthesis_checker(self):
        from research import workflow
        from research.store import canonical, digest
        plan = {"method": "synthesis-reference-audit/v1"}
        # Projects published under PR #2 have already pinned these exact module bytes.
        module_hash = "050de45fecb4d2239e80a7ed5ffa15b8cc680c3077a4bd1878311481d533c9e5"
        pinned = digest(canonical({"plan": plan, "structural_checker_module_sha256": module_hash}))
        self.assertIsNotNone(workflow.synthesis_engine(plan, pinned))

    def test_route_upgrade_preserves_published_synthesis_digest(self):
        from research import workflow
        from research.store import canonical, digest
        plan = {"method": "synthesis-reference-audit/v1"}
        baseline = "b7c1f2c408e9aac9a62a9e1bcbff24da45ba7015d9f7d53b52ac41f3c3bd67ff"
        pinned = digest(canonical({"plan": plan, "structural_checker_module_sha256": baseline}))
        self.assertEqual(workflow.synthesis_digest(plan), pinned)
        self.assertIsNotNone(workflow.synthesis_engine(plan, pinned))

    def test_legacy_fallback_and_human_proof(self):
        self.assertEqual(kind_for({}, "modular_counterexample"), "counterexample")
        self.assertEqual(kind_for({}, "synthesis"), "synthesis")
        self.assertEqual(declared_kind({"contribution_kind": "proof"}, "synthesis"), {"contribution_kind": "proof"})
        with self.assertRaises(store.Error):
            declared_kind({"contribution_kind": "proof"}, "modular_counterexample")

    def test_reproduction_credit_leaves_mathematical_report_and_decision_empty(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            state = root / "community"
            store.initialize(state, "Simulated project")
            store.project_add(state, "demo")
            tokens = {}
            for role in ("lead", "member"):
                keyfile = root / role
                store.grant(state, "demo", role, role, keyfile, 900)
                tokens[role] = keyfile.read_text().strip()

            def call(role, action, data):
                return store.dispatch(state, tokens[role], "demo", action, data, store.uid())

            revision = call("lead", "publish", {"task":"parity", "title":"Simulation", "demo":True,
                             "statement":TARGET, "acceptance":"One integer witness."})["revision"]
            ticket = call("member", "claim", {"revision":revision})
            body = dict(ticket, statement="Reproduced at zero.", scope="One integer",
                        ai_disclosure="Simulated member", files={"argument.md":"P(0)=1", "witness.json":'{"n":0}'})
            with self.assertRaises(store.Error) as failure:
                call("member", "submit", dict(body, contribution_kind="review"))
            self.assertEqual((failure.exception.status, failure.exception.code), (422, "invalid_workflow_input"))
            result = call("member", "submit", dict(body, contribution_kind="reproduction"))
            records = call("member", "history", {})["records"]
            credit = next(record for record in records if record["id"] == result["contribution"])
            self.assertEqual(credit["data"]["contribution_kind"], "reproduction")
            self.assertEqual(credit["data"]["claim"], result["claim"])
            self.assertFalse(any(r["kind"] in {"review","report","decision"} for r in records))
