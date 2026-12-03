import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from urllib import request, error

from research import community_admin as site, jobs, ops, service_worker, service_registry, store, verification, worker_service
from scripts.demo import server
from tests.test_verification import ResearchFixture


class CommunityOperatorTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / "state"
        store.initialize(self.state,"Test community")
        self.token = self.issue("operator")

    def issue(self, filename):
        path = self.root / filename
        site.issue_operator(self.state,"operator",path,600)
        self.assertEqual(path.stat().st_mode & 0o077,0)
        return path.read_text().strip()

    def call(self, action, data, key=None):
        return site.dispatch(self.state,self.token,action,data,key or store.uid())

    def test_http_projects_authorities_history_and_redaction(self):
        service_registry.register_alias(self.state,"credential_ref","ops-key")
        service_registry.register_alias(self.state,"config_ref","ops-directory")
        with server(self.state) as url:
            def api(path, token, body, key="same"):
                req = request.Request(url+"/v1/"+path,store.canonical(body),
                                      {"Authorization":"Bearer "+token,"Content-Type":"application/json","Idempotency-Key":key})
                try:
                    with request.urlopen(req) as response:
                        return response.status,json.load(response)
                except error.HTTPError as err:
                    return err.code,json.load(err)
            project_tokens={}
            for project in ("archive","analysis"):
                secret="private-"+project
                project_tokens[project]=secret
                body={"project":project,"admin":"manager","token_sha256":hashlib.sha256(secret.encode()).hexdigest()}
                first=api("community/project-create",self.token,body,project)
                self.assertEqual(first[0],200,first)
                self.assertEqual(first,api("community/project-create",self.token,body,project))
                self.assertEqual(api("p/"+project+"/identity",secret,{})[1]["role"],"admin")
            self.assertEqual(api("community/overview",project_tokens["archive"],{})[0],403)
            self.assertEqual(api("p/analysis/identity",project_tokens["archive"],{})[0],401)
            self.assertEqual(api("p/archive/identity",self.token,{})[0],401)
            denied=api("community/service-save",self.token,{"id":"oops","secret":"forbidden"})
            self.assertEqual(denied[0],422)
            spec={"id":"shared","kind":"independent","version":"1","protocol":"research.validation-service/v2",
                  "capacity":2,"config_ref":"ops-directory","credential_ref":"ops-key","previous":0,
                  "rules":[{"id":"measure","version":"1","rule_sha256":"1"*64,"formats":["json"]}]}
            saved=api("community/service-save",self.token,spec)
            self.assertEqual(saved[0],200,saved)
            grant={"project":"analysis","service":"shared","actor":"executor","capacity":1,"previous":0}
            self.assertEqual(api("community/service-grant",self.token,grant)[0],200)
            analysis=api("p/analysis/project-services",project_tokens["analysis"],{})
            self.assertEqual(analysis[0],200,analysis)
            self.assertNotIn("ops-key",json.dumps(analysis))
            self.assertEqual(api("p/archive/project-services",project_tokens["archive"],{})[1]["services"],[])
            self.assertEqual(api("community/service-grant",self.token,grant,"stale")[1]["error"],"service_revision_conflict")
            status=api("community/project-status",self.token,{"project":"analysis"})[1]
            self.assertEqual(status["membership"]["members"][0]["actor"],"manager")
            self.assertIsNone(status["grants"][0]["connection"])
            disabled={**grant,"previous":1,"active":False}
            self.assertEqual(api("community/service-grant",self.token,disabled,"revoke")[1]["revision"],2)
            self.assertEqual(api("p/analysis/project-services",project_tokens["analysis"],{})[1]["services"],[])
            events=api("community/service-history",self.token,{"project":"analysis","service":"shared"})[1]["events"]
            self.assertEqual([e["revision"] for e in events],[2,1])

    def test_rotation_restore_and_duplicate_member_token(self):
        old=self.token
        self.token=self.issue("renewed")
        with self.assertRaisesRegex(store.Error,"current community"):
            site.dispatch(self.state,old,"overview",{})
        self.call("project-create",{"project":"sample","admin":"lead","token_sha256":"3"*64})
        with self.assertRaises(store.Error):
            self.call("project-create",{"project":"bad","admin":"other","token_sha256":store.digest(self.token.encode())})
        self.assertEqual([p["id"] for p in self.call("overview",{})["projects"]],["sample"])
        self.call("service-save",{"id":"files","kind":"file","version":"1","protocol":"files/v1","previous":0})
        self.call("service-grant",{"service":"files","project":"sample","actor":"reader","previous":0})
        snapshot=self.root/"snapshot"
        ops.backup(self.state,snapshot)
        restored=self.root/"recovered"
        ops.restore(snapshot,restored,Path((self.state/"authority.path").read_text()))
        self.state=restored
        with self.assertRaisesRegex(store.Error,"current community"):
            self.call("overview",{})
        self.token=self.issue("post-restore")
        self.assertEqual(self.call("project-status",{"project":"sample"})["grants"],[])
        self.assertTrue(self.call("service-history",{"service":"files"})["events"])
        site.revoke_operator(self.state,"operator")
        with self.assertRaisesRegex(store.Error,"current community"):
            self.call("overview",{})


class LocalServiceTests(ResearchFixture,unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root=Path(self.tmp.name)
        self.directory=self.root/"worker-secrets"
        self.directory.mkdir(mode=0o700)
        self.worker=self.directory/"p.token"
        worker_service.issue(self.state,"p","compute",self.worker,600)
        self.token=self.worker.read_text().strip()
        op=self.root/"operator.token"
        site.issue_operator(self.state,"ops",op,600)
        self.op=op.read_text().strip()
        self.admin("service-save",{"id":"node","kind":"local-worker","version":"1","protocol":"research.local/v1",
                                   "previous":0,"capacity":1})
        self.grant={"project":"p","service":"node","actor":"compute","capacity":1,"previous":0}
        self.admin("service-grant",self.grant)

    def admin(self,action,body):
        return site.dispatch(self.state,self.op,action,body,store.uid())

    def enqueue(self):
        return self.call("reviewer","check-queue",claim=self.subject)["job"]

    def test_capacity_fencing_and_reauthorization(self):
        first,second=self.enqueue(),self.enqueue()
        ticket,inputs=jobs.take(self.state,"p",self.token,first,service_id="node")
        busy,_=jobs.take(self.state,"p",self.token,second,service_id="node")
        self.assertEqual(busy["reason"],"service_capacity")
        self.admin("service-grant",{**self.grant,"previous":1,"active":False})
        result=verification.evaluate(inputs)
        with self.assertRaisesRegex(store.Error,"discard|no current grant"):
            jobs.finish(self.state,"p",self.token,ticket,result)
        with self.assertRaisesRegex(store.Error,"no current grant"):
            jobs.work_once(self.state,"p",self.token,second)
        self.admin("service-grant",{**self.grant,"previous":2})
        with self.assertRaisesRegex(store.Error,"authorization changed|expired"):
            jobs.finish(self.state,"p",self.token,ticket,result)
        self.assertNotIn("report",self.call("reviewer","check-status",job=first))

    def test_local_capacity_and_observations_release_expired_worker(self):
        import time
        from unittest.mock import patch
        from research import authority_lifecycle

        now = int(time.time())
        with patch("time.time", return_value=now):
            worker_service.issue(self.state, "p", "compute", self.worker, 5)
            _, inputs = jobs.take(self.state, "p", self.worker.read_text().strip(), self.enqueue(), service_id="node")
            self.assertIsNotNone(inputs)
            self.assertEqual(self.admin("project-status", {"project": "p"})["grants"][0]["usage"]["active"], 1)
        with patch("time.time", return_value=now+6):
            view = self.admin("project-status", {"project": "p"})["grants"][0]
            self.assertEqual((view["usage"]["active"], view["usage"]["completed"]), (0, 0))
            with store.transaction(self.state) as (db, meta):
                ctx = authority_lifecycle.operator(db, meta, "p")
                grant = service_registry.authorized(db, meta, "p", kind="local-worker")[0]
                self.assertTrue(service_registry.local_capacity(ctx, grant))

    def check_local_slot_after_invalid_subject(self, fault):
        import time
        from unittest.mock import patch
        from research import client
        from research.verification import TARGET

        store.project_add(self.state, "q")
        self.admin("service-grant", {**self.grant, "project":"q"})
        q_worker = self.directory / "q.token"
        worker_service.issue(self.state, "q", "compute", q_worker, 600)
        actors = {}
        for role in ("lead", "member", "reviewer"):
            path = self.root / ("q-" + role)
            store.grant(self.state, "q", role, role, path, 600)
            actors[role] = path.read_text().strip()
        now = int(time.time())
        with server(self.state) as url:
            def call(role, action, body):
                return client.call(url, actors[role], "q", action, body)
            revision = call("lead", "publish", {"task":"test", "title":"Test", "statement":TARGET,
                                                "acceptance":"Review the evidence"})["revision"]
            lease = call("member", "claim", {"revision":revision})
            claim = call("member", "submit", {**lease, "statement":"Observed", "scope":"fixture", "ai_disclosure":"fixture",
                                              "files":{"witness.json":'{"n":0}', "argument.md":"At zero the value is one."}})
            queued = call("reviewer", "check-queue", {"claim":claim["claim"]})["job"]
            with patch("time.time", return_value=now):
                if fault == "expiry":
                    short = self.root / "temporary-reviewer"
                    store.grant(self.state, "p", "reviewer", "reviewer", short, 3)
                    self.tokens["reviewer"] = short.read_text().strip()
                primary, inputs = jobs.take(self.state, "p", self.token, self.enqueue(), service_id="node")
                second_token = q_worker.read_text().strip()
                busy, _ = jobs.take(self.state, "q", second_token, queued, service_id="node")
                self.assertEqual(busy["reason"], "service_capacity")
                self.assertTrue(service_worker.status(self.state, "node")["available"])
                if fault == "withdrawal":
                    admin = self.root / "p-admin"
                    store.grant(self.state, "p", "admin", "admin", admin, 600)
                    client.call(url, admin.read_text().strip(), "p", "material-withdraw",
                                {"manifest":inputs["report"]["manifest"], "reason":"Withdraw the fixture"})
            with patch("time.time", return_value=now + 4):
                # No worker or maintenance sweep has run in the source project.
                usage = self.admin("project-status", {"project":"p"})["grants"][0]["usage"]
                self.assertEqual(usage["active"], 0)
                self.assertFalse(service_worker.status(self.state, "node")["available"])
                next_job = jobs.work_once(self.state, "q", second_token, queued, service_id="node")
                self.assertEqual((next_job["job"], next_job["outcome"]), (queued, "pass"))
                refused = jobs.finish(self.state, "p", self.token, primary, verification.evaluate(inputs))
                self.assertEqual(refused["reason"], "requester_authority_changed" if fault == "expiry" else "evidence_unavailable")
                history = self.admin("project-status", {"project":"p"})["grants"][0]["usage"]
                self.assertEqual(history, {"active":0, "completed":0, "failed":1})
                self.assertEqual(self.admin("project-status", {"project":"q"})["grants"][0]["usage"]["completed"], 1)

    def test_other_local_project_can_start_after_requester_expiry(self):
        self.check_local_slot_after_invalid_subject("expiry")

    def test_other_local_project_can_start_after_material_withdrawal(self):
        self.check_local_slot_after_invalid_subject("withdrawal")

    def test_project_credential_failure_isolated_real_worker(self):
        for project in ("absent","other"):
            store.project_add(self.state,project)
        self.admin("service-grant",{**self.grant,"project":"absent"})
        self.enqueue()
        result=list(service_worker.supervise(self.state,"node",self.directory,once=True,interval=0.01))
        by_project={r["project"]:r for r in result}
        self.assertEqual(set(by_project),{"p","absent"})
        self.assertEqual(by_project["p"]["outcome"],"pass")
        self.assertEqual(by_project["absent"]["error"],"credential_or_storage_unavailable")
        status=self.admin("project-status",{"project":"absent"})
        self.assertEqual(status["grants"][0]["connection"]["failures"],1)
        self.assertEqual(status["grants"][0]["recent_errors"][0]["code"], "credential_or_storage_unavailable")
        worker_service.issue(self.state,"absent",self.grant["actor"],self.directory/"absent.token",600)
        list(service_worker.supervise(self.state,"node",self.directory,once=True,interval=0.01))
        recovered = self.admin("project-status", {"project": "absent"})["grants"][0]
        self.assertEqual(recovered["connection"]["outcome"], "ok")
        self.assertEqual(recovered["recent_errors"][0]["occurrences"], 1)
        self.assertEqual(self.admin("project-status", {"project":"p"})["grants"][0]["recent_errors"], [])

    def test_recent_error_codes_are_bounded_and_survive_a_successful_poll(self):
        with store.transaction(self.state) as (db, meta):
            for index in range(10):
                service_registry.observe(db, meta, "p", "node", "error", "failure-" + str(index))
            service_registry.observe(db, meta, "p", "node", "error", "failure-3")
            service_registry.observe(db, meta, "p", "node", "ok")
        grant = self.admin("project-status", {"project": "p"})["grants"][0]
        recent = grant["recent_errors"]
        self.assertEqual(len(recent), 8)
        self.assertEqual((recent[0]["code"], recent[0]["occurrences"]), ("failure-3", 2))
        self.assertNotIn("failure-0", [row["code"] for row in recent])
        self.assertEqual((grant["connection"]["calls"], grant["connection"]["failures"]), (12, 11))

    def test_shared_capacity_across_scientific_projects(self):
        from concurrent.futures import ThreadPoolExecutor
        project="archive"
        store.project_add(self.state,project)
        self.admin("service-grant",{**self.grant,"project":project,"actor":"checker"})
        second_token=self.directory/"archive.token"
        worker_service.issue(self.state,project,"checker",second_token,600)
        moderator=self.root/"research-lead"
        member=self.root/"archivist"
        store.grant(self.state,project,"lead","lead",moderator,600)
        store.grant(self.state,project,"archivist","member",member,600)
        def rpc(path,action,**body):
            return store.dispatch(self.state,path.read_text().strip(),project,action,body,store.uid())
        tid=rpc(moderator,"template-save",key="notes",title="Oral history",
                contract={"domain":"oral-history","outputs":[{"path":"note.md","format":"markdown"}]})["template"]
        rev=rpc(moderator,"publish",task="account",title="Report",statement="Record an account",
                acceptance="An excerpt with attribution",template=tid)["revision"]
        claim=rpc(member,"submit",**rpc(member,"claim",revision=rev),statement="Annotated note",
                  scope="one interview",ai_disclosure="test member",files={"note.md":"One record."})["claim"]
        work=[("p",self.token,self.enqueue()),(project,second_token.read_text().strip(),rpc(member,"check-queue",claim=claim)["job"])]
        def acquire(params):
            name,token,job=params
            return jobs.take(self.state,name,token,job,service_id="node")
        with ThreadPoolExecutor(2) as pool:
            replies=list(pool.map(acquire,work))
        started=next(i for i,(_,prepared) in enumerate(replies) if prepared)
        idle=1-started
        self.assertEqual(replies[idle][0].get("reason"),"service_capacity")
        ticket,prepared=replies[started]
        jobs.finish(self.state,*work[started][:2],ticket,verification.evaluate(prepared))
        final=jobs.work_once(self.state,*work[idle],service_id="node")
        self.assertEqual(final["state"],"completed")
        for name,_,_ in work:
            stats=self.admin("project-status",{"project":name})["grants"][0]["usage"]
            self.assertEqual((stats["active"],stats["completed"]),(0,1))

    def test_reassigned_worker_counts_only_service_that_finished_job(self):
        job=self.enqueue()
        jobs.take(self.state,"p",self.token,job,service_id="node")
        self.admin("service-grant",{**self.grant,"previous":1,"active":False})
        self.admin("service-save",{"id":"replacement","kind":"local-worker","version":"1",
                                   "protocol":"research.local/v1","previous":0})
        self.admin("service-grant",{**self.grant,"service":"replacement"})
        result=jobs.work_once(self.state,"p",self.token,job,service_id="replacement")
        self.assertEqual(result["state"],"completed")
        counts={r["service"]:r["usage"]["completed"] for r in self.admin("project-status",{"project":"p"})["grants"]}
        self.assertEqual(counts,{"node":0,"replacement":1})
