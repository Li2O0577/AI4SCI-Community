"""Real HTTP, separate role credentials and a real Git merge; GitHub transport simulated."""
import base64
import hashlib
import hmac
import json
import tempfile
import threading
import unittest
from pathlib import Path

from research import client, exchange, github, server, store
from tests.local_research_pr import ResearchRemote, contract


class ResearchPR(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root/"live"
        store.initialize(self.state,"Research simulation")
        store.project_add(self.state,"lab")
        self.tokens = {}
        for role in ("admin","lead","member","reviewer","integrator"):
            self.grant(role,role)
        self.grant("agent","member","member",["submit","claim","my-feedback","github-my-pr"])
        self.secret = self.root/"webhook"
        self.secret.write_bytes(b"s"*32)
        self.secret.chmod(0o600)
        key = self.root/"private"
        key.touch(mode=0o600)
        github.configure(self.state,"lab","lab/research",12,42,3,key,self.secret)
        self.http = server.make_server(self.state,"127.0.0.1",0)
        thread = threading.Thread(target=self.http.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.url = "http://127.0.0.1:"+str(self.http.server_port)
        self.remote = ResearchRemote(self.root, fork=self._testMethodName != "test_same_repository_and_scoped_identities")
        self.mapping = self.call("admin","github-member-map",member="member",user_id=91)["mapping"]
        self.revision = self.call("lead","publish",task="sediment",title="Field study",statement="Collect site counts",
                acceptance="Review the survey and protected PR",contract=contract())["revision"]
        self.grant("analyst","member")
        self.down = self.call("lead","publish",task="synthesis",title="Compare counts",statement="Compare accepted counts",
            acceptance="Review the summary",slots=2,contract={"outputs":[{"path":"summary.md","format":"markdown"}]})["revision"]
        for key,node in (("source",{"revision":self.revision}),("analysis",{"revision":self.down,"depends_on":["source"],
                    "handoffs":{"source":{"condition":"merged","files":["counts.csv"]}}})):
            plan = self.call("lead","research-map")["plan"]
            proposal = self.call("lead","plan-propose",key=key,previous=plan,rationale="Pass reviewed data",
                            node={"type":"task","title":key,**node})["proposal"]
            self.call("lead","plan-decide",proposal=proposal,decision="approve",rationale="Approved study plan")
        self.claim()

    def grant(self,actor,role,owner=None,scopes=None):
        path = self.root/(actor+".token")
        store.grant(self.state,"lab",actor,role,path,1200,owner=owner,scopes=scopes or ())
        self.tokens[actor]=path.read_text().strip()

    def call(self,actor,action,**body):
        return client.call(self.url,self.tokens[actor],"lab",action,body,store.uid())

    def claim(self):
        self.ticket = self.call("agent","claim",revision=self.revision)
        self.remote.marker = self.ticket["attempt"]

    def sync(self):
        result = github.sync(self.state,[("pr",2)],api=self.remote)
        self.assertEqual(result["errors"],[])

    def submit(self, data, **extra):
        body = {**self.ticket,"statement":"Observed site counts","scope":"One site","ai_disclosure":"Simulated agent",
                "files":{"counts.csv":data},"github_pr":{"number":2,"head":self.remote.head,"base":self.remote.base}}
        return self.call("agent","submit",**dict(body,**extra))

    def event(self, delivery):
        raw = store.canonical({"action":"synchronize","installation":{"id":42},"repository":{"id":12},"pull_request":{"number":2}})
        signature = "sha256="+hmac.new(self.secret.read_bytes(),raw,hashlib.sha256).hexdigest()
        return github.receive(self.state,{"X-Hub-Signature-256":signature,"X-GitHub-Event":"pull_request",
                                         "X-GitHub-Delivery":delivery},raw)

    def test_fork_revision_native_merge_and_withdrawal(self):
        bad = "site,count\nDelta,-1\n"
        first = self.remote.push(bad)
        self.assertFalse(self.event("open")["duplicate"])
        self.assertTrue(self.event("open")["duplicate"])
        self.sync()
        with self.assertRaises(client.ApiError) as mismatch:
            self.submit(bad+"Delta,2\n")
        self.assertEqual(mismatch.exception.code,"github_material_mismatch")
        old = self.submit(bad)
        report = self.call("reviewer","review",claim=old["claim"],verdict="revise",scope="one site",
                           rationale="Recount the negative measurement",requested_changes="Recount Delta",
                           relationship="simulation")["review"]
        check = self.call("agent","github-my-pr",claim=old["claim"])
        self.assertIn("check_required: Counts",check["reasons"])
        self.assertEqual(self.call("agent","my-feedback",claim=old["claim"])["review"]["requested_changes"],"Recount Delta")
        self.remote.open = False
        self.sync()
        self.assertIn("pr_not_open_for_merge",self.call("agent","github-my-pr",claim=old["claim"])["reasons"])
        self.remote.open = True
        self.claim()
        fixed = "site,count\nDelta,8\n"
        final = self.remote.push(fixed)
        self.sync()
        self.assertIn("pr_subject_changed",self.call("agent","github-my-pr",claim=old["claim"])["reasons"])
        new = self.submit(fixed,revision_of=old["claim"],responds_to=[report])
        self.assertEqual(new["revision_of"],old["claim"])
        review = self.call("reviewer","review",claim=new["claim"],verdict="support",scope="single site",
                           rationale="Checked against field log",relationship="simulation")["review"]
        self.remote.check_app = 12
        self.sync()
        with self.assertRaises(client.ApiError) as denied:
            self.call("integrator","decide",claim=new["claim"],review=review,decision="adopted",rationale="site only")
        self.assertEqual(denied.exception.code,"github_acceptance_pending")
        self.remote.check_app = 17
        self.sync()
        decision = self.call("integrator","decide",claim=new["claim"],review=review,decision="adopted",rationale="site only")["decision"]
        self.remote.protected = False
        self.sync()
        self.assertIn("repository_rules_pending",self.call("integrator","github-merge-readiness",claim=new["claim"])["reasons"])
        self.remote.protected = True
        self.sync()
        self.assertTrue(self.call("integrator","github-merge-readiness",claim=new["claim"])["ready"])
        args = dict(claim=new["claim"],head=final,base=self.remote.base,decision=decision)
        handoff = self.call("integrator","github-merge-handoff",**args)["handoff"]
        with self.assertRaises(client.ApiError) as early:
            self.call("analyst","claim",revision=self.down)
        self.assertEqual(early.exception.code,"execution_dependency")
        merged = self.remote.merge()
        self.sync()
        self.sync()
        state = self.call("agent","github-my-pr",claim=new["claim"])
        self.assertEqual((state["merged"],state["adoption"]),(True,"adopted"))
        result = state["merge_receipt"]
        self.assertEqual((result["merge_sha"],result["parents"],result["result"],result["handoff"]),
                         (merged,[self.remote.base,final],"materials_matched",handoff))
        records = self.call("reviewer","github-status")
        self.assertEqual(len(records["merge_receipts"]),1)
        self.assertEqual([r["data"]["head"] for r in records["research_submissions"]],[first,final])
        down = self.call("analyst","claim",revision=self.down)
        context = self.call("analyst","task-context",attempt=down["attempt"])
        premise, = context["execution"]["prerequisites"]
        self.assertEqual((premise["merge_sha"],premise["merge_receipt"],premise["merge_handoff"],premise["decision"]),
                         (merged,state["merge_receipt_id"],handoff,decision))
        artifact = self.call("analyst","input-file",attempt=down["attempt"],manifest=premise["manifest"],name="counts.csv")
        self.assertEqual(base64.b64decode(artifact["base64"]),fixed.encode())
        self.call("integrator","withdraw",claim=new["claim"],decision=decision,rationale="Retracted field calibration")
        state = self.call("agent","github-my-pr",claim=new["claim"])
        self.assertTrue(state["merged"])
        self.assertNotEqual(state["adoption"],"adopted")
        with self.assertRaises(client.ApiError) as withdrawn:
            self.call("member","claim",revision=self.down)
        self.assertEqual(withdrawn.exception.code,"execution_dependency")
        retained = self.call("analyst","task-context",attempt=down["attempt"])
        self.assertEqual(retained["execution"],context["execution"])
        self.assertTrue(retained["status"]["needs_review"])
        self.assertEqual(exchange.inspect(self.call("lead","export"))["integrity"],"verified")

    def test_same_repository_and_scoped_identities(self):
        data = "site,count\nDelta,1\n"
        self.remote.push(data)
        self.remote.author = 92
        self.sync()
        with self.assertRaises(client.ApiError) as err:
            self.submit(data)
        self.assertEqual(err.exception.code,"github_identity_mismatch")
        self.remote.author = 91
        self.remote.marker = "f"*32
        self.sync()
        with self.assertRaises(client.ApiError) as err:
            self.submit(data)
        self.assertEqual(err.exception.code,"github_pr_binding")
        self.remote.marker = self.ticket["attempt"]
        self.sync()
        new = self.submit(data)
        self.assertEqual(self.call("agent","github-my-pr",claim=new["claim"])["head"],self.remote.head)
        with self.assertRaises(client.ApiError):
            self.call("member","github-my-pr",claim=new["claim"])
        self.event("changed")
        state = self.call("agent","github-my-pr",claim=new["claim"])
        self.assertIn("sync_needed",state["reasons"])

    def test_adoption_retains_checks_after_remote_observation_changes(self):
        data = "site,count\nDelta,3\n"
        head = self.remote.push(data)
        self.sync()
        claim = self.submit(data)["claim"]
        review = self.call("reviewer","review",claim=claim,verdict="support",scope="site counts",
                           rationale="Survey agrees",relationship="simulated external reviewer")["review"]
        decision = self.call("integrator","decide",claim=claim,review=review,decision="adopted",
                             rationale="Counts for one site only")["decision"]
        self.remote.marker = ""
        self.remote.check_app = 72
        self.sync()
        status = self.call("integrator","github-merge-readiness",claim=claim)
        self.assertTrue(status["adoption"] == "needs_review")
        self.assertIn("pr_contract_changed",status["reasons"])
        self.assertIn("check_required: Counts",status["reasons"])
        with self.assertRaises(client.ApiError) as refused:
            self.call("integrator","github-merge-handoff",claim=claim,decision=decision,head=head,base=self.remote.base)
        self.assertEqual(refused.exception.code,"github_merge_not_ready")
        archive=self.call("lead","export")
        self.assertEqual(exchange.inspect(archive)["integrity"],"verified")
        record=next(r for r in archive["records"] if r["id"] == decision)
        evidence=record["data"]["github_checks"]
        self.assertEqual((evidence["head"],evidence["base"]),(head,self.remote.base))
        self.assertEqual(evidence["checks"],[{"name":"Counts","app_id":17,"id":39,
                                              "status":"completed","conclusion":"success"}])
        archive.pop("exchange")
        evidence["checks"][0]["app_id"] = 72
        with self.assertRaisesRegex(exchange.InvalidArchive,"required App"):
            exchange.inspect(archive)

    def auto_submission(self):
        spec=contract()
        spec["github"].update(auto_self_check=True,required_checks=[])
        spec["checks"]=[{"id":"oscillator-energy","version":"1","artifact":"counts.csv"}]
        self.revision=self.call("lead","publish",task="autocheck",title="Samples",
            statement="Verify sampled energy",acceptance="Sampled times only",contract=spec)["revision"]
        self.claim()
        data="t,x,v\n0,1,0\n1,0,1\n"
        self.remote.push(data)
        repo=self.remote.repo
        self.remote.repo=lambda path: ({"total_count":0,"check_runs":[]} if "/check-runs?" in path else repo(path))
        self.sync()
        body={**self.ticket,"statement":"Stable energy","scope":"Sample times","ai_disclosure":"Simulation",
              "files":{"counts.csv":data},"github_pr":{"number":2,"head":self.remote.head,"base":self.remote.base}}
        return lambda:client.call(self.url,self.tokens["agent"],"lab","submit",body,key="frozen-auto-submission")

    def test_pr_auto_job_one_reservation_is_an_author_self_check(self):
        from research import jobs
        self.grant("worker","verifier")
        submit=self.auto_submission()
        original=submit()
        self.assertEqual(submit(),original)
        job=original["auto_check"]["job"]
        budget=self.call("admin","check-budget")
        self.assertEqual((budget["reserved"],budget["settled"]),(1,0))
        completed=jobs.work_once(self.state,"lab",self.tokens["worker"],job)
        self.assertEqual(completed["outcome"],"pass")
        state=self.call("agent","github-my-pr",claim=original["claim"])
        self.assertEqual(state["auto_check"]["report"],completed["report"])
        report=self.call("lead","record",kind="report",id=completed["report"])["data"]
        self.assertEqual((report["provenance"],report["requester"],report["responsible_owner"]),
                         ("author_self_check","agent","member"))
        claim=original["claim"]
        def review(report):
            return self.call("reviewer","review",claim=claim,report=report,verdict="support",scope="sample times",
                             relationship="simulated independent role",rationale="Examined sample values")["review"]
        with self.assertRaises(client.ApiError) as exc:
            self.call("integrator","decide",claim=claim,review=review(completed["report"]),decision="adopted",rationale="scope")
        self.assertEqual(exc.exception.code,"self_review")
        independent=self.call("reviewer","check",claim=claim)
        self.call("integrator","decide",claim=claim,review=review(independent["report"]),decision="adopted",rationale="scope")
        self.assertEqual(self.call("admin","check-budget")["settled"],2)

    def test_auto_budget_deferral_preserves_material_and_receipt(self):
        self.call("admin","check-budget-set",limit=0)
        submit=self.auto_submission()
        original=submit()
        self.assertEqual(original["auto_check"],{"state":"deferred","reason":"budget_exhausted","provenance":"author_self_check"})
        self.assertEqual(self.call("admin","check-budget")["reserved"],0)
        self.assertEqual(self.call("member","record",kind="manifest",id=original["manifest"])["data"]["files"]["counts.csv"]["text"],
                         "t,x,v\n0,1,0\n1,0,1\n")
        self.call("admin","check-budget-set",limit=1)
        self.assertEqual(submit(),original)
        self.assertEqual(self.call("admin","check-budget")["reserved"],0)
        report=self.call("reviewer","check",claim=original["claim"])
        self.assertEqual(report["outcome"],"pass")

    def test_agent_revocation_before_auto_start_releases_reservation(self):
        from research import jobs
        self.grant("worker","verifier")
        original=self.auto_submission()()
        self.call("member","undelegate",agent="agent")
        failed=jobs.work_once(self.state,"lab",self.tokens["worker"],original["auto_check"]["job"])
        self.assertEqual((failed["state"],failed["reason"]),("failed","requester_authority_changed"))
        self.assertEqual(self.call("reviewer","check-budget")["settled"],0)

    def test_native_queue_checks_exact_candidate_and_reconciles_lost_reply(self):
        from research import merge_queue
        spec=contract()
        spec["github"]["merge_mode"]="service_queue"
        self.revision=self.call("lead","publish",task="queue",title="Independent count",statement="Count samples",
                                acceptance="Scoped expert decision and protected branch",contract=spec)["revision"]
        self.claim()
        data="site,count\nDelta,3\n"
        head=self.remote.push(data)
        self.sync()
        claim=self.submit(data)["claim"]
        checks=[]
        queued=[]
        repo=self.remote.repo
        enabled=False
        required_rule=False
        candidate_runs={}
        def read(path,payload=None):
            if path.startswith("/rules/branches/"):
                return ([{"type":"merge_queue","parameters":{"merge_method":"MERGE","max_entries_to_merge":1}},
                         {"type":"required_status_checks","parameters":{"required_status_checks":[
                             {"context":merge_queue.CHECK,"integration_id":3}]+([{"context":"Counts","integration_id":17}] if required_rule else [])}}] if enabled else [])
            if path=="/check-runs":
                checks.append({**payload,"app":{"id":3}})
                return checks[-1]
            if "?check_name=" in path:
                selected=[r for r in checks if r["head_sha"]==path.split("/")[2]]
                return {"total_count":len(selected),"check_runs":selected}
            if path.startswith("/commits/") and path.split("/")[2] in candidate_runs:
                runs=candidate_runs[path.split("/")[2]]
                return {"total_count":len(runs),"check_runs":runs}
            return repo(path,payload)
        self.remote.repo=read
        entry = {"id":"queue-2","pullRequest":{"number":2},"baseCommit":{"oid":self.remote.base},"headCommit":{}}
        self.remote.queue_state=lambda n:{"mergeQueueEntry":entry,"id":"pull/2","baseRefOid":self.remote.base,"headRefOid":head,
                                           "isInMergeQueue":bool(queued),"merged":False}
        sends=[]
        def enqueue(pr,expected,key):
            sends.append(key)
            if len(sends)==1:
                raise OSError("Simulated disconnection before GitHub received the request")
            self.assertEqual((pr,expected),("pull/2",head))
            queued.append(key)
            raise OSError("Simulated lost response after accepting the queued entry")
        self.remote.enqueue=enqueue
        def tick():
            return merge_queue.supervise(self.state,self.remote)
        self.assertEqual(tick()["queued"],0)
        review=self.call("reviewer","review",claim=claim,verdict="support",scope="samples",rationale="Inspected",
                         relationship="simulation")["review"]
        self.call("integrator","decide",claim=claim,review=review,decision="adopted",rationale="Fixed sample")
        self.assertEqual(tick()["queued"],0)
        enabled=True
        self.assertEqual(tick()["eligible"],0)
        required_rule=True
        self.assertEqual(tick()["queued"],0)
        self.assertEqual(tick()["queued"],0)
        self.assertEqual(len(sends),1)
        unknown, = [r for r in self.call("admin","service-overview")["github"]["merge_queue"] if r["state"]=="unknown"]
        self.call("admin","github-queue-retry",key=unknown["key"],reason="Operator checked that PR is open and absent from queue")
        self.assertEqual(tick()["queued"],0)
        self.assertEqual(tick()["queued"],1)
        self.assertEqual(len(set(sends)),1)
        self.assertEqual(len(queued),1)
        tree=self.remote.git(self.remote.path,"rev-parse",head+"^{tree}")
        def candidate(base):
            return self.remote.git(self.remote.path,"commit-tree",tree,"-p",base,"-p",head,"-m","Queue candidate")
        def group(base,sha,delivery):
            entry["headCommit"] = {"oid":sha}
            obj={"action":"checks_requested","installation":{"id":42},"repository":{"id":12},
                 "merge_group":{"head_sha":sha,"base_sha":base,"base_ref":"refs/heads/main",
                                "head_ref":"refs/heads/gh-readonly-queue/main/pr-2-"+sha}}
            raw=store.canonical(obj)
            sig="sha256="+hmac.new(self.secret.read_bytes(),raw,hashlib.sha256).hexdigest()
            return github.receive(self.state,{"X-Hub-Signature-256":sig,"X-GitHub-Event":"merge_group",
                                             "X-GitHub-Delivery":delivery},raw)
        other=self.remote.git(self.remote.path,"commit-tree",tree,"-p",self.remote.base,"-m","Concurrent base")
        stale=candidate(other)
        group(other,stale,"different-base")
        self.assertEqual(tick()["candidates_confirmed"],0)
        sha=candidate(self.remote.base)
        group(self.remote.base,sha,"exact")
        self.assertTrue(group(self.remote.base,sha,"exact")["duplicate"])
        checked={"app":{"id":17},"name":"Counts","head_sha":sha,"status":"completed","conclusion":"success","id":71}
        for runs in ([],[dict(checked,head_sha=head)],[dict(checked,app={"id":91})],
                     [dict(checked,conclusion="failure")],[checked,dict(checked,id=72)]):
            candidate_runs[sha]=runs
            self.assertEqual(tick()["candidates_confirmed"],0)
        candidate_runs[sha]=[checked]
        self.assertEqual(tick()["candidates_confirmed"],1)
        self.assertEqual(tick()["candidates_confirmed"],1)
        self.assertEqual([c["head_sha"] for c in checks],[head,sha])
        self.remote.git(self.remote.path,"merge","--ff-only",sha)
        self.remote.merge_commit=sha
        self.remote.open=False
        self.sync()
        receipt=self.call("agent","github-my-pr",claim=claim)["merge_receipt"]
        self.assertEqual(receipt["result"],"materials_matched")
        self.assertEqual(receipt["queue_admission"]["candidate"],sha)
        self.assertEqual(receipt["queue_admission"]["candidate_checks"],[{"name":"Counts","app_id":17,"run":71,"head_sha":sha}])
        self.assertEqual(exchange.inspect(self.call("lead","export"))["integrity"],"verified")
