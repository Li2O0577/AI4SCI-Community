"""Real HTTP role boundaries, two CI controllers, fixed multi-file input and durable jobs."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from research import client, exchange, jobs, server, store, validation_controller, validation_executor
from scripts.install_async_validator import install
from scripts import validation_container
from tests.test_verification import ResearchFixture


RULE = """import json, pathlib, sys
files = pathlib.Path(sys.argv[1])
readings = json.loads((files / 'lab/data.json').read_text())
expected = int((files / 'total.txt').read_text())
total = sum(readings)
print(json.dumps({'outcome':'pass' if total==expected else 'fail','reason':f'Measured sum {total}',
      'scope':'The two supplied files','limitations':'No population inference',
      'measurements':{'sum':total},'artifacts':{}}))
"""


class ServiceTest(ResearchFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name)
        self.rule = self.root/"trusted-rule.py"
        self.rule.write_text(RULE)
        self.sha = hashlib.sha256(self.rule.read_bytes()).hexdigest()
        self.dir = self.root/"validators"
        for provider,actor in [("jenkins","ci-lab"),("github-actions","actions-lab"),("independent","other-lab")]:
            path=self.root/(actor+".token")
            store.grant(self.state,"p",actor,"verifier",path,600)
            self.tokens[actor]=path.read_text().strip()
            install(self.dir,actor,"1",provider,actor,self.sha,3600)
        env=patch.dict(os.environ,AI4SCI_VALIDATORS=str(self.dir),JOB_NAME="verified/sums",BUILD_NUMBER="17",
                       GITHUB_REPOSITORY="demo/validation",GITHUB_RUN_ID="123",GITHUB_RUN_ATTEMPT="2")
        env.start()
        self.addCleanup(env.stop)
        http = server.make_server(self.state,port=0)
        self.service=http
        thread=threading.Thread(target=http.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.url=f"http://127.0.0.1:{http.server_port}"
        self.http("member","resource-profile",tags=[],available={"cpu":4},environment="fixture")

    def http(self,role,action,**body):
        return client.call(self.url,self.tokens[role],"p",action,body)

    def begin(self, total, providers=("ci-lab",)):
        spec={"outputs":[{"path":"lab/data.json","format":"json"},{"path":"total.txt","format":"text"},
                         {"path":"private.txt","format":"text"}],
              "resources":{"cpu":1}, "environment":"offline", "checks":[
                    {"id":name,"version":"1","artifact":"lab/data.json","artifacts":["lab/data.json","total.txt"]}
                    for name in providers]}
        revision=self.http("lead","publish",task=store.uid(),title="Blind sample",statement="Check sum",
                           acceptance="Declared sum agrees with observations",contract=spec)["revision"]
        ticket=self.http("member","claim",revision=revision)
        submission=self.http("member","submit",**ticket,scope="fixed sample",statement="Sample sum reproduced",
                             ai_disclosure="fixture", files={"lab/data.json":"[1,2,3]","total.txt":str(total),"private.txt":"notes"})
        claim=submission["claim"]
        queued=self.http("reviewer","check",claim=claim)
        self.assertEqual(queued["state"],"running")
        self.assertNotIn("report",queued)
        return claim,queued["job"]

    def controller(self, provider,actor,work,*args):
        command=[sys.executable,"-m","research.ci_service","--provider",provider,"--url",self.url,
                 "--project","p","--token-file",str(self.root/(actor+".token")),"--work",str(work),*args]
        proc=subprocess.run(command,capture_output=True,text=True)
        self.assertEqual(proc.returncode,0,proc.stderr)
        return json.loads(proc.stdout)

    def test_fixed_queue_counts_only_waiting_files_available_to_its_service(self):
        from research import service_registry
        self.begin(6, ("ci-lab",))
        def pending():
            return {s["id"]:s["pending"] for s in self.http("lead","validation-services")["services"]}
        self.assertEqual(pending()["ci-lab"], 1)
        # A fixed descriptor remains eligible through enrollment with matching formats.
        with store.transaction(self.state) as (db,meta):
            service_registry.save(db,meta,"ops",{"id":"managed","kind":"jenkins","version":"1",
                "protocol":"research.validation-service/v2","previous":0,"capacity":1,
                "rules":[{"id":"ci-lab","version":"1","rule_sha256":self.sha,"formats":["json","text"]}]})
            service_registry.grant(db,meta,"ops",{"project":"p","service":"managed","actor":"ci-lab","capacity":1,"previous":0})
        self.assertEqual((pending()["ci-lab"], pending()["managed"]), (1, 1))
        request = self.http("ci-lab","validation-take",provider="jenkins",run="sample")["request"]
        self.assertIsNotNone(request)
        self.assertEqual((pending()["ci-lab"], pending()["managed"]), (0, 0))

    def test_legacy_fixed_request_uses_frozen_formats_in_monitor_and_take(self):
        from research import service_registry
        _, job = self.begin(6, ("ci-lab",))
        rule = {"id":"ci-lab","version":"1","rule_sha256":self.sha,"formats":["json"]}
        service = {"id":"managed","kind":"jenkins","version":"1","protocol":"research.validation-service/v2",
                   "previous":0,"capacity":1,"rules":[rule]}
        with store.transaction(self.state) as (db, meta):
            row = db.execute("SELECT id,request FROM service_checks WHERE job=?", (job,)).fetchone()
            # The old fixed receipt predates the convenience formats field. Its manifest
            # and pinned task revision still describe both the JSON and text material.
            receipt = json.loads(row["request"])
            del receipt["formats"]
            encoded = store.canonical(receipt)
            db.execute("UPDATE service_checks SET request=?,digest=? WHERE id=?",
                       (encoded.decode(), store.digest(encoded), row["id"]))
            service_registry.save(db, meta, "ops", service)
            service_registry.grant(db, meta, "ops", {"project":"p","service":"managed","actor":"ci-lab","previous":0})
        def blocked():
            checks = self.http("lead", "validation-monitor", group="waiting")["checks"]
            return next(check["blocked"] for check in checks if check["job"] == job)
        self.assertEqual(blocked(), "no_matching_service")
        self.assertIsNone(self.http("ci-lab","validation-take",provider="jenkins",run="ineligible")["request"])
        with store.transaction(self.state) as (db, meta):
            service_registry.save(db, meta, "ops", {**service,"previous":1,"rules":[{**rule,"formats":["json","text"]}]})
        self.assertEqual(blocked(), "no_recent_poll")
        eligible = self.http("ci-lab","validation-take",provider="jenkins",run="compatible")["request"]
        self.assertEqual(eligible["job"], job)

    def test_two_ci_controllers_fetch_compute_and_finish(self):
        claim,job=self.begin(6,("ci-lab","actions-lab"))
        for provider,actor in [("jenkins","ci-lab"),("github-actions","actions-lab")]:
            work=self.root/actor
            receipt=self.controller(provider,actor,work,"take")
            self.assertEqual(receipt["inputs"],2)
            self.assertEqual(self.controller(provider,actor,work,"take"),receipt)
            self.assertFalse((work/"inputs/private.txt").exists())
            self.controller(provider,actor,work,"progress","--percent","35","--log","Comparing fixed files")
            self.assertTrue(any(s["progress"]==35 for s in self.http("member","my-validation",claim=claim)["jobs"][0]["services"]))
            output=work/"result.json"
            output.write_bytes(subprocess.check_output([sys.executable,"-I",str(self.rule),str(work/"inputs")],env={}))
            args=("finish","--rule",str(self.rule),"--result",str(output))
            self.assertEqual(self.controller(provider,actor,work,*args)["outcome"],"pass")
            self.assertEqual(self.controller(provider,actor,work,*args)["outcome"],"pass")
        completed=jobs.work_once(self.state,"p",self.tokens["other-lab"])
        self.assertEqual(completed["outcome"],"pass")
        self.assertEqual(completed["job"],job)
        report=self.call("reviewer","record",kind="report",id=completed["report"])["data"]
        self.assertEqual([c["measurements"]["sum"] for c in report["checks"][1:]],[6,6])
        self.assertEqual([c["execution_record"]["actor"] for c in report["checks"][1:]],["ci-lab","actions-lab"])
        self.assertEqual(self.call("member","my-result",claim=claim)["adoption"]["status"],"proposed")
        self.adopt(claim,self.review(claim,completed["report"]))
        self.assertEqual(self.call("member","check-budget")["settled"],1)
        archive = self.call("lead","export")
        self.assertEqual(exchange.inspect(archive,True)["replay"][-1]["status"],"skipped")
        # Strip the outer integrity receipt to exercise the semantic binding check itself.
        archive.pop("exchange")
        archive["modules"]["async_validation"]["executions"][0]["run"] = "unrelated-build"
        with self.assertRaisesRegex(exchange.InvalidArchive,"receipt differs"):
            exchange.inspect(archive)
        services = self.http("lead","validation-services")["services"]
        self.assertEqual(sum(s["last_poll"] is not None for s in services),2)
        with self.assertRaises(client.ApiError):
            self.http("member","validation-services")


    def test_ci_container_uses_the_frozen_rule_and_execution_limit(self):
        self.begin(6,("actions-lab",))
        work = self.root / "actions"
        self.controller("github-actions","actions-lab",work,"take")
        rules = self.root / "installed-ci-rules"
        rules.mkdir()
        installed = rules / (self.sha + ".py")
        installed.write_bytes(self.rule.read_bytes())
        args = SimpleNamespace(rule=None,rules_dir=rules,timeout=None,receipt=work/"receipt.json")
        rule,timeout,sha = validation_container.select(args)
        self.assertEqual((rule,timeout,sha),(installed,3600,self.sha))
        args.timeout = 900
        self.assertEqual(validation_container.select(args)[1],900)
        result = work/"result.json"
        result.write_bytes(subprocess.check_output([sys.executable,"-I",str(rule),str(work/"inputs")],env={}))
        finished = self.controller("github-actions","actions-lab",work,"finish","--rules-dir",str(rules),"--result",str(result))
        self.assertEqual(finished["outcome"],"pass")
        installed.write_text("# rotated")
        with self.assertRaisesRegex(ValueError,"differs from the fixed receipt"):
            validation_container.execute(work/"inputs",installed,timeout=timeout,expected=sha)
        ticket = json.loads(args.receipt.read_bytes())
        ticket["request"]["service"]["timeout_seconds"] = 42
        args.receipt.write_bytes(store.canonical(ticket))
        with self.assertRaisesRegex(ValueError,"differs from the admitted request"):
            validation_container.select(args)

    def independent_controller(self):
        args=SimpleNamespace(url=self.url,project="p",provider="independent",spool=self.root/"spool",
                             rule=self.rule,token_file=self.root/"other-lab.token",exchange=self.root/"exchange")
        args.spool.mkdir()
        args.exchange.mkdir()
        return args

    def test_changed_installed_rule_finishes_infrastructure_error_and_unblocks(self):
        args=self.independent_controller()
        _,job=self.begin(6,("other-lab",))
        self.rule.write_text("# replacement at rolling upgrade")
        self.assertEqual(validation_controller.cycle(args)["outcome"],"infra_error")
        self.assertFalse((args.spool/"active").exists())
        check=self.http("reviewer","check-status",job=job)["services"][0]
        self.assertEqual(check["outcome"],"infra_error")
        self.rule.write_text(RULE)
        self.begin(6,("other-lab",))
        staged=validation_controller.cycle(args)
        validation_executor.execute_one(args.exchange/staged["request_sha256"],self.rule)
        self.assertEqual(validation_controller.cycle(args)["outcome"],"pass")

    def test_unknown_finish_replays_sealed_report_after_rule_rotation(self):
        args=self.independent_controller()
        self.begin(6,("other-lab",))
        staged=validation_controller.cycle(args)
        validation_executor.execute_one(args.exchange/staged["request_sha256"],self.rule)
        original=self.service.RequestHandlerClass
        class DropFinish(original):
            def reply(self,status,data,*rest):
                if self.path.endswith("/validation-finish") and status==200:
                    self.close_connection=True
                    return
                return super().reply(status,data,*rest)
        self.service.RequestHandlerClass=DropFinish
        try:
            with self.assertRaises(OSError):
                validation_controller.cycle(args)
        finally:
            self.service.RequestHandlerClass=original
        self.rule.unlink()
        self.assertEqual(validation_controller.cycle(args)["outcome"],"pass")
        self.assertFalse((args.spool/"active").exists())

    def test_revocation_stops_staged_execution_but_keeps_reconciliation_receipt(self):
        args=self.independent_controller()
        self.begin(6,("other-lab",))
        staged=validation_controller.cycle(args)
        folder=args.exchange/staged["request_sha256"]
        self.assertTrue((folder/"inputs"/"total.txt").exists())
        store.revoke(self.state,"p","other-lab")
        command=[sys.executable,"-m","research.validation_controller","--url",self.url,"--project","p",
                 "--spool",str(args.spool),"--rule",str(args.rule),"--token-file",str(args.token_file),
                 "--exchange",str(args.exchange),"--interval","1","--loop"]
        process=subprocess.Popen(command,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            deadline=time.monotonic()+8
            while folder.exists() and time.monotonic()<deadline:
                time.sleep(.05)
            self.assertFalse(folder.exists())
            self.assertTrue((args.spool/"active"/"receipt.json").exists())
            self.assertIsNone(process.poll())
        finally:
            process.terminate()
            process.wait(5)

    def test_invalid_result_envelope_is_diagnosed(self):
        args=self.independent_controller()
        self.begin(6,("other-lab",))
        staged=validation_controller.cycle(args)
        result=args.exchange/staged["request_sha256"]/"result.json"
        result.write_text('{"request_sha256":"wrong","result":{"outcome":"pass"}}')
        self.assertEqual(validation_controller.cycle(args)["outcome"],"infra_error")
        self.assertFalse(result.exists())

    def test_fast_check_deadline_does_not_fence_parallel_long_check(self):
        path = self.dir / "ci-lab--1.async.json"
        rule = json.loads(path.read_bytes())
        path.write_bytes(store.canonical({**rule, "timeout_seconds":5}))
        _, job = self.begin(6, ("ci-lab", "actions-lab"))
        fast = self.http("ci-lab","validation-take",run="quick",provider="jenkins")
        slow = self.http("actions-lab","validation-take",run="long",provider="github-actions")
        result = {"outcome":"pass","reason":"Read both fixed files","scope":"sample","limitations":"sample only",
                  "rule_sha256":self.sha}
        def send(actor, action, run, ticket, **body):
            return self.http(actor,action,run=run,id=ticket["request"]["id"],
                             request_sha256=ticket["request_sha256"],**body)
        send("ci-lab","validation-finish","quick",fast,result=result)
        # Cross the five-second deadline while the one-hour rule is still working.
        with patch("time.time", return_value=time.time()+7):
            send("actions-lab","validation-progress","long",slow,percent=62,log="Second observation")
            send("actions-lab","validation-finish","long",slow,result=result)
            checked = jobs.work_once(self.state,"p",self.tokens["other-lab"],job)
        self.assertEqual((checked["outcome"],checked["starts"]),("pass",1))

    def test_managed_identity_cannot_fall_back_to_fixed_descriptor(self):
        from research import service_registry
        _, original = self.begin(6)
        original_key = "old-admission"
        admission = client.call(self.url,self.tokens["ci-lab"],"p","validation-take",
                                {"run":"before","provider":"jenkins"},original_key)
        def read(receipt,run):
            return self.http("ci-lab","validation-file",id=receipt["request"]["id"],run=run,
                             request_sha256=receipt["request_sha256"],path="total.txt")
        self.assertEqual(read(admission,"before")["sha256"],store.digest(b"6"))
        with store.transaction(self.state) as (db,meta):
            service_registry.save(db,meta,"operator",{"id":"managed","kind":"jenkins","version":"1",
                "protocol":"research.validation-service/v2","previous":0,"capacity":1,
                "rules":[{"id":"ci-lab","version":"1","rule_sha256":self.sha,"formats":["json","text"]}]})
            service_registry.grant(db,meta,"operator",{"project":"p","actor":"ci-lab","service":"managed","previous":0})
        with self.assertRaises(client.ApiError) as previous:
            read(admission,"before")
        self.assertEqual(previous.exception.code,"stale_validation")
        with self.assertRaises(client.ApiError):
            client.call(self.url,self.tokens["ci-lab"],"p","validation-take",
                        {"run":"before","provider":"jenkins"},original_key)
        stopped = jobs.work_once(self.state,"p",self.tokens["other-lab"],original)
        self.assertEqual(stopped["outcome"],"infra_error")
        self.begin(6)
        self.begin(6)
        active = self.http("ci-lab","validation-take",run="after",provider="jenkins")
        self.assertEqual(active["request"]["assignment"]["id"],"managed")
        self.assertIsNone(self.http("ci-lab","validation-take",run="full",provider="jenkins")["request"])
        with store.transaction(self.state) as (db,meta):
            service_registry.grant(db,meta,"operator",{"project":"p","actor":"ci-lab","service":"managed",
                                                        "previous":1,"active":False})
        with self.assertRaises(client.ApiError):
            read(active,"after")
        self.assertIsNone(self.http("ci-lab","validation-take",run="revoked",provider="jenkins")["request"])

    def test_project_enrollment_preserves_another_projects_live_legacy_run(self):
        from research import service_registry

        store.project_add(self.state, "other")
        other = self.root / "other-project-ci.token"
        store.grant(self.state, "other", "ci-lab", "verifier", other, 600)
        _, job = self.begin(6)
        receipt = self.http("ci-lab", "validation-take", provider="jenkins", run="legacy")
        binding = {"id": receipt["request"]["id"], "run": "legacy", "request_sha256": receipt["request_sha256"]}
        with store.transaction(self.state) as (db, meta):
            service_registry.save(db, meta, "operator", {
                "id": "measurement", "kind": "jenkins", "version": "1", "protocol": "research.validation-service/v2",
                "previous": 0, "rules": [{"id": "ci-lab", "version": "1", "rule_sha256": self.sha}]})
            grant = {"project": "other", "service": "measurement", "actor": "ci-lab", "previous": 0}
            service_registry.grant(db, meta, "operator", grant)
            service_registry.grant(db, meta, "operator", {**grant, "active": False, "previous": 1})

        # The worker's ordinary collection pass also exercises migration of pre-enrollment receipts.
        jobs.work_once(self.state, "p", self.tokens["other-lab"], job)
        self.assertEqual(self.http("ci-lab", "validation-file", **binding, path="total.txt")["sha256"],
                         store.digest(b"6"))
        result = {"outcome": "pass", "rule_sha256": self.sha, "reason": "Observed total",
                  "scope": "test sample", "limitations": "fixture"}
        self.http("ci-lab", "validation-finish", **binding, result=result)
        completed = jobs.work_once(self.state, "p", self.tokens["other-lab"], job)
        self.assertEqual((completed["job"], completed["outcome"]), (job, "pass"))

    def test_mismatch_denial_failure_and_cancellation(self):
        claim,job=self.begin(99)
        take={"run":"build-1","provider":"jenkins"}
        with self.assertRaises(client.ApiError):
            self.http("member","validation-take",**take)
        self.assertIsNone(self.http("other-lab","validation-take",**take)["request"])
        r=self.http("ci-lab","validation-take",**take)
        binding={"id":r["request"]["id"],"run":"build-1","request_sha256":r["request_sha256"]}
        for role,path,sha in [("other-lab","total.txt",r["request_sha256"]),("ci-lab","private.txt",r["request_sha256"]),
                              ("ci-lab","total.txt","0"*64)]:
            with self.assertRaises(client.ApiError):
                self.http(role,"validation-file",**{**binding,"request_sha256":sha},path=path)
        result={"outcome":"fail","scope":"supplied files","reason":"Sum differs","limitations":"sample only","rule_sha256":self.sha}
        with self.assertRaises(client.ApiError):
            self.http("member","validation-finish",**binding,result=result)
        self.http("ci-lab","validation-finish",**binding,result=result)
        response=jobs.work_once(self.state,"p",self.tokens["other-lab"])
        self.assertEqual(response["outcome"],"fail")
        with self.assertRaises(store.Error):
            self.adopt(claim,self.review(claim,response["report"]))
        _,job=self.begin(6)
        r=self.http("ci-lab","validation-take",**take)
        self.http("reviewer","check-cancel",job=job)
        with self.assertRaises(client.ApiError) as exc:
            self.http("ci-lab","validation-finish",run=take["run"],id=r["request"]["id"],request_sha256=r["request_sha256"],result=result)
        self.assertEqual(exc.exception.code,"stale_validation")

    def test_deadline_fences_old_delivery_and_service_revocation(self):
        _,job=self.begin(6)
        take={"run":"expired","provider":"jenkins"}
        r=self.http("ci-lab","validation-take",**take)
        # Inject a missed deadline while keeping all project credentials valid.
        import time
        now=int(time.time())
        with store.transaction(self.state) as (db,meta):
            db.execute("UPDATE verifier_jobs SET deadline=? WHERE id=?",(now-1,job))
        with self.assertRaises(client.ApiError) as expired:
            self.http("ci-lab","validation-file",run="expired",id=r["request"]["id"],request_sha256=r["request_sha256"],path="total.txt")
        self.assertEqual(expired.exception.code,"stale_validation")
        jobs.work_once(self.state,"p",self.tokens["other-lab"])
        new=self.http("ci-lab","validation-take",run="retry",provider="jenkins")
        self.assertEqual(new["request"]["epoch"],2)
        self.assertNotEqual(r["request_sha256"],new["request_sha256"])
        with self.assertRaises(client.ApiError) as exc:
            self.http("ci-lab","validation-file",run="expired",id=r["request"]["id"],request_sha256=r["request_sha256"],path="total.txt")
        self.assertEqual(exc.exception.code,"stale_validation")
        store.revoke(self.state,"p","ci-lab")
        with self.assertRaises(client.ApiError) as exc:
            self.http("ci-lab","validation-file",run="retry",id=new["request"]["id"],request_sha256=new["request_sha256"],path="total.txt")
        self.assertEqual(exc.exception.status,401)

    def test_service_regrant_fences_the_old_run_and_keeps_independent_check_live(self):
        _, job = self.begin(6, providers=("ci-lab", "actions-lab"))
        assigned = self.http("ci-lab", "validation-take", provider="jenkins", run="first")
        def read(actor, run, request):
            return self.http(actor, "validation-file", run=run, id=request["request"]["id"],
                             request_sha256=request["request_sha256"], path="total.txt")
        self.assertEqual(read("ci-lab", "first", assigned)["sha256"], store.digest(b"6"))
        store.revoke(self.state, "p", "ci-lab")
        path = self.root / "regranted.token"
        store.grant(self.state, "p", "ci-lab", "verifier", path, 600)
        self.tokens["ci-lab"] = path.read_text().strip()
        with self.assertRaises(client.ApiError) as fenced:
            read("ci-lab", "first", assigned)
        self.assertEqual(fenced.exception.code, "stale_validation")
        status = self.http("reviewer", "check-status", job=job)
        outcomes = {s["name"]: s["outcome"] for s in status["services"]}
        self.assertEqual(outcomes, {"ci-lab": "infra_error", "actions-lab": None})
        second = self.http("actions-lab", "validation-take", provider="github-actions", run="second")
        self.assertEqual(read("actions-lab", "second", second)["sha256"], store.digest(b"6"))
        store.revoke(self.state, "p", "reviewer")
        with self.assertRaises(client.ApiError) as withdrawn:
            read("actions-lab", "second", second)
        self.assertEqual(withdrawn.exception.code, "stale_validation")
        final = self.http("lead", "check-status", job=job)
        self.assertEqual(final["reason"], "requester_authority_changed")
        self.assertTrue(all(s["outcome"] == "infra_error" for s in final["services"]))
