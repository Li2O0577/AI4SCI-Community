"""The public handoff and the exact distributable must work without the server checkout."""
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from research import ops, store
from research.client import call
from scripts.demo import server


class MemberHandoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        store.initialize(self.state, "Member package acceptance")
        store.project_add(self.state, "third")
        token_file = self.root / "admin.token"
        store.grant(self.state, "third", "publisher", "admin", token_file, 3600)
        self.token = token_file.read_text().strip()
        self.profile = dict(name="Third community", goal="Review integer witnesses", summary="Demo",
                            demo=True, scope="Approved records only", maintainers=["Operator (simulated)"],
                            roadmap=["Check certificates"], visibility="public", previous=None, records=[], files={},
                            participation={"version": "3.2", "steps": ["Keep this project's original guide."]})

    def test_versioned_archive_is_reproducible_and_runs_as_a_separate_member(self):
        expected = {"research/__init__.py", "research/client.py", "runner/__init__.py", "runner/__main__.py"}
        client = self.root / "member"
        client.mkdir()
        owner, delegated = self.root / "owner.token", client / "delegated.token"
        store.grant(self.state, "third", "owner", "member", owner, 3600)
        store.grant(self.state, "third", "assistant", "member", delegated, 600, "owner", ["tasks"])
        with server(self.state) as base:
            call(base, self.token, "third", "topic-configure", self.profile)
            with urlopen(base + "/v1/topics/third/guide") as r:
                doc = json.load(r)
            info = doc["client"]
            self.assertEqual((doc["version"], doc["steps"]), ("3.2", self.profile["participation"]["steps"]))
            self.assertEqual({f["path"] for f in info["files"]}, expected)
            with urlopen(base + info["url"]) as r:
                blob = r.read()
                self.assertEqual(r.headers.get_content_type(), "application/zip")
            self.assertEqual(len(blob), info["size"])
            self.assertEqual(hashlib.sha256(blob).hexdigest(), info["sha256"])
            # A new portable release must declare its new version and reviewed archive digest.
            self.assertEqual((info["version"],info["sha256"]),
                             ("1.12.0","fb28512030bd7c7cfedfc8ce76de554fbed28e668f26ce60f0e9d92d3f39d741"))
            with ZipFile(BytesIO(blob)) as archive:
                self.assertEqual(archive.namelist(), [f["path"] for f in info["files"]] + ["MANIFEST.json"])
                manifest = json.loads(archive.read("MANIFEST.json"))
                self.assertEqual((manifest["version"], manifest["files"]), (info["version"], info["files"]))
                for entry in manifest["files"]:
                    raw = archive.read(entry["path"])
                    self.assertEqual((len(raw), hashlib.sha256(raw).hexdigest()), (entry["size"], entry["sha256"]))
                archive.extractall(client)
            env = {"PATH": os.defpath, "HOME": str(client), "PYTHONNOUSERSITE": "1", "NO_PROXY": "127.0.0.1"}
            result = subprocess.run([sys.executable,"-m","runner","--url",base,"--project","third","--token-file",
                                     str(delegated),"--work","attempt","discover"], cwd=client, env=env,
                                    capture_output=True,text=True,check=True)
            self.assertEqual(json.loads(result.stdout)["tasks"], [])
            with self.assertRaises(HTTPError) as absent:
                urlopen(base + "/v1/member-client/" + "0"*64 + ".zip")
            self.assertEqual(absent.exception.code, 404)
        with server(self.state) as base:
            with urlopen(base + info["url"]) as r:
                self.assertEqual(r.read(), blob)

    def test_english_guide_keeps_publication_content_and_client_identity(self):
        authored = "安装与核对 {0}"
        profile = dict(self.profile, name=authored, participation={"version": "3.2", "steps": [authored]})
        with server(self.state) as base:
            call(base, self.token, "third", "topic-configure", profile)
            url = base + "/v1/topics/third/guide"
            with urlopen(url) as response:
                chinese = json.load(response)
            with urlopen(url + "?lang=zh-CN") as response:
                self.assertEqual(json.load(response), chinese)
            with urlopen(url + "?lang=en") as response:
                english = json.load(response)
            for field in chinese.keys() - {"instructions", "prompt"}:
                self.assertEqual(english[field], chinese[field], field)
            self.assertEqual(english["steps"], [authored])
            self.assertIn(authored, english["prompt"])
            self.assertIn("/guide?lang=en", english["prompt"])
            self.assertEqual(english["instructions"][0]["title"], "Install and verify the client")
            self.assertEqual(len(english["instructions"]), len(chinese["instructions"]))
            with urlopen(url + ".txt?lang=en") as response:
                self.assertEqual(response.headers.get_content_type(), "text/plain")
                contents = response.read().decode()
            self.assertIn(english["prompt"], contents)
            self.assertIn("1. " + authored, contents)
            self.assertIn(english["client"]["sha256"], contents)

    def test_publication_controls_both_guide_formats_and_restore(self):
        def absent(base):
            for path in ("/v1/topics/third/guide", "/v1/topics/third/guide.txt",
                         "/v1/topics/third/guide?lang=en", "/v1/topics/third/guide.txt?lang=en"):
                with self.assertRaises(HTTPError) as response:
                    urlopen(base + path)
                self.assertEqual(response.exception.code, 404)

        with server(self.state) as base:
            absent(base)
            first = call(base, self.token, "third", "topic-configure", self.profile)["configuration"]
            with urlopen(base + "/v1/topics/third/guide.txt") as r:
                text = r.read().decode()
                self.assertEqual(r.headers.get_content_type(), "text/plain")
            self.assertIn(self.profile["participation"]["steps"][0], text)
            for command in ("context", "discover", "claim", "feedback", "--responds-to", "retry", "release"):
                self.assertIn(command, text)
            self.assertNotIn(self.token, text)
            changed = dict(self.profile, previous=first, participation={"version": "3.3", "steps": ["Updated step."]})
            second = call(base, self.token, "third", "topic-configure", changed)["configuration"]
            with urlopen(base + "/v1/topics/third/guide") as r:
                current = json.load(r)
            self.assertEqual((current["version"], current["steps"]), ("3.3", ["Updated step."]))
            backup = self.root / "before-withdrawal"
            ops.backup(self.state, backup)
            call(base, self.token, "third", "topic-configure", dict(changed, previous=second, visibility="private"))
            absent(base)
        restored = self.root / "restored"
        ops.restore(backup, restored, self.state / "authority.db")
        with server(restored) as base:
            absent(base)
