"""Exercise actual uploads, storage, export, consent withdrawal and independent recovery."""
import base64
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from research import client, exchange, ops, store
from scripts.demo import server


class MaterialStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.auth = self.root / "authority.db"
        store.initialize(self.state, "Simulated archive community", self.auth)
        store.project_add(self.state, "field")
        self.tokens = {}
        for role in ["lead","admin","member"]:
            path = self.root / role
            store.grant(self.state,"field",role,role,path,3600)
            self.tokens[role] = path.read_text().strip()
        self.service = server(self.state)
        self.url = self.service.__enter__()
        self.addCleanup(self.service.__exit__, None, None, None)

    def call(self, actor, action, data=None, key=None):
        return client.call(self.url, self.tokens[actor], "field", action, data, key)

    def claim(self):
        example = Path(__file__).resolve().parents[1] / "examples/contracts/material-batch.json"
        rev = self.call("lead", "publish", {"task":"field-notes","title":"Study",
            "statement":"Review the raw recordings.", "acceptance":"Curator reviews provenance.",
            "contract":json.loads(example.read_text())})["revision"]
        return self.call("member", "claim", {"revision":rev})

    def payload(self, ticket, raw):
        return {**ticket,"files":{"archive.bin":{"encoding":"base64","base64":base64.b64encode(raw).decode()},
                **{f"batch/{i}.txt":"observation" for i in range(34)}},
                "statement":"Field recording","scope":"Simulated material","ai_disclosure":"simulated"}

    def test_large_binary_many_files_roundtrip_backup_restore_and_withdrawal(self):
        raw = os.urandom(3*1024*1024)
        upstream_ticket = self.claim()
        body = self.payload(upstream_ticket, raw)
        reply = self.call("member","submit",body,"original-upload")
        self.assertEqual(self.call("member","submit",body,"original-upload"),reply)
        self.assertLess((self.state/"control.db").stat().st_size, len(raw)//4)
        sha = hashlib.sha256(raw).hexdigest()
        path = self.state/"blobs"/"field"/sha
        self.assertEqual(path.read_bytes(),raw)
        self.assertEqual(len(list(path.parent.iterdir())),2)
        self.assertEqual(self.call("admin","budget")["settled"],len(raw)+34*11)
        query = {"manifest":reply["manifest"], "name":"archive.bin"}
        parsed = bytearray()
        while True:
            chunk = self.call("member","material-file",{**query,"offset":len(parsed)})
            self.assertEqual(chunk["sha256"],sha)
            parsed.extend(base64.b64decode(chunk["base64"],validate=True))
            if chunk["next_offset"] is None:
                break
        self.assertEqual(parsed,raw)
        # A scoped agent can only retrieve its own sealed files.
        self.call("member","delegate",{"agent":"helper","scopes":["material-file","bundle","claim","release"],
                  "token_sha256":store.digest(b"fixture"),"ttl_seconds":120})
        self.tokens["helper"]="fixture"
        with self.assertRaises(client.ApiError) as denied:
            self.call("helper","material-file",query)
        self.assertEqual(denied.exception.status,404)
        derived = self.call("lead","publish",{"task":"curate","title":"Index the files",
            "statement":"Inspect recording","acceptance":"Curator reviews the index",
            "contract":{"outputs":[{"path":"index.md","format":"markdown"}]},
            "input_manifests":[{"manifest":reply["manifest"],"revision":upstream_ticket["revision"]}]})["revision"]
        preview = self.call("helper","bundle",{"revision":derived})["input_materials"][0]
        self.assertEqual(preview["read_action"],"material-file")
        self.assertNotIn("base64",preview["files"]["archive.bin"])
        ticket = self.call("helper","claim",{"revision":derived})
        part = self.call("helper","material-file",{**query,"attempt":ticket["attempt"],"limit":128})
        self.assertEqual(base64.b64decode(part["base64"]),raw[:128])
        self.call("helper","release",{**ticket,"reason":"Completed read"})
        with self.assertRaises(client.ApiError) as stale:
            self.call("helper","material-file",{**query,"attempt":ticket["attempt"]})
        self.assertEqual(stale.exception.code,"stale_lease")
        snapshot = self.root/"backup"
        self.assertEqual(ops.backup(self.state,snapshot)["files"]["blobs/field/"+sha],sha)
        self.assertTrue(ops.check_backup(snapshot,self.auth)["artifact_bytes"]>=len(raw))
        archive = self.call("lead","export")
        self.assertEqual(exchange.inspect(archive)["integrity"],"verified")
        rec = next(row for row in archive["records"] if row["id"]==reply["manifest"])
        exported = rec["data"]["files"]
        self.assertEqual(set(exported), set(body["files"]))
        self.assertEqual(sum(entry["size"] for entry in exported.values()), len(raw) + 34 * 11)
        self.assertEqual(base64.b64decode(exported["archive.bin"]["base64"]), raw)
        self.call("admin","material-withdraw",{"manifest":reply["manifest"],"reason":"Consent revoked"})
        with self.assertRaises(client.ApiError) as denied:
            self.call("member","material-file",query)
        self.assertEqual(denied.exception.status,404)
        self.assertEqual(exchange.inspect(self.call("lead","export"))["integrity"],"verified")
        restored = self.root/"restored"
        ops.restore(snapshot,restored,self.auth)
        self.assertFalse(store.ready(self.state))
        fresh = self.root/"fresh"
        store.grant(restored,"field","member","member",fresh,600)
        with self.assertRaises(store.Error) as denied:
            store.dispatch(restored,fresh.read_text().strip(),"field","material-file",query)
        self.assertEqual(denied.exception.status,404)
        ops.erase(restored,"field","field")
        self.assertFalse((restored/"blobs"/"field"/sha).exists())

    def test_atomic_failure_orphan_collection_and_corruption_detection(self):
        body = self.payload(self.claim(),b"sample")
        before = self.call("admin","budget")
        with patch("research.evidence_budget.settle",side_effect=store.Error("injected","Simulated interrupted seal.",409)):
            with self.assertRaises(store.Error):
                store.dispatch(self.state,self.tokens["member"],"field","submit",body,"retry")
        self.assertEqual(before,self.call("admin","budget"))
        folder = self.state/"blobs"/"field"
        self.assertEqual(list(folder.iterdir()),[])
        leftover = folder/(".staging-demo")
        leftover.write_bytes(b"interrupted process")
        self.assertEqual(ops.collect_blobs(self.state)["unreferenced_files_removed"],1)
        reply = self.call("member","submit",body,"retry")
        target = folder/hashlib.sha256(b"sample").hexdigest()
        archive = self.root/"backup"
        ops.backup(self.state,archive)
        (archive/"blobs"/"field"/target.name).write_bytes(b"broken")
        with self.assertRaisesRegex(store.Error,"checksum"):
            ops.restore(archive,self.root/"bad",self.auth)
        self.assertTrue(store.ready(self.state))
        target.write_bytes(b"broken")
        with self.assertRaises(client.ApiError) as broken:
            self.call("member","material-file",{"manifest":reply["manifest"],"name":"archive.bin"})
        self.assertEqual(broken.exception.code,"evidence_corrupt")
