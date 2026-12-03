import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import ops, store


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "research"
        self.authority = self.root / "separate-authority.db"
        store.initialize(self.state, "Recovery exercise", self.authority)
        self.tokens = {}
        for project in ["retained", "erase"]:
            store.project_add(self.state, project)
            for actor,role in [("curator","lead"),("reader","observer"),("contributor","member")]:
                path = self.root / (project+actor)
                store.grant(self.state,project,actor,role,path,3600)
                self.tokens[project,actor]=path.read_text().strip()

    def call(self,project,actor,action,body, key=None):
        return store.dispatch(self.state,self.tokens[project,actor],project,action,body,key)

    def test_restore_keeps_prepared_database_offline_and_syncs_binding_before_cutover(self):
        archive = self.root / "backup"
        target = self.root / "replacement"
        ops.backup(self.state, archive)
        observed = []
        sync = os.fsync
        def interrupt(fd):
            filename = Path(os.readlink(f"/proc/self/fd/{fd}"))
            if filename == target / "authority.path":
                observed.append(filename)
                # No second deployment may run on the old active generation.
                self.assertFalse(store.ready(target))
                raise OSError("injected persistence error")
            return sync(fd)
        with patch.object(os, "fsync", interrupt), self.assertRaisesRegex(OSError, "persistence"):
            ops.restore(archive, target, self.authority)
        self.assertEqual(observed, [target / "authority.path"])
        self.assertFalse(target.exists())
        self.assertTrue(store.ready(self.state))

    def test_restore_checks_final_database_bytes_before_activation(self):
        archive = self.root / "backup"
        target = self.root / "replacement"
        ops.backup(self.state, archive)
        copyfile = shutil.copyfile
        def damaged_copy(source, destination, *args, **kwargs):
            result = copyfile(source, destination, *args, **kwargs)
            if Path(destination) == target / "control.db":
                with Path(destination).open("ab") as f:
                    f.write(b"copy fault")
            return result
        with patch.object(shutil, "copyfile", damaged_copy), self.assertRaises(store.Error) as caught:
            ops.restore(archive, target, self.authority)
        self.assertEqual(caught.exception.code, "backup_corrupt")
        self.assertTrue(store.ready(self.state))
        self.assertFalse(target.exists())

    def test_restore_preserves_destination_when_commit_result_is_unknown(self):
        archive = self.root / "backup"
        target = self.root / "replacement"
        ops.backup(self.state, archive)
        original = store.Connection.commit
        def lost_ack(db):
            original(db)
            databases = {r[1]:r[2] for r in db.execute("PRAGMA database_list")}
            if databases.get("main") == str(target / "control.db") and "auth" in databases:
                raise sqlite3.OperationalError("injected loss of commit acknowledgement")
        with patch.object(store.Connection, "commit", lost_ack), self.assertRaisesRegex(sqlite3.OperationalError, "acknowledgement"):
            ops.restore(archive, target, self.authority)
        self.assertFalse(store.ready(self.state))
        self.assertTrue(store.ready(target))

    def test_concurrent_switch_does_not_retire_the_successful_restore(self):
        archive = self.root / "backup"
        first, second = self.root / "first", self.root / "second"
        ops.backup(self.state, archive)
        copyfile = shutil.copyfile
        def overlap(source, destination, *args, **kwargs):
            result = copyfile(source, destination, *args, **kwargs)
            if Path(destination) == first / "control.db":
                ops.restore(archive, second, self.authority)
            return result
        with patch.object(shutil, "copyfile", overlap), self.assertRaises(store.Error) as conflict:
            ops.restore(archive, first, self.authority)
        self.assertEqual(conflict.exception.code, "restore_conflict")
        self.assertFalse(first.exists())
        self.assertTrue(store.ready(second))
        self.assertFalse(store.ready(self.state))

    def test_erasure_revocation_generation_cutover_and_artifact_integrity(self):
        from research.verification import TARGET
        def specimen(project):
            rev = self.call(project,"curator","publish",{"kind":"counterexample","task":"t","title":"test",
                "statement":TARGET,"acceptance":"Semantic human review"}, "pub")["revision"]
            ticket = self.call(project,"contributor","claim",{"revision":rev},"take")
            result = self.call(project,"contributor","submit",{**ticket,"statement":"counterexample","scope":"one witness",
                "ai_disclosure":"none","files":{"witness.json":'{"n":0}',"argument.md":"evidence-"+project}},"send")
            return rev, result["manifest"]
        rev, manifest = specimen("retained")
        specimen("erase")
        old = self.call("retained","contributor","claim",{"revision":rev},"open")
        receipt = ops.backup(self.state,self.root/"backup")
        self.assertGreater(receipt["artifact_bytes"],0)
        store.revoke(self.state,"retained","reader")
        ops.erase(self.state,"erase","erase")
        old_state = self.state
        self.state = self.root / "isolated"
        recovered = ops.restore(self.root/"backup", self.state, self.authority)
        self.assertNotEqual(recovered["generation"],old["generation"])
        self.assertFalse(store.ready(old_state))
        self.assertTrue(store.ready(self.state))
        with self.assertRaises(store.Error):
            self.call("retained","reader","export",{})
        with self.assertRaises(store.Error):
            self.call("erase","curator","history",{})
        with self.assertRaises(store.Error):
            store.project_add(self.state,"erase")
        token_file = self.root/"fresh"
        store.grant(self.state,"retained","contributor","member",token_file,3600)
        self.tokens["retained","contributor"]=token_file.read_text().strip()
        with self.assertRaises(store.Error):
            self.call("retained","contributor","heartbeat",old,"old")
        rows = self.call("retained","contributor","history",{})["records"]
        evidence = next(r["data"] for r in rows if r["id"]==manifest)
        self.assertEqual(evidence["files"]["argument.md"]["text"],"evidence-retained")
        with store.transaction(self.state) as (db,_):
            self.assertEqual(db.execute("SELECT count(*) FROM records WHERE project='erase'").fetchone()[0],0)
            self.assertIsNone(db.execute("SELECT token_hash FROM auth.members WHERE project='retained' AND actor='reader'").fetchone()[0])

    def test_corruption_or_missing_authority_blocks_restore_without_cutover(self):
        ops.backup(self.state,self.root/"bak")
        with (self.root/"bak"/"control.db").open("ab") as f:
            f.write(b"damaged")
        with self.assertRaises(store.Error):
            ops.restore(self.root/"bak",self.root/"broken",self.authority)
        self.assertFalse((self.root/"broken").exists())
        with self.assertRaises(store.Error):
            ops.restore(self.root/"bak",self.root/"broken",self.root/"missing")
        self.assertTrue(store.ready(self.state))

    def test_storage_policy_reduction_after_backup_survives_restore(self):
        project="retained"
        path=self.root/"quota-admin"
        store.grant(self.state,project,"quota-admin","admin",path,3600)
        token=path.read_text().strip()
        ops.backup(self.state,self.root/"bak")
        store.dispatch(self.state,token,project,"budget-set",{"cap":10},"reduce")
        fresh=self.root/"restored"
        ops.restore(self.root/"bak",fresh,self.authority)
        p=self.root/"fresh-quota"
        store.grant(fresh,project,"quota-admin","admin",p,3600)
        self.assertEqual(store.dispatch(fresh,p.read_text().strip(),project,"budget",{})["cap"],10)

    def test_stale_authority_is_rejected_against_independent_witness(self):
        import shutil
        ops.backup(self.state,self.root/"bak")
        old = self.root/"stale-authority.db"
        shutil.copyfile(self.authority,old)
        store.revoke(self.state,"retained","reader")
        with self.assertRaises(store.Error) as stopped:
            ops.restore(self.root/"bak",self.root/"must-not-open",old)
        self.assertEqual(stopped.exception.code,"authority_rollback")
        self.assertTrue(store.ready(self.state))

    def test_member_grants_only_own_actor_and_revokes_immediately(self):
        token="stand-in-for-a-local-random-token"
        body={"agent":"lab-assistant","ttl_seconds":300,"scopes":["bundle"],"token_sha256":store.digest(token.encode())}
        self.call("retained","contributor","delegate",body,"grant")
        with self.assertRaises(store.Error) as denied:
            store.dispatch(self.state,token,"retained","history",{})
        self.assertEqual(denied.exception.status,403)
        with self.assertRaises(store.Error):
            self.call("retained","contributor","delegate",{**body,"agent":"curator"},"takeover")
        self.call("retained","contributor","undelegate",{"agent":"lab-assistant"},"stop")
        with self.assertRaises(store.Error) as revoked:
            store.dispatch(self.state,token,"retained","bundle",{"revision":"anything"})
        self.assertEqual(revoked.exception.status,401)
