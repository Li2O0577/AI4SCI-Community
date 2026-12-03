"""Authorization changes fence live work while preserving sealed evidence."""
import base64
import secrets
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from research import jobs, store, workflow
from tests.test_verification import ResearchFixture


class AuthorityLifecycle(ResearchFixture, unittest.TestCase):
    def grant(self, actor, role):
        path = Path(self.tmp.name) / store.uid()
        store.grant(self.state, "p", actor, role, path, 600)
        self.tokens[actor] = path.read_text().strip()

    def setUp(self):
        super().setUp()
        self.grant("admin", "admin")
        self.grant("next", "member")
        self.grant("worker", "verifier")
        self.rev = self.call("lead", "publish", task="archive", title="Source images",
                             statement="Deposit a source scan", acceptance="Inspect the source",
                             contract={"resources": {"cpu": 1}, "max_bytes": 128, "max_files": 1,
                                       "outputs": [{"path": "scan.bin", "format": "binary"}]})["revision"]
        for actor in ("member", "next"):
            self.call(actor, "resource-profile", tags=[], available={"cpu": 1}, environment="personal device")

    def stage(self, actor):
        ticket = self.call(actor, "claim", revision=self.rev)
        sample = b"image"
        sha = store.digest(sample)
        upload = self.call(actor, "upload-begin", attempt=ticket["attempt"], name="scan.bin",
                           size=len(sample), sha256=sha)["id"]
        self.call(actor, "upload-part", attempt=ticket["attempt"], upload=upload, offset=0, sha256=sha,
                  base64=base64.b64encode(sample).decode())
        return ticket, {"scan.bin": {"upload": upload, "sha256": sha, "size": len(sample)}}

    def counts(self, ticket):
        with store.transaction(self.state) as (db, _):
            return tuple(db.execute("""SELECT a.status,r.state,
                (SELECT count(*) FROM artifact_parts p JOIN artifact_uploads u ON p.upload=u.id WHERE u.attempt=a.id)
                FROM workflow_attempts a JOIN evidence_reservations r ON r.attempt=a.id WHERE a.id=?""",
                                    (ticket["attempt"],)).fetchone())

    def test_revoke_releases_slot_artifacts_and_only_affected_jobs(self):
        ticket, _ = self.stage("member")
        own = self.call("member", "check-queue", claim=self.subject)["job"]
        independent = self.call("reviewer", "check-queue", claim=self.subject)["job"]
        body = {"actor": "member", "previous_role": "member"}
        for _ in range(2):
            store.dispatch(self.state, self.tokens["admin"], "p", "membership-revoke", body, "revoke-once")
        self.assertEqual(self.counts(ticket), ("revoked", "released", 0))
        self.assertEqual(self.call("admin", "check-status", job=own)["reason"], "requester_authority_changed")
        self.assertEqual(self.call("admin", "check-status", job=independent)["state"], "queued")
        self.assertEqual(self.call("admin", "check-budget")["reserved"], 1)
        self.assertGreater(self.call("next", "claim", revision=self.rev)["epoch"], ticket["epoch"])
        for action, body in (("heartbeat", ticket), ("claim", {"revision": self.rev}),
                             ("submit", ticket), ("input-file", ticket)):
            with self.assertRaises(store.Error) as exc:
                self.call("member", action, **body)
            self.assertEqual(exc.exception.status, 401)
        self.assertEqual(self.call("admin", "record", kind="claim", id=self.subject)["actor"], "member")

    def delegate(self, scopes, secret=None):
        token = secret or secrets.token_urlsafe(32)
        self.call("member", "delegate", agent="assistant", token_sha256=store.digest(token.encode()),
                  ttl_seconds=300, scopes=scopes)
        self.tokens["assistant"] = token

    def test_active_rotations_preserve_work_scope_loss_and_role_demotion_fence_it(self):
        scopes = ["claim", "heartbeat", "submit", "upload-begin", "upload-part", "resource-profile", "late"]
        self.delegate(scopes)
        self.call("assistant", "resource-profile", available={"cpu": 1}, environment="shared device")
        ticket, _ = self.stage("assistant")
        first = self.tokens["assistant"]
        self.delegate(scopes)
        replacement = secrets.token_urlsafe(32)
        self.call("member", "credential-renew", token_sha256=store.digest(replacement.encode()))
        self.tokens["member"] = replacement
        self.assertEqual(self.call("assistant", "heartbeat", **ticket)["status"], "running")
        self.assertEqual(self.counts(ticket), ("running", "held", 1))
        with self.assertRaises(store.Error) as retired:
            self.delegate(scopes, first)
        self.assertEqual(retired.exception.code, "credential_in_use")
        self.delegate(["tasks"])
        self.assertEqual(self.counts(ticket), ("revoked", "released", 0))
        self.assertEqual(self.call("member", "coordination")["my_capacity"]["reserved"], {})

        self.delegate(scopes)
        with self.assertRaises(store.Error) as lost:
            self.call("assistant", "late", **ticket)
        self.assertEqual(lost.exception.code, "stale_lease")
        new, _ = self.stage("assistant")
        store.dispatch(self.state, self.tokens["admin"], "p", "membership-role",
                       {"actor": "member", "previous_role": "member", "role": "reviewer"}, store.uid())
        self.assertEqual(self.counts(new), ("revoked", "released", 0))
        with self.assertRaises(store.Error):
            self.call("assistant", "heartbeat", **new)
        store.dispatch(self.state, self.tokens["admin"], "p", "membership-role",
                       {"actor": "member", "previous_role": "reviewer", "role": "member"}, store.uid())
        with self.assertRaises(store.Error):
            self.call("assistant", "heartbeat", **new)
        offer = self.call("lead", "task-offer", revision=self.rev, actor="next", reason="Cover released task")["offer"]
        reassigned = self.call("next", "task-respond", offer=offer, answer="accept")["ticket"]
        self.assertGreater(reassigned["epoch"], new["epoch"])

    def test_failure_rolls_back_authority_slot_and_parts_before_retry(self):
        ticket, _ = self.stage("member")
        def interrupted(*args):
            finish(*args)
            raise RuntimeError("Interrupted before commit")
        finish = workflow.finish
        with patch.object(workflow, "finish", side_effect=interrupted):
            with self.assertRaisesRegex(RuntimeError, "Interrupted"):
                store.revoke(self.state, "p", "member")
        self.assertEqual(self.call("member", "heartbeat", **ticket)["status"], "running")
        self.assertEqual(self.counts(ticket), ("running", "held", 1))
        store.revoke(self.state, "p", "member")
        store.revoke(self.state, "p", "member")
        self.assertEqual(self.counts(ticket), ("revoked", "released", 0))
        events = self.call("admin", "history")["records"]
        ended = [r for r in events if r["kind"] == "attempt_event" and r["data"]["attempt"] == ticket["attempt"]
                 and r["data"]["status"] == "revoked"]
        self.assertEqual(len(ended), 1)

    def test_expired_owner_regrant_cannot_revive_agent_and_expiry_is_swept_by_worker(self):
        scopes = ["claim", "heartbeat", "resource-profile", "upload-begin", "upload-part"]
        self.delegate(scopes)
        self.call("assistant", "resource-profile", available={"cpu": 1}, environment="shared device")
        ticket, _ = self.stage("assistant")
        with store.transaction(self.state) as (db, _):
            db.execute("UPDATE auth.members SET expires=0 WHERE project='p' AND actor='member'")
        self.grant("member", "member")
        self.assertEqual(self.counts(ticket), ("revoked", "released", 0))
        with self.assertRaises(store.Error):
            self.call("assistant", "heartbeat", **ticket)
        ticket, _ = self.stage("member")
        job = self.call("member", "check-queue", claim=self.subject)["job"]
        with store.transaction(self.state) as (db, _):
            db.execute("UPDATE auth.members SET expires=0 WHERE project='p' AND actor='member'")
        self.assertEqual(jobs.take(self.state, "p", self.tokens["worker"])[0], {"job": None})
        self.assertEqual(self.counts(ticket), ("revoked", "released", 0))
        self.assertEqual(self.call("admin", "check-status", job=job)["state"], "failed")

    def test_concurrent_seal_and_revoke_have_one_durable_order(self):
        ticket, files = self.stage("member")
        gate = threading.Barrier(2, timeout=10)
        def submit():
            gate.wait()
            try:
                return self.call("member", "submit", **ticket, files=files, statement="Scan", scope="One image",
                                 ai_disclosure="simulated")
            except store.Error as exc:
                self.assertEqual(exc.status, 401)
        def revoke():
            gate.wait()
            store.revoke(self.state, "p", "member")
        with ThreadPoolExecutor(max_workers=2) as executor:
            submission = executor.submit(submit)
            removal = executor.submit(revoke)
            removal.result()
            result = submission.result()
        if result:
            self.assertEqual(self.call("admin", "record", kind="claim", id=result["claim"])["actor"], "member")
            self.assertEqual(self.counts(ticket), ("completed", "settled", 0))
        else:
            self.assertEqual(self.counts(ticket), ("revoked", "released", 0))

    def test_active_worker_rotation_preserves_fence_and_regrant_requires_fresh_execution(self):
        from research import verification
        job = self.call("reviewer", "check-queue", claim=self.subject)["job"]
        ticket, inputs = jobs.take(self.state, "p", self.tokens["worker"], job)
        result = verification.evaluate(inputs)
        self.grant("worker", "verifier")
        self.assertEqual(jobs.finish(self.state, "p", self.tokens["worker"], ticket, result)["state"], "completed")
        next_job = self.call("reviewer", "check-queue", claim=self.subject)["job"]
        stale, inputs = jobs.take(self.state, "p", self.tokens["worker"], next_job)
        store.revoke(self.state, "p", "worker")
        self.grant("worker", "verifier")
        with self.assertRaises(store.Error) as fenced:
            jobs.finish(self.state, "p", self.tokens["worker"], stale, verification.evaluate(inputs))
        self.assertEqual(fenced.exception.code, "stale_job")
        self.assertEqual(jobs.work_once(self.state, "p", self.tokens["worker"])["state"], "completed")

    def test_old_backup_and_original_secret_cannot_resurrect_revoked_lease(self):
        from research import ops
        original = self.tokens["member"]
        ticket, _ = self.stage("member")
        archive = Path(self.tmp.name) / "snapshot"
        restored = Path(self.tmp.name) / "restored"
        ops.backup(self.state, archive)
        store.revoke(self.state, "p", "member")
        ops.restore(archive, restored, Path((self.state / "authority.path").read_text()))
        self.state = restored
        with self.assertRaises(store.Error):
            self.call("member", "heartbeat", **ticket)
        self.grant("member", "member")
        with self.assertRaises(store.Error) as previous:
            self.call("member", "credential-renew", token_sha256=store.digest(original.encode()))
        self.assertEqual(previous.exception.code, "credential_in_use")
        for action in ("late", "heartbeat"):
            with self.assertRaises(store.Error) as previous:
                self.call("member", action, **ticket)
            self.assertEqual(previous.exception.code, "stale_lease")

    def test_returned_tickets_remain_retired_after_expiry_or_regrant(self):
        from research import client
        from scripts.demo import server
        self.delegate(["claim","release","late"])
        submission = {"files":{"witness.json":"{}","argument.md":"Recorded measurement."},"statement":"Offline observations","scope":"This task","ai_disclosure":"controlled"}
        held = {}
        for name in ("assistant","member"):
            ticket = self.call(name,"claim",revision=self.revision)
            self.call(name,"release",**ticket,reason="Ended before completing the analysis")
            held[name] = ticket
        with store.transaction(self.state) as (db, _):
            db.execute("UPDATE auth.members SET expires=0 WHERE project='p' AND actor='member'")
        self.grant("member","member")
        self.delegate(["claim","release","late"])
        with server(self.state) as url:
            for name,ticket in held.items():
                with self.assertRaises(client.ApiError) as denied:
                    client.call(url,self.tokens[name],"p","late",{**ticket,**submission})
                self.assertEqual(denied.exception.code, "stale_lease")
        with store.transaction(self.state) as (db, _):
            for ticket in held.values():
                self.assertEqual(db.execute("SELECT status FROM workflow_attempts WHERE id=?", (ticket["attempt"],)).fetchone()[0], "cancelled")
                self.assertFalse(db.execute("SELECT 1 FROM records WHERE kind='claim' AND json_extract(data,'$.attempt')=?",(ticket["attempt"],)).fetchone())
        current = self.call("member","claim",revision=self.revision)
        self.call("member","release",**current,reason="Completed offline")
        self.grant("member","member")  # Continuous membership rotation preserves late submission.
        self.assertEqual(self.call("member","late",**current,**submission)["revision"],self.revision)

    def test_rc2_late_tickets_reconcile_historical_authority_boundaries(self):
        old = self.call("member","claim",revision=self.revision)
        self.call("member","release",**old,reason="Offline calculations")
        store.revoke(self.state,"p","member")
        self.grant("member","member")
        eligible = self.call("next","claim",revision=self.revision)
        self.call("next","release",**eligible,reason="Offline calculations")
        with store.transaction(self.state) as (db, _):
            db.execute("DROP TABLE workflow_late_fences")
        data = {"files":{"witness.json":"{}","argument.md":"Original notes."},
                "scope":"One case","statement":"Offline result","ai_disclosure":"controlled"}
        with self.assertRaises(store.Error) as stale:
            self.call("member","late",**old,**data)
        self.assertEqual(stale.exception.code,"stale_lease")
        self.assertEqual(self.call("next","late",**eligible,**data)["revision"],self.revision)

    def test_undelegation_releases_only_that_agent_and_old_secret_stays_retired(self):
        scopes = ["claim", "heartbeat", "submit", "upload-begin", "upload-part", "resource-profile"]
        self.delegate(scopes)
        secret = self.tokens["assistant"]
        self.call("assistant", "resource-profile", available={"cpu": 1}, environment="member device")
        ticket, _ = self.stage("assistant")
        own = self.call("member", "claim", revision=self.revision)
        self.call("member", "undelegate", agent="assistant")
        self.assertEqual(self.call("member", "heartbeat", **own)["status"], "running")
        self.assertEqual(self.counts(ticket), ("revoked", "released", 0))
        with self.assertRaises(store.Error) as retired:
            self.delegate(scopes, secret)
        self.assertEqual(retired.exception.code, "credential_in_use")
        self.delegate(scopes)
        with self.assertRaises(store.Error) as fenced:
            self.call("assistant", "heartbeat", **ticket)
        self.assertEqual(fenced.exception.code, "stale_lease")
