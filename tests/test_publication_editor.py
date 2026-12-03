"""A draft is visible only to its operator and uses the anonymous read model."""
import json
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from research import ops, store, topics
from research.client import ApiError, call
from scripts.demo import server
from tests import test_topics


class PublicationEditorTests(unittest.TestCase):
    def setUp(self):
        self.lab = test_topics.TopicTests()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        _, sealed, self.report, self.review, self.decision = self.lab.submission()
        self.claim, self.manifest = sealed["claim"], sealed["manifest"]
        self.draft = dict(self.lab.profile, records=[self.lab.revision, self.claim, self.manifest,
                                                    self.report, self.review, self.decision],
                          files={self.manifest:["witness.json"]})

    def api(self, action, body, role="admin"):
        return self.lab.action("alpha", role, action, body)

    def journal(self):
        with store.transaction(self.lab.state) as (db, _):
            return {name:db.execute("SELECT count(*) FROM " + name).fetchone()[0]
                    for name in ("records", "requests", "audit", "outbox")}

    def test_find_local_candidates_by_task_or_claim_and_choose_files_individually(self):
        for kind, identifier in (("revision",self.lab.revision), ("claim",self.claim), ("manifest",self.manifest),
                                 ("report",self.report), ("review",self.review), ("decision",self.decision)):
            search = "published" if kind == "revision" else "n=0 differs"
            result = self.api("topic-candidates", {"kind":kind, "query":search})["items"]
            self.assertEqual([r["id"] for r in result], [identifier])
            self.assertEqual(self.api("topic-candidates", {"query":identifier})["items"], result)
            if kind == "manifest":
                row = result[0]
                self.assertEqual(row["links"]["claim"], self.claim)
                self.assertEqual(row["links"]["revision"], self.lab.revision)
                self.assertEqual({f["name"] for f in row["files"]}, {"witness.json", "argument.md", "work.txt"})
                self.assertTrue(all(set(f)=={"name","size","sha256"} for f in row["files"]))
                self.assertNotIn("private dataset", json.dumps(row))
        page = self.api("topic-candidates", {"kind":"revision","limit":1})
        next_page = self.api("topic-candidates", {"kind":"revision","limit":1,"cursor":page["next_cursor"]})
        self.assertEqual({page["items"][0]["id"], next_page["items"][0]["id"]}, {self.lab.hidden,self.lab.revision})
        self.assertIsNone(next_page["next_cursor"])
        self.assertEqual(self.api("topic-candidates", {"query":self.lab.foreign})["items"], [])
        for query in ({"cursor":self.lab.foreign}, {"kind":"topic_configuration"}, {"limit":101}):
            with self.assertRaises(store.Error) as caught:
                self.api("topic-candidates", query)
            self.assertEqual(caught.exception.status,422)

    def test_preview_equals_each_public_route_and_draft_leaves_no_journal_entry(self):
        admin = self.lab.tokens["alpha", "admin"]
        before = self.journal()
        with server(self.lab.state) as url:
            def preview(section, identifier=None):
                return call(url, admin, "alpha", "topic-preview",
                            {"settings":self.draft, "section":section, **({"id":identifier} if identifier else {})})
            readings = [("",preview("home")), ("/tasks/"+self.lab.revision,preview("tasks",self.lab.revision)),
                        ("/results/"+self.claim,preview("results",self.claim))]
            self.assertEqual(self.journal(), before)
            self.assertTrue(all(v["visible"] for _,v in readings))
            self.assertEqual(readings[0][1]["diff"]["records"]["added"],sorted(self.draft["records"]))
            self.assertEqual(readings[0][1]["diff"]["files"]["added"],[{"manifest":self.manifest,"name":"witness.json"}])
            self.assertNotIn("private dataset",json.dumps(readings))
            self.assertFalse(preview("results", self.lab.foreign)["visible"])
            with urlopen(url+"/v1/topics") as directories:
                self.assertEqual(json.load(directories)["topics"], [])
            for path, _ in readings:
                with self.assertRaises(HTTPError) as missing:
                    urlopen(url+"/v1/topics/alpha"+path)
                self.assertEqual(missing.exception.code,404)
                missing.exception.close()
            call(url,admin,"alpha","topic-configure",self.draft)
            for path, result in readings:
                with urlopen(url+"/v1/topics/alpha"+path) as published:
                    self.assertEqual(json.load(published),result["projection"])
            with self.assertRaises(ApiError) as conflict:
                preview("home")
            self.assertEqual((conflict.exception.status,conflict.exception.code),(409,"topic_head_changed"))

    def test_no_implicit_grants_and_preview_differences_for_single_removals_and_full_withdrawal(self):
        first = self.api("topic-configure",self.draft)["configuration"]
        current = self.api("topic-configuration", {})
        self.assertTrue(current["active"])
        orphan = dict(self.draft, previous=first, records=[self.claim], files={})
        self.assertFalse(self.api("topic-preview", {"section":"results", "id":self.claim,
                                                   "settings":orphan})["visible"])
        kept = self.draft["records"].copy()
        kept.remove(self.review)
        edit = dict(self.draft, previous=first, records=kept, files={})
        view = self.api("topic-preview", {"settings":edit, "section":"results", "id":self.claim})
        self.assertEqual(view["diff"]["records"], {"added":[],"kept":sorted(kept),"removed":[self.review]})
        self.assertEqual(view["projection"]["result"]["reviews"], [])
        self.assertEqual(view["diff"]["files"]["removed"], [{"manifest":self.manifest,"name":"witness.json"}])
        self.assertEqual(view["projection"]["result"]["files"], [])
        self.assertTrue(topics.read(self.lab.state,"alpha","results",self.claim)["result"]["reviews"])
        no_task = dict(self.draft, previous=first, records=self.draft["records"][1:])
        detached = self.api("topic-preview", {"settings":no_task})
        self.assertEqual(detached["projection"]["counts"], {"results":0, "tasks":0})
        self.assertTrue(any("缺少已公开的任务" in w for w in detached["warnings"]))
        self.assertTrue(any("缺少已公开的成果入口" in w for w in detached["warnings"]))
        gone = self.api("topic-preview", {"settings":dict(self.draft, previous=first, visibility="private")})
        self.assertFalse(gone["visible"])
        self.assertIsNone(gone["projection"])
        self.assertEqual(gone["diff"]["records"]["removed"],sorted(self.draft["records"]))
        self.assertEqual(gone["diff"]["files"]["removed"],view["diff"]["files"]["removed"])

    def test_withdraw_whole_topic_after_artifact_erasure_and_revalidate_before_republishing(self):
        first = self.api("topic-configure", self.draft)["configuration"]
        with store.transaction(self.lab.state) as (db, _):
            db.execute("INSERT INTO auth.tombstones VALUES(?,?,?)", ("alpha", self.manifest, "private erase event"))
        private = dict(self.draft, previous=first, visibility="private")
        row = self.api("topic-candidates", {"query":self.manifest})["items"][0]
        self.assertEqual(row["files"], [])
        self.assertFalse(self.api("topic-preview", {"settings":private})["visible"])
        second = self.api("topic-configure", private)["configuration"]
        self.assertEqual(topics.read(self.lab.state), {"topics":[]})
        for action, body in (("topic-preview", {"settings":dict(self.draft, previous=second)}),
                             ("topic-configure", dict(self.draft, previous=second)),
                             ("topic-configure", dict(private, previous=second, files={self.manifest:["unknown"]}))):
            with self.assertRaises(store.Error) as caught:
                self.api(action, body)
            self.assertEqual(caught.exception.status, 422)
        self.api("topic-configure", dict(self.draft, previous=second, files={}))
        self.assertEqual(topics.read(self.lab.state,"alpha","results",self.claim)["result"]["files"], [])

    def test_restoring_private_configuration_preserves_history_and_flags_dormant_grants(self):
        private = dict(self.draft, visibility="private")
        first = self.api("topic-configure", private)["configuration"]
        self.assertFalse(self.api("topic-configuration", {})["requires_reauthorization"])
        backup, restored = self.lab.root / "backup", self.lab.root / "restored"
        ops.backup(self.lab.state, backup)
        ops.restore(backup, restored, self.lab.state / "authority.db")
        path = self.lab.root / "new-admin.token"
        store.grant(restored, "alpha", "admin", "admin", path, 3600)
        admin = path.read_text().strip()
        current = store.dispatch(restored, admin, "alpha", "topic-configuration", {})
        self.assertEqual(current["configuration"], first)
        self.assertTrue(current["requires_reauthorization"])
        self.assertFalse(current["active"])
        self.assertEqual(current["settings"]["files"], self.draft["files"])
        self.assertEqual(topics.read(restored), {"topics":[]})
        empty = dict(private, previous=first, records=[], files={})
        store.dispatch(restored, admin, "alpha", "topic-configure", empty, store.uid())
        current = store.dispatch(restored, admin, "alpha", "topic-configuration", {})
        self.assertFalse(current["requires_reauthorization"])
        self.assertFalse(current["active"])

    def test_new_reads_require_admin_and_feasible_drafts(self):
        token_path = self.lab.root / "agent"
        store.grant(self.lab.state,"alpha","assistant","member",token_path,120,owner="member",scopes=["tasks"])
        self.lab.tokens["alpha","assistant"] = token_path.read_text().strip()
        for role in ("lead","reviewer","integrator","member","assistant"):
            for action,body in (("topic-candidates",{}),("topic-preview",{"settings":self.draft})):
                with self.assertRaises(store.Error) as caught:
                    self.api(action, body, role)
                self.assertEqual(caught.exception.status,403)
        self.assertFalse(self.api("topic-configuration", {})["active"])
        for settings in (dict(self.draft, records=[self.lab.foreign]), dict(self.draft, files={self.manifest:["absent"]})):
            with self.assertRaises(store.Error) as invalid:
                self.api("topic-preview", {"settings":settings})
            self.assertEqual(invalid.exception.status,422)
        settings = dict(self.draft, participation={"version":"very-long","steps":["字"*1500]*16})
        with self.assertRaises(store.Error) as invalid:
            self.api("topic-preview", {"settings":settings})
        self.assertEqual(invalid.exception.code,"metadata_too_large")
