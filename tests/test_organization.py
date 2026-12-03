import unittest
from tests.test_verification import ResearchFixture


class Organization(ResearchFixture, unittest.TestCase):
    def task(self,key,**config):
        contract={"outputs":[{"path":"note.md","format":"markdown"}],**config}
        return self.call("lead","publish",task=key,title=key,statement="Explore "+key,
                         acceptance="Report observations",contract=contract)["revision"]

    def node(self,key,**node):
        plan=self.call("lead","research-map")["plan"]
        prop=self.call("member","plan-propose",key=key,node=node,previous=plan,rationale="Expert split")["proposal"]
        return self.call("lead","plan-decide",proposal=prop,decision="approve",rationale="Reviewed")["plan"]

    def test_structure_versions_execution_and_scientific_links(self):
        a,b=self.task("source"),self.task("downstream")
        self.node("goal",type="problem",title="Research question")
        self.node("a",type="task",title="Data",revision=a,parent="goal")
        plan=self.node("b",type="task",title="Analysis",revision=b,parent="goal",depends_on=["a"])
        snapshot = self.call("lead", "research-map", diagram=True)
        self.assertEqual(snapshot["plan"], plan)
        self.assertEqual(snapshot["problems"], self.call("lead", "problem-status")["problems"])
        with self.assertRaises(self.store.Error):
            self.node("a",type="task",title="Data",revision=a,depends_on=["b"])
        with self.assertRaisesRegex(self.store.Error,"upstream"):
            self.call("member","claim",revision=b)
        t=self.call("member","claim",revision=a)
        c=self.call("member","submit",**t,files={"note.md":"negative outcome"},statement="No signal",scope="test",
                    ai_disclosure="simulated")["claim"]
        t=self.call("member","claim",revision=b)
        fixed=self.call("member","record",kind="snapshot",id=t["input_snapshot"])["data"]["inputs"]
        self.assertEqual(fixed["execution"]["prerequisites"],[{"revision":a,"submission":c}])
        self.assertEqual(fixed["required_claims"],[])
        self.assertEqual(fixed["execution"]["plan"],plan)
        next_source=self.call("member","claim",revision=a)
        replacement=self.call("member","submit",**next_source,files={"note.md":"Follow-up observation"},
                    statement="Revised measurements",scope="test",ai_disclosure="simulation")["claim"]
        old=self.call("member","task-context",attempt=t["attempt"])
        self.assertEqual(old["execution"]["prerequisites"][0]["submission"],c)
        self.assertTrue(old["status"]["execution_inputs_changed"])
        self.assertFalse(old["status"]["plan_changed"])
        self.assertEqual([n["key"] for n in old["research_path"]],["goal","b"])
        current=self.call("member","task-context",revision=b)
        self.assertEqual(current["execution"]["prerequisites"][0]["submission"],replacement)
        self.assertFalse(current["scientific_premises"])

    def test_map_limit_pending_decisions_and_affected_descendants(self):
        from unittest.mock import patch
        from research import organization
        plan = self.node("root", type="problem", title="Regional survey")
        plan = self.node("region", type="package", title="Region", parent="root")
        plan = self.node("station", type="package", title="Station", parent="region")
        first = self.call("lead", "plan-propose", previous=plan, key="root",
                          node={"type":"problem","title":"Updated survey"}, rationale="Refine scope")["proposal"]
        second = self.call("member", "plan-propose", previous=plan, key="alternative",
                           node={"type":"route","title":"Second approach"}, rationale="Alternative")["proposal"]

        seen = []
        unpack = self.store.Context.unpack
        def observe(ctx, row):
            if row["kind"] == "plan_proposal":
                seen.append(row["id"])
            return unpack(ctx,row)
        with patch.object(self.store.Context, "unpack", observe):
            view = self.call("lead","research-map")
        self.assertEqual(seen, [first, second])
        self.assertEqual([r["id"] for r in view["proposals"]], seen)
        self.call("lead","plan-decide",proposal=first,decision="approve",rationale="Amended scope")
        view = self.call("lead","research-map")
        self.assertEqual(view["affected"], ["region", "root", "station"])
        self.assertEqual([r["id"] for r in view["proposals"]], [second])
        self.call("lead","plan-decide",proposal=second,decision="decline",rationale="Out of date")
        self.assertEqual(self.call("lead","research-map")["proposals"], [])
        with self.assertRaisesRegex(self.store.Error, "already has a decision"):
            self.call("lead","plan-decide",proposal=second,decision="decline",rationale="Repeat")

        nodes = {f"n{i}": {"type":"package","title":"Study region"} for i in range(view["node_limit"])}
        self.assertGreaterEqual(len(nodes), 201)
        organization.check_nodes(None, nodes)
        nodes["extra"] = {"type":"package","title":"Outside the supported map"}
        with self.assertRaisesRegex(self.store.Error, "at most"):
            organization.check_nodes(None, nodes)

    def test_shared_capacity_profile_quotas_and_offer_ownership(self):
        rev=self.task("fit",eligibility=["analysis"],resources={"cpu":2})
        with self.assertRaisesRegex(self.store.Error,"resources"):
            self.call("member","claim",revision=rev)
        self.call("member","resource-profile",tags=["analysis"],available={"cpu":4},environment="laptop")
        application=self.call("member","task-apply",revision=rev,reason="available")["application"]
        offer=self.call("lead","task-offer",revision=rev,actor="member",application=application,reason="match")["offer"]
        ticket=self.call("member","claim",revision=rev)
        with self.assertRaisesRegex(self.store.Error,"slots"):
            self.call("member","task-respond",offer=offer,answer="accept")
        self.call("member","release",**ticket,reason="switch assignment")
        receipt=self.call("member","task-respond",offer=offer,answer="accept")["ticket"]
        with self.assertRaises(self.store.Error):
            self.call("member","task-respond",offer=offer,answer="accept")
        self.call("lead","resource-limit",limits={"hours":3})
        self.call("lead","resource-limit",revision=rev,limits={"hours":1})
        self.call("member","resource-log",attempt=receipt["attempt"],amounts={"hours":1})
        with self.assertRaisesRegex(self.store.Error,"quota"):
            self.call("member","resource-log",attempt=receipt["attempt"],amounts={"hours":1})
        self.assertEqual(self.call("lead","coordination")["usage"],{"hours":1})

    def test_assignment_authority_and_filtered_discovery(self):
        token = self.state.parent / "another-member"
        self.store.grant(self.state,"p","other","member",token,600)
        self.tokens["other"]=token.read_text().strip()
        revision=self.call("lead","publish",task="archive",title="Interview",statement="Compare transcripts",
                           acceptance="Deliver notes",task_owner="member",contract={
                           "domain":"history","priority":70,"tags":["interview"],"outputs":[{"path":"notes","format":"text"}]})["revision"]
        with self.assertRaises(self.store.Error):
            self.call("other","task-offer",revision=revision,actor="other",reason="Unassigned member")
        offer=self.call("member","task-offer",revision=revision,actor="other",reason="Assigned by owner")["offer"]
        with self.assertRaises(self.store.Error):
            self.call("member","task-respond",offer=offer,answer="accept")
        self.call("other","task-respond",offer=offer,answer="decline")
        found=self.call("other","task-search",domain="history",tag="interview",min_priority=60,claimable=True)
        self.assertEqual([r["revision"] for r in found["tasks"]],[revision])
        self.assertNotIn("summary", found["tasks"][0])
        workbench = self.call("other", "task-search", query="history", workbench=True)
        self.assertEqual(workbench["tasks"][0]["summary"]["acceptance"], "Deliver notes")
