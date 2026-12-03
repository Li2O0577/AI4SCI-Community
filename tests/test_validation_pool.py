"""Actual HTTP dispatch and credential-free rule processes against two project scopes."""
import json
from pathlib import Path
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import unittest
from unittest.mock import patch

from research import client, exchange, jobs, server, service_registry, store
from tests.test_verification import ResearchFixture


class ValidationPoolTest(ResearchFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = Path(self.tmp.name)
        self.rules_dir = self.root / "rules"
        self.rules_dir.mkdir()
        self.rules = []
        for name, field in (("count", "items"), ("length", "label")):
            script = ("import json,pathlib,sys\n"
                      "value=json.loads((pathlib.Path(sys.argv[1])/'observation.json').read_bytes())\n"
                      f"size=len(value[{field!r}])\n"
                      "print(json.dumps({'outcome':'pass' if size>0 else 'fail','reason':'size='+str(size),"
                      "'scope':'fixed observation','limitations':'sample only'}))\n")
            sha = store.digest(script.encode())
            (self.rules_dir / (sha + ".py")).write_text(script)
            self.rules.append({"id":name,"version":"1","formats":["json"],"resources":{"cpu":1},
                               "environment":"observatory-2","rule_sha256":sha})
        store.project_add(self.state,"q")
        self.credentials = {("p",k):v for k,v in self.tokens.items()}
        for proj in ("p","q"):
            for actor in ("north","south","reviewer","lead","member"):
                if (proj,actor) in self.credentials:
                    continue
                path = self.root / f"{proj}-{actor}.token"
                role = "verifier" if actor in ("north","south") else actor
                store.grant(self.state,proj,actor,role,path,1800)
                self.credentials[proj,actor] = path.read_text().strip()
        http = server.make_server(self.state,port=0)
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.url = f"http://127.0.0.1:{http.server_port}"
        for actor in ("north","south"):
            spec = {"id":actor,"kind":"independent","protocol":"research.validation-service/v2",
                    "version":"1","resources":{"cpu":1},"rules":self.rules,"capacity":2,"previous":0}
            with store.transaction(self.state) as (db,meta):
                service_registry.save(db,meta,"test-operator",spec)
            self.grant(actor, "p")

    def grant(self,actor,project,active=True,previous=0):
        with store.transaction(self.state) as (db,meta):
            service_registry.grant(db,meta,"test-operator",{
                "service":actor,"project":project,"actor":actor,"capacity":2,"previous":previous,"active":active})

    def http(self, actor, action, project="p", **data):
        return client.call(self.url,self.credentials[project,actor],project,action,data)

    def check(self, project="p", rules=("count","length"), optional=(), priority=0):
        checks = []
        for name in rules:
            index = 0 if name=="count" else 1
            checks.append({"id":name,"version":"1","artifact":"observation.json","required":name not in optional,
                           "scheduling":{"rule_sha256":self.rules[index]["rule_sha256"],"timeout_seconds":5 if not index else 3600,
                           "queue_timeout_seconds":300,"max_attempts":2,"environment":"observatory-2","resources":{"cpu":1}}})
        contract = {"priority":priority, "checks":checks,"outputs":[{"path":"observation.json","format":"json"}]}
        published = self.http("lead","publish",project,task=store.uid(),title="Sample",statement="Compare observations",
                              acceptance="Check required fields and review",contract=contract)
        ticket = self.http("member","claim",project,revision=published["revision"])
        item = self.http("member","submit",project,**ticket,scope="one observation",statement="Observed sample",
                         ai_disclosure="fixture",files={"observation.json":'{"items":[1,2],"label":"AD"}'})
        return item["claim"],self.http("reviewer","check",project,claim=item["claim"])["job"]

    def poll(self, actor, run, project="p"):
        return self.http(actor,"validation-take",project,provider="independent",run=run)

    def binding(self, ticket, run):
        return {"id":ticket["request"]["id"],"request_sha256":ticket["request_sha256"],"run":run}

    def finish(self, actor, run, ticket, project="p"):
        result = {"outcome":"pass","rule_sha256":ticket["request"]["service"]["rule_sha256"],
                  "reason":"Positive observed size","scope":"one sample","limitations":"fixture"}
        return self.http(actor,"validation-finish",project,**self.binding(ticket,run),result=result)

    def test_shared_capacity_project_isolation_and_independent_slots(self):
        self.grant("north","q")
        self.check("p",("count",))
        self.check("q",("length",))
        first = self.poll("north","p-1")
        def reserved(project):
            view = self.http("reviewer", "project-services", project)
            service = next(item for item in view["activity"] if item["service"] == "north")
            return service["usage"]["reserved"]
        self.assertEqual(reserved("p"), {"cpu": 1})
        self.assertEqual(reserved("q"), {})
        self.assertIsNone(self.poll("north","q-1","q")["request"])
        self.assertIsNone(self.poll("south","q-2","q")["request"])
        with self.assertRaises(client.ApiError):
            self.http("north","validation-file","q",**self.binding(first,"p-1"),path="observation.json")
        self.finish("north","p-1",first)
        self.assertEqual(reserved("p"), {})
        second = self.poll("north","q-3","q")
        self.assertEqual(second["request"]["check"]["id"],"length")
        self.assertEqual(second["request"]["assignment"]["reserved"],{"cpu":1})
        self.finish("north","q-3",second,"q")

    def test_waiting_project_gets_next_turn_before_a_new_backlog_claim(self):
        self.grant("north","q")
        self.check("p",("length",))
        self.check("p",("length",))
        self.check("q",("length",))
        a = self.poll("north","p1")
        self.assertIsNone(self.poll("north","busy","q")["request"])
        self.finish("north","p1",a)
        self.assertIsNone(self.poll("north","p2")["request"])
        b = self.poll("north","q1","q")
        self.assertEqual(b["request"]["project"],"q")
        self.finish("north","q1",b,"q")
        self.assertEqual(self.poll("north","p3")["request"]["project"],"p")

    def test_pending_pre_dispatch_check_reserves_a_slot_on_first_managed_take(self):
        self.grant("north","q")
        _,legacy_job = self.check("p",("length",))
        self.check("q",("length",))
        with store.transaction(self.state) as (db,_):
            db.execute("DELETE FROM service_dispatch WHERE request_id IN (SELECT id FROM service_checks WHERE job=?)",
                       (legacy_job,))
        ticket = self.poll("north","migrated")
        self.assertEqual(ticket["request"]["job"],legacy_job)
        self.assertIsNone(self.poll("north","second","q")["request"])
        usage = self.http("reviewer","validation-monitor")["services"][0]
        self.assertEqual((usage["used_slots"],usage["reserved"]),(1,{"cpu":1}))
        self.finish("north","migrated",ticket)
        self.assertEqual(self.poll("north","released","q")["request"]["project"],"q")

    def test_empty_take_replays_after_queue_arrival_and_audits_new_sessions(self):
        def counts():
            with store.transaction(self.state) as (db, _):
                return tuple(db.execute(query).fetchone()[0] for query in (
                    "SELECT count(*) FROM requests WHERE project='p' AND action='validation-take'",
                    "SELECT count(*) FROM audit WHERE project='p' AND action='request.validation-take'",
                    "SELECT count(*) FROM outbox WHERE project='p' AND event='request.validation-take'"))

        def take(run, key):
            return client.call(self.url, self.credentials["p","north"], "p", "validation-take",
                               {"provider":"independent","run":run}, key)

        self.assertIsNone(take("first", "first")["request"])
        self.assertEqual(counts(), (1, 1, 1))
        self.assertEqual(take("empty", "replay"), {"request":None})
        self.assertEqual(counts(), (2, 1, 1))
        now = time.time()
        with patch("time.time", return_value=now + 31):
            self.assertEqual(take("resumed", "resumed"), {"request":None})
            self.assertEqual(counts(), (3, 2, 2))
            _, job = self.check(rules=("length",))
            self.assertEqual(take("empty", "replay"), {"request":None})
            with self.assertRaises(client.ApiError) as changed:
                take("different", "replay")
            self.assertEqual(changed.exception.code, "idempotency_conflict")
            assigned = take("working", "new")
            self.assertEqual(assigned["request"]["job"], job)
            self.assertEqual(take("working", "new"), assigned)
            self.assertEqual(counts(), (4, 3, 3))
            self.check(rules=("length",))
            self.assertEqual(take("waiting", "waiting"), {"request":None})
            # A capacity-blocked candidate still gets a fair turn and an audit.
            self.assertEqual(counts(), (5, 4, 4))
            self.finish("north", "working", assigned)
            next_ticket = take("next", "next")
            self.finish("north", "next", next_ticket)
            rotated = self.root / "rotated-verifier.token"
            store.grant(self.state, "p", "north", "verifier", rotated, 1800)
            with self.assertRaises(client.ApiError) as revoked:
                take("empty", "replay")
            self.assertEqual(revoked.exception.status, 401)
            self.credentials["p","north"] = rotated.read_text().strip()
            self.assertEqual(take("new-session", "new-session"), {"request":None})
            self.assertEqual(counts(), (7, 6, 6))

    def test_lost_poll_expires_without_losing_project_work(self):
        self.grant("north","q")
        self.check("p",("length",))
        self.check("p",("length",))
        self.check("q",("length",))
        a = self.poll("north","first")
        self.assertIsNone(self.poll("north","offline","q")["request"])
        self.finish("north","first",a)
        with patch("time.time",return_value=time.time()+31):
            self.assertEqual(self.poll("north","remaining")["request"]["project"],"p")

    def test_contract_priority_and_wait_age_both_affect_selection(self):
        _,low = self.check(rules=("length",),priority=0)
        _,urgent = self.check(rules=("length",),priority=20)
        ticket = self.poll("north","urgent")
        self.assertEqual(ticket["request"]["job"],urgent)
        self.finish("north","urgent",ticket)
        with patch("time.time",return_value=time.time()+70):
            self.check(rules=("length",),priority=20)
            self.assertEqual(self.poll("north","aged")["request"]["job"],low)

    def test_monitor_reads_committed_state_while_scheduler_writes(self):
        from research import community_admin
        self.check(rules=("length",))
        receipt = self.poll("north","observe")["request"]
        operator_file = self.root/"operator"
        community_admin.issue_operator(self.state,"operator",operator_file)
        operator = operator_file.read_text().strip()
        def project():
            return self.http("reviewer","validation-monitor")["checks"][0]
        def community():
            return community_admin.dispatch(self.state,operator,"validation-monitor",{"project":"p"})["checks"][0]

        # An existing schema-2 deployment may need an additive monitor index on first read.
        with store.transaction(self.state) as (db,_):
            db.execute("DROP INDEX service_open_checks")
        with self.assertRaises(client.ApiError) as denied:
            self.http("member","validation-monitor")
        self.assertEqual(denied.exception.status,403)
        with store.transaction(self.state) as (db,_):
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='service_open_checks'").fetchone())
        self.assertEqual(project()["id"],receipt["id"])
        with ThreadPoolExecutor(2) as pool:
            with store.transaction(self.state) as (db,_):
                self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='service_open_checks'").fetchone())
                db.execute("UPDATE service_checks SET progress=61 WHERE id=?",(receipt["id"],))
                reads = [pool.submit(fn) for fn in (project,community)]
                for read in reads:
                    self.assertEqual(read.result(timeout=3)["progress"],0)
        self.assertEqual(project()["progress"],61)
        self.assertEqual(community()["progress"],61)

    def test_monitor_scopes_controls_pagination_and_current_contact(self):
        from research import community_admin
        self.grant("north","q")
        self.check(rules=("length",))
        _,q_job = self.check("q",("length",))
        self.check(rules=("length",))
        live = self.poll("north","pulse")
        check_id = live["request"]["id"]
        blocked = self.poll("north","wait","q")
        self.assertIsNone(blocked["request"])
        q_view = self.http("reviewer","validation-monitor","q",group="waiting")
        self.assertEqual(q_view["checks"][0]["blocked"],"resource_capacity")
        self.assertTrue(q_view["checks"][0]["can_cancel"])
        lead_row, = self.http("lead","validation-monitor","q",group="waiting")["checks"]
        self.assertFalse(lead_row["can_cancel"])
        other_member = self.http("member","check-status","q",job=q_job)["services"][0]
        self.assertFalse(other_member["cancel_available"])
        self.assertTrue(self.http("reviewer","check-status","q",job=q_job)["services"][0]["cancel_available"])
        with self.assertRaises(client.ApiError) as forbidden:
            self.http("lead","validation-cancel","q",job=q_job,id=lead_row["id"])
        self.assertEqual(forbidden.exception.status,403)
        self.assertNotIn("projects",q_view["services"][0])
        self.assertEqual(q_view["services"][0]["used_slots"],0)
        with self.assertRaises(client.ApiError):
            self.http("member","validation-monitor")
        with self.assertRaises(client.ApiError):
            self.http("reviewer","validation-diagnostic","q",job=live["request"]["job"],id=check_id)
        operator_file = self.root/"operator"
        community_admin.issue_operator(self.state,"operator",operator_file)
        operator = operator_file.read_text().strip()

        def operate(action,**body):
            return community_admin.dispatch(self.state,operator,action,{"project":"p",**body},store.uid())

        page = operate("validation-monitor",limit=1)
        next_page = operate("validation-monitor",limit=1,before=page["next_before"])
        self.assertNotEqual(page["checks"][0]["id"],next_page["checks"][0]["id"])
        shared = next(s for s in page["services"] if s["id"]=="north")
        self.assertEqual((shared["total_used_slots"],shared["state"]),(1,"online"))
        self.assertEqual([(p["project"],p["slots"]) for p in shared["projects"]],[("p",1),("q",0)])
        with self.assertRaises(store.Error):
            operate("validation-cancel",job=q_job,id=q_view["checks"][0]["id"])
        body = {"job":live["request"]["job"],"id":check_id}
        operate("validation-cancel",**body)
        history = operate("validation-monitor",group="history")["checks"]
        self.assertTrue(history[0]["can_retry"])
        self.assertFalse(self.http("lead","validation-monitor",group="history")["checks"][0]["can_retry"])
        for principal in ("lead","member"):
            row, = self.http(principal,"check-status",job=body["job"])["services"]
            self.assertFalse(row["retry_available"])
        self.assertEqual(history[0]["state"],"cancelled")
        operate("validation-retry",**body)
        retried = next(c for c in operate("validation-monitor")["checks"] if c["job"]==body["job"])
        self.assertEqual(retried["try_no"],2)
        diag = operate("validation-diagnostic",job=body["job"],id=retried["id"])
        self.assertEqual(diag["history"][0]["result"]["reason"],"check_cancelled")
        self.assertEqual(diag["history"][0]["request_sha256"],live["request_sha256"])
        self.grant("north","p",active=False,previous=1)
        self.grant("north","p",previous=2)
        north = next(x for x in operate("validation-monitor")["services"] if x["id"]=="north")
        self.assertEqual((north["state"],north["seen"]),("unobserved",None))
        self.assertEqual(self.http("reviewer","validation-monitor","q")["services"][0]["state"],"online")
        replacement = self.root/"q-rotated"
        store.grant(self.state,"q","north","verifier",replacement,600)
        self.assertEqual(self.http("reviewer","validation-monitor","q")["services"][0]["state"],"unobserved")

    def test_member_can_control_own_checks_only_while_job_is_live(self):
        claim, _ = self.check(rules=("length",))
        job = self.http("member","check",claim=claim)["job"]
        def status():
            return self.http("member","check-status",job=job)["services"][0]
        self.assertTrue(status()["cancel_available"])
        self.http("member","validation-cancel",job=job,id=status()["id"])
        self.assertFalse(status()["cancel_available"])
        self.assertTrue(status()["retry_available"])
        completed = jobs.work_once(self.state,"p",self.credentials["p","north"],job)
        self.assertEqual(completed["outcome"],"infra_error")
        self.assertFalse(status()["retry_available"])
        with self.assertRaises(client.ApiError) as terminal:
            self.http("member","validation-retry",job=job,id=status()["id"])
        self.assertEqual(terminal.exception.status,409)

    def test_retry_fences_revocation_and_does_not_restart_sibling(self):
        claim,job = self.check()
        one = self.poll("north","r1")
        two = self.poll("south","r2")
        self.assertNotEqual(one["request"]["check"]["id"],two["request"]["check"]["id"])
        self.finish("south","r2",two)
        self.grant("north","p",active=False,previous=1)
        with self.assertRaises(client.ApiError) as denied:
            self.http("north","validation-file",**self.binding(one,"r1"),path="observation.json")
        self.assertEqual(denied.exception.code,"stale_validation")
        jobs.work_once(self.state,"p",self.credentials["p","south"])
        reassigned = self.poll("south","r3")
        self.assertEqual(reassigned["request"]["check_attempt"],2)
        self.assertNotEqual(reassigned["request"]["id"],one["request"]["id"])
        self.finish("south","r3",reassigned)
        checked = jobs.work_once(self.state,"p",self.credentials["p","south"])
        self.assertEqual((checked["outcome"],checked["starts"],checked["job"]),("pass",1,job))
        self.adopt(claim,self.review(claim,checked["report"]))
        archive = self.call("lead","export")
        self.assertEqual(len(archive["modules"]["async_validation"]["attempt_history"]),1)
        report = self.call("reviewer","record",kind="report",id=checked["report"])["data"]
        for check in report["checks"][1:]:
            instance = check["execution_record"]["assignment"]
            self.assertEqual((instance["version"],instance["rule"]["environment"]),("1","observatory-2"))
            self.assertEqual(instance["rule"]["rule_sha256"],check["rule_sha256"])
        exchange.inspect(archive,True)

    def test_expired_project_credential_releases_shared_capacity_without_its_worker(self):
        self.grant("north", "q")
        short = self.root / "short.token"
        store.grant(self.state, "p", "north", "verifier", short, 15)
        self.credentials["p", "north"] = short.read_text().strip()
        self.check("p", ("length",))
        self.check("q", ("length",))
        first = self.poll("north", "p-running")
        self.assertEqual(first["request"]["project"], "p")
        self.assertIsNone(self.poll("north", "q-wait", "q")["request"])

        with patch("time.time", return_value=time.time() + 16):
            with self.assertRaises(client.ApiError) as expired:
                self.finish("north", "p-running", first)
            self.assertEqual(expired.exception.status, 401)
            # Project p has no worker left to sweep its leases.
            second = self.poll("north", "q-start", "q")
            self.assertIsNotNone(second["request"])
            self.assertEqual(second["request"]["project"], "q")
            self.assertEqual(self.finish("north", "q-start", second, "q")["outcome"], "pass")

    def assert_inactive_subject_releases_shared_slot(self, change):
        self.grant("north","q")
        if change == "expiry":
            credential = self.root / "reviewer-short"
            store.grant(self.state,"p","reviewer","reviewer",credential,15)
            self.credentials["p","reviewer"] = credential.read_text().strip()
        self.check("p",("length",)); self.check("q",("length",))
        original = self.poll("north","p-active")
        request = original["request"]
        self.assertIsNone(self.poll("north","q-before","q")["request"])
        if change == "withdrawal":
            path = self.root / "admin-for-withdrawal.token"
            store.grant(self.state,"p","withdrawer","admin",path,3600)
            self.credentials["p","withdrawer"] = path.read_text().strip()
            self.http("withdrawer","material-withdraw",manifest=request["subject"]["manifest"],reason="Withdraw material")
        elif change == "suspension":
            self.http("lead","suspend-checker",sha256=request["service"]["rule_sha256"],reason="Review rule")
        elif change == "demotion":
            store.grant(self.state,"p","reviewer","member",self.root/"changed-role",3600)
        elif change == "revocation":
            store.revoke(self.state,"p","reviewer")
        with patch("time.time",return_value=time.time()+16):
            with self.assertRaises(client.ApiError) as refused:
                self.finish("north","p-active",original)
            self.assertIn(refused.exception.code,("stale_validation","evidence_unavailable"))
            # No local verifier or maintenance sweep has run in project p.
            active = self.http("lead","validation-monitor",group="active")["checks"]
            self.assertNotIn(request["id"],[r["id"] for r in active])
            archived = self.http("lead","validation-monitor",group="history")["checks"]
            historical = next(r for r in archived if r["id"]==request["id"])
            self.assertIn(historical["state"],("fenced","failed","cancelled","infra_error"))
            status = self.http("lead","check-status",job=request["job"])["services"][0]
            self.assertEqual(status["state"],historical["state"])
            self.assertEqual(status["reserved"],{})
            self.assertEqual(status["assigned_resources"],{"cpu":1})
            self.assertEqual(next(x for x in self.http("reviewer","project-services","q")["activity"]
                                  if x["service"]=="north")["usage"]["reserved"],{})
            second = self.poll("north","q-after","q")
            self.assertIsNotNone(second["request"])
            self.assertEqual(self.finish("north","q-after",second,"q")["outcome"],"pass")
        with store.transaction(self.state) as (db,_):
            self.assertIsNotNone(db.execute("SELECT 1 FROM records WHERE project='p' AND id=?",
                                            (request["subject"]["manifest"],)).fetchone())

    def test_expired_requester_frees_other_project_without_local_sweep(self):
        self.assert_inactive_subject_releases_shared_slot("expiry")

    def test_withdrawn_material_frees_other_project_without_local_sweep(self):
        self.assert_inactive_subject_releases_shared_slot("withdrawal")

    def test_suspended_rule_frees_other_project_without_local_sweep(self):
        self.assert_inactive_subject_releases_shared_slot("suspension")

    def test_requester_demotion_frees_other_project(self):
        self.assert_inactive_subject_releases_shared_slot("demotion")

    def test_requester_revocation_frees_other_project(self):
        self.assert_inactive_subject_releases_shared_slot("revocation")

    def test_expired_requester_releases_wait_turn_without_its_worker(self):
        self.grant("north","q")
        expires = self.root/"short-q-reviewer.token"
        store.grant(self.state,"q","reviewer","reviewer",expires,16)
        self.credentials["q","reviewer"] = expires.read_text().strip()
        self.check("p",("length",))
        self.check("p",("length",))
        _, waiting_job = self.check("q",("length",))
        first = self.poll("north","first")
        self.assertIsNone(self.poll("north","wait","q")["request"])
        self.finish("north","first",first)
        self.assertIsNone(self.poll("north","still-reserved")["request"])
        # The older turn is still inside its 30 s fairness window. No Q worker
        # polls again. P's admission must consult the original requester's grant.
        with patch("time.time",return_value=time.time()+18):
            waiting = self.http("lead","validation-monitor","q",group="waiting")["checks"]
            self.assertNotIn(waiting_job,[r["job"] for r in waiting])
            self.assertEqual(self.http("lead","check-status","q",job=waiting_job)["services"][0]["state"],"fenced")
            next_job = self.poll("north","released")
            self.assertIsNotNone(next_job["request"])
            self.assertEqual(next_job["request"]["project"],"p")
            with store.transaction(self.state) as (db,_):
                row = db.execute("SELECT run,result FROM service_checks WHERE project='q' AND job=?",
                                 (waiting_job,)).fetchone()
                self.assertEqual(tuple(row),(None,None))

    def test_eligible_queue_observes_grant_credentials_and_rule_fences(self):
        def counts():
            view = self.http("lead", "project-services")["activity"]
            return {r["service"]:r["usage"]["eligible_queue"] for r in view}

        short = self.root / "temporary-verifier"
        store.grant(self.state, "p", "south", "verifier", short, 12)
        self.check(rules=("length",))
        self.assertEqual(counts(), {"north":1, "south":1})
        self.grant("north", "p", False, 1)
        self.assertEqual(counts(), {"north":0, "south":1})
        self.grant("north", "p", True, 2)
        with patch("time.time", return_value=time.time() + 15):
            self.assertEqual(counts(), {"north":1, "south":0})
            self.http("lead", "suspend-checker", sha256=self.rules[1]["rule_sha256"], reason="Review rule")
            self.assertEqual(counts(), {"north":0, "south":0})
            self.assertEqual(self.http("lead", "validation-monitor", group="waiting")["checks"], [])
            self.assertIsNone(self.poll("north", "no-suspended")["request"])

    def test_eligible_queue_drops_expired_requester_without_local_sweep(self):
        short = self.root / "short-requester"
        store.grant(self.state, "p", "reviewer", "reviewer", short, 15)
        self.credentials["p","reviewer"] = short.read_text().strip()
        self.check(rules=("length",))
        def pending():
            return [s["pending"] for s in self.http("lead", "validation-services")["services"]]
        self.assertEqual(pending(), [1, 1])
        with patch("time.time", return_value=time.time()+20):
            self.assertEqual(pending(), [0, 0])
            with store.transaction(self.state) as (db, _):
                state = db.execute("SELECT run, result FROM service_checks").fetchone()
                self.assertEqual(tuple(state), (None, None))

    def test_concurrent_takes_consume_only_one_available_cpu_and_run(self):
        self.check()
        gate = threading.Barrier(2)
        def poll(run):
            gate.wait(timeout=5)
            return self.poll("north",run)
        runs = ["n1","n2"]
        with ThreadPoolExecutor(2) as workers:
            receipts = list(workers.map(poll,runs))
        winners = [(run,t) for run,t in zip(runs,receipts) if t["request"]]
        self.assertEqual(len(winners),1)
        run,ticket = winners[0]
        self.assertEqual(self.poll("north",run),ticket)
        state = self.http("lead","validation-services")["services"]
        view = next(s for s in state if s["id"] == "north")
        self.assertEqual((view["usage"]["active"],view["pending"]),(1,1))
        second = self.poll("south","s1")
        self.assertNotEqual(second["request"]["id"],ticket["request"]["id"])

    def test_required_check_exhausts_queue_attempts_offline(self):
        _,job = self.check(rules=("count",))
        now = time.time()
        with patch("time.time",return_value=now+301):
            jobs.work_once(self.state,"p",self.credentials["p","south"],job)
            check = self.http("reviewer","check-status",job=job)["services"][0]
            self.assertEqual((check["attempt"],check["history"][0]["reason"]),(2,"queue_timeout"))
        with patch("time.time",return_value=now+590):
            # Rotate the requester before its original grant expires.
            replacement = self.root / "new-reviewer.token"
            store.grant(self.state,"p","reviewer","reviewer",replacement,600)
        with patch("time.time",return_value=now+602):
            completed = jobs.work_once(self.state,"p",self.credentials["p","south"],job)
        self.assertEqual((completed["outcome"],completed["starts"]),("infra_error",1))
        self.assertEqual(completed["services"][0]["reason"],"queue_timeout")

    def test_expiry_and_optional_disposition(self):
        claim,job = self.check(optional=("length",))
        ticket = self.poll("north","fast")
        binding = self.binding(ticket,"fast")
        self.assertEqual(ticket["request"]["check"]["id"],"count")
        with patch("time.time",return_value=time.time()+7):
            with self.assertRaises(client.ApiError):
                self.http("north","validation-file",**binding,path="observation.json")
            jobs.work_once(self.state,"p",self.credentials["p","south"])
            fresh = self.poll("south","retry")
            self.assertEqual(fresh["request"]["check_attempt"],2)
            self.finish("south","retry",fresh)
            checked = jobs.work_once(self.state,"p",self.credentials["p","south"])
        self.assertEqual(checked["outcome"],"pass")
        self.assertEqual([s["outcome"] for s in checked["services"]],["pass","skipped"])
        self.adopt(claim,self.review(claim,checked["report"]))
        exchange.inspect(self.call("lead","export"),True)

    def test_cancel_retry_required_cannot_be_adopted(self):
        claim,job = self.check(rules=("count",))
        ticket = self.poll("north","first")
        row = self.http("reviewer","validation-cancel",job=job,id=ticket["request"]["id"])["services"][0]
        self.assertTrue(row["retry_available"])
        self.http("reviewer","validation-retry",job=job,id=row["id"])
        other = self.poll("south","second")
        self.assertEqual(other["request"]["check_attempt"],2)
        self.http("reviewer","validation-cancel",job=job,id=other["request"]["id"])
        with self.assertRaises(client.ApiError):
            self.finish("south","second",other)
        checked = jobs.work_once(self.state,"p",self.credentials["p","north"])
        self.assertEqual(checked["outcome"],"infra_error")
        with self.assertRaises(store.Error):
            self.adopt(claim,self.review(claim,checked["report"]))

    def test_one_network_controller_runs_two_distinct_rules_offline(self):
        _,job = self.check()
        spool, transfer = self.root/"spool", self.root/"exchange"
        token = self.root/"p-north.token"
        proc = subprocess.Popen([sys.executable,"-m","research.validation_controller","--url",self.url,
            "--project","p","--token-file",str(token),"--rules-dir",str(self.rules_dir),"--spool",str(spool),
            "--exchange",str(transfer),"--loop","--interval","1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic()+18
            while time.monotonic()<deadline:
                if transfer.exists():
                    subprocess.run([sys.executable,"-m","research.validation_executor","--exchange",str(transfer),
                        "--rules-dir",str(self.rules_dir)], check=True, capture_output=True, timeout=5,
                        env={})
                checks = self.http("reviewer","check-status",job=job)["services"]
                if all(c["outcome"] for c in checks):
                    break
                time.sleep(.15)
            checked = jobs.work_once(self.state,"p",self.credentials["p","south"])
            self.assertEqual(checked.get("outcome"),"pass",checks)
            report = self.call("reviewer","record",kind="report",id=checked["report"])["data"]
            self.assertEqual([c["reason"] for c in report["checks"][1:]],["size=2","size=2"])
            self.assertEqual({c["execution_record"]["actor"] for c in report["checks"][1:]},{"north"})
        finally:
            proc.terminate()
            proc.wait(timeout=5)
