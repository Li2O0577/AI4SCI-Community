import concurrent.futures
import unittest
from pathlib import Path

from research import jobs, verification
from tests.test_verification import ResearchFixture


class JobTests(ResearchFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for role in ("admin", "verifier"):
            path = Path(self.tmp.name) / role
            self.store.grant(self.state, "p", role, role, path, 600)
            self.tokens[role] = path.read_text().strip()

    def enqueue(self, claim=None):
        return self.call("reviewer", "check-queue", claim=claim or self.subject)["job"]

    def test_replay_100_and_two_workers(self):
        def enqueue(_):
            return self.store.dispatch(self.state, self.tokens["reviewer"], "p", "check-queue",
                                       {"claim": self.subject}, "one-operation")["job"]
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            ids = set(pool.map(enqueue, range(100)))
        self.assertEqual(len(ids), 1)
        job, = ids
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            workers = [pool.submit(jobs.work_once, self.state, "p", self.tokens["verifier"]) for _ in range(2)]
            replies = [future.result() for future in workers]
        self.assertEqual({r["job"] for r in replies}, {None, job})
        self.assertEqual(self.call("reviewer", "check-status", job=job)["outcome"], "pass")
        self.assertEqual(self.call("admin", "check-budget")["settled"], 1)
        data = self.call("reviewer", "history")["records"]
        self.assertEqual(sum(r["kind"] == "report" for r in data), 1)
        with self.assertRaises(self.store.Error):
            self.call("verifier", "review", claim=self.subject)

    def test_deleted_material_before_finish_fences_the_job_and_preserves_siblings(self):
        revision = self.call("lead","publish",task="files",title="Evidence",statement="Check recording",
                             acceptance="Record present",contract={"storage":"filesystem",
                             "outputs":[{"path":"notes.md","format":"markdown"}]})["revision"]
        lease = self.call("member","claim",revision=revision)
        claim = self.call("member","submit",**lease,statement="Scope confirmed",scope="Sample",
                          ai_disclosure="Fixture",files={"notes.md":"Observation"})["claim"]
        job = self.enqueue(claim)
        healthy = self.enqueue()
        old, prepared = jobs.take(self.state,"p",self.tokens["verifier"],job)
        report = verification.evaluate(prepared)
        material = self.state / "blobs" / "p" / self.store.digest(b"Observation")
        material.unlink()
        result = jobs.finish(self.state,"p",self.tokens["verifier"],old,report)
        self.assertEqual((result["state"],result["reason"]),("failed","evidence_unavailable"))
        self.assertNotIn("report",result)
        material.write_bytes(b"Observation")
        with self.assertRaisesRegex(self.store.Error,"expired"):
            jobs.finish(self.state,"p",self.tokens["verifier"],old,report)
        self.assertEqual(jobs.work_once(self.state,"p",self.tokens["verifier"],healthy)["outcome"],"pass")
        self.assertEqual(self.call("admin","check-budget")["reserved"],0)

    def test_lost_worker_retry_fence_cancel_and_restart_budget(self):
        job = self.enqueue()
        old, old_input = jobs.take(self.state, "p", self.tokens["verifier"], job)
        with self.store.transaction(self.state) as (db, _):
            db.execute("UPDATE verifier_jobs SET deadline=0 WHERE id=?", (job,))
        second, fresh = jobs.take(self.state, "p", self.tokens["verifier"], job)
        self.assertNotEqual(old["fence"], second["fence"])
        with self.assertRaisesRegex(self.store.Error, "expired"):
            jobs.finish(self.state, "p", self.tokens["verifier"], old, verification.evaluate(old_input))
        result = jobs.finish(self.state, "p", self.tokens["verifier"], second, verification.evaluate(fresh))
        self.assertEqual(result["outcome"], "pass")
        budget = self.call("admin", "check-budget")
        self.assertEqual((budget["settled"], budget["reserved"]), (2, 0))
        self.call("admin", "check-budget-set", limit=3)
        queued = self.enqueue()
        with self.assertRaisesRegex(self.store.Error, "No verifier starts"):
            self.enqueue()
        self.call("reviewer", "check-cancel", job=queued)
        live = self.enqueue()
        lease, inputs = jobs.take(self.state, "p", self.tokens["verifier"], live)
        self.call("reviewer", "check-cancel", job=live)
        with self.assertRaisesRegex(self.store.Error, "discard"):
            jobs.finish(self.state, "p", self.tokens["verifier"], lease, verification.evaluate(inputs))
        self.assertEqual(self.call("admin", "check-budget")["settled"], 3)

    def test_worker_cannot_cross_bind_results(self):
        other = self.submit()
        one, two = self.enqueue(), self.enqueue(other)
        _, first_input = jobs.take(self.state, "p", self.tokens["verifier"], one)
        second_ticket, _ = jobs.take(self.state, "p", self.tokens["verifier"], two)
        with self.assertRaises(self.store.Error) as error:
            jobs.finish(self.state, "p", self.tokens["verifier"], second_ticket, verification.evaluate(first_input))
        self.assertEqual(error.exception.code, "job_subject_mismatch")
        self.assertNotIn("report", self.call("reviewer", "check-status", job=two))

    def test_modular_program_with_positive_and_negative_witnesses(self):
        params = {"coefficients": [1, 0, 1], "modulus": 3, "residue": 1}
        self.revision = self.call("lead", "publish", task="polynomial", title="A modular conjecture",
                                  kind="modular_counterexample", parameters=params,
                                  acceptance="Check integer witness; human evaluates scope.")["revision"]
        for n, outcome in ((0, "fail"), (1, "pass"), (-1, "pass")):
            ticket = self.call("member", "claim", revision=self.revision)
            claim = self.call("member", "submit", **ticket, statement="This n violates the congruence.",
                              scope="specified integer", ai_disclosure="scripted test",
                              files={"witness.json": '{"n":%d}' % n, "argument.md": "Compute P at the witness."})["claim"]
            response = self.call("reviewer", "check", claim=claim)
            self.assertEqual(response["outcome"], outcome)
            if outcome == "pass":
                self.adopt(claim, self.review(claim, response["report"]))
        with self.assertRaises(self.store.Error):
            self.call("lead", "publish", task="new", title="Mismatched", kind="modular_counterexample",
                      parameters=params, statement="An unrelated claim.", acceptance="demo")

    def test_quarantine_checker_blocks_promotion_preserves_reports_and_propagates(self):
        report = self.call("reviewer", "check", claim=self.subject)["report"]
        review = self.review(self.subject, report)
        self.adopt(self.subject, review)
        self.call("lead", "suspend-checker", sha256=verification.checker_digest(), reason="Fault drill: suspect rule")
        items = self.call("reviewer", "queue")["items"]
        self.assertEqual(items[0]["disposition"], "needs_review")
        self.assertEqual(items[0]["outcome"], "pass")
        result = self.call("reviewer", "check", claim=self.subject)
        self.assertEqual(result["outcome"], "inconclusive")
        found = next(x for x in self.call("member", "history")["records"] if x["id"] == result["report"])
        self.assertEqual(found["data"]["checks"][0]["outcome"], "skipped")

    def test_old_generation_fences_worker_and_queued_reservation(self):
        from research import ops
        root = Path(self.tmp.name)
        first = self.enqueue()
        ticket, prepared = jobs.take(self.state, "p", self.tokens["verifier"], first)
        second = self.enqueue()
        snapshot = root / "snapshot"
        ops.backup(self.state, snapshot)
        authority = Path((self.state / "authority.path").read_text())
        restored = root / "restored"
        ops.restore(snapshot, restored, authority)
        self.state = restored
        for role in ("admin", "verifier", "reviewer"):
            token = root / ("restored-" + role)
            self.store.grant(restored, "p", role, role, token, 600)
            self.tokens[role] = token.read_text().strip()
        with self.assertRaisesRegex(self.store.Error, "discard"):
            jobs.finish(restored, "p", self.tokens["verifier"], ticket, verification.evaluate(prepared))
        self.assertEqual(self.call("admin", "check-budget")["reserved"], 0)
        self.assertEqual(self.call("admin", "check-budget")["settled"], 1)
        for job in (first, second):
            self.assertEqual(self.call("reviewer", "check-status", job=job)["reason"], "restore_generation_changed")

    def test_post_backup_verifier_charges_survive_rollback(self):
        from research import ops
        root = Path(self.tmp.name)
        snapshot = root / "before-usage"
        ops.backup(self.state, snapshot)
        self.call("admin", "check-budget-set", limit=1)
        result = self.call("reviewer", "check", claim=self.subject)
        authority = Path((self.state / "authority.path").read_text())
        restored = root / "post-usage"
        ops.restore(snapshot, restored, authority)
        self.state = restored
        token = root / "new-reviewer"
        self.store.grant(restored, "p", "reviewer", "reviewer", token, 600)
        self.tokens["reviewer"] = token.read_text().strip()
        budget = self.call("reviewer", "check-budget")
        self.assertEqual((budget["limit"], budget["available"], budget["settled"]), (1,0,1))
        with self.assertRaisesRegex(self.store.Error, "No verifier starts"):
            self.enqueue()
        ledger = self.call("reviewer", "export")["modules"]["jobs"]["start_ledger"]
        self.assertEqual(ledger[0]["job"], result["job"])

    def test_completed_m1_check_replay_never_schedules_a_new_job(self):
        body = {"claim": self.subject}
        result = self.call("reviewer", "check", **body)
        legacy = {key: result[key] for key in ("report", "outcome")}
        with self.store.transaction(self.state) as (db, meta):
            db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)",
                       ("p","reviewer","check","lost-response",meta["generation"],
                        self.store.digest(self.store.canonical(body)), self.store.canonical(legacy).decode()))
            jobs.upgrade_m1(db)
        replay = self.store.dispatch(self.state, self.tokens["reviewer"], "p", "check", body, "lost-response")
        self.assertEqual(replay, legacy)
        self.assertEqual(self.call("reviewer","check-budget")["settled"],1)
        different_op = self.store.dispatch(self.state, self.tokens["reviewer"], "p", "check-queue", body, "lost-response")
        self.assertIn("job", different_op)
