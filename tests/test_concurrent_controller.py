"""Independent controller processes, real project credentials, HTTP and durable receipts."""
import json
import subprocess
import sys
import time
import unittest

from research import jobs, service_registry, store, validation_executor
from tests import test_validation_pool


class ConcurrentControllerTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_validation_pool.ValidationPoolTest("test_one_network_controller_runs_two_distinct_rules_offline")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        with store.transaction(f.state) as (db, meta):
            spec = json.loads(db.execute("SELECT spec FROM auth.community_services WHERE id='north'").fetchone()[0])
            service_registry.save(db, meta, "test-operator", {**spec, "previous": 1, "resources": {"cpu": 2}})
        f.grant("north", "q")
        self.spool = f.root / "spool"
        self.exchange = f.root / "exchange"
        self.projects = f.root / "projects.json"
        self.projects.write_text(json.dumps({p: p + "-north.token" for p in ("p", "q")}))
        self.process = None
        self.addCleanup(self.stop)

    def start(self, capacity):
        f = self.fixture
        self.process = subprocess.Popen(
            [sys.executable, "-m", "research.validation_controller", "--url", f.url,
             "--projects-file", str(self.projects), "--spool", str(self.spool), "--exchange", str(self.exchange),
             "--rules-dir", str(f.rules_dir), "--loop", "--interval", "1", "--concurrency", str(capacity)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def stop(self):
        if self.process is not None:
            self.process.terminate()
            self.process.wait(5)
            self.process = None

    def wait_for(self, condition):
        end = time.monotonic() + 12
        while time.monotonic() < end:
            self.assertIsNone(self.process.poll(), "controller exited")
            result = condition()
            if result:
                return result
            time.sleep(.05)
        self.fail("controller did not reach expected state")

    def staged(self):
        return {json.loads((p / "request.json").read_bytes())["project"]: p
                for p in validation_executor.published_folders(self.exchange)}

    def test_two_pending_receipts_survive_process_restart(self):
        f = self.fixture
        checks = {p: f.check(p, ("length",))[1] for p in ("p", "q")}
        self.start(2)
        self.wait_for(lambda: len(self.staged()) == 2)
        self.stop()
        bound = list(self.spool.glob("runs/*/*/receipt.json"))
        self.assertEqual(len(bound), 2)
        runs = {p.parent.parent.name: (p.parent / "run").read_text() for p in bound}
        self.assertEqual(len(set(runs.values())), 2)
        environments = f.root / "toolchains.json"
        environments.write_text(json.dumps({"observatory-2": sys.executable}))
        subprocess.run([sys.executable, "-m", "research.validation_executor", "--exchange", str(self.exchange),
                        "--rules-dir", str(f.rules_dir), "--concurrency", "2",
                        "--environment-map", str(environments)], check=True, timeout=10)
        # Resume all older receipts even when restarting with a lower admission limit.
        self.start(1)
        for p, job in checks.items():
            def finished():
                check = f.http("reviewer", "check-status", p, job=job)["services"][0]
                return check if check["outcome"] else None
            observed = self.wait_for(finished)
            self.assertEqual(observed["outcome"], "pass", observed)
            completed = jobs.work_once(f.state, p, f.credentials[p, "north"], job)
            self.assertEqual(completed["outcome"], "pass")
            report = f.http("reviewer", "record", p, kind="report", id=completed["report"])["data"]
            check = report["checks"][1]
            self.assertEqual(check["execution_record"]["run"], runs[p])
            runtime = check["environment"]["executor"]
            self.assertEqual(runtime["environment"], "observatory-2")
            self.assertIn(runtime["isolation"], ("landlock", "bubblewrap"))
            self.assertLessEqual(runtime["started_at"], runtime["finished_at"])
        self.assertFalse(list(self.exchange.glob("*/request.json")))
        self.assertFalse(list(self.spool.glob("runs/*/*/sealed-result.json")))

    def test_revoked_project_does_not_hold_single_local_slot(self):
        f = self.fixture
        f.check("p", ("length",))
        _, other = f.check("q", ("length",))
        self.start(1)
        staged = self.wait_for(lambda: self.staged().get("p"))
        store.revoke(f.state, "p", "north")
        next_job = self.wait_for(lambda: self.staged().get("q"))
        self.assertFalse(staged.exists())
        self.assertEqual(len(list(self.spool.glob("runs/p/*/receipt.json"))), 1)
        validation_executor.execute_one(next_job, rules_dir=f.rules_dir)
        self.wait_for(lambda: f.http("reviewer", "check-status", "q", job=other)["services"][0]["outcome"] == "pass")
