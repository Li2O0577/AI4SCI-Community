"""A separately distributed client reads immutable Git objects and sends a real scoped HTTP request."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from zipfile import ZipFile

from research.handoff import client_package
from tests import test_research_pr as scenario


class GitTreeRunner(unittest.TestCase):
    setUp = scenario.ResearchPR.setUp
    call = scenario.ResearchPR.call
    sync = scenario.ResearchPR.sync

    def grant(self, actor, role, owner=None, scopes=None):
        if actor == "agent":
            scopes = [*scopes, "bundle"]
        scenario.ResearchPR.grant(self, actor,role,owner,scopes)

    def claim(self):
        pass  # Get the real lease using the distributed runner below.

    def test_pinned_git_files_and_http_submission(self):
        dist = self.root/"portable"
        work = self.root/"work"
        with ZipFile(io.BytesIO(client_package()[1])) as archive:
            archive.extractall(dist)
        def cli(*argv, error=False):
            cmd = [sys.executable,"-m","runner","--url",self.url,"--project","lab","--token-file",
                   self.root/"agent.token","--work",work,*argv]
            res = subprocess.run(cmd,cwd=dist,text=True,capture_output=True,timeout=20,
                env={k:v for k,v in os.environ.items() if k not in ("PYTHONPATH","RESEARCH_TOKEN")})
            self.assertEqual(res.returncode,1 if error else 0,res.stderr)
            return json.loads(res.stderr if error else res.stdout)
        ticket = cli("claim", self.revision)
        self.remote.marker = ticket["attempt"]
        data = "site,count\nDelta,2\n"
        head = self.remote.push(data)
        meta = dist/"meta.json"
        meta.write_text(json.dumps({"statement":"Counts","scope":"Delta","ai_disclosure":"Simulated member"}))
        def submit(oid, path, error=False):
            return cli("submit-pr","--repository",path,"--pr","2","--head",oid,"--base",self.remote.base,
                       "--metadata",meta,error=error)
        clone = self.remote.clone
        (clone/"draft-notes").write_text("internal notes")
        self.remote.git(clone,"add","draft-notes")
        self.remote.git(clone,"commit","-qm","Unrelated path")
        wrong = self.remote.git(clone,"rev-parse","HEAD")
        self.assertIn("regular files named by the task",submit(wrong,clone,error=True)["error"])
        self.assertFalse((work/"submit-request.json").exists())
        self.remote.git(clone,"rm","draft-notes")
        self.remote.git(clone,"rm","counts.csv")
        (clone/"counts.csv").symlink_to("README")
        self.remote.git(clone,"add","counts.csv")
        self.remote.git(clone,"commit","-qm","Symlink is not a material file")
        link = self.remote.git(clone,"rev-parse","HEAD")
        self.assertIn("regular files named by the task",submit(link,clone,error=True)["error"])
        self.sync()
        # Local checkout HEAD now points at the symlink. The requested commit is still available.
        bare = self.root/"bare.git"
        subprocess.run(["git","clone","--bare","-q",str(clone),str(bare)],check=True)
        result = submit(head,bare)
        frozen = json.loads((work/"submit-request.json").read_text())
        self.assertEqual(list(frozen["body"]["files"]),["counts.csv"])
        self.assertEqual(base64.b64decode(frozen["body"]["files"]["counts.csv"]["base64"]),data.encode())
        self.assertEqual(result,cli("retry"))
        self.assertEqual(cli("pr-status")["head"],head)
