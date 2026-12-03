"""Exercise the SQLite acquisition boundary independently of machine throughput."""
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from research import store
from tests import test_integration as fixtures


class ClaimContentionTests(unittest.TestCase):
    def test_contended_claim_retries_only_admission_and_keeps_one_receipt(self):
        lab = fixtures.SynthesisTests()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        revision = lab.task("source")
        args = (lab.state, lab.tokens["member"], "demo", "claim", {"revision": revision}, "same-request")
        contended = threading.Event()
        attempts = []
        original = store.Connection.execute

        def trace(db, sql, *params):
            if sql == "BEGIN IMMEDIATE":
                attempts.append(sql)
                if len(attempts) == 2:
                    contended.set()
            return original(db, sql, *params)

        # The control file is available, the attached authority has a writer.
        with closing(store.connect(lab.state / "authority.db")) as blocker, ThreadPoolExecutor(1) as pool:
            blocker.execute("BEGIN IMMEDIATE")
            try:
                with patch.object(store.Connection, "execute", trace):
                    request = pool.submit(store.dispatch, *args)
                    self.assertTrue(contended.wait(3))
                    self.assertFalse(request.done())
                    blocker.rollback()
                    ticket = request.result(timeout=5)
            finally:
                blocker.rollback()
        self.assertEqual(store.dispatch(*args), ticket)
        with closing(store.connect(lab.state / "control.db")) as db:
            self.assertEqual(db.execute("SELECT id FROM workflow_attempts").fetchall()[0][0], ticket["attempt"])
            for sql in ("SELECT count(*) FROM workflow_attempts", "SELECT count(*) FROM evidence_reservations",
                        "SELECT count(*) FROM requests WHERE action='claim'",
                        "SELECT count(*) FROM audit WHERE action='request.claim'"):
                self.assertEqual(db.execute(sql).fetchone()[0], 1)

    def test_busy_timeout_restored_after_success_busy_and_nonbusy_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "budget.db"
            path.touch()
            with closing(store.connect(path)) as holder, closing(store.connect(path)) as writer:
                holder.execute("BEGIN IMMEDIATE")
                writer.execute("PRAGMA busy_timeout=100")
                commands = []
                writer.set_trace_callback(commands.append)
                with self.assertRaises(sqlite3.OperationalError) as busy:
                    store._begin_writer(writer)
                self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertFalse(writer.in_transaction)
                self.assertGreater(commands.count("BEGIN IMMEDIATE"), 1)
                self.assertLessEqual(commands.count("BEGIN IMMEDIATE"), 33)
                self.assertEqual(writer.execute("PRAGMA busy_timeout").fetchone()[0], 100)
                holder.rollback()
                store._begin_writer(writer)
                self.assertTrue(writer.in_transaction)
                self.assertEqual(writer.execute("PRAGMA busy_timeout").fetchone()[0], 100)
                commands.clear()
                with self.assertRaises(sqlite3.OperationalError) as nested:
                    store._begin_writer(writer)
                self.assertEqual(nested.exception.sqlite_errorcode, sqlite3.SQLITE_ERROR)
                self.assertEqual(commands.count("BEGIN IMMEDIATE"), 1)
                self.assertTrue(writer.in_transaction)
                self.assertEqual(writer.execute("PRAGMA busy_timeout").fetchone()[0], 100)
