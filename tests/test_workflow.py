from concurrent.futures import ThreadPoolExecutor
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from research import store
from research.verification import TARGET


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.state = self.base / "state"
        store.initialize(self.state, "Teaching community")
        self.keys = {}
        for project in ("lab", "other"):
            store.project_add(self.state, project)
            for actor in ("lead", "member", "admin"):
                path = self.base / (project + actor)
                store.grant(self.state, project, actor, actor, path, 3600)
                self.keys[(project, actor)] = path.read_text().strip()
        self.contract = {"task": "evenness", "kind": "counterexample", "title": "Teaching example",
                         "statement": TARGET, "acceptance": "Supply one integral witness", "demo": True}
        self.revision = self.call("lead", "publish", self.contract)["revision"]
        self.sub = {"files": {"witness.json": '{"n":0}', "argument.md": "0·1+1 is odd"},
                    "statement": "A counterexample at 0", "scope": "This witness", "ai_disclosure": "scripted demo"}

    def call(self, actor, action, data, project="lab", key=None):
        return store.dispatch(self.state, self.keys[(project, actor)], project, action, data, key or store.uid())

    def expect_code(self, code, fn, *args, **kwargs):
        with self.assertRaises(store.Error) as exc:
            fn(*args, **kwargs)
        self.assertEqual(exc.exception.code, code)

    def test_close_and_reopen_are_independent_of_scientific_decisions(self):
        result = self.call("lead", "task-state", {"revision": self.revision, "state": "closed", "reason":"work paused"})
        with self.assertRaises(store.Error) as closed:
            self.call("member", "claim", {"revision": self.revision})
        self.assertEqual(closed.exception.code, "task_unavailable")
        with self.assertRaises(store.Error):
            self.call("lead", "task-state", {"revision":self.revision,"state":"ready","reason":"stale request"})
        self.call("lead", "task-state", {"revision":self.revision, "previous":result["event"],
                                         "state":"ready","reason":"new coordinator"})
        self.call("member", "claim", {"revision": self.revision})
        history=self.call("member","history",{})["records"]
        self.assertEqual(sum(r["kind"]=="task_state" for r in history),2)
        self.assertFalse(any(r["kind"] in ("decision","report") for r in history))

    def test_pinned_revision_and_evidence(self):
        ticket = self.call("member", "claim", {"revision": self.revision})
        rev2 = self.call("lead", "publish", {**self.contract, "parent": self.revision, "acceptance": "Include units"})
        self.assertNotEqual(rev2["revision"], self.revision)
        self.expect_code("revision_conflict", self.call, "lead", "publish", self.contract)
        self.expect_code("superseded_revision", self.call, "member", "claim", {"revision": self.revision})
        self.expect_code("stale_lease", self.call, "member", "submit",
                         {**ticket, **self.sub, "revision": rev2["revision"]})
        submission = self.call("member", "submit", {**ticket, **self.sub}, key="original")
        self.assertEqual(submission, self.call("member", "submit", {**ticket, **self.sub}, key="original"))
        result = self.call("member", "export", {})
        records = {record["id"]: record for record in result["records"]}
        manifest = records[submission["manifest"]]["data"]
        self.assertEqual(manifest["revision"], self.revision)
        for entry in manifest["files"].values():
            self.assertEqual(entry["sha256"], store.digest(entry["text"].encode()))
            self.assertEqual(entry["size"], len(entry["text"].encode()))
        self.assertFalse(any(r["kind"] in ("decision", "report") for r in records.values()))
        self.assertEqual(records[ticket["input_snapshot"]]["data"]["inputs"]["revision"], self.revision)
        self.assertEqual(result["modules"]["workflow"]["workflow_attempts"][0]["status"], "completed")
        self.assertEqual(self.call("member", "bundle", {"revision": self.revision})["data"]["acceptance"],
                         self.contract["acceptance"])

    def test_expiry_release_and_fencing(self):
        clock = int(time.time())
        with patch("research.store.time.time", return_value=clock):
            ticket = self.call("member", "claim", {"revision": self.revision})
            self.call("member", "block", {**ticket, "reason": "awaiting clarification"})
            self.expect_code("slot_busy", self.call, "member", "claim", {"revision": self.revision})
            self.expect_code("stale_lease", self.call, "member", "heartbeat", {**ticket, "epoch": True})
        with patch("research.store.time.time", return_value=clock + 901):
            newer = self.call("member", "claim", {"revision": self.revision})
            self.assertGreater(newer["epoch"], ticket["epoch"])
            for action in ("heartbeat", "release", "submit"):
                self.expect_code("stale_lease", self.call, "member", action, {**ticket, **self.sub, "reason": "late"})
            self.call("member", "release", {**newer, "reason": "cannot finish"})
            self.expect_code("stale_lease", self.call, "member", "submit", {**newer, **self.sub})
        statuses = [row["status"] for row in self.call("member", "export", {})["modules"]["workflow"]["workflow_attempts"]]
        self.assertCountEqual(statuses, ["expired", "cancelled"])

    def test_reject_partial_package_and_cross_project_reads(self):
        ticket = self.call("member", "claim", {"revision": self.revision})
        for files in ({"witness.json": "{}"}, {**self.sub["files"], "../bad": "x"},
                      {**self.sub["files"], "extra": "x" * 131072}):
            self.expect_code("invalid_workflow_input", self.call, "member", "submit",
                             {**ticket, **self.sub, "files": files})
        for kind in ("manifest", "claim", "contribution"):
            self.assertFalse(any(r["kind"] == kind for r in self.call("member", "history", {})["records"]))
        self.expect_code("not_found", self.call, "member", "bundle", {"revision": self.revision}, project="other")
        self.expect_code("forbidden", self.call, "member", "publish", self.contract)
        self.call("member", "submit", {**ticket, **self.sub})

    def test_budget_race_and_settlement(self):
        self.call("admin", "budget-set", {"cap": 100})
        revision = self.call("lead", "publish", {**self.contract, "parent": self.revision,
                             "reserve_bytes": 8, "slots": 20})["revision"]
        def claimant(slot):
            try:
                return self.call("member", "claim", {"revision": revision, "slot": slot})
            except store.Error as err:
                self.assertEqual(err.code, "budget_exhausted")
                return None

        with ThreadPoolExecutor(max_workers=20) as pool:
            winners = [ticket for ticket in pool.map(claimant, range(1, 21)) if ticket]
        self.assertEqual(len(winners), 12)
        self.assertEqual(self.call("member", "budget", {})["reserved"], 96)
        self.expect_code("reservation_exceeded", self.call, "member", "submit", {**winners[0], **self.sub})
        self.assertEqual(self.call("member", "budget", {})["settled"], 0)
        evidence = {**self.sub, "files": {"witness.json": '{"n":0}', "argument.md": "1"}}
        self.call("member", "submit", {**winners[0], **evidence}, key="settle-once")
        self.call("member", "submit", {**winners[0], **evidence}, key="settle-once")
        self.call("member", "release", {**winners[1], "reason": "release unused 8"})
        budget = self.call("member", "budget", {})
        self.assertEqual((budget["settled"], budget["reserved"], budget["available"]), (8, 80, 12))
        self.expect_code("budget_in_use", self.call, "admin", "budget-set", {"cap": 87})

    def test_late_and_manual_evidence_preserve_slot(self):
        ticket = self.call("member", "claim", {"revision": self.revision})
        self.call("member", "release", {**ticket, "reason": "cancel"})
        newer = self.call("member", "claim", {"revision": self.revision})
        self.expect_code("stale_lease", self.call, "member", "submit", {**ticket, **self.sub})
        self.expect_code("not_late", self.call, "member", "late", {**newer, **self.sub})
        late = self.call("member", "late", {**ticket, **self.sub})
        manual = self.call("member", "manual", {"revision": self.revision, **self.sub})
        result = self.call("member", "export", {})
        records = {row["id"]: row for row in result["records"]}
        self.assertEqual(records[late["claim"]]["data"]["submission_mode"], "late")
        self.assertEqual(records[manual["claim"]]["data"]["submission_mode"], "manual")
        self.assertEqual(records[late["claim"]]["data"]["attempt"], ticket["attempt"])
        attempts = {a["id"]: a for a in result["modules"]["workflow"]["workflow_attempts"]}
        self.assertEqual(attempts[ticket["attempt"]]["status"], "cancelled")
        self.assertEqual(attempts[newer["attempt"]]["status"], "running")
        self.expect_code("slot_busy", self.call, "member", "claim", {"revision": self.revision})
        actual = sum(len(content.encode()) for content in self.sub["files"].values())
        self.assertEqual(self.call("member", "budget", {})["settled"], 2 * actual)

    def test_competing_late_submissions_settle_original_attempt_once(self):
        ticket = self.call("member","claim",{"revision":self.revision})
        self.call("member","release",{**ticket,"reason":"Shift ended"})
        working = self.call("member","claim",{"revision":self.revision})
        def late(key):
            try:
                return self.call("member","late",{**ticket,**self.sub},key=key)
            except store.Error as error:
                return error.code
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(late,("late-1","late-2")))
        self.assertEqual(replies.count("attempt_already_submitted"),1)
        winner = next(i for i,r in enumerate(replies) if isinstance(r,dict))
        self.assertEqual(late(f"late-{winner+1}"),replies[winner])
        archive = self.call("lead","export",{})
        sealed = [r["kind"] for r in archive["records"] if r["data"].get("attempt")==ticket["attempt"]]
        for kind in ("claim","manifest","contribution"):
            self.assertEqual(sealed.count(kind),1)
        self.assertEqual(self.call("member","budget",{})["settled"],sum(len(v.encode()) for v in self.sub["files"].values()))
        self.assertEqual(self.call("member","heartbeat",working)["status"],"running")

    def test_expired_budget_available_without_restart_or_reclaim(self):
        self.call("admin", "budget-set", {"cap": 131072})
        clock = int(time.time())
        with patch("research.store.time.time", return_value=clock):
            ticket = self.call("member", "claim", {"revision": self.revision})
            self.assertEqual(self.call("member", "budget", {})["available"], 0)
        with patch("research.store.time.time", return_value=clock + 901):
            self.assertEqual(self.call("member", "budget", {})["available"], 131072)
            self.assertEqual(self.call("lead", "reap", {})["expired"], 1)
            self.assertEqual(self.call("lead", "reap", {})["expired"], 0)
            late = self.call("member", "late", {**ticket, **self.sub})
            self.assertEqual(late["revision"], self.revision)
            rows = self.call("member", "export", {})["modules"]["workflow"]["evidence_reservations"]
            self.assertCountEqual((r["state"] for r in rows), ["released", "settled"])

    def test_separate_material_prerequisite_and_scientific_dependency(self):
        upstream = self.call("member", "manual", {"revision": self.revision, **self.sub})
        contract = {**self.contract, "task": "input-dependent",
                    "input_manifests": [{"revision": self.revision, "manifest": upstream["manifest"]}]}
        self.expect_code("input_unavailable", self.call, "lead", "publish",
                         {**contract, "input_manifests": [{"revision": "wrong", "manifest": upstream["manifest"]}]})
        revision = self.call("lead", "publish", contract)["revision"]
        ticket = self.call("member", "claim", {"revision": revision})
        bundle = self.call("member", "bundle", {"revision": revision})
        self.assertEqual(bundle["input_materials"][0]["files"]["witness.json"]["text"], '{"n":0}')
        snapshot = next(r for r in self.call("member", "history", {})["records"] if r["id"] == ticket["input_snapshot"])
        self.assertEqual(snapshot["data"]["inputs"]["required_claims"], [])
        self.assertEqual(snapshot["data"]["inputs"]["input_manifests"][0]["manifest"], upstream["manifest"])
        scientific = self.call("lead", "publish", {**self.contract, "task": "scientific-input",
                                                   "required_claims": [upstream["claim"]]})["revision"]
        self.expect_code("dependency_needs_review", self.call, "member", "claim", {"revision": scientific})
