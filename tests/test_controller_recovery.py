"""Corrupt private volumes, ambiguous results and explicit retry recovery."""
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from research import controller_recovery as recovery, store, validation_controller as controller
from research import validation_executor as executor
from scripts import validation_container
from tests import test_concurrent_controller, test_validation_service


def interrupt_controller():
    """Child process only. Die immediately before or after one real durable boundary."""
    phase = sys.argv.pop(1)

    def around(point, operation, *args):
        if phase == point + "-before":
            os._exit(87)
        result = operation(*args)
        if phase == point + "-after":
            os._exit(87)
        return result

    write, call, rename = controller.ci_service.write, controller.client.call, Path.rename
    controller.ci_service.write = lambda path, data: around(path.name, write, path, data)
    controller.client.call = lambda *args: around(args[3], call, *args)

    def move(path, target):
        point = "publish" if path.name == "slot" else "retire" if target.parent.name == "cleanup" else "move"
        return around(point, rename, path, target)

    Path.rename = move
    controller.main()


class RecoveryProtocolTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_validation_service.ServiceTest("test_two_ci_controllers_fetch_compute_and_finish")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_abrupt_death_replays_each_durable_controller_boundary(self):
        f = self.fixture
        args = f.independent_controller()
        work = args.spool / "active"
        phases = ["run-before", "run-after", "route.json-after", "validation-take-before", "validation-take-after",
                  "binding.json-after", "receipt.json-after", "validation-file-after", "data.json-after",
                  "total.txt-after", "prepared-after", "request.json-after", "publish-after"]
        finish_phases = ["sealed-result.json-before", "sealed-result.json-after", "validation-finish-before",
                         "validation-finish-after", "retire-before", "retire-after"]
        command = [sys.executable, "-c", "from tests.test_controller_recovery import interrupt_controller; interrupt_controller()"]
        for number, phase in enumerate(phases + finish_phases, 1):
            with self.subTest(phase=phase):
                _, job = f.begin(6, ("other-lab",))
                if phase in finish_phases:
                    staged = controller.cycle(args)
                    executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
                child = subprocess.run([*command, phase, "--url", f.url, "--project","p", "--rule", str(f.rule),
                                        "--spool", str(args.spool), "--token-file", str(args.token_file), "--loop",
                                        "--exchange", str(args.exchange)], capture_output=True, timeout=10)
                self.assertEqual(child.returncode, 87, child.stderr)
                original_run = f.http("reviewer","check-status",job=job)["services"][0]["run"]
                if work.exists():
                    replay = controller.cycle(args)
                    if replay["status"] == "awaiting_executor":
                        folder = args.exchange / replay["request_sha256"]
                        if not (folder / "result.json").exists():
                            executor.execute_one(folder, f.rule)
                        replay = controller.cycle(args)
                    self.assertEqual(replay["outcome"], "pass")
                executor.reap_retired(args.spool / "cleanup")
                check = f.http("reviewer","check-status",job=job)["services"][0]
                self.assertEqual(check["outcome"], "pass")
                if original_run:
                    self.assertEqual(check["run"], original_run)
                self.assertFalse(work.exists())
                self.assertFalse(executor.published_folders(args.exchange))
                with store.transaction(f.state) as (db, _):
                    for action in ("validation-take", "validation-finish"):
                        accepted = db.execute("SELECT count(*) FROM requests WHERE action=?", (action,)).fetchone()[0]
                        self.assertEqual(accepted, number)

    def test_corrupt_admitted_receipt_finishes_once_and_releases_original_slot(self):
        f = self.fixture
        args = f.independent_controller()
        _, job = f.begin(6, ("other-lab",))
        first = controller.cycle(args)
        work = args.spool / "active"
        (work / "receipt.json").write_bytes(b'{')
        (work / "run").unlink()
        result = controller.cycle(args)
        self.assertEqual((result["outcome"], result["run"]), ("infra_error", first["run"]))
        check = f.http("reviewer", "check-status", job=job)["services"][0]
        self.assertEqual(check["outcome"], "infra_error")
        self.assertFalse(work.exists())
        self.assertFalse((args.exchange / first["request_sha256"]).exists())
        with store.transaction(f.state) as (db, _):
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='validation-finish'").fetchone()[0],1)

    @unittest.skipIf(os.geteuid() == 0, "Unix owner permissions require an unprivileged process")
    def test_temporarily_unreadable_records_preserve_the_original_calculation(self):
        f = self.fixture
        args = f.independent_controller()
        _, job = f.begin(6, ("other-lab",))
        staged = controller.cycle(args)
        work = args.spool / "active"
        private = work / "receipt.json"
        private.chmod(0)
        try:
            self.assertTrue(controller.attempt(args,"p",args.token_file,work)["unavailable"])
        finally:
            private.chmod(0o600)
        ledger = args.exchange / ".executor-recovery"
        ledger.mkdir(mode=0)
        try:
            self.assertEqual(controller.cycle(args)["status"], "awaiting_executor")
        finally:
            ledger.chmod(0o700)
        executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
        actual = controller.ci_service.perform
        def offline(scope, **kwargs):
            if scope.command == "finish":
                raise OSError("Offline before publication")
            return actual(scope, **kwargs)
        with patch.object(controller.ci_service, "perform", side_effect=offline), self.assertRaises(OSError):
            controller.cycle(args)
        sealed = work / "sealed-result.json"
        sealed.chmod(0)
        try:
            self.assertTrue(controller.attempt(args,"p",args.token_file,work)["unavailable"])
            self.assertIsNone(f.http("reviewer","check-status",job=job)["services"][0]["outcome"])
        finally:
            sealed.chmod(0o600)
        self.assertEqual(controller.cycle(args)["outcome"], "pass")
        self.assertEqual(f.http("reviewer","check-status",job=job)["services"][0]["run"], staged["run"])

    def test_lost_finish_reply_replays_without_its_receipt(self):
        f = self.fixture
        args = f.independent_controller()
        _, job = f.begin(6, ("other-lab",))
        staged = controller.cycle(args)
        executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
        real = f.service.RequestHandlerClass
        class Drop(real):
            def reply(self, status, data, *rest):
                if self.path.endswith("/validation-finish") and status == 200:
                    self.close_connection = True
                    return
                return super().reply(status, data, *rest)
        f.service.RequestHandlerClass = Drop
        try:
            with self.assertRaises(OSError):
                controller.cycle(args)
        finally:
            f.service.RequestHandlerClass = real
        work = args.spool / "active"
        (work / "receipt.json").unlink()
        (work / "run").unlink()
        result = controller.cycle(args)
        self.assertEqual((result["outcome"],result["run"]),("pass",staged["run"]))
        self.assertEqual(f.http("reviewer","check-status",job=job)["services"][0]["outcome"],"pass")
        with store.transaction(f.state) as (db, _):
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='validation-finish'").fetchone()[0],1)

    def test_invalid_seal_releases_current_service_without_replacing_prior_success(self):
        f = self.fixture
        args = f.independent_controller()
        work = args.spool / "active"
        for accepted in (False, True):
            _,job = f.begin(6, ("other-lab",))
            staged = controller.cycle(args)
            if accepted:
                executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
                with patch.object(controller, "cleanup", side_effect=OSError("interrupt after commit")):
                    with self.assertRaises(OSError):
                        controller.cycle(args)
            (work / "sealed-result.json").write_bytes(b"{")
            decision = controller.cycle(args)
            self.assertTrue(decision["terminal"])
            self.assertEqual(decision["server_disposition"], "earlier_finish_retained" if accepted else "infra_error")
            check=f.http("reviewer", "check-status", job=job)["services"][0]
            self.assertEqual(check["outcome"], "pass" if accepted else "infra_error")
            self.assertEqual((work / "sealed-result.json").read_bytes(), b"{")
            controller.cleanup(args,work)
        with store.transaction(f.state) as (db,_):
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='validation-finish'").fetchone()[0],2)

    def test_checksum_is_mandatory_on_bound_seals_and_old_rc2_seals_still_finish(self):
        f = self.fixture
        args = f.independent_controller()
        work = args.spool / "active"
        for legacy in (True, False):
            with self.subTest(legacy=legacy):
                _, job = f.begin(6, ("other-lab",))
                staged = controller.cycle(args)
                executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
                child = subprocess.run([sys.executable, "-c",
                                        "from tests.test_controller_recovery import interrupt_controller; interrupt_controller()",
                                        "sealed-result.json-after", "--url", f.url, "--project", "p", "--rule", str(f.rule),
                                        "--spool", str(args.spool), "--token-file", str(args.token_file),
                                        "--loop", "--exchange", str(args.exchange)], capture_output=True, timeout=10)
                self.assertEqual(child.returncode, 87, child.stderr)
                frozen = work / "sealed-result.json"
                report = json.loads(frozen.read_bytes())
                del report["result_sha256"]
                frozen.write_bytes(store.canonical(report))
                if legacy:
                    (work / "binding.json").unlink()
                controller.cycle(args)
                self.assertEqual(f.http("reviewer","check-status",job=job)["services"][0]["outcome"],
                                 "pass" if legacy else "infra_error")
                if not legacy:
                    self.assertTrue(frozen.exists())
                    controller.cleanup(args,work)

    def test_rc2_work_recovers_corrupt_receipt_using_original_admission(self):
        f = self.fixture
        args = f.independent_controller()
        _, job = f.begin(6, ("other-lab",))
        staged = controller.cycle(args)
        work = args.spool / "active"
        (work / "binding.json").unlink()
        (work / "receipt.json").write_bytes(b"{")
        executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
        result = controller.cycle(args)
        self.assertEqual((result["run"],result["outcome"]),(staged["run"],"pass"))
        self.assertEqual(f.http("reviewer","check-status",job=job)["services"][0]["outcome"],"pass")

    def test_network_failure_budget_survives_restart_and_operator_resumes_original_finish(self):
        f = self.fixture
        args = f.independent_controller()
        _, job = f.begin(6, ("other-lab",))
        staged = controller.cycle(args)
        executor.execute_one(args.exchange / staged["request_sha256"], f.rule)
        requests = []
        original = f.service.RequestHandlerClass
        class Unavailable(original):
            def do_POST(self):
                if self.path.endswith("/validation-finish"):
                    requests.append(time.monotonic())
                    return self.reply(503,{"error":"service_unavailable","message":"Test interruption"})
                return super().do_POST()
        f.service.RequestHandlerClass = Unavailable
        command = [sys.executable, "-m", "research.validation_controller", "--url", f.url,
                   "--token-file",str(args.token_file),"--project","p","--rule",str(f.rule),
                   "--spool",str(args.spool),"--exchange",str(args.exchange),"--loop"]
        ledger = recovery.state_file(args.spool,args.spool/"active")
        def wait_for(check, seconds):
            end = time.monotonic()+seconds
            while time.monotonic()<end:
                if check():
                    return
                time.sleep(.03)
            self.fail("Controller did not reach the expected durable state")
        def start():
            return subprocess.Popen(command,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        def stop(proc):
            proc.terminate()
            proc.wait(5)
        proc = start()
        try:
            wait_for(lambda: (recovery.state(ledger) or {}).get("failures")==2,8)
        finally:
            stop(proc)
        proc = start()
        try:
            wait_for(lambda: (recovery.state(ledger) or {}).get("failures")==recovery.MAX_FAILURES,25)
            self.assertEqual(len(requests),recovery.MAX_FAILURES)
            self.assertTrue((args.spool/"active"/"sealed-result.json").is_file())
            self.assertFalse((args.exchange/staged["request_sha256"]).exists())
            self.assertTrue(all(b-a >= .9 for a,b in zip(requests,requests[1:])))
        finally:
            stop(proc)
            f.service.RequestHandlerClass = original
        recovery.main(["--spool",str(args.spool),"resume","active"])
        proc = start()
        try:
            wait_for(lambda: f.http("reviewer","check-status",job=job)["services"][0]["outcome"]=="pass",8)
        finally:
            stop(proc)
        with store.transaction(f.state) as (db,_):
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='validation-finish'").fetchone()[0],1)

    def test_inline_rechecks_input_digest_and_excludes_extra_files(self):
        f = self.fixture
        args = f.independent_controller()
        _, job = f.begin(6, ("other-lab",))
        controller.cycle(args)
        args.exchange = None
        inputs = args.spool / "active" / "inputs"
        (inputs / "total.txt").write_text("7")
        self.assertEqual(controller.cycle(args)["outcome"],"infra_error")
        self.assertEqual(f.http("reviewer","check-status",job=job)["services"][0]["outcome"],"infra_error")
        args.exchange = f.root / "exchange2"
        args.exchange.mkdir()
        f.begin(6, ("other-lab",))
        controller.cycle(args)
        args.exchange = None
        (inputs / "unlisted.txt").write_text("unlisted")
        real = executor.execute
        def inspect(rule, directory, *pos):
            self.assertEqual({p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()},
                             {"total.txt", "lab/data.json"})
            return real(rule,directory,*pos)
        with patch.object(executor,"execute",side_effect=inspect):
            self.assertEqual(controller.cycle(args)["outcome"],"pass")

    def test_ci_container_uses_only_manifest_files(self):
        f = self.fixture
        args = f.independent_controller()
        f.begin(6, ("other-lab",))
        controller.cycle(args)
        work = args.spool / "active"
        (work / "inputs" / "unlisted.txt").write_text("extra")
        def inspect(directory, *unused):
            self.assertFalse((directory / "unlisted.txt").exists())
            self.assertEqual((directory / "total.txt").read_text(), "6")
            return {"outcome":"pass"}
        with patch("sys.argv",["container","--receipt",str(work/"receipt.json"),"--rule",str(f.rule),
                               "--inputs",str(work/"inputs")]), patch.object(validation_container,"execute",side_effect=inspect) as run:
            validation_container.main()
            run.assert_called_once()


class PoolRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_concurrent_controller.ConcurrentControllerTest("test_two_pending_receipts_survive_process_restart")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def finish_healthy_project(self):
        case = self.fixture
        _, job = case.fixture.check("q", ("length",))
        case.start(1)
        folder = case.wait_for(lambda: case.staged().get("q"))
        executor.execute_one(folder, rules_dir=case.fixture.rules_dir)
        case.wait_for(lambda: case.fixture.http("reviewer","check-status","q",job=job)["services"][0]["outcome"]=="pass")

    @unittest.skipIf(os.geteuid() == 0, "Unix owner permissions require an unprivileged process")
    def test_unreadable_attempt_blocks_only_its_project(self):
        case = self.fixture
        path = case.spool / "runs" / "p" / store.uid()
        path.mkdir(parents=True)
        path.chmod(0)
        self.addCleanup(path.chmod, 0o700)
        self.finish_healthy_project()
        self.assertTrue(recovery.state(recovery.state_file(case.spool,path))["blocked"])
        self.assertEqual(list(path.parent.iterdir()), [path])

    @unittest.skipIf(os.geteuid() == 0, "Unix owner permissions require an unprivileged process")
    def test_unbound_legacy_survives_read_only_ledger_with_healthy_sibling(self):
        case = self.fixture
        legacy = case.spool / "active"
        legacy.mkdir(parents=True)
        route = legacy / "route.json"
        route.write_bytes(b"{")
        ledger = case.spool / "recovery"
        ledger.mkdir(mode=0o500)
        self.addCleanup(ledger.chmod, 0o700)
        self.finish_healthy_project()
        self.assertEqual(route.read_bytes(), b"{")
        self.assertFalse(list(ledger.iterdir()))

    @unittest.skipIf(os.geteuid() == 0, "Unix owner permissions require an unprivileged process")
    def test_unwritable_spool_stops_unknown_admissions_until_repaired(self):
        case = self.fixture
        f = case.fixture
        _, job = f.check("q", ("length",))
        case.spool.mkdir()
        (case.spool / "controller.lock").touch()
        case.spool.chmod(0o500)
        self.addCleanup(case.spool.chmod, 0o700)
        with tempfile.TemporaryFile() as log:
            proc = subprocess.Popen([sys.executable,"-m","research.validation_controller","--url",f.url,
                                     "--projects-file",str(case.projects),"--spool",str(case.spool),"--loop",
                                     "--exchange",str(case.exchange),"--rules-dir",str(f.rules_dir)],
                                    stdout=log, stderr=log)
            case.process = proc
            def diagnostics():
                lines = os.pread(log.fileno(),8192,0).splitlines()
                return [json.loads(line) for line in lines]
            case.wait_for(lambda: len(diagnostics()) == 2)
            time.sleep(1.2)
            self.assertIsNone(proc.poll())
            self.assertEqual({(v["project"],v["error"],v["blocked"]) for v in diagnostics()},
                             {(p,"recovery_storage_unavailable",True) for p in ("p","q")})
            self.assertEqual(len(diagnostics()),2)
            self.assertFalse(f.http("reviewer","check-status","q",job=job)["services"][0]["run"])
            case.stop()
        case.spool.chmod(0o700)
        case.start(1)
        folder = case.wait_for(lambda: case.staged().get("q"))
        executor.execute_one(folder, rules_dir=f.rules_dir)
        case.wait_for(lambda: f.http("reviewer","check-status","q",job=job)["services"][0]["outcome"]=="pass")

    def test_retired_read_only_subtree_does_not_disable_shared_controller(self):
        case = self.fixture
        f = case.fixture
        retired = case.spool / "cleanup" / store.uid() / "retained"
        retired.mkdir(parents=True)
        (retired / "receipt").write_text("operator cleanup needed")
        retired.chmod(0o500)
        self.addCleanup(lambda: retired.chmod(0o700) if retired.exists() else None)
        _, job = f.check("q",("length",))
        case.start(1)
        check = case.wait_for(lambda: case.staged().get("q"))
        executor.execute_one(check,rules_dir=f.rules_dir)
        case.wait_for(lambda: f.http("reviewer","check-status","q",job=job)["services"][0]["outcome"]=="pass")
        if os.geteuid()!=0:
            self.assertTrue((retired / "receipt").exists())

    def test_unbound_legacy_and_partial_pool_directory_do_not_block_healthy_project(self):
        case = self.fixture
        f = case.fixture
        bad = case.spool / "active"
        bad.mkdir(parents=True)
        (bad / "route.json").write_text("{")
        partial = case.spool / "runs" / "p" / store.uid()
        partial.mkdir(parents=True)
        (partial / "route.json").write_text(json.dumps({"url":f.url, "project":"p", "provider":"independent"}))
        (partial / "prepared").write_text("damaged")
        _, job = f.check("q",("length",))
        case.start(1)
        check = case.wait_for(lambda: case.staged().get("q"))
        executor.execute_one(check,rules_dir=f.rules_dir)
        case.wait_for(lambda: f.http("reviewer","check-status","q",job=job)["services"][0]["outcome"] == "pass")
        case.stop()
        self.assertFalse((partial / "run").exists())
        for path in (bad,partial):
            record = recovery.state(recovery.state_file(case.spool,path))
            self.assertEqual(record["failures"],recovery.MAX_FAILURES)
        # The operator can restore the route/run under the original identity and
        # clear only the repaired attempt. Other evidence and ledgers survive.
        recovery.main(["--spool",str(case.spool),"resume",recovery.key(case.spool,partial)])
        self.assertIsNone(recovery.state(recovery.state_file(case.spool,partial)))
        self.assertIsNotNone(recovery.state(recovery.state_file(case.spool,bad)))


class RecoveryStorageTests(unittest.TestCase):
    def test_resume_reconciles_an_interruption_after_forgetting_only_its_retry_budget(self):
        from io import StringIO
        with tempfile.TemporaryDirectory() as temp:
            spool = Path(temp)
            work = spool / "runs" / "project" / store.uid()
            work.mkdir(parents=True)
            (work / "run").write_text(work.name)
            sibling = spool / "active"
            sibling.mkdir()
            path = recovery.state_file(spool,work)
            other = recovery.state_file(spool,sibling)
            for ledger in (path,other):
                recovery.failure(ledger,None,"volume_unavailable",interval=1,terminal=True)
            command = ["--spool",str(spool),"resume",recovery.key(spool,work)]
            with patch.object(controller.ci_service,"sync_directory",side_effect=OSError), self.assertRaises(OSError):
                recovery.main(command)
            output = StringIO()
            with patch("sys.stdout",output):
                recovery.main(command)
            self.assertEqual(json.loads(output.getvalue())["status"],"already_eligible")
            self.assertIsNone(recovery.state(path))
            self.assertEqual(recovery.state(other)["failures"],recovery.MAX_FAILURES)
            self.assertEqual((work / "run").read_text(),work.name)

    @unittest.skipIf(os.geteuid() == 0, "Unix owner permissions require an unprivileged process")
    def test_executor_stops_unreadable_global_scan_with_broken_log(self):
        from threading import Event
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            root.chmod(0o100)
            stop = Event()
            clock = 0

            def tick(interval):
                nonlocal clock
                clock += interval
                if clock > 120:
                    stop.set()

            try:
                with patch.object(executor,"published_folders",wraps=executor.published_folders) as scan, \
                     patch.object(stop,"wait",side_effect=tick), patch("time.monotonic", side_effect=lambda: clock), \
                     patch("sys.stderr.write", side_effect=BrokenPipeError):
                    args = SimpleNamespace(exchange=root,concurrency=1,loop=True,interval=1)
                    executor.supervise(args, stop)
                    self.assertEqual(scan.call_count,recovery.MAX_FAILURES)
            finally:
                root.chmod(0o700)

    def test_retry_deadline_and_terminal_budget_survive_process_restart(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "record.json"
            with patch("time.time",return_value=1000):
                deadlines = []
                for n in range(recovery.MAX_FAILURES):
                    record = recovery.failure(path,recovery.state(path),"unavailable",interval=1,blocked=True)
                    deadlines.append(record["next_at"])
                    self.assertEqual(record["failures"],n+1)
            self.assertEqual(deadlines,[1001,1002,1004,1008,1016])
            updated = {**recovery.state(path), "operator_note": "private diagnostic content"}
            path.write_text(json.dumps(updated))
            self.assertNotIn("operator_note",recovery.state(path))
            path.write_text(json.dumps({**updated, "error":"sensitive free text"}))
            self.assertEqual(recovery.state(path)["error"],"invalid_retry_ledger")
            path.write_text("{")
            self.assertEqual(recovery.state(path)["failures"],recovery.MAX_FAILURES)

    def test_special_rule_and_credential_files_fail_without_blocking_siblings(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            pipe=root/"pipe"
            os.mkfifo(pipe)
            with self.assertRaises(ValueError):
                executor.read_small(pipe, 16384, follow=True)
            with self.assertRaises((OSError,ValueError)):
                with controller.ci_service.lock_file(pipe):
                    self.fail("Unexpected nonregular lock")
            with self.assertRaises(controller.ci_service.CredentialUnavailable):
                controller.ci_service.perform(SimpleNamespace(run_id="run",token_file=pipe))
            runs=root/"runs"; runs.mkdir()
            (runs/"broken").write_text("incomplete")
            good=runs/"good"/store.uid()
            good.mkdir(parents=True)
            unavailable=set()
            self.assertEqual(list(recovery.attempts(root,unavailable)),[good])
            self.assertEqual(unavailable,{"broken"})
            ledger=root/"retry.json"
            ledger.write_text('{"next_at":'+('9'*400)+',"failures":1,"blocked":false}')
            self.assertEqual(recovery.state(ledger)["failures"],recovery.MAX_FAILURES)

    def test_unreadable_executor_input_and_old_tmp_leave_healthy_job_runnable(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            work=root/".executor-work"/"old"/"retained"
            work.mkdir(parents=True)
            (work/"receipt").write_text("old")
            work.chmod(0o500)
            failed=root/("0"*64)
            failed.mkdir()
            failed.chmod(0)
            rule=root/"rule.py"
            rule.write_text("print('{}')")
            request={"service":{"rule_sha256":store.digest(rule.read_bytes()),"timeout_seconds":5},"files":{}}
            good=executor.stage(root,{"request":request,"request_sha256":store.digest(store.canonical(request))},root)
            try:
                run=subprocess.run([sys.executable,"-m","research.validation_executor","--exchange",str(root),
                                    "--rule",str(rule),"--concurrency","1"],capture_output=True,timeout=8)
                self.assertTrue((good/"result.json").is_file(),run.stderr)
                if os.geteuid()!=0:
                    self.assertNotEqual(run.returncode,0)
                    self.assertTrue((work/"receipt").exists())
                    self.assertIsNotNone(recovery.state(root/".executor-recovery"/(failed.name+".json")))
            finally:
                failed.chmod(0o700)
                if work.exists():
                    work.chmod(0o700)

    def test_exhausted_executor_failure_does_not_retry_after_restart(self):
        from threading import Event
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            failed = root / ("a"*64)
            other = root / ("b"*64)
            failed.mkdir()
            other.mkdir()
            ledger = root / ".executor-recovery" / (failed.name+".json")
            recovery.failure(ledger,None,"storage_error",interval=1,terminal=True)
            args = SimpleNamespace(exchange=root,concurrency=1,loop=False,interval=1,rule=None,rules_dir=None,
                                   environment_map=None,memory_mib=64)
            def execute(path,*args,**kwargs):
                self.assertEqual(path, other)
                (path / "result.json").write_text("{}")
            with patch.object(executor,"execute_one",side_effect=execute) as run, self.assertRaises(SystemExit):
                executor.supervise(args,Event())
            run.assert_called_once()
            self.assertTrue((other / "result.json").exists())
            executor.retire(root,failed.name)
            self.assertFalse(ledger.exists())
