"""Exercise the isolated member CLI and its release journal over HTTP."""
from contextlib import closing
import json
from unittest import TestCase

from research import store
from tests import test_member_runner


class ReleaseRecovery(TestCase):
    def setUp(self):
        self.member = test_member_runner.RunnerHTTP()
        self.addCleanup(self.member.doCleanups)
        self.member.setUp()
        self.member.delegate(["bundle", "claim", "release"])
        self.attempt = self.member.cli("claim", self.member.revision)["attempt"]
        self.pending = self.member.work / "release-request.json"

    def release(self, reason, success=True):
        return self.member.cli("release", "--reason", reason, success=success)

    def assert_once(self, reason):
        with closing(store.connect(self.member.state / "control.db")) as db:
            row = db.execute("SELECT status,reason FROM workflow_attempts WHERE id=?", (self.attempt,)).fetchone()
            self.assertEqual(tuple(row), ("cancelled", reason))
            reservations = db.execute("SELECT state,settled,reserved FROM evidence_reservations WHERE attempt=?",
                                      (self.attempt,)).fetchall()
            self.assertEqual(len(reservations), 1)
            self.assertEqual(tuple(reservations[0])[:2], ("released", 0))
            self.assertGreater(reservations[0]["reserved"], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM records WHERE kind='attempt_event' AND "
                             "json_extract(data,'$.attempt')=? AND json_extract(data,'$.status')='cancelled'",
                             (self.attempt,)).fetchone()[0], 1)
            rows = db.execute("SELECT key,response FROM requests WHERE action='release'").fetchall()
            self.assertEqual(len(rows), 1)
            request = json.loads(self.pending.read_text())
            self.assertEqual(rows[0]["key"], request["key"])
            return json.loads(rows[0]["response"])

    def check_correction(self, reason, expected_status, expected_code):
        before = self.member.database_state()
        error = self.release(reason, success=False)
        self.assertEqual((error["http"], error["code"]), (expected_status, expected_code))
        self.assertEqual(self.member.database_state(), before)
        result = self.release("Other pressing work")
        self.assertEqual(result, self.assert_once("Other pressing work"))
        archives = list(self.member.work.glob("release-rejected-*.json"))
        self.assertEqual(len(archives), 1)
        archive = json.loads(archives[0].read_text())
        self.assertEqual(archive["body"], {**json.loads((self.member.work / "ticket.json").read_text()),
                                          "reason": reason})
        self.assertEqual(archive["rejection"], error)
        self.assertNotEqual(archive["key"], json.loads(self.pending.read_text())["key"])

    def test_empty_reason_then_correct_and_release(self):
        self.check_correction("", 422, "invalid_workflow_input")

    def test_metadata_rejection_then_correct_and_release(self):
        self.check_correction("字"*12000, 413, "metadata_too_large")

    def test_lost_release_response_replays_original_receipt_once(self):
        handler = self.member.http.RequestHandlerClass

        class DropReleaseReply(handler):
            def reply(self, status, data, *args):
                if self.path.endswith("/release") and status == 200:
                    self.close_connection = True
                    return
                return super().reply(status, data, *args)

        self.member.http.RequestHandlerClass = DropReleaseReply
        try:
            self.release("Needs a different method", success=False)
        finally:
            self.member.http.RequestHandlerClass = handler
        frozen = self.pending.read_bytes()
        expected = self.assert_once("Needs a different method")
        after_commit = self.member.database_state()
        self.assertIn("Frozen release request differs", self.release("Changed reason", success=False)["error"])
        self.assertFalse((self.member.work / "release-receipt.json").exists())
        self.assertEqual(self.release("Needs a different method"), expected)
        self.assertEqual(self.release("Needs a different method"), expected)
        self.assertEqual(self.member.database_state(), after_commit)
        self.assertEqual(self.pending.read_bytes(), frozen)
        self.assertEqual(list(self.member.work.glob("release-rejected-*.json")), [])

    def test_unrecognized_rejection_stays_frozen(self):
        handler = self.member.http.RequestHandlerClass

        class ProxyReply(handler):
            def do_POST(self):
                if self.path.endswith("/release"):
                    self.reply(422, {"error": "intermediary_error", "message": "Unable to confirm"})
                    return
                return super().do_POST()

        self.member.http.RequestHandlerClass = ProxyReply
        try:
            error = self.release("Original reason", success=False)
        finally:
            self.member.http.RequestHandlerClass = handler
        self.assertEqual((error["http"], error["code"]), (422, "intermediary_error"))
        frozen = self.pending.read_bytes()
        self.assertIn("Frozen release request differs", self.release("Other reason", success=False)["error"])
        self.assertEqual(self.pending.read_bytes(), frozen)
        self.assertEqual(self.release("Original reason"), self.assert_once("Original reason"))
        self.assertEqual(list(self.member.work.glob("release-rejected-*.json")), [])
