"""Exercise versioned cross-member material grants under real HTTP and SQLite."""
import base64
import copy
import unittest

from research import client, exchange
from scripts.demo import server
from tests.test_verification import ResearchFixture


class WorkInputs(ResearchFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.down = self.call("lead", "publish", task="study", title="Review evidence", statement="Inspect receipt",
                              acceptance="Deliver scoped observation", contract={
                                  "outputs": [{"path": "note.md", "format": "markdown"}]})["revision"]
        for name, scopes in (("agent", ["input-file", "claim", "task-context"]),
                             ("sibling", ["input-file"]), ("old", ["claim"])):
            path = self.state.parent / (name + ".token")
            self.store.grant(self.state, "p", name, "member", path, 300, "member", scopes)
            self.tokens[name] = path.read_text().strip()
        self.http = self.enterContext(server(self.state))
        self.node("source", revision=self.revision)

    def post(self, role, action, **body):
        return client.call(self.http, self.tokens[role], "p", action, body)

    def node(self, key, **options):
        plan = self.post("lead", "research-map")["plan"]
        prop = self.post("lead", "plan-propose", key=key, previous=plan, rationale="Handoff",
                         node={"type": "task", "title": key, **options})["proposal"]
        self.post("lead", "plan-decide", proposal=prop, decision="approve", rationale="Approved selected inputs")

    def handoff(self, condition, **fields):
        self.node("use", revision=self.down, depends_on=["source"],
                  handoffs={"source": {"condition": condition, "files": ["witness.json"], **fields}})

    def fails(self, reason, role, action, **body):
        with self.assertRaises(client.ApiError) as error:
            self.post(role, action, **body)
        self.assertEqual(error.exception.code, reason)

    def test_scoped_file_read_verification_and_snapshot_revocation(self):
        self.handoff("verified")
        self.post("member", "check", claim=self.subject)
        self.fails("execution_dependency", "agent", "claim", revision=self.down)
        report = self.post("reviewer", "check", claim=self.subject)["report"]
        ticket = self.post("agent", "claim", revision=self.down)
        ctx = self.post("agent", "task-context", attempt=ticket["attempt"])
        upstream, = ctx["execution"]["prerequisites"]
        self.assertEqual((upstream["report"],upstream["submission"],upstream["revision"]),
                         (report,self.subject,self.revision))
        args = {"attempt":ticket["attempt"],"manifest":upstream["manifest"],"name":"witness.json"}
        chunk = self.post("agent", "input-file", **args)
        self.assertEqual((base64.b64decode(chunk["base64"]), chunk["input_snapshot"]), (b'{"n":0}',ticket["input_snapshot"]))
        self.fails("scope_denied", "old", "input-file", **args)
        self.fails("forbidden", "sibling", "input-file", **args)
        self.fails("not_found", "agent", "input-file", **{**args, "name":"argument.md"})
        self.handoff("adopted")
        self.fails("input_unavailable", "agent", "input-file", **args)
        self.assertTrue(self.post("agent","task-context",attempt=ticket["attempt"])["status"]["needs_review"])
        self.assertEqual(self.post("agent","task-context",attempt=ticket["attempt"])["execution"],ctx["execution"])
        decision = self.adopt(self.subject,self.review(self.subject,report))
        self.assertEqual(self.post("agent","input-file",**args)["sha256"],chunk["sha256"])
        self.post("integrator","withdraw", claim=self.subject, decision=decision, rationale="Withdraw the prior scientific decision")
        self.fails("input_unavailable", "agent", "input-file", **args)

    def test_scientific_handoff_checks_evidence_outside_download_grant(self):
        source = self.post("lead", "publish", task="fixed-sample", title="Sample", statement="Observe series",
                           acceptance="Evidence and calculation", contract={"storage":"filesystem",
                               "outputs":[{"path":"series.csv","format":"csv"},{"path":"notes.md","format":"markdown"}],
                               "checks":[{"id":"oscillator-energy","version":"1","artifact":"series.csv"}]})["revision"]
        ticket = self.post("member", "claim", revision=source)
        files = {"series.csv":"t,x,v\n0,1,0\n1,0,1\n", "notes.md":"Independent notes"}
        result = self.post("member", "submit", **ticket, files=files, statement="Bounded measurements",
                           scope="Recorded samples", ai_disclosure="Trial")
        claim = result["claim"]
        report = self.post("reviewer","check",claim=claim)["report"]
        decision = self.adopt(claim,self.review(claim,report))
        self.node("source",revision=source)
        notes = self.state / "blobs" / "p" / self.store.digest(files["notes.md"].encode())
        for condition in ("verified","adopted"):
            with self.subTest(condition=condition):
                self.handoff(condition, files=["series.csv"])
                consumer = self.post("member","claim",revision=self.down)
                allowed = {"attempt":consumer["attempt"],"manifest":result["manifest"],"name":"series.csv"}
                self.fails("not_found","member","input-file",**{**allowed,"name":"notes.md"})
                notes.unlink()
                try:
                    state = self.post("member","my-result",claim=claim)["adoption"]
                    self.assertTrue(state["needs_review"])
                    self.assertEqual(state["decision"],decision)
                    self.assertTrue(self.post("member","heartbeat",**consumer)["needs_review"])
                    self.fails("input_unavailable","member","input-file",**allowed)
                    self.fails("execution_inputs_changed","member","submit",**consumer,files={"note.md":"Old"},
                               statement="Dependent",scope="Trial",ai_disclosure="Trial")
                finally:
                    notes.write_bytes(files["notes.md"].encode())
                    self.post("member","release",**consumer,reason="End fixture")
                self.assertFalse(self.post("member","my-result",claim=claim)["adoption"]["needs_review"])

    def test_revised_source_blocks_derived_material_across_three_nodes(self):
        self.handoff("submitted")
        middle = self.post("member", "claim", revision=self.down)
        source = self.post("member", "submit", **middle, statement="Bound result", scope="Simulation",
                           ai_disclosure="Fixture", files={"note.md":"Original analysis"})["claim"]
        third = self.post("lead", "publish", task="compare", title="Compare", statement="Compare observations",
                          acceptance="Written assessment", contract={"outputs":[{"path":"table.csv","format":"csv"}]})["revision"]
        self.node("third",revision=third,depends_on=["use"],handoffs={"use":{"condition":"submitted","files":["note.md"]}})
        ticket = self.post("agent", "claim", revision=third)
        frozen = self.post("agent", "task-context", attempt=ticket["attempt"])
        self.assertEqual(frozen["execution"]["prerequisites"][0]["submission"],source)
        self.submit()
        live = self.post("agent", "task-context", revision=third)
        self.assertEqual(live["execution"]["prerequisites"][0]["blocked"], "upstream_inputs_changed")
        result = self.post("agent", "task-context", attempt=ticket["attempt"])
        self.assertTrue(result["status"]["execution_inputs_changed"])
        self.assertEqual(result["input_digest"],frozen["input_digest"])
        self.fails("execution_dependency", "member", "claim", revision=third)

    def test_offline_handoff_verifies_granted_files_and_independent_report(self):
        self.handoff("verified")
        report = self.post("reviewer", "check", claim=self.subject)["report"]
        other = self.submit()
        wrong_report = self.post("reviewer", "check", claim=other)["report"]
        self.handoff("verified", submission=self.subject)
        ticket = self.post("agent", "claim", revision=self.down)
        archive = self.post("lead", "export")
        self.assertEqual(exchange.inspect(archive)["integrity"], "verified")
        for changes, reason in (({"files": []}, "file selection"), ({"report": wrong_report}, "verification")):
            altered = copy.deepcopy(archive)
            envelope = altered.pop("exchange")
            snap = next(r["data"] for r in altered["records"] if r["id"] == ticket["input_snapshot"])
            edge = snap["inputs"]["execution"]["prerequisites"][0]
            self.assertEqual(edge["report"], report)
            edge.update(changes)
            snap["digest"] = exchange.hash_json(snap["inputs"])
            exchange.attach(altered, envelope["generation"])
            with self.assertRaisesRegex(exchange.InvalidArchive, reason):
                exchange.inspect(altered)

    def test_fixed_submission_and_unapproved_paths(self):
        self.handoff("submitted", submission=self.subject)
        self.submit()
        ctx = self.post("agent","task-context",revision=self.down)
        self.assertEqual(ctx["execution"]["prerequisites"][0]["submission"],self.subject)
        with self.assertRaises(client.ApiError):
            self.handoff("submitted",files=["unrelated.txt"])
        self.assertEqual(self.post("agent","task-context",revision=self.down)["input_digest"],ctx["input_digest"])

    def test_material_only_chain_reopens_adopted_research_and_preserves_history(self):
        self.handoff("submitted")
        second = self.post("member", "claim", revision=self.down)
        item = self.post("member", "submit", **second, statement="Computed with A", scope="sample",
                         ai_disclosure="fixture", files={"note.md":"Computed with original sample"})
        middle = item["claim"]
        review = self.post("reviewer","review",claim=middle,verdict="support",scope="sample",
                           relationship="fixture",rationale="Read the data")["review"]
        decision = self.adopt(middle, review)
        third = self.post("lead","publish",task="confirm",title="C",statement="Read B",acceptance="note",
                          contract={"outputs":[{"path":"c.txt","format":"text"}]})["revision"]
        self.node("third", revision=third, depends_on=["use"],
                  handoffs={"use":{"condition":"adopted","files":["note.md"]}})
        ticket = self.post("member","claim",revision=third)
        self.submit()
        state = self.post("member","my-result",claim=middle)["adoption"]
        self.assertTrue(state["needs_review"])
        self.assertEqual(state["decision"], decision)
        self.assertTrue(self.post("member","task-context",attempt=ticket["attempt"])["status"]["needs_review"])
        self.fails("execution_inputs_changed","member","submit",**ticket,statement="stale",scope="sample",
                   ai_disclosure="fixture",files={"c.txt":"old data"})
        archive = self.post("lead","export")
        self.assertTrue(archive["claim_validity"][middle]["needs_review"])
        self.assertEqual(exchange.inspect(archive)["integrity"],"verified")
        fresh = self.post("member","claim",revision=self.down)
        revised = self.post("member","submit",**fresh,statement="Recomputed with corrected A",scope="sample",
                            ai_disclosure="fixture", files={"note.md":"New observation"})["claim"]
        review = self.post("reviewer","review",claim=revised,verdict="support",scope="sample",
                           relationship="fixture",rationale="Read amended material")["review"]
        renewed = self.adopt(revised,review)
        self.post("member","release",**ticket,reason="Old B has been replaced")
        restored = self.post("member","claim",revision=third)
        edge = self.post("member","task-context",attempt=restored["attempt"])["execution"]["prerequisites"][0]
        self.assertEqual((edge["submission"],edge["decision"]),(revised,renewed))
        self.assertEqual(self.post("member","my-result",claim=middle)["adoption"]["status"],"needs_review")

    def test_fixed_manifest_without_map_reopens_after_source_withdrawal(self):
        source = self.post("lead","record",kind="claim",id=self.subject)["data"]
        report = self.post("reviewer","check",claim=self.subject)["report"]
        decision = self.adopt(self.subject,self.review(self.subject,report))
        revision = self.post("lead","publish",task="fixed-archive",title="Catalogue",statement="Read fixed inputs",
                             acceptance="Inspect note",slots=2,input_manifests=[{"revision":self.revision,"manifest":source["manifest"]}],
                             contract={"outputs":[{"path":"note.txt","format":"text"}]})["revision"]
        first = self.post("member","claim",revision=revision)
        pending = self.post("member","claim",revision=revision)
        body = dict(statement="Observed",scope="one sample",ai_disclosure="fixture",files={"note.txt":"observation"})
        result = self.post("member","submit",**first,**body)["claim"]
        review = self.post("reviewer","review",claim=result,verdict="support",rationale="Inspected",
                           scope="one sample",relationship="fixture")["review"]
        accepted = self.adopt(result,review)
        self.post("integrator","withdraw",claim=self.subject,decision=decision,rationale="Original dataset withdrawn")
        self.assertTrue(self.post("member","my-result",claim=result)["adoption"]["needs_review"])
        self.assertTrue(self.post("member","task-context",attempt=pending["attempt"])["status"]["needs_review"])
        self.fails("execution_inputs_changed","member","submit",**pending,**body)
        self.fails("input_unavailable","member","claim",revision=revision)
        self.assertEqual(self.post("member","my-result",claim=result)["adoption"]["decision"],accepted)

    def test_new_required_input_reopens_unmapped_and_mapped_results(self):
        evidence = dict(statement="Observations", scope="sample", ai_disclosure="fixture",
                        files={"note.md": "Observed signal"})
        ticket = self.post("member", "claim", revision=self.down)
        proposed = self.post("member", "submit", **ticket, **evidence)["claim"]
        self.node("use", revision=self.down)
        second = self.post("member", "claim", revision=self.down)
        accepted = self.post("member", "submit", **second, **evidence)["claim"]
        def review(claim):
            return self.post("reviewer", "review", claim=claim, verdict="support", scope="sample",
                             relationship="fixture", rationale="Reviewed observation")["review"]
        prior_review = review(proposed)
        accepted_review = review(accepted)
        decision = self.adopt(accepted, accepted_review)

        third = self.post("lead", "publish", task="combine", title="Combine", statement="Read the observation",
                          acceptance="Write a summary", contract={"outputs":[{"path":"summary.txt","format":"text"}]})["revision"]
        self.node("third", revision=third, depends_on=["use"],
                  handoffs={"use":{"condition":"adopted","files":["note.md"]}})
        third_ticket = self.post("member", "claim", revision=third)
        third_claim = self.post("member", "submit", **third_ticket, statement="Combined", scope="sample",
                                ai_disclosure="fixture", files={"summary.txt":"Combined observations"})["claim"]
        self.adopt(third_claim, review(third_claim))
        self.node("overall", type="problem")
        plan = self.post("lead","research-map")["plan"]
        integration = self.post("integrator","problem-integrate",node="overall",plan=plan,claims=[third_claim],
                                summary="Observed signal",gaps=[],state="resolved")["integration"]
        self.assertEqual(self.post("member","problem-status")["problems"][0]["state"], "resolved")

        pending = self.post("member","claim",revision=self.down)
        saved = self.post("member","task-context",attempt=pending["attempt"])
        self.handoff("submitted")
        for claim in (proposed, accepted, third_claim):
            with self.subTest(claim=claim):
                self.assertTrue(self.post("member", "my-result", claim=claim)["adoption"]["needs_review"])
        fixed = self.post("member","task-context",attempt=pending["attempt"])
        self.assertEqual((fixed["input_snapshot"], fixed["input_digest"]), (saved["input_snapshot"], saved["input_digest"]))
        self.assertTrue(fixed["status"]["execution_inputs_changed"])
        self.assertEqual(self.post("member","my-result",claim=accepted)["adoption"]["decision"], decision)
        self.fails("revision_requires_correction", "integrator", "decide", claim=proposed, review=prior_review,
                   decision="adopted", rationale="Recheck the basis")
        self.fails("execution_inputs_changed", "member", "submit", **pending, **evidence)
        self.fails("execution_dependency", "member", "claim", revision=third)
        self.assertEqual(self.post("member","problem-status")["problems"][0]["state"], "needs_review")
        archive = self.post("lead","export")
        self.assertTrue(archive["claim_validity"][accepted]["needs_review"])
        self.assertEqual(exchange.inspect(archive)["integrity"], "verified")

        self.post("member", "release", **pending, reason="Obtain current inputs")
        renewed = self.post("member", "claim", revision=self.down)
        revised = self.post("member", "submit", **renewed, **evidence,
                            revision_of=accepted, responds_to=[accepted_review])["claim"]
        fresh_decision = self.adopt(revised, review(revised))
        next_ticket = self.post("member", "claim", revision=third)
        edge, = self.post("member", "task-context", attempt=next_ticket["attempt"])["execution"]["prerequisites"]
        self.assertEqual((edge["submission"], edge["decision"]), (revised, fresh_decision))
        refreshed = self.post("member", "submit", **next_ticket, statement="Rechecked", scope="sample",
                              ai_disclosure="fixture", files={"summary.txt":"Revised observations"})["claim"]
        self.adopt(refreshed, review(refreshed))
        self.assertEqual(self.post("member","problem-status")["problems"][0]["state"], "needs_review")
        self.post("integrator","problem-integrate",node="overall",plan=self.post("lead","research-map")["plan"],
                  previous=integration,claims=[refreshed],summary="Reconfirmed",gaps=[],state="resolved")
        self.assertEqual(self.post("member","problem-status")["problems"][0]["state"], "resolved")

    def test_unmapped_attempt_detects_late_handoff(self):
        ticket = self.post("member","claim",revision=self.down)
        original = self.post("member","task-context",attempt=ticket["attempt"])
        self.handoff("submitted")
        stale = self.post("member","task-context",attempt=ticket["attempt"])
        self.assertEqual(stale["input_digest"], original["input_digest"])
        self.assertTrue(stale["status"]["needs_review"])
        self.assertTrue(self.post("member", "heartbeat", **ticket)["needs_review"])
        self.fails("execution_inputs_changed","member","submit",**ticket,statement="stale",scope="sample",
                   ai_disclosure="fixture",files={"note.md":"old analysis"})

    def test_handoff_edits_use_semantic_requirements_and_keep_source_history(self):
        self.handoff("submitted", files=["argument.md","witness.json"])
        ticket = self.post("member", "claim", revision=self.down)
        claim = self.post("member", "submit", **ticket, statement="Checked sample", scope="sample",
                          ai_disclosure="fixture", files={"note.md":"Observation"})["claim"]
        def state():
            return self.post("member", "my-feedback", claim=claim)["adoption"]

        self.handoff("submitted", files=["witness.json","argument.md"])
        self.assertFalse(state()["needs_review"])
        self.handoff("submitted", files=["witness.json","argument.md"], submission=self.subject)
        self.assertIn("execution_inputs_changed", state()["reasons"])
        self.handoff("submitted")
        self.assertTrue(state()["needs_review"])
        self.handoff("verified", files=["argument.md","witness.json"])
        self.assertTrue(state()["needs_review"])
        self.node("use", revision=self.down)
        self.assertTrue(state()["needs_review"])
        self.handoff("submitted", files=["witness.json","argument.md"])
        self.assertFalse(state()["needs_review"])

        alternate = self.submit()
        self.handoff("submitted", files=["witness.json","argument.md"], submission=alternate)
        self.assertTrue(state()["needs_review"])
        frozen = self.post("member","task-context",attempt=ticket["attempt"])
        self.assertEqual(frozen["execution"]["prerequisites"][0]["submission"], self.subject)

    def test_replacing_and_reordering_upstream_tasks(self):
        other = self.post("lead", "publish", task="catalogue", title="Catalogue", statement="Summarize",
                          acceptance="File", contract={"outputs": [{"path":"source.txt", "format":"text"}]})["revision"]
        other_ticket = self.post("member", "claim", revision=other)
        self.post("member", "submit", **other_ticket, statement="Observation", scope="sample",
                  ai_disclosure="fixture", files={"source.txt":"Second source"})
        self.node("catalogue", revision=other)
        self.node("use", revision=self.down, depends_on=["source", "catalogue"])
        ticket = self.post("member", "claim", revision=self.down)
        def changed():
            return self.post("member", "task-context", attempt=ticket["attempt"])["status"]["execution_inputs_changed"]
        self.node("use", revision=self.down, depends_on=["catalogue", "source"])
        self.assertFalse(changed())
        self.node("use", revision=self.down, depends_on=["source"])
        self.assertTrue(changed())
        self.post("member", "release", **ticket, reason="Only first source is required now")
        ticket = self.post("member", "claim", revision=self.down)
        self.node("use", revision=self.down, depends_on=["catalogue"])
        self.assertTrue(changed())
