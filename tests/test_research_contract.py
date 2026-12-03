import unittest
from research import exchange
from tests.test_verification import ResearchFixture


class PortableContracts(ResearchFixture, unittest.TestCase):
    def issue(self, key, contract, files):
        template = self.call("lead", "template-save", key=key, title=key, contract=contract)["template"]
        exported = self.call("lead", "template-export", template=template)
        copy = self.call("lead", "template-save", **dict(exported, key=key+"-copy"))["template"]
        rev = self.call("lead","publish",task=key,title=key,statement="Evaluate the submitted materials",
                        acceptance="Review the declared scope", template=copy)["revision"]
        ticket = self.call("member","claim", revision=rev)
        return self.call("member","submit", **ticket, statement="Observed result", scope=key,
                         ai_disclosure="Simulated participant", files=files)["claim"]

    def test_unconfigured_domain_and_manual_acceptance(self):
        contract = {"domain":"oral history", "outputs":[{"path":"transcript.md","format":"markdown"},
                    {"path":"archive.bin","format":"binary"}], "fields":{"collection":"A"}}
        subject = self.issue("history", contract, {"transcript.md":"Interview account",
                             "archive.bin":{"encoding":"base64","base64":"/wA="}})
        review = self.call("reviewer","review",claim=subject,verdict="support",scope="catalogue",rationale="Inspected",
                           relationship="simulation")["review"]
        self.adopt(subject, review)
        report = self.call("reviewer","record",kind="review",id=review)["data"]["report"]
        data = self.call("reviewer","record",kind="report",id=report)["data"]
        self.assertEqual((data["aggregate_outcome"],data["domain_validation"]),("format_only","not_requested"))
        self.assertEqual(self.call("reviewer","check-budget")["settled"],0)
        self.assertEqual(exchange.inspect(self.call("lead","export"),True)["integrity"],"verified")

    def test_actual_plugin_fails_and_blocks_adoption(self):
        contract = {"outputs":[{"path":"trajectory.csv","format":"csv"}],
                    "checks":[{"id":"oscillator-energy","version":"1","artifact":"trajectory.csv"}]}
        for key, final, expected in (("conserved",1,"pass"),("drift",2,"fail")):
            subject = self.issue(key,contract,{"trajectory.csv":f"t,x,v\n0,1,0\n1,0,{final}\n"})
            with self.assertRaises(self.store.Error):
                self.call("reviewer","review",claim=subject,verdict="support")
            result = self.call("reviewer","check",claim=subject)
            self.assertEqual(result["outcome"],expected)
            review = self.review(subject,result["report"])
            if expected == "pass":
                self.adopt(subject,review)
            else:
                with self.assertRaises(self.store.Error):
                    self.adopt(subject,review)
        self.assertEqual(exchange.inspect(self.call("lead","export"),True)["integrity"],"verified")

    def test_suspending_shared_plugin_preserves_reports_and_optional_policy(self):
        from research.validators import catalog
        rule = next(r for r in catalog() if r["id"]=="oscillator-energy")
        claims = []
        for required in (True,False):
            contract = {"outputs":[{"path":"series.csv","format":"csv"}],
                        "checks":[{"id":rule["id"],"version":rule["version"],"required":required,"artifact":"series.csv"}]}
            subject = self.issue("energy-"+str(required).lower(),contract,{"series.csv":"t,x,v\n0,1,0\n1,0,1\n"})
            report = self.call("reviewer","check",claim=subject)["report"]
            self.adopt(subject,self.review(subject,report))
            claims.append((subject,report))
        self.call("lead","suspend-checker",sha256=rule["sha256"],reason="Calibration under review")
        for required,(subject,report) in zip((True,False),claims):
            self.assertEqual(self.call("member","my-result",claim=subject)["adoption"]["needs_review"],required)
            self.assertEqual(self.call("lead","record",kind="report",id=report)["data"]["checks"][-1]["outcome"],"pass")
            current = self.call("reviewer","check",claim=subject)["report"]
            checks = self.call("lead","record",kind="report",id=current)["data"]["checks"]
            self.assertEqual(checks[-1]["outcome"],"skipped")

    def test_schema_checked_and_template_revision_fenced(self):
        contract = {"outputs":[{"path":"counts.json","format":"json","schema":{"type":"object",
                    "required":["n"],"properties":{"n":{"type":"integer","minimum":1}}}}]}
        with self.assertRaisesRegex(self.store.Error, "outside contract"):
            self.issue("counts",contract,{"counts.json":'{"n":0}'})
        with self.assertRaisesRegex(self.store.Error, "current revision"):
            self.call("lead","template-save",key="counts",title="wrong parent",contract=contract)

    def test_compressed_storage_preserves_transport_and_backup(self):
        from research import ops
        import json
        raw = "Original UTF-8 文本" * 80
        subject=self.issue("compress",{"storage":"compressed","outputs":[{"path":"source.txt","format":"text"}]},
                           {"source.txt":raw})
        claim=self.call("lead","record",kind="claim",id=subject)
        manifest=claim["data"]["manifest"]
        with self.store.transaction(self.state) as (db,_):
            saved=json.loads(db.execute("SELECT data FROM records WHERE id=?",(manifest,)).fetchone()[0])
            self.assertIn("compressed",saved["files"]["source.txt"])
            self.assertNotIn("text",saved["files"]["source.txt"])
        self.assertEqual(self.call("lead","record",kind="manifest",id=manifest)["data"]["files"]["source.txt"]["text"],raw)
        ops.backup(self.state,self.state.parent/"archive")
        self.assertEqual(exchange.inspect(self.call("lead","export"))["integrity"],"verified")
