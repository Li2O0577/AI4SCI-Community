"""Public releases must be project-local, file-specific, reversible and safe on restore."""
from pathlib import Path
import json
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from research import ops, store, topics
from research.checker import TARGET
from scripts.demo import server


class TopicTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        store.initialize(self.state, "Topic publishing exercise")
        self.tokens = {}
        for project in ("alpha","beta"):
            store.project_add(self.state, project)
            for role in ("admin","lead","member","reviewer","integrator"):
                path = self.root / (project + role)
                store.grant(self.state, project, role, role, path, 3600)
                self.tokens[project, role] = path.read_text().strip()
        self.revision = self.publish("alpha","published")
        self.hidden = self.publish("alpha","private")
        self.foreign = self.publish("beta","unlisted")
        self.profile = {"name":"Number theory", "goal":"Test one fixed predicate", "summary":"Simulated people",
                        "scope":"Release selected fields and one file", "demo":True, "visibility":"public",
                        "roadmap":["Witness","Review"], "maintainers":["Test curator"],
                        "participation":{"version":"1.0","steps":["Claim one task."]},
                        "records":[self.revision], "files":{}, "previous":None}

    def action(self, project, role, action, data):
        return store.dispatch(self.state, self.tokens[project,role], project, action, data, store.uid())

    def publish(self, project, name):
        return self.action(project, "lead", "publish", {"task":name, "kind":"counterexample","demo":True,
                           "statement":TARGET, "title":name, "acceptance":"An exact arithmetic witness"})["revision"]

    def submission(self):
        t = self.action("alpha","member","claim",{"revision":self.revision})
        r = self.action("alpha","member","submit",{**t,
            "files":{"witness.json":'{"n":0}',"argument.md":"secret explanation","work.txt":"private dataset"},
            "scope":"One value","statement":"n=0 differs","ai_disclosure":"unpublished AI details"})
        check = self.action("alpha","reviewer","check",{"claim":r["claim"]})
        review = self.action("alpha","reviewer","review",{"claim":r["claim"],"report":check["report"],"scope":"n=0",
                             "verdict":"support","rationale":"Matches","relationship":"private relationship",
                             "independence":"shared_control"})["review"]
        decision = self.action("alpha","integrator","decide",{"claim":r["claim"],"review":review,
                               "decision":"adopted","rationale":"Adopt for this scope"})["decision"]
        return t,r,check["report"],review,decision

    def test_anonymous_http_only_reads_released_fields_and_subjects(self):
        t,r,report,review,decision = self.submission()
        self.profile.update(theme="ocean",records=[self.revision,t["attempt"],*r.values(),report,review,decision],
                            files={r["manifest"]:["witness.json"]})
        self.profile["records"] = list(dict.fromkeys(self.profile["records"]))
        self.action("alpha","admin","topic-configure",self.profile)
        with server(self.state) as base:
            def get(path):
                with urlopen(base+path,timeout=5) as response:
                    return json.load(response)
            self.assertEqual([p["project"] for p in get("/v1/topics")["topics"]],["alpha"])
            home = get("/v1/topics/alpha")
            self.assertEqual(home["counts"],{"tasks":1,"results":1})
            self.assertEqual(home["topic"]["theme"], "ocean")
            self.assertEqual([item["id"] for item in home["adopted_results"]], [r["claim"]])
            self.assertEqual(home["adopted_results"][0]["contributors"], [])
            detail = get("/v1/topics/alpha/results/"+r["claim"])["result"]
            self.assertEqual(detail["files"][0]["text"],'{"n":0}')
            self.assertEqual(detail["adoption"],"adopted")
            self.assertEqual(detail["reviews"][0]["verdict"],"support")
            self.assertEqual(detail["machine"][0]["outcome"],"pass")
            page = get("/v1/topics/alpha/tasks/"+self.revision)["task"]
            payload = json.dumps([home,detail,page])
            for withheld in (self.hidden,self.foreign,"work.txt","private dataset","secret explanation",
                             "private relationship","unpublished AI details","input_snapshot","input_digest"):
                self.assertNotIn(withheld,payload)
            for suffix in ("tasks/"+self.hidden,"tasks/"+self.foreign,"results/"+review,"export","history"):
                with self.assertRaises(HTTPError) as error:
                    get("/v1/topics/alpha/"+suffix)
                self.assertEqual(error.exception.code,404)
            with self.assertRaises(HTTPError):
                get("/v1/topics/beta")
            self.assertEqual(topics.read(self.state,"alpha","tasks",self.revision)["task"]["claimability"],
                             home["tasks"][0]["claimability"])

    def test_public_integration_follows_only_released_unchanged_subtree(self):
        def node(key, title, previous=None):
            proposal = self.action("alpha","lead","plan-propose",{
                "key":key, "node":{"type":"problem","title":title}, "rationale":"Update scope", "previous":previous})
            return self.action("alpha","lead","plan-decide",{
                "proposal":proposal["proposal"], "decision":"approve", "rationale":"Reviewed"})["plan"]
        _, result, _, _, decision = self.submission()
        original = node("study","Study")
        record = self.action("alpha","integrator","problem-integrate",{
            "node":"study","plan":original,"claims":[result["claim"]],"state":"partial",
            "gaps":["More data"],"summary":"Released integration"})["integration"]
        other = node("other","Separate study",original)
        grants = [self.revision, result["claim"], decision, record, original, other]
        previous = None
        def publish(records):
            nonlocal previous
            previous = self.action("alpha","admin","topic-configure",{
                **self.profile,"previous":previous,"records":records})["configuration"]
            return topics.read(self.state,"alpha","map")["community"]["problems"]
        current = self.action("alpha","member","problem-status",{})["problems"]
        self.assertEqual(next(r["state"] for r in current if r["node"]=="study"),"partial")
        [problem] = publish(grants)
        self.assertEqual((problem["node"],problem["summary"],problem["state"]),("study","Released integration","partial"))
        for missing in (original, record, self.revision, result["claim"], decision):
            with self.subTest(missing=missing):
                self.assertEqual(publish([r for r in grants if r != missing]),[])
        changed = node("study","Changed scientific scope",other)
        self.assertEqual(publish([*grants,changed]),[])
        self.assertEqual(self.action("alpha","member","record",{"kind":"problem_integration","id":record})["data"]["plan"],original)

    def test_denials_stale_reconfiguration_and_unpublishing(self):
        with self.assertRaises(store.Error) as denied:
            self.action("alpha","lead","topic-configure",self.profile)
        self.assertEqual(denied.exception.status,403)
        for bad in ({"records":[self.foreign]}, {"files":{self.hidden:["x"]}}, {"records":[True]},
                    {"records":[self.revision]*2}, {"public_all":True}, {"theme":"unrecognized"}):
            with self.assertRaises(store.Error) as invalid:
                self.action("alpha","admin","topic-configure",{**self.profile,**bad})
            self.assertEqual(invalid.exception.status,422)
        first = self.action("alpha","admin","topic-configure",self.profile)["configuration"]
        self.assertEqual(topics.read(self.state,"alpha")["topic"]["goal"],self.profile["goal"])
        with self.assertRaises(store.Error) as stale:
            self.action("alpha","admin","topic-configure",self.profile)
        self.assertEqual(stale.exception.status,409)
        self.action("alpha","admin","topic-configure",{**self.profile,"previous":first,"visibility":"private"})
        self.assertEqual(topics.read(self.state),{"topics":[]})
        with self.assertRaises(store.Error) as gone:
            topics.read(self.state,"alpha","tasks",self.revision)
        self.assertEqual(gone.exception.status,404)

    def test_restore_cannot_republish_old_public_release(self):
        first = self.action("alpha","admin","topic-configure",self.profile)["configuration"]
        backup = self.root / "backup"
        ops.backup(self.state, backup)
        self.action("alpha","admin","topic-configure",{**self.profile,"previous":first,"visibility":"private"})
        restored = self.root / "restored"
        ops.restore(backup, restored, self.state / "authority.db")
        self.assertEqual(topics.read(restored),{"topics":[]})
        with self.assertRaises(store.Error):
            topics.read(restored,"alpha","tasks",self.revision)
        self.assertFalse(store.ready(self.state))
        path = self.root / "restored-token"
        store.grant(restored,"alpha","admin","admin",path,3600)
        store.dispatch(restored,path.read_text().strip(),"alpha","topic-configure",
                       {**self.profile,"previous":first}, store.uid())
        self.assertEqual(topics.read(restored,"alpha")["tasks"][0]["id"],self.revision)

    def test_inline_and_compressed_public_files_check_only_the_approved_bytes(self):
        from research.artifacts import compress_manifest
        _, receipt, *_ = self.submission()
        manifest = receipt["manifest"]
        original = self.action("alpha","admin","record",{"kind":"manifest","id":manifest})["data"]
        self.action("alpha","admin","topic-configure",{**self.profile,
            "records":[self.revision,receipt["claim"],manifest], "files":{manifest:["witness.json"]}})
        def replace(value):
            with store.transaction(self.state) as (db, _):
                db.execute("UPDATE records SET data=? WHERE id=?", (store.canonical(value).decode(),manifest))
        with server(self.state) as url:
            endpoint = url+"/v1/topics/alpha/results/"+receipt["claim"]
            for form in ("inline", "compressed"):
                with self.subTest(form=form):
                    data = json.loads(json.dumps(original))
                    data["storage"] = "inline"
                    if form == "compressed":
                        data = compress_manifest(data)
                        data["files"]["argument.md"]["compressed"] = "invalid"
                    replace(data)
                    with urlopen(endpoint) as response:
                        files = json.load(response)["result"]["files"]
                    self.assertEqual([(item["name"],item["text"]) for item in files],[("witness.json",'{"n":0}')])
                    data["files"]["witness.json"]["sha256"] = "0"*64
                    replace(data)
                    with self.assertRaises(HTTPError) as denied:
                        urlopen(endpoint)
                    self.assertEqual(denied.exception.code,404)

    def test_tombstoned_file_cannot_be_read_or_republished(self):
        _, r, *_ = self.submission()
        profile = {**self.profile, "records":[self.revision,r["claim"],r["manifest"]],
                   "files":{r["manifest"]:["witness.json"]}}
        first = self.action("alpha","admin","topic-configure",profile)["configuration"]
        with store.transaction(self.state) as (db, _):
            db.execute("INSERT INTO auth.tombstones VALUES(?,?,?)", ("alpha",r["manifest"],"private cause"))
        self.assertEqual(topics.read(self.state,"alpha","results",r["claim"])["result"]["files"], [])
        self.assertEqual(topics.read(self.state,"alpha","tasks",self.revision)["task"]["results"][0]["files"],[])
        with self.assertRaises(store.Error) as invalid:
            self.action("alpha","admin","topic-configure",{**profile,"previous":first})
        self.assertEqual(invalid.exception.status,422)

    def test_restored_publication_requires_regrant_and_respects_post_backup_withdrawal(self):
        from research.client import ApiError, call

        _, submission, *_ = self.submission()
        claim, manifest = submission["claim"], submission["manifest"]
        settings = {**self.profile, "records": [self.revision, claim, manifest],
                    "files": {manifest: ["witness.json"]}}
        first = self.action("alpha", "admin", "topic-configure", settings)["configuration"]
        snapshot = self.root / "publication-backup"
        ops.backup(self.state, snapshot)

        # Fault fixture: the authority retains a withdrawal newer than the business snapshot.
        with store.transaction(self.state) as (db, _):
            db.execute("INSERT INTO auth.tombstones VALUES(?,?,?)", ("alpha", manifest, "private incident"))
        self.action("alpha", "admin", "topic-configure",
                    {**settings, "previous": first, "visibility": "private", "records": [], "files": {}})
        restored = self.root / "restored-publication"
        ops.restore(snapshot, restored, self.state / "authority.db")
        fresh = self.root / "new-admin.token"
        store.grant(restored, "alpha", "new-admin", "admin", fresh, 600)
        token = fresh.read_text().strip()
        fixed = {**settings, "previous": first, "files": {}}
        with server(restored) as base:
            def public(suffix):
                return urlopen(base + "/v1/topics/alpha/" + suffix, timeout=5)

            def hidden(suffix):
                with self.assertRaises(HTTPError) as error:
                    with public(suffix):
                        pass
                self.assertEqual(error.exception.code, 404)

            for route in ("guide", "guide.txt", "results/" + claim):
                hidden(route)
            with self.assertRaises(ApiError) as old:
                call(base, self.tokens["alpha", "admin"], "alpha", "topic-candidates", {})
            self.assertEqual(old.exception.status, 401)
            items = call(base, token, "alpha", "topic-candidates", {"kind": "manifest"})["items"]
            self.assertEqual(next(i["files"] for i in items if i["id"] == manifest), [])
            with self.assertRaises(ApiError) as invalid:
                call(base, token, "alpha", "topic-preview", {"settings": {**settings, "previous": first}})
            self.assertEqual(invalid.exception.status, 422)
            preview = call(base, token, "alpha", "topic-preview",
                           {"settings": fixed, "section": "results", "id": claim})
            self.assertEqual(preview["projection"]["result"]["files"], [])
            hidden("guide")
            hidden("results/" + claim)
            second = call(base, token, "alpha", "topic-configure", fixed)["configuration"]
            with public("guide") as response:
                self.assertEqual(json.load(response)["version"], settings["participation"]["version"])
            with public("results/" + claim) as response:
                self.assertEqual(json.load(response), preview["projection"])
            call(base, token, "alpha", "topic-configure", {**fixed, "previous": second, "visibility": "private"})
            hidden("guide")
            hidden("guide.txt")
            hidden("results/" + claim)

    def test_diagram_scopes_scientific_and_material_edges_to_separately_published_records(self):
        _, result, *_ = self.submission()
        seed = self.revision
        synth = self.action("alpha", "lead", "publish", {
            "task": "next", "title": "Infer from sample", "kind":"synthesis", "demo":True,
            "statement": "Infer only for this sample", "acceptance":"Review scope",
            "input_manifests":[{"revision": seed, "manifest": result["manifest"]}],
            "required_claims":[result["claim"]]})["revision"]
        plan = None
        for key, revision in (("source", seed), ("downstream", synth)):
            node = {"title": key, "type": "task", "revision": revision}
            if key == "downstream":
                node.update(depends_on=["source"], handoffs={"source":{"condition":"adopted","files":["witness.json"]}})
            proposal = self.action("alpha", "lead", "plan-propose", {
                "previous":plan,"key":key,"node":node,"rationale":"Map the task"})["proposal"]
            plan = self.action("alpha", "lead", "plan-decide", {
                "proposal":proposal,"decision":"approve","rationale":"Reviewed"})["plan"]
        with server(self.state) as base:
            from research.client import call
            def configure(records, previous):
                return call(base, self.tokens["alpha","admin"], "alpha", "topic-configure",
                            {**self.profile, "records":[seed,synth,plan,*records], "previous":previous})["configuration"]

            def diagram():
                with urlopen(base+"/v1/topics/alpha/map") as response:
                    return json.load(response)["community"]

            internal = call(base, self.tokens["alpha","lead"], "alpha", "research-map", {"diagram":True})
            expected = [{"source":"source","target":"downstream","claim":result["claim"],"title":"n=0 differs"}]
            self.assertEqual(internal["scientific_links"], expected)
            self.assertEqual(internal["material_links"][0]["source"], "source")
            public = configure([], None)
            limited = diagram()
            self.assertEqual(limited["scientific_links"], [])
            self.assertEqual(limited["material_links"], [])
            for private in (result["claim"],result["manifest"],"witness.json","n=0 differs"):
                self.assertNotIn(private, json.dumps(limited))
            public = configure([result["claim"]], public)
            self.assertEqual(diagram()["scientific_links"], expected)
            self.assertEqual(diagram()["material_links"], [])
            configure([result["manifest"]], public)
            limited = diagram()
            self.assertEqual(limited["scientific_links"], [])
            self.assertEqual(limited["material_links"], internal["material_links"])
            self.assertNotIn("witness.json", json.dumps(limited))

    def test_private_objection_blocks_public_task_without_releasing_trigger(self):
        _, r, report, *_ = self.submission()
        synth = self.action("alpha","lead","publish",{"task":"synthesis", "title":"Implication", "kind":"synthesis",
                            "statement":"Infer from the premise.", "acceptance":"Analyze scope", "demo":True,
                            "required_claims":[r["claim"]]})["revision"]
        objection = self.action("alpha","reviewer","review",{"claim":r["claim"],"report":report,
                              "verdict":"oppose","scope":"One value","rationale":"unpublished concern",
                              "relationship":"not independently field tested"})["review"]
        profile = {**self.profile,"records":[self.revision, r["claim"],synth]}
        first = self.action("alpha","admin","topic-configure",profile)["configuration"]
        task = topics.read(self.state,"alpha","tasks",synth)["task"]
        self.assertFalse(task["claimability"]["claimable"])
        reason = task["claimability"]["reasons"][0]
        self.assertEqual(reason["code"],"dependency_needs_review")
        self.assertNotIn("cause",reason)
        self.assertNotIn(objection,json.dumps(task))
        self.assertNotIn("unpublished concern",json.dumps(task))
        self.action("alpha","admin","topic-configure",{**profile,"previous":first,"records":profile["records"]+[objection]})
        reason = topics.read(self.state,"alpha","tasks",synth)["task"]["claimability"]["reasons"][0]
        self.assertEqual(reason["cause"],"objection")

    def test_observed_merge_on_other_head_does_not_report_fixed_result_merged(self):
        from research import github
        from tests.test_github import GitHubTest
        fixture = GitHubTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        report_id = fixture.prepared_report(project_check=False)
        report = fixture.action("reviewer","record",{"kind":"report","id":report_id})["data"]
        rev = fixture.action("reviewer","record",{"kind":"revision","id":report["revision"]})
        store.grant(fixture.state,"lab","admin","admin",fixture.root/"admin.token",3600)
        fixture.tokens["admin"] = (fixture.root/"admin.token").read_text().strip()
        fixture.action("admin","topic-configure",{**self.profile, "records":[rev["id"],rev["data"]["source"],
                                                                              report["claim"],report_id]})
        def observation():
            return topics.read(fixture.state,"lab","results", report["claim"])["result"]["github"]
        self.assertEqual(observation()["merge"],"not_merged")
        fixture.remote.merged = True
        fixture.remote.head = "a"*40
        github.sync(fixture.state, [("pr",2)], api=fixture.remote)
        moved = observation()
        self.assertEqual((moved["freshness"],moved["merge"]),("stale","unknown"))
        self.assertNotEqual(moved["head"],fixture.remote.head)
