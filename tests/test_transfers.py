"""Interrupted uploads/downloads, duplicate blocks and live lease ownership."""
import base64
import hashlib
from pathlib import Path
from types import SimpleNamespace
import unittest

from research import store, transfers
from runner.__main__ import download_file
from tests.test_verification import ResearchFixture


class Transfers(ResearchFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.raw = bytes(range(256))*1152
        self.sha = hashlib.sha256(self.raw).hexdigest()
        contract = {"storage":"filesystem", "max_bytes":len(self.raw), "max_files":1,
                    "outputs":[{"path":"archive.bin","format":"binary"}]}
        self.rev = self.call("lead","publish",task="archive",title="Archival scan",statement="Deposit the scan",
                             acceptance="Expert inspects the source",contract=contract)["revision"]
        self.ticket = self.call("member","claim",revision=self.rev)
        self.begin = {"attempt":self.ticket["attempt"],"name":"archive.bin","size":len(self.raw),"sha256":self.sha}
        self.upload = self.call("member","upload-begin",**self.begin)["id"]

    def part(self, offset, raw):
        return {"attempt":self.ticket["attempt"],"upload":self.upload,"offset":offset,
                "sha256":hashlib.sha256(raw).hexdigest(),"base64":base64.b64encode(raw).decode()}

    def seal(self):
        return self.call("member","submit",**self.ticket,statement="Original scan",scope="One collection",
                         ai_disclosure="Simulated",files={"archive.bin":{"upload":self.upload,"sha256":self.sha,"size":len(self.raw)}})

    def test_resume_retry_and_sealing(self):
        split = transfers.CHUNK
        first = self.part(0,self.raw[:split])
        with self.assertRaisesRegex(store.Error,"next aligned"):
            self.call("member","upload-part",**self.part(split,self.raw[split:]))
        with self.assertRaisesRegex(store.Error,"complete"):
            self.seal()
        self.call("member","upload-part",**first)
        self.assertEqual(self.call("member","upload-begin",**self.begin)["received"],split)
        self.assertEqual(self.call("member","upload-part",**first)["received"],split)
        with self.assertRaisesRegex(store.Error,"different chunk"):
            self.call("member","upload-part",**self.part(0,b'x'*split))
        path = Path(self.tmp.name)/"other"
        store.grant(self.state,"p","other","member",path,600)
        self.tokens["other"] = path.read_text().strip()
        with self.assertRaisesRegex(store.Error,"original execution"):
            self.call("other","upload-status",attempt=self.ticket["attempt"],upload=self.upload)
        self.call("member","upload-part",**self.part(split,self.raw[split:]))
        sealed = self.seal()
        artifact = self.call("member","material-file",manifest=sealed["manifest"],name="archive.bin")
        self.assertEqual(base64.b64decode(artifact["base64"]),self.raw)
        with store.transaction(self.state) as (db,_):
            self.assertEqual(db.execute("SELECT count(*) FROM artifact_parts").fetchone()[0],0)
        with self.assertRaisesRegex(store.Error,"Lease expired"):
            self.call("member","upload-status",attempt=self.ticket["attempt"],upload=self.upload)

    def test_correction_release_and_provider_expiry(self):
        with self.assertRaisesRegex(store.Error,"Discard"):
            self.call("member","upload-begin",**dict(self.begin,sha256="0"*64))
        self.call("member","upload-discard",attempt=self.ticket["attempt"],upload=self.upload)
        self.call("member","upload-begin",**self.begin)
        self.call("member","release",**self.ticket,reason="new scan")
        with store.transaction(self.state) as (db,_):
            self.assertEqual(db.execute("SELECT count(*) FROM artifact_uploads").fetchone()[0],0)
        self.call("member","resource-profile",tags=["scan"],available={"cpu":1},environment="owned workstation")
        self.call("member","executor-heartbeat",ttl_seconds=35)
        self.assertTrue(self.call("lead","executors")["providers"][0]["online"])
        with store.transaction(self.state) as (db,_):
            db.execute("UPDATE executor_presence SET expires=0")
        self.assertFalse(self.call("lead","executors")["providers"][0]["online"])
        store.revoke(self.state,"p","member")
        self.assertFalse(self.call("lead","executors")["providers"])

    def test_download_restarts_at_durable_offset_and_checks_whole_digest(self):
        split = 4096
        calls = []
        fail_once = True
        def read_page(action,body):
            nonlocal fail_once
            offset=body["offset"]
            calls.append(offset)
            if offset and fail_once:
                fail_once=False
                raise ConnectionError("connection interrupted")
            end = min(offset+split,len(self.raw))
            return {**body,"size":len(self.raw),"sha256":self.sha,"base64":base64.b64encode(self.raw[offset:end]).decode(),
                    "next_offset":end if end<len(self.raw) else None}
        args = SimpleNamespace(output=self.state/"download",work=self.state,name="scan",manifest="fixed",resume_download=True)
        expected={"size":len(self.raw),"sha256":self.sha}
        with self.assertRaises(ConnectionError):
            download_file(args,read_page,"material-file",expected,{},{})
        self.assertFalse(args.output.exists())
        download_file(args,read_page,"material-file",expected,{}, {})
        self.assertEqual(calls[:3],[0,split,split])
        self.assertEqual(args.output.read_bytes(),self.raw)
        self.assertFalse(list(args.output.parent.glob("*.partial")))
