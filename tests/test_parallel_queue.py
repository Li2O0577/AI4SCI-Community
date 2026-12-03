"""The platform and Git are real. This transport models a protected one-entry GitHub queue."""
import hashlib
import hmac
import unittest

from research import exchange, github, merge_queue, ops, store
from research.github_compare import operator_context
from tests import test_research_pr as research_pr
from tests.local_research_pr import contract


class ParallelQueue(unittest.TestCase):
    grant = research_pr.ResearchPR.grant
    call = research_pr.ResearchPR.call
    claim = research_pr.ResearchPR.claim

    def setUp(self):
        research_pr.ResearchPR.setUp(self)
        self.pulls = {}
        self.checks = []
        self.enqueued = set()
        self.cancelled = []
        self.unreadable = set()
        self.inject = None
        self.required = []
        self.ci_status = {}
        self.read = self.remote.repo
        self.remote.repo = self.repo
        self.remote.queue_state = self.queue_state
        self.remote.enqueue = lambda pr, head, key: self.enqueued.add(int(pr))
        self.remote.dequeue = lambda pr, key: self.enqueued.discard(int(pr))
        self.remote.update_admission = self.update_admission

    def update_admission(self, run_id):
        self.cancelled.append(run_id)
        run = next(run for run in self.checks if run["id"] == run_id)
        run.update(conclusion="failure")

    def queue_state(self, number):
        pull = self.pulls[number]
        return {"id":str(number), "baseRefOid":pull["base"], "headRefOid":pull["head"],
                "isInMergeQueue":number in self.enqueued, "merged":bool(pull.get("merged")),
                "mergeQueueEntry":{"id":"entry-"+str(number),"pullRequest":{"number":number},
                    "baseCommit":{"oid":pull["base"]},"headCommit":{"oid":pull.get("candidate")}}}

    def repo(self, path, payload=None):
        if path.startswith("/rules/"):
            return [{"type":"merge_queue","parameters":{"merge_method":"MERGE","max_entries_to_merge":1}},
                    {"type":"required_status_checks","parameters":{"required_status_checks":[
                        {"integration_id":3,"context":merge_queue.CHECK}]+[{"integration_id":r["app_id"],"context":r["name"]}
                        for r in self.required]}}]
        if path == "/check-runs":
            self.checks.append({**payload,"id":len(self.checks)+1,"app":{"id":3}})
            return self.checks[-1]
        if path.startswith("/commits/"):
            runs = [r for r in self.checks if r["head_sha"] == path.split("/")[2]]
            sha = path.split("/")[2]
            if "?check_name=" not in path:
                runs += [{"id":1001,"head_sha":sha,"name":r["name"],"app":{"id":r["app_id"]},
                          "status":"completed","conclusion":self.ci_status.get(sha,"success")} for r in self.required]
            if self.inject and "?check_name=" in path:
                callback, self.inject = self.inject, None
                callback()
            return {"total_count":len(runs),"check_runs":runs}
        if path.startswith("/pulls/"):
            number = int(path.split("/")[2])
            p = self.pulls[number]
            if path.endswith("/files?per_page=100"):
                return [{"status":"added","filename":p["name"],"sha":self.remote.git(
                    self.remote.path,"rev-parse",p["head"]+":"+p["name"])}]
            self.remote.head, self.remote.marker = p["head"], p["attempt"]
            self.remote.merge_commit = p.get("merged")
            self.remote.open = not self.remote.merge_commit
            result = self.read("/pulls/2")
            result.update(id=100+number,number=number)
            return result
        if path.startswith("/git/commits/") and path.rsplit("/",1)[1] in self.unreadable:
            raise store.Error("github_http_404","Candidate was removed",502)
        return self.read(path,payload)

    def prepare(self, number, name):
        remote = self.remote
        spec = contract()
        spec["github"].update(merge_mode="service_queue",required_checks=self.required)
        spec["outputs"] = [{"path":name,"format":"text"}]
        rev = self.call("lead","publish",task="parallel-"+str(number),title="Independent field log",
                        statement="Inspect samples",acceptance="Scoped observation",contract=spec)["revision"]
        ticket = self.call("agent","claim",revision=rev)
        repo = self.root/("work-"+str(number))
        remote.git(self.root,"clone","-q",str(remote.path),str(repo))
        remote.commit_as(repo)
        data = "Sample "+str(number)+"\n"
        (repo/name).write_text(data)
        remote.git(repo,"add",name)
        remote.git(repo,"commit","-qm","Sample observation")
        remote.git(repo,"push","-q","origin","HEAD:refs/pull/"+str(number)+"/head")
        head = remote.git(repo,"rev-parse","HEAD")
        p = self.pulls[number] = dict(head=head, base=remote.base, name=name, attempt=ticket["attempt"])
        self.assertEqual(github.sync(self.state,[("pr",number)],api=remote)["errors"],[])
        p["claim"] = self.call("agent","submit",**ticket,statement="Field sample",scope="One observation",
            ai_disclosure="Simulated member",files={name:data},
            github_pr={"number":number,"head":head,"base":remote.base})["claim"]
        review = self.call("reviewer","review",claim=p["claim"],verdict="support",scope="one sample",
                           rationale="Checked materials",relationship="independent")["review"]
        p["decision"] = self.call("integrator","decide",claim=p["claim"],review=review,
                                  decision="adopted",rationale="Sample confirmed")["decision"]
        tree = remote.git(repo,"rev-parse","HEAD^{tree}")
        sha = remote.git(remote.path,"commit-tree",tree,"-p",remote.base,"-p",head,"-m","Candidate "+str(number))
        p["candidate"] = sha
        self.group(sha,number)
        return p

    def group(self, sha, number=2):
        raw = store.canonical({"action":"checks_requested","installation":{"id":42},"repository":{"id":12},
            "merge_group":{"head_sha":sha,"base_sha":self.remote.base,"base_ref":"refs/heads/main",
                           "head_ref":"refs/heads/gh-readonly-queue/main/pr-"+str(number)+"-"+sha}})
        sig = hmac.new(self.secret.read_bytes(),raw,hashlib.sha256).hexdigest()
        return github.receive(self.state,{"X-Hub-Signature-256":"sha256="+sig,"X-GitHub-Event":"merge_group",
                                         "X-GitHub-Delivery":"delivery-"+sha},raw)

    def withdraw(self, p):
        self.call("integrator","withdraw",claim=p["claim"],decision=p["decision"],rationale="New field calibration")

    def tick(self):
        return merge_queue.supervise(self.state,self.remote)

    def test_many_real_trees_independent_even_after_candidate_disappears(self):
        pulls = [self.prepare(2,"north.txt"),self.prepare(3,"south.txt"),self.prepare(4,"north.txt")]
        self.assertEqual(self.tick()["candidates_confirmed"],3)
        missing = "c"*40
        self.unreadable.add(missing)
        self.group(missing)
        self.assertEqual(self.tick()["candidates_confirmed"],3)
        self.unreadable.add(pulls[1]["candidate"])
        tick = self.tick()
        self.assertEqual((tick["candidates_confirmed"],tick["error_count"]),(2,1))
        self.assertEqual(tick["errors"][0]["pr"],3)
        self.unreadable.clear()
        self.assertEqual(self.enqueued,{2,3,4})
        self.assertEqual({c["head_sha"] for c in self.checks},
                         {p[k] for p in pulls for k in ("head","candidate")})
        self.assertEqual(len(self.checks),6)
        self.pulls[2]["base"] = self.pulls[3]["head"]
        self.assertEqual(self.tick()["candidates_confirmed"],2)
        self.assertNotIn(2,self.enqueued)
        self.assertTrue(all(r["conclusion"]=="failure" for r in self.checks
                            if r["head_sha"] in (pulls[0]["head"],pulls[0]["candidate"])))

    def test_revocation_between_remote_read_and_admission_write(self):
        p = self.prepare(2,"log.txt")
        self.inject = lambda:self.withdraw(p)
        self.tick()
        self.assertEqual(self.checks,[])
        self.assertEqual(self.enqueued,set())

    def test_withdrawn_queued_check_invalidated_and_external_merge_reconciled(self):
        p = self.prepare(2,"log.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        self.withdraw(p)
        def offline(number):
            raise store.Error("queue_remote_unknown","Queue temporarily offline",502)
        self.remote.queue_state = offline
        self.assertEqual(self.tick()["error_count"],1)
        self.assertEqual(set(self.cancelled),{1,2})
        self.remote.queue_state = self.queue_state
        self.tick()
        self.tick()
        self.assertEqual(self.enqueued,set())
        self.assertEqual(set(self.cancelled),{1,2})
        self.assertEqual(len(self.cancelled),2)
        self.remote.git(self.remote.path,"merge","--no-ff","-m","External delayed merge",p["head"])
        p["merged"] = self.remote.git(self.remote.path,"rev-parse","main")
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        self.tick()
        self.tick()
        status = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertTrue(status["merged"])
        self.assertTrue(status["repository_merge_needs_review"])
        alert, = self.call("admin","service-overview")["github"]["merge_alerts"]
        self.assertEqual((alert["pr"],alert["merge_sha"]),(2,p["merged"]))
        self.call("admin","github-queue-acknowledge",alert=alert["id"],reason="Expert notified and correction scheduled")
        self.assertEqual(self.call("admin","service-overview")["github"]["merge_alerts"],[])
        self.assertEqual(self.remote.git(self.remote.path,"rev-parse","main"),p["merged"])
        self.assertEqual(exchange.inspect(self.call("lead","export"))["integrity"],"verified")

    def test_different_merge_object_with_identical_parents_and_tree_requires_review(self):
        p = self.prepare(2,"field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        git = lambda *args:self.remote.git(self.remote.path,*args)
        git("merge","--no-ff","-m","Equivalent tree integrated outside admitted queue object",p["head"])
        p["merged"] = git("rev-parse","main")
        self.assertNotEqual(p["merged"],p["candidate"])
        self.assertEqual(git("show","-s","--format=%P %T",p["merged"]),
                         git("show","-s","--format=%P %T",p["candidate"]))
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        status = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertEqual(status["merge_receipt"]["result"],"materials_matched")
        self.assertEqual(status["merge_receipt"]["merge_sha"],p["merged"])
        self.assertTrue(status["merge_receipt"]["queue_admission_unconfirmed"])
        self.assertEqual(status["adoption"],"needs_review")
        self.assertTrue(status["repository_merge_needs_review"])

    def test_legacy_success_receipt_is_rechecked_against_its_actual_merge_sha(self):
        p = self.prepare(2,"field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        self.remote.git(self.remote.path,"merge","--no-ff","-m","Legacy equivalent merge",p["head"])
        p["merged"] = self.remote.git(self.remote.path,"rev-parse","main")
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        assessment = self.call("integrator","github-merge-readiness",claim=p["claim"])
        legacy = dict(assessment["merge_receipt"],queue_admission_unconfirmed=False)
        legacy.pop("queue_admission")
        with store.transaction(self.state) as (db,meta):
            historical = operator_context(db,meta,"lab").put("github_merge_receipt",legacy)["id"]
        pending = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertEqual((pending["merge_receipt_id"],pending["adoption"]),(historical,"needs_review"))
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        checked = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertNotEqual(checked["merge_receipt_id"],historical)
        self.assertTrue(checked["merge_receipt"]["queue_admission_unconfirmed"])
        self.assertIsNone(checked["merge_receipt"]["queue_admission"])
        self.assertEqual(self.call("lead","record",kind="github_merge_receipt",id=historical)["data"],legacy)

    def test_restored_generation_keeps_original_admission_in_the_historical_receipt(self):
        p = self.prepare(2,"field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        self.remote.git(self.remote.path,"merge","--ff-only",p["candidate"])
        p["merged"] = self.remote.git(self.remote.path,"rev-parse","main")
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        historical = self.call("integrator","github-merge-readiness",claim=p["claim"])["merge_receipt"]
        backup, restored = self.root/"backup", self.root/"restored"
        ops.backup(self.state,backup)
        ops.restore(backup,restored,(self.state/"authority.path").read_text())
        github.configure(restored,"lab","lab/research",12,42,3,self.root/"private",self.secret)
        self.assertEqual(github.sync(restored,[("pr",2)],api=self.remote)["errors"],[])
        fresh = self.root/"restored-lead.token"
        store.grant(restored,"lab","lead","lead",fresh,1200)
        token = fresh.read_text().strip()
        status = store.dispatch(restored,token,"lab","github-merge-readiness",{"claim":p["claim"]},None)
        self.assertNotEqual(historical["generation"],status["merge_receipt"]["generation"])
        self.assertEqual(historical["queue_admission"]["candidate"],p["merged"])
        self.assertIsNone(status["merge_receipt"]["queue_admission"])
        self.assertTrue(status["repository_merge_needs_review"])
        self.assertEqual(exchange.inspect(store.dispatch(restored,token,"lab","export",{},None))["integrity"],"verified")

    def test_external_merge_keeps_superseded_check_for_review(self):
        self.required = [{"name":"Field review","app_id":17}]
        p = self.prepare(2,"field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        self.ci_status[p["head"]] = "failure"
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        self.remote.git(self.remote.path,"merge","--ff-only",p["candidate"])
        p["merged"] = self.remote.git(self.remote.path,"rev-parse","main")
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        status = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertEqual(status["merge_receipt"]["result"],"materials_matched")
        self.assertTrue(status["merge_receipt"]["changed_checks_before_merge"])
        self.assertTrue(status["repository_merge_needs_review"])
        self.assertEqual(status["adoption"],"needs_review")

    def test_actual_merge_survives_unavailable_material_and_recovers_on_reread(self):
        p = self.prepare(2,"field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        self.remote.git(self.remote.path,"merge","--ff-only",p["candidate"])
        p["merged"] = self.remote.git(self.remote.path,"rev-parse","main")
        self.unreadable.add(p["merged"])
        sync = github.sync(self.state,[("pr",2)],api=self.remote)
        self.assertEqual(sync["errors"][0]["reason"],"github_http_404")
        status = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertEqual(status["merge_receipt"]["merge_sha"],p["merged"])
        self.assertEqual(status["merge_receipt"]["result"],"materials_unavailable")
        self.assertTrue(status["repository_merge_needs_review"])
        self.unreadable.clear()
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        status = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertEqual(status["merge_receipt"]["result"],"materials_matched")
        self.assertFalse(status["repository_merge_needs_review"])
        self.assertEqual(status["merge_receipt"]["queue_admission"]["candidate"],p["merged"])
        archive = self.call("lead","export")
        self.assertEqual(exchange.inspect(archive)["integrity"],"verified")
        archive.pop("exchange")
        receipt = next(r["data"] for r in archive["records"] if r["id"]==status["merge_receipt_id"])
        receipt["queue_admission"]["candidate"] = p["head"]
        with self.assertRaisesRegex(exchange.InvalidArchive,"approved Git candidate"):
            exchange.inspect(archive)
        self.assertEqual(len(self.call("admin","github-status")["merge_receipts"]),2)

    def test_merge_after_candidate_ci_changes_requires_expert_review(self):
        self.required = [{"name":"Field review","app_id":17}]
        p = self.prepare(2,"field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"],1)
        self.ci_status[p["candidate"]] = "failure"
        self.assertEqual(self.tick()["candidates_confirmed"],0)
        self.remote.git(self.remote.path,"merge","--ff-only",p["candidate"])
        p["merged"] = self.remote.git(self.remote.path,"rev-parse","main")
        self.assertEqual(github.sync(self.state,[("pr",2)],api=self.remote)["errors"],[])
        status = self.call("integrator","github-merge-readiness",claim=p["claim"])
        self.assertEqual(status["merge_receipt"]["result"],"materials_matched")
        self.assertTrue(status["merge_receipt"]["queue_admission_unconfirmed"])
        self.assertEqual(status["adoption"],"needs_review")

    def demote_and_restore_member(self):
        from research import client
        for previous, new in (("member", "observer"), ("observer", "member")):
            client.call(self.url, self.tokens["admin"], "lab", "membership-role",
                        {"actor": "member", "previous_role": previous, "role": new}, store.uid())

    def test_reinstatement_does_not_revive_previous_pr_authorization(self):
        p = self.prepare(2, "field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"], 1)
        self.demote_and_restore_member()
        status = self.call("integrator", "github-merge-readiness", claim=p["claim"])
        self.assertIn("identity_reauthorization_needed", status["reasons"])
        self.assertEqual(status["adoption"], "adopted")
        mappings = [r for r in self.call("lead", "history")["records"] if r["kind"] == "github_identity"]
        retired = next(r for r in mappings if r["data"].get("previous") == self.mapping)
        self.call("admin", "github-member-map", member="member", user_id=91, previous=retired["id"])
        self.assertIn("identity_reauthorization_needed", self.call(
            "lead", "github-merge-readiness", claim=p["claim"])["reasons"])
        self.tick()
        self.assertEqual(self.enqueued, set())
        self.assertEqual(set(self.cancelled), {1, 2})

    def test_external_merge_during_membership_loss_records_authority_review(self):
        p = self.prepare(2, "field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"], 1)
        from research import client
        client.call(self.url, self.tokens["admin"], "lab", "membership-revoke",
                    {"actor": "member", "previous_role": "member"}, store.uid())
        self.remote.git(self.remote.path, "merge", "--ff-only", p["candidate"])
        p["merged"] = self.remote.git(self.remote.path, "rev-parse", "main")
        self.assertEqual(github.sync(self.state, [("pr", 2)], api=self.remote)["errors"], [])
        status = self.call("integrator", "github-merge-readiness", claim=p["claim"])
        self.assertTrue(status["merged"])
        self.assertTrue(status["repository_merge_needs_review"])
        self.assertEqual(status["adoption"], "needs_review")
        self.assertEqual(status["merge_receipt"]["result"], "materials_matched")
        self.assertIn("responsible_member_inactive", status["merge_receipt"]["member_authority_unconfirmed"])
        self.assertEqual(exchange.inspect(self.call("lead", "export"))["integrity"], "verified")
        self.assertEqual(len(self.call("admin", "service-overview")["github"]["merge_alerts"]), 1)

    def test_role_change_after_reconciliation_preserves_observed_merge_and_adoption(self):
        p = self.prepare(2, "field.txt")
        self.assertEqual(self.tick()["candidates_confirmed"], 1)
        self.remote.git(self.remote.path, "merge", "--ff-only", p["candidate"])
        p["merged"] = self.remote.git(self.remote.path, "rev-parse", "main")
        self.assertEqual(github.sync(self.state, [("pr", 2)], api=self.remote)["errors"], [])
        receipt = self.call("lead", "github-merge-readiness", claim=p["claim"])["merge_receipt_id"]
        self.demote_and_restore_member()
        self.assertEqual(github.sync(self.state, [("pr", 2)], api=self.remote)["errors"], [])
        status = self.call("integrator", "github-merge-readiness", claim=p["claim"])
        self.assertEqual(status["merge_receipt_id"], receipt)
        self.assertEqual(status["adoption"], "adopted")
        self.assertFalse(status["repository_merge_needs_review"])

    def test_new_execution_requirement_withdraws_queued_candidate(self):
        p = self.prepare(2, "sample.txt")
        self.assertEqual(self.tick()["candidates_confirmed"], 1)
        claim = self.call("lead", "record", kind="claim", id=p["claim"])
        plan = self.call("lead", "research-map")["plan"]
        proposed = self.call("lead", "plan-propose", key="queued-study", previous=plan, rationale="Calibrate input",
                             node={"type":"task", "title":"Delayed calibration", "revision":claim["data"]["revision"],
                                   "depends_on":["source"]})["proposal"]
        self.call("lead", "plan-decide", proposal=proposed, decision="approve", rationale="Required for the study")
        status = self.call("integrator", "github-merge-readiness", claim=p["claim"])
        self.assertEqual(status["adoption"], "needs_review")
        self.tick()
        self.assertEqual(self.enqueued, set())
        self.assertEqual(set(self.cancelled), {1, 2})
