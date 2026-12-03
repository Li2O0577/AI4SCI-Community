import unittest
from research import exchange
from tests.test_verification import ResearchFixture


class CommunityKnowledge(ResearchFixture, unittest.TestCase):
    def test_negative_result_creates_followup_without_resolving_problem(self):
        claim=self.call("member","record",kind="claim",id=self.subject)
        note=self.call("member","discussion-post",anchor={"kind":"claim","id":self.subject},category="negative",
                       title="Sampling blind spot",text="Uniform sampling missed the endpoint",attachments=[
                       {"manifest":claim["data"]["manifest"],"name":"argument.md"}])["post"]
        reply=self.call("reviewer","discussion-post",reply_to=note,quotes=[note],category="idea",title="Follow up",
                        text="Try adaptive sampling")["post"]
        self.assertEqual(self.call("member","discussion-updates")["items"][0]["id"],reply)
        self.assertEqual(self.call("member","discussion-file",post=note,index=0)["name"],"argument.md")
        hit=self.call("lead","knowledge-search",query="endpoint",category="negative")["items"][0]
        self.assertEqual(hit["id"],note)
        spec={"task":"followup","title":"Adaptive sampling","statement":"Measure endpoint","acceptance":"File with samples",
              "contract":{"outputs":[{"path":"samples.csv","format":"csv"}]}}
        derived=self.call("lead","discussion-derive",post=note,kind="revision",spec=spec)["target"]
        linked=self.call("member","knowledge-search",subject=derived)["items"]
        self.assertEqual((linked[0]["id"],linked[0]["links"][0]["target"]),(note,derived))
        self.assertEqual(self.call("reviewer","queue")["items"][0]["review"],None)
        self.assertEqual(exchange.inspect(self.call("lead","export"))["integrity"],"verified")

    def test_resolution_is_explicit_and_withdrawal_reopens_review(self):
        proposal=self.call("lead","plan-propose",key="root",node={"type":"problem","title":"Main question"},
                           rationale="Start")["proposal"]
        plan=self.call("lead","plan-decide",proposal=proposal,decision="approve",rationale="Scope fixed")["plan"]
        self.assertEqual(self.call("member","problem-status")["problems"][0]["state"],"open")
        result=self.call("reviewer","check",claim=self.subject)
        decision=self.adopt(self.subject,self.review(self.subject,result["report"]))
        spec=dict(node="root",plan=plan,claims=[self.subject],summary="Independent integration",gaps=[],state="resolved")
        with self.assertRaises(self.store.Error):
            self.call("member","problem-integrate",**spec)
        with self.assertRaises(self.store.Error):
            self.call("integrator","problem-integrate",**dict(spec,gaps=["unresolved"]))
        self.call("integrator","problem-integrate",**spec)
        self.assertEqual(self.call("member","problem-status")["problems"][0]["state"],"resolved")
        self.call("integrator","withdraw",claim=self.subject,decision=decision,rationale="Evidence requires correction")
        self.assertEqual(self.call("member","problem-status")["problems"][0]["state"],"needs_review")
