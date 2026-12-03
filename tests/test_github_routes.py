"""One running webhook endpoint, three real Git repositories, and an isolated GitHub peer."""
import hashlib
import hmac
import http.client
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from research import community_admin, github, github_connections, membership, server, store
from tests.local_research_pr import ResearchRemote, contract


class Repository(ResearchRemote):
    def __init__(self, root, repo_id, name):
        root.mkdir()
        super().__init__(root, fork=False)
        self.repo_id, self.name = repo_id, name
        self.head = self.push("site,count\nSite,"+str(repo_id)+"\n")
        self.offline = False
        self.comment = None

    def repo(self, endpoint, data=None):
        if self.offline:
            raise store.Error("github_unavailable","Simulated repository outage.",503)
        if endpoint == "":
            return {"id":self.repo_id}
        if endpoint.startswith("/issues/comments/"):
            return self.comment
        value = super().repo(endpoint,data)
        if endpoint=="/pulls/2":
            value["base"]["repo"]["id"] = self.repo_id
            value["head"]["repo"].update(id=self.repo_id,full_name=self.name)
        return value


class ProjectRoutes(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=self.root/"state"
        store.initialize(self.state,"Multi-project trial")
        admin=self.root/"admin"
        community_admin.issue_operator(self.state,"operator",admin)
        self.operator=admin.read_text().strip()
        self.tokens, self.peers, self.secrets = {}, {}, {}
        self.key=self.root/"app.pem"
        self.key.touch(mode=0o600)
        for project in ("field","literature"):
            self.manage("project-create",{"project":project,"admin":"site-admin","token_sha256":store.digest(os.urandom(32))})
            token=self.root/(project+".token")
            store.grant(self.state,project,"contributor","member",token,3600)
            self.tokens[project]=token.read_text().strip()

    def manage(self, action, body):
        return community_admin.dispatch(self.state,self.operator,action,body,store.uid())

    def member(self,project,action,**body):
        return store.dispatch(self.state,self.tokens[project],project,action,body,store.uid())

    def grant(self,project,name,**changes):
        return self.manage("service-grant",dict(project=project,service=name,actor=name+"-sync",capacity=1,
                                                     **{"previous":0,"active":True,**changes}))

    def add(self,project,repo,name):
        slug="trial/"+name
        secret=self.root/(name+".hook")
        secret.write_bytes(os.urandom(32).hex().encode())
        secret.chmod(0o600)
        self.secrets[repo]=secret
        self.peers[repo]=Repository(self.root/name,repo,slug)
        github_connections.profile(self.state,name,slug,repo,42,3,self.key,secret)
        self.manage("service-save",dict(id=name,kind="github",protocol="github-app/v1",version="1",
                                            config_ref=name,credential_ref=name,capacity=1,previous=0))
        self.grant(project,name)

    def start_http(self):
        httpd=server.make_server(self.state,"127.0.0.1",0)
        runner=threading.Thread(target=httpd.serve_forever,daemon=True)
        runner.start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(runner.join)
        self.addCleanup(httpd.shutdown)
        self.port=httpd.server_port

    def delivery(self,repo,*,sign=None,identifier="parallel",installation=42,group=None):
        event = {"action":"opened","pull_request":{"number":2}} if group is None else {"action":"checks_requested","merge_group":group}
        raw=store.canonical({"repository":{"id":repo},"installation":{"id":installation},**event})
        signature=hmac.new(self.secrets[sign or repo].read_bytes(),raw,hashlib.sha256).hexdigest()
        conn=http.client.HTTPConnection("127.0.0.1",self.port,timeout=5)
        try:
            conn.request("POST","/hooks/github",raw,{"Content-Type":"application/json",
                "X-Hub-Signature-256":"sha256="+signature,"X-GitHub-Event":"merge_group" if group is not None else "pull_request",
                "X-GitHub-Delivery":identifier})
            response=conn.getresponse()
            return response.status,json.load(response)
        finally:
            conn.close()

    def test_signed_routing_and_pinned_git_observations_across_topics(self):
        self.add("field",101,"survey")
        self.add("field",102,"models")
        self.add("literature",201,"citations")
        self.start_http()
        self.assertEqual(self.delivery(201,sign=101)[0],403)
        self.assertEqual(self.delivery(101,installation=17)[0],403)
        for repo in self.peers:
            self.assertEqual(self.delivery(repo),(202,{"state":"pending","duplicate":False}))
            self.assertTrue(self.delivery(repo)[1]["duplicate"])
        with self.assertRaises(store.Error) as denied:
            self.grant("literature","survey")
        self.assertEqual(denied.exception.code,"github_route_conflict")
        with self.assertRaises(store.Error) as ambiguous:
            github.config(self.state,project="field")
        self.assertEqual(ambiguous.exception.code,"github_route_required")
        for project,repo in github.watch_scopes(self.state):
            result=github.reconcile_scope(self.state,(project,repo),False,lambda cfg:self.peers[cfg["repo_id"]])
            self.assertFalse(result["sync"]["errors"])
        for project,allowed in (("field",{101,102}),("literature",{201})):
            status=self.member(project,"github-status")
            objects=status["objects"]
            self.assertEqual({r["repo"] for r in objects},allowed)
            for r in objects:
                self.assertEqual(r["snapshot"]["head_sha"],self.peers[r["repo"]].head)
                self.assertIn("repository_route",r["snapshot"])
            self.assertEqual({r["id"] for r in self.member(project,"github-repositories")["repositories"]},allowed)
        self.peers[101].offline=True
        for project,repo in github.watch_scopes(self.state):
            result=github.reconcile_scope(self.state,(project,repo),False,lambda cfg:self.peers[cfg["repo_id"]])
            self.assertEqual("error" in result,repo==101)
        field=self.manage("project-status",{"project":"field"})
        self.assertEqual({r["service"]:r["connection"]["outcome"] for r in field["grants"]},{"survey":"error","models":"ok"})
        overview=self.manage("overview",{})
        self.assertNotIn(str(self.root),str(overview))
        self.assertNotIn(self.secrets[101].read_text(),str(overview))
        self.assertEqual({p["name"] for p in overview["github_profiles"]},{"survey","models","citations"})

    def test_merge_groups_require_queue_policy_for_the_exact_repository(self):
        self.add("field",101,"survey")
        self.add("field",102,"models")
        self.start_http()
        lead=self.root/"lead"
        store.grant(self.state,"field","scientist","lead",lead,3600)
        groups={}
        for repo,peer in self.peers.items():
            groups[repo]={"base_ref":"refs/heads/main","base_sha":peer.base,"head_sha":peer.merge()}
            if repo==102:
                self.assertEqual(self.delivery(repo,group=groups[repo])[1],{"state":"ignored"})
            spec=contract()
            spec["github"].update(repository=peer.name,repository_id=repo,merge_mode="service_queue")
            store.dispatch(self.state,lead.read_text().strip(),"field","publish",
                           {"task":"trial-"+str(repo),"title":"Trial","statement":"Report the count",
                            "acceptance":"Review fixed input", "contract":spec},store.uid())
            self.assertFalse(self.delivery(repo,group=groups[repo])[1]["duplicate"])
        for repo in groups:
            self.assertTrue(self.delivery(repo,group=groups[repo])[1]["duplicate"])
        with store.transaction(self.state) as (db,meta):
            rows=db.execute("SELECT repo,candidate FROM github_queue_candidates WHERE project='field'").fetchall()
            self.assertEqual(dict(rows),{repo:g["head_sha"] for repo,g in groups.items()})

    def test_one_shot_sync_and_watcher_count_each_network_round_once(self):
        self.add("field",101,"survey")
        cfg=github.config(self.state,project="field",service="survey")
        peer=self.peers[101]
        github.sync(self.state,[("pr",2)],cfg=cfg,api=peer)
        peer.offline=True
        with self.assertRaises(store.Error):
            github.sync(self.state,[("pr",2)],cfg=cfg,api=peer)
        def observed():
            return self.manage("project-status",{"project":"field"})["grants"][0]["connection"]
        self.assertEqual((observed()["calls"],observed()["failures"],observed()["outcome"]),(2,1,"error"))
        peer.offline=False
        github.reconcile_scope(self.state,("field",101),False,lambda cfg:peer)
        self.assertEqual((observed()["calls"],observed()["failures"],observed()["outcome"]),(3,1,"ok"))

    def test_member_challenge_cannot_be_consumed_by_another_repository(self):
        self.add("field",101,"survey")
        self.add("field",102,"models")
        with self.assertRaises(store.Error) as ambiguous:
            self.member("field","github-link-start")
        self.assertEqual(ambiguous.exception.code,"github_route_required")
        link=self.member("field","github-link-start",repository_id=101)
        self.member("field","github-link-confirm",request=link["request"],comment=42)
        for repo,user in ((102,8),(101,99)):
            self.peers[repo].comment={"id":42,"body":link["comment_text"],"user":{"type":"User","id":user}}
            membership.sync_links(self.state,github.config(self.state,repo_id=repo),self.peers[repo])
            observed=self.member("field","github-link-status")
            self.assertEqual(observed["latest"]["state"],"submitted" if repo==102 else "verified")
        self.assertEqual(observed["user_id"],99)

    def test_pending_identity_confirmation_requires_the_original_repository_grant(self):
        from research import client
        from scripts.demo import server
        self.add("field",101,"survey")
        with server(self.state) as url:
            def call(action, **body):
                return client.call(url,self.tokens["field"],"field",action,body)
            first = call("github-link-start",repository_id=101)
            call("github-link-confirm",request=first["request"],comment=42)
            self.grant("field","survey",previous=1,active=False)
            self.grant("field","survey",previous=2,active=True)
            cfg = github.config(self.state,project="field",service="survey")
            self.peers[101].comment = {"id":42,"body":first["comment_text"],"user":{"type":"User","id":99}}
            membership.sync_links(self.state,cfg,self.peers[101])
            self.assertIsNone(call("github-link-status")["user_id"])
            with store.transaction(self.state) as (db, _):
                self.assertFalse(db.execute("SELECT 1 FROM records WHERE kind='github_identity'").fetchone())
            new = call("github-link-start",repository_id=101)
            call("github-link-confirm",request=new["request"],comment=42)
            self.peers[101].comment["body"] = new["comment_text"]
            membership.sync_links(self.state,cfg,self.peers[101])
            self.assertEqual(call("github-link-status")["user_id"],99)

    def test_migrated_legacy_route_rotation_and_withdrawal(self):
        secret=self.root/"old.hook"
        secret.write_bytes(b"w"*32)
        secret.chmod(0o600)
        github.configure(self.state,"field","trial/old",7,42,3,self.key,secret)
        self.assertEqual(self.member("field","github-repositories")["repositories"],[{"name":"trial/old","id":7,"installation":42}])
        config=self.state/"github.json"
        data=config.read_text()
        changed=json.loads(data)
        changed.update(repo="other/unrelated",repo_id=999)
        config.write_text(json.dumps(changed))
        self.assertIsNone(self.member("field","github-repositories")["repositories"][0]["name"])
        config.write_text(data)
        self.assertNotIn("service",github.config(self.state))
        github_connections.profile(self.state,"old","trial/old",7,42,3,self.key,secret)
        self.manage("service-save",dict(id="old",kind="github",protocol="github-app/v1",version="1",
                                        config_ref="old",credential_ref="old",previous=0))
        self.assertNotIn("service",github.config(self.state))
        self.grant("field","old")
        current=github.config(self.state)
        self.assertEqual(current["service"],"old")
        github_connections.profile(self.state,"old","trial/old",7,42,3,self.key,secret,rotate=True)
        with store.transaction(self.state) as (db,meta),self.assertRaises(store.Error):
            github.active_project(db,current,meta)
        self.grant("field","old",previous=1,active=False)
        with self.assertRaises(store.Error):
            github.config(self.state,repo_id=7)
        with self.assertRaises(store.Error) as wrong_project:
            self.grant("literature","old")
        self.assertEqual(wrong_project.exception.code,"github_route_conflict")
        self.assertTrue((self.state/"github.json").is_file())
        self.assertEqual(self.member("field","github-repositories")["repositories"],[])
