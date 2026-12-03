"""Frozen requests on confirmed GitHub mismatches and lost submission replies."""
import io
import json
import os
import subprocess
import sys
import unittest
from zipfile import ZipFile

from research.handoff import client_package
from tests import test_research_pr


class MemberPR(unittest.TestCase):
    setUp = test_research_pr.ResearchPR.setUp
    call = test_research_pr.ResearchPR.call
    sync = test_research_pr.ResearchPR.sync

    def grant(self, actor, role, owner=None, scopes=None):
        if actor == "agent":
            scopes = [*scopes, "bundle", "material-file"]
        test_research_pr.ResearchPR.grant(self, actor, role, owner, scopes)

    def claim(self):
        # The distributed client below performs the first claim.
        pass

    def test_correct_then_recover_committed_pr_once(self):
        dist = self.root/"dist"
        with ZipFile(io.BytesIO(client_package()[1])) as z:
            z.extractall(dist)
        work = self.root/"agent-work"
        def cli(*args, ok=True):
            p = subprocess.run([sys.executable, "-m", "runner", "--url", self.url, "--project", "lab",
                                "--token-file", self.root/"agent.token", "--work", work, *args], cwd=dist,
                               capture_output=True, text=True, timeout=15,
                               env={k:v for k,v in os.environ.items() if k not in {"PYTHONPATH","RESEARCH_TOKEN"}})
            self.assertEqual(p.returncode, 0 if ok else 1, p.stderr)
            return json.loads(p.stdout if ok else p.stderr)
        ticket = cli("claim", self.revision)
        self.remote.marker = ticket["attempt"]
        content = "site,count\nDelta,2\n"
        head = self.remote.push(content)
        self.sync()
        (dist/"meta").write_text(json.dumps({"statement":"Test count","scope":"one sample","ai_disclosure":"simulated"}))
        selected = dist/"member-file"
        selected.write_text(content.replace(",2",",3"))
        args = ["submit","--pr","2","--head",head,"--base",self.remote.base,"--metadata","meta","--text","counts.csv=member-file"]
        error = cli(*args, ok=False)
        self.assertEqual((error["http"],error["code"]), (409,"github_material_mismatch"))
        archived = list(work.glob("submit-rejected-*.json"))
        self.assertEqual(len(archived), 1)
        original = json.loads(archived[0].read_bytes())
        self.assertEqual(original["rejection"]["code"], error["code"])
        self.assertEqual(original["body"]["github_pr"]["head"], head)
        self.assertEqual(original["body"]["files"]["counts.csv"], selected.read_text())
        self.assertFalse((work/"submit-request.json").exists())
        selected.write_text(content)
        handler = self.http.RequestHandlerClass
        class LoseReply(handler):
            def reply(self, status, data, *extra):
                if self.path.endswith("/submit") and status == 200:
                    self.close_connection = True
                    return
                return super().reply(status, data, *extra)
        self.http.RequestHandlerClass = LoseReply
        try:
            cli(*args, ok=False)
        finally:
            self.http.RequestHandlerClass = handler
        pending = (work/"submit-request.json").read_bytes()
        self.assertNotEqual(original["key"], json.loads(pending)["key"])
        selected.write_text(content.replace(",2",",9"))
        self.assertIn("Frozen request differs",cli(*args,ok=False)["error"])
        sealed = cli("retry")
        self.assertEqual(cli("retry"), sealed)
        self.assertEqual((work/"submit-request.json").read_bytes(), pending)
        self.assertEqual(cli("pr-status")["head"], head)
        out = dist/"download"
        cli("material-file",sealed["manifest"],"counts.csv","--output",out)
        self.assertEqual(out.read_text(),content)
        records = self.call("lead","history")["records"]
        self.assertEqual([r["id"] for r in records if r["kind"]=="claim"], [sealed["claim"]])
