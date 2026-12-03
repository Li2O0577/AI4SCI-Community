"""Checker and evidence-gate regression tests, including isolated process execution."""
import subprocess
import signal
import sys
import unittest
from unittest.mock import patch

from research.verification import SOURCE, checker_digest, run_checker


class CheckerTests(unittest.TestCase):
    def execute(self, value):
        return run_checker(value, checker_digest())

    def test_exact_witness_returns_recomputed_measurements(self):
        self.assertEqual(self.execute(b'{"n":0}')["measurements"],
                         {"n": 0, "value": 1, "remainder_mod_2": 1})
        self.assertEqual(self.execute(b'{"n":-8,"claimed_value":57}')["outcome"], "pass")
        large = 10 ** 100
        result = self.execute(('{"n":%d}' % large).encode())
        self.assertEqual(result["measurements"]["value"], large * (large + 1) + 1)

    def test_false_claim_invalid_domain_and_schema(self):
        for raw in (b'{"n":2,"claimed_value":4}', b'{"n":true}', b'{"n":"0"}',
                    b'{"n":0,"n":5}', b'{"n":0.0}', b'{"n":0,"pass":true}', b'{}',
                    b'[]', b'{"n":NaN}', b'not json', b'\xff'):
            with self.subTest(raw=raw):
                self.assertEqual(self.execute(raw)["outcome"], "fail")

    def test_resource_limits_distinguished_from_mathematical_failure(self):
        for raw in (b'{"n":' + b'1' * 257 + b'}', b' ' * 65537):
            self.assertEqual(self.execute(raw)["outcome"], "inconclusive")

    def test_seccomp_terminates_harmless_socket_and_file_open_probes(self):
        # Use the exact installed isolation function. None of these small probes
        # performs a connection or writes to the filesystem.
        prelude = "__name__ = 'trusted_probe'\n" + SOURCE.read_text()
        for operation in ("socket.socket()", "open('/dev/null', 'rb')"):
            result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c",
                                     prelude + "\nimport socket\nisolate()\n" + operation],
                                    capture_output=True, env={}, timeout=4, check=False)
            self.assertEqual(result.returncode, -signal.SIGSYS)

    def test_rule_upgrade_never_silently_substitutes_checker(self):
        with patch("research.verification.subprocess.run") as execute:
            self.assertEqual(run_checker(b'{"n":0}', '0' * 64)["reason"], "pinned_checker_unavailable")
            execute.assert_not_called()

    def test_worker_crash_and_broken_protocol_cannot_pass(self):
        for completed in (subprocess.CompletedProcess([], -9, b'{}'),
                          subprocess.CompletedProcess([], 0, b'not json'),
                          subprocess.CompletedProcess([], 0, b'{}'),
                          subprocess.CompletedProcess([], 0, b'{"outcome":"pass","reason":"ok"}')):
            with patch("research.verification.subprocess.run", return_value=completed):
                self.assertEqual(self.execute(b'{"n":0}')["outcome"], "infra_error")


class ResearchFixture:
    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from research import store
        from research.verification import TARGET
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.store = store
        store.initialize(self.state, "Decision tests")
        store.project_add(self.state, "p")
        self.tokens = {}
        for role in ("member", "reviewer", "integrator", "lead"):
            path = Path(self.tmp.name) / role
            store.grant(self.state, "p", role, role, path, 600)
            self.tokens[role] = path.read_text().strip()
        self.revision = self.call("lead", "publish", task="q", statement=TARGET, title="demo",
                                  acceptance="exact counterexample and scoped semantic review")["revision"]
        self.subject = self.submit()

    def call(self, role, action, **kwargs):
        return self.store.dispatch(self.state, self.tokens[role], "p", action, kwargs, self.store.uid())

    def submit(self):
        ticket = self.call("member", "claim", revision=self.revision)
        result = self.call("member", "submit", **ticket, statement="n=0 refutes the frozen target",
                           scope="integer witness", ai_disclosure="test fixture",
                           files={"witness.json": '{"n":0}', "argument.md": "At zero the value is one."})
        return result["claim"]

    def review(self, claim, report):
        return self.call("reviewer", "review", claim=claim, report=report, scope="fixed target",
                         verdict="support", rationale="Witness and target match.",
                         relationship="Test accounts under one controller.", independence="shared_control")["review"]

    def adopt(self, claim, review, role="integrator"):
        return self.call(role, "decide", claim=claim, review=review, decision="adopted",
                         rationale="Adopt only the counterexample.")["decision"]



class DecisionTests(ResearchFixture, unittest.TestCase):
    def test_self_checks_and_version_mismatches_block_adoption(self):
        report = self.call("member", "check", claim=self.subject)["report"]
        review = self.review(self.subject, report)
        with self.assertRaisesRegex(self.store.Error, "self-check"):
            self.adopt(self.subject, review)
        checked = self.call("reviewer", "check", claim=self.subject)
        self.assertEqual(checked["outcome"], "pass")
        with self.assertRaisesRegex(self.store.Error, "recent"):
            self.adopt(self.subject, review)
        with self.assertRaisesRegex(self.store.Error, "another"):
            self.review(self.submit(), checked["report"])
        independent_review = self.review(self.subject, checked["report"])
        with self.assertRaises(self.store.Error) as denied:
            self.adopt(self.subject, independent_review, "member")
        self.assertEqual(denied.exception.status, 403)
        decision = self.adopt(self.subject, independent_review)
        history = self.call("member", "history")["records"]
        accepted = next(row for row in history if row["id"] == decision)
        self.assertEqual(accepted["data"]["report"], checked["report"])
        self.assertEqual(accepted["data"]["revision"], self.revision)
        with self.assertRaisesRegex(self.store.Error, "previous decision"):
            self.adopt(self.subject, independent_review)

    def test_later_self_check_does_not_supersede_scientific_review(self):
        report = self.call("reviewer", "check", claim=self.subject)["report"]
        review = self.review(self.subject, report)
        author_report = self.call("member", "check", claim=self.subject)["report"]
        self.assertNotEqual(author_report, report)
        decision = self.adopt(self.subject, review)
        self.assertTrue(decision)
