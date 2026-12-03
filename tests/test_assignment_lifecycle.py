"""Invitation and capacity transitions through the deployed HTTP action handlers."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from research import client, server, store


class AssignmentLifecycle(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        store.initialize(self.state, "Simulated field team")
        store.project_add(self.state, "field")
        self.tokens = {}
        for actor, role in (("expert","lead"),("ana","member"),("ben","member")):
            self.grant(actor, role)
        self.grant("ana-agent","member",owner="ana",scopes=["tasks","claim","release","resource-profile","my-offers","task-respond"])
        http = server.make_server(self.state,"127.0.0.1",0)
        thread = Thread(target=http.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.url = "http://127.0.0.1:" + str(http.server_port)

    def grant(self, actor, role, **kwargs):
        path = self.state.parent / (actor+".key")
        store.grant(self.state,"field",actor,role,path,ttl=3600,**kwargs)
        self.tokens[actor] = path.read_text().strip()

    def action(self, who, action, key=None, **body):
        return client.call(self.url,self.tokens[who],"field",action,body,key)

    def denied(self, code, *args, **kwargs):
        with self.assertRaises(client.ApiError) as refusal:
            self.action(*args,**kwargs)
        self.assertEqual(refusal.exception.code,code)

    def task(self, name, **contract):
        return self.action("expert","publish",task=name,title=name,statement="Classify the observation",
                acceptance="Record results",contract={"outputs":[{"path":"data.md","format":"markdown"}],**contract})["revision"]

    def offer(self, revision, actor="ana-agent", **kwargs):
        return self.action("expert","task-offer",revision=revision,actor=actor,reason="Assigned by lead",**kwargs)["offer"]

    def test_exclusive_expiry_reassignment_decline_and_fenced_termination(self):
        revision = self.task("observations",assignment_mode="invited")
        self.denied("invitation_required","ben","claim",revision=revision)
        self.denied("invitation_required","ben","manual",revision=revision)
        clock = int(time.time())
        with patch("research.store.time.time",return_value=clock):
            old = self.offer(revision,ttl_seconds=2)
        with patch("research.store.time.time",return_value=clock+2):
            self.assertEqual(self.action("ana-agent","my-offers")["offers"],[])
            self.denied("offer_closed","ana-agent","task-respond",offer=old,answer="accept")
            self.assertEqual(self.action("ana-agent","my-offers",include_closed=True)["offers"][0]["status"],"expired")
            first = self.offer(revision)
            self.denied("forbidden","ben","task-reassign",offer=first,actor="ben",reason="not lead")
            self.denied("invalid_workflow_input","expert","task-reassign",offer=first,actor="unknown",reason="not a member")
            changed = self.action("expert","task-reassign",offer=first,actor="ben",reason="shift changed")["offer"]
            self.denied("offer_closed","ana-agent","task-respond",offer=first,answer="accept")
            self.action("ben","task-respond",offer=changed,answer="decline")
            self.denied("invitation_required","ben","claim",revision=revision)
            active = self.offer(revision)
            self.denied("context_changed","ana-agent","task-respond",offer=active,answer="accept",expected_input_digest="0"*64)
            ticket = self.action("ana-agent","claim",revision=revision)
            self.assertEqual(self.action("ana-agent","my-offers")["offers"],[])
            self.assertEqual(self.action("expert","coordination")["assigned_leases"][0]["id"],active)
            receipt = self.action("expert","task-revoke",key="cancel",offer=active,reason="field closed")
            self.assertEqual(receipt,self.action("expert","task-revoke",key="cancel",offer=active,reason="field closed"))
            self.denied("stale_lease","ana-agent","release",**ticket,reason="late")
            self.denied("invitation_required","ana-agent","claim",revision=revision)
            replacement = self.offer(revision,"ben")
            result = self.action("ben","task-respond",offer=replacement,answer="accept")["ticket"]
            self.assertGreater(result["epoch"],ticket["epoch"])
            self.action("ben","submit",**result,files={"data.md":"Field data."},statement="Measured",scope="Survey",ai_disclosure="simulated")
            self.denied("offer_closed","expert","task-revoke",offer=replacement,reason="already done")

    def test_concurrent_direct_and_assigned_claims_share_reported_provider_capacity(self):
        first = self.task("a",resources={"gpu":1})
        second = self.task("b",resources={"gpu":1})
        for actor in ("ana","ana-agent"):
            self.action(actor,"resource-profile",environment="same host",available={"gpu":1})
        invitation = self.offer(second)
        def request(actor, action, **body):
            try:
                result = self.action(actor,action,**body)
                return actor,result.get("ticket",result)
            except client.ApiError as exc:
                return actor,exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = [pool.submit(request,"ana","claim",revision=first),
                         pool.submit(request,"ana-agent","task-respond",offer=invitation,answer="accept")]
        results = [r.result() for r in responses]
        self.assertEqual(sum(isinstance(ticket,dict) for _,ticket in results),1,results)
        self.assertEqual([x for _,x in results if isinstance(x,str)],["resource_mismatch"])
        accounting = self.action("ana","coordination")["my_capacity"]
        self.assertEqual(accounting["reserved"],{"gpu":1})
        self.assertEqual(accounting["available"],{"gpu":0})
        for actor,ticket in results:
            if isinstance(ticket,dict):
                self.action(actor,"release",**ticket,reason="Run finished")
        self.assertEqual(self.action("ana","coordination")["my_capacity"]["reserved"],{})
        self.action("ana","claim",revision=second)
