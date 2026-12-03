import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from research import jobs, store
from tests.test_verification import ResearchFixture


class WorkerServiceTests(ResearchFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.directory = Path(self.tmp.name) / "credentials"
        self.directory.mkdir(mode=0o700)
        self.path = self.directory / "worker.token"

    def issue(self, ttl=600, **options):
        from research.worker_service import issue
        return issue(self.state, "p", "worker", self.path, ttl, **options)

    def status(self):
        from research.worker_service import status
        return status(self.state, "p", "worker")

    def test_expiry_live_loop_rotation_and_actual_queued_job(self):
        self.issue(ttl=3)
        first = self.path.read_text().strip()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        proc = subprocess.Popen([sys.executable, "-m", "research.jobs", "--state", str(self.state),
                                 "--project", "p", "--token-file", str(self.path), "--loop"],
                                stdout=subprocess.DEVNULL)
        try:
            def wait(fn, limit=12):
                deadline = time.monotonic() + limit
                while time.monotonic() < deadline:
                    if fn():
                        return
                    self.assertIsNone(proc.poll())
                    time.sleep(0.05)
                self.fail("worker did not reach expected state")
            wait(lambda: self.status()["worker"]["available"])
            self.assertTrue(self.status()["credential"]["renew_soon"])
            wait(lambda: self.status()["credential"]["status"] == "expired")
            job = self.call("reviewer", "check-queue", claim=self.subject)["job"]
            self.assertFalse(self.status()["worker"]["available"])
            self.assertEqual(self.status()["queue"]["queued"], 1)
            self.assertEqual(self.status()["queue"]["activity"], "awaiting_progress")
            # Allow the existing loop to try using the expired credential.
            time.sleep(2.1)
            self.assertIsNone(proc.poll())
            self.assertEqual(self.call("reviewer", "check-budget")["settled"], 0)
            self.issue()
            with self.assertRaises(store.Error) as rejected:
                jobs.take(self.state, "p", first)
            self.assertEqual(rejected.exception.status, 401)
            wait(lambda: self.call("reviewer", "check-status", job=job)["state"] == "completed")
            final = self.status()
            self.assertTrue(final["worker"]["available"])
            self.assertEqual(final["queue"]["activity"], "idle")
            self.assertIsNotNone(final["queue"]["last_completed_at"])
            self.assertEqual(self.call("reviewer", "check-status", job=job)["outcome"], "pass")
            self.assertEqual(self.call("reviewer", "check-budget")["settled"], 1)
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    def test_preexpiry_rotation_revocation_and_explicit_reauthorization(self):
        self.issue()
        first = self.path.read_text().strip()
        jobs.take(self.state, "p", first)
        self.assertTrue(self.status()["worker"]["available"])
        self.issue()
        self.assertFalse(self.status()["worker"]["available"])
        with self.assertRaises(store.Error):
            jobs.take(self.state, "p", first)
        self.store.revoke(self.state, "p", "worker")
        with self.assertRaisesRegex(store.Error, "authorize"):
            self.issue()
        self.issue(authorize=True)
        self.assertEqual(self.status()["credential"]["status"], "valid")

    def test_idle_stalled_and_stale_worker_are_distinct(self):
        self.issue()
        token = self.path.read_text().strip()
        self.assertEqual(self.status()["queue"]["activity"], "idle")
        jobs.take(self.state, "p", token)
        self.call("reviewer", "check-queue", claim=self.subject)
        opened = self.status()
        with patch("time.time", return_value=opened["observed_at"] + 40):
            waiting = self.status()
            self.assertEqual(waiting["credential"]["status"], "valid")
            self.assertFalse(waiting["worker"]["available"])
            self.assertEqual(waiting["queue"]["activity"], "stalled")
            _, inputs = jobs.take(self.state, "p", token)
            self.assertIsNotNone(inputs)
            moving = self.status()
            self.assertTrue(moving["worker"]["available"])
            self.assertEqual(moving["queue"]["activity"], "recent_progress")
            self.assertEqual(moving["queue"]["running"], 1)

    def test_restore_requires_fresh_explicit_operator_grant(self):
        from research import ops
        self.issue()
        token = self.path.read_text().strip()
        jobs.take(self.state, "p", token)
        snapshot = Path(self.tmp.name) / "snapshot"
        authority = Path((self.state / "authority.path").read_text())
        recovered = Path(self.tmp.name) / "recovered"
        ops.backup(self.state, snapshot)
        ops.restore(snapshot, recovered, authority)
        self.state = recovered
        self.assertEqual(self.status()["credential"]["status"], "old_generation")
        with self.assertRaises(store.Error):
            self.issue()
        self.issue(authorize=True)
        with self.assertRaises(store.Error):
            jobs.take(self.state, "p", token)
        self.assertFalse(self.status()["worker"]["available"])
        jobs.take(self.state, "p", self.path.read_text().strip())
        self.assertTrue(self.status()["worker"]["available"])

    def test_atomic_publication_crash_retry_and_role_guard(self):
        from research import worker_service
        self.issue()
        old = self.path.read_bytes()
        with patch.object(worker_service, "_activate", side_effect=OSError("handoff interrupted")):
            with self.assertRaisesRegex(OSError, "handoff interrupted"):
                self.issue()
        self.assertEqual(old, self.path.read_bytes())
        with self.assertRaises(store.Error):
            jobs.take(self.state, "p", old.decode().strip())
        self.assertEqual(self.issue()["operation"], "recovered")
        jobs.take(self.state, "p", self.path.read_text().strip())
        with self.assertRaises(store.Error):
            worker_service.issue(self.state, "p", "reviewer", self.path, 20)
        self.path.unlink()
        original = self.directory / "important"
        original.write_text("original bytes")
        self.path.symlink_to(original)
        with self.assertRaises((OSError, store.Error)):
            self.issue()
        self.assertEqual(original.read_text(), "original bytes")
