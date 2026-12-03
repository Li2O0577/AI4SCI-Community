"""Exercise the portable coordination commands against real project credentials and HTTP."""
import json
import unittest

from tests import test_member_runner


class AgentCommands(unittest.TestCase):
    setUp = test_member_runner.RunnerHTTP.setUp
    cli = test_member_runner.RunnerHTTP.cli
    delegate = test_member_runner.RunnerHTTP.delegate
    as_human = test_member_runner.RunnerHTTP.as_human
    submit = test_member_runner.RunnerHTTP.submit

    def test_search_application_lost_accept_and_submission(self):
        self.assertEqual(self.cli("offers", success=False)["http"], 403)
        self.delegate(["task-search", "resource-profile", "task-apply", "my-offers", "task-respond",
                       "knowledge-search", "bundle", "task-context", "submit","block","heartbeat"])
        found = self.cli("search", "--query", "Simulation", "--claimable")
        self.assertEqual([r["revision"] for r in found["tasks"]], [self.revision])
        self.as_human("lead", "discussion-post", {"anchor": {"kind": "revision", "id": self.revision},
                      "category": "negative", "title": "Previous attempt", "text": "Trial used wrong modulus"})
        post = self.cli("discussions", "--subject", self.revision, "--category", "negative")["items"][0]
        self.assertEqual(post["data"]["text"], "Trial used wrong modulus")
        (self.distribution / "profile.json").write_text(json.dumps(
            {"environment": "Simulation laptop", "available": {"cpu": 2}, "tags": ["arithmetic"]}))
        profile = self.cli("profile", "--input", "profile.json")
        self.assertEqual(profile, self.cli("profile", "--input", "profile.json"))
        apply = ("apply", self.revision, "--reason", "Can reproduce")
        application = self.cli(*apply)["application"]
        self.assertEqual(application, self.cli(*apply)["application"])
        offer = self.as_human("lead", "task-offer", {"revision": self.revision, "actor": "simulated-helper",
                                                       "application": application, "reason": "Reproduce"})["offer"]
        self.assertEqual(self.cli("offers")["offers"][0]["id"], offer)
        self.cli("context", self.revision)
        original = self.http.RequestHandlerClass
        class DropAcceptanceReply(original):
            def reply(self, status, data, *args):
                if status == 200 and self.path.endswith("/task-respond"):
                    self.close_connection = True
                    return
                return super().reply(status, data, *args)
        self.http.RequestHandlerClass = DropAcceptanceReply
        try:
            self.cli("accept", offer, success=False)
        finally:
            self.http.RequestHandlerClass = original
        frozen = (self.work / "claim-request.json").read_bytes()
        self.assertEqual(self.cli("offers")["offers"], [])
        attempt = self.cli("accept", offer)["attempt"]
        self.assertEqual(self.cli("accept", offer)["attempt"], attempt)
        self.assertEqual((self.work / "claim-request.json").read_bytes(), frozen)
        self.assertEqual(json.loads((self.work / "context-fixed.json").read_bytes())["attempt"], attempt)
        self.assertEqual(self.cli("pause","--reason","awaiting equipment")["status"],"blocked")
        self.assertEqual(self.cli("resume")["status"],"running")
        receipt = self.submit()
        self.assertEqual(self.cli("retry"), receipt)
        again = self.as_human("lead", "task-offer", {"revision": self.revision, "actor": "simulated-helper",
                                                       "reason": "Second invitation"})["offer"]
        declined = self.cli("decline", again)
        self.assertIsNone(declined["ticket"])
        self.assertEqual(self.cli("decline", again), declined)

    def test_download_only_selected_bytes_from_accepted_snapshot(self):
        self.delegate(["bundle", "task-context", "input-file", "claim", "release"])
        downstream = self.as_human("lead", "publish", {"task": "downstream", "title": "Read notes",
            "statement": "Classify the source's observations", "acceptance": "Expert review",
            "contract": {"outputs": [{"path": "notes.md", "format": "markdown"}]}})["revision"]
        plan = None
        for key, node in [("source", {"type": "task", "title": "Previous work", "revision": self.revision}),
                          ("reader", {"type": "task", "title": "Follow-up", "revision": downstream,
                            "depends_on": ["source"], "handoffs": {"source": {
                                "files": ["argument.md"], "condition": "submitted"}}})]:
            proposal = self.as_human("lead", "plan-propose", {"key": key, "node": node, "previous": plan,
                                                             "rationale": "Simulated handoff"})["proposal"]
            plan = self.as_human("lead", "plan-decide", {"proposal": proposal, "decision": "approve",
                                                       "rationale": "Expert approves the specified inputs"})["plan"]
        ticket = self.as_human("member", "claim", {"revision": self.revision})
        note = "simulation observations\n" * 3600
        submission = self.as_human("member", "submit", {**ticket, **self.metadata,
                                        "files": {"argument.md": note, "witness.json": '{"n":0}'}})
        manifest = submission["manifest"]
        self.cli("context", downstream)
        self.cli("claim", downstream)
        output = self.work / "notes"
        self.cli("input-file", manifest, "argument.md", "--output", str(output))
        self.assertEqual(output.read_bytes(), note.encode())
        self.assertIn("error", self.cli("input-file", manifest, "witness.json", "--output",
                                        str(self.work / "not-selected"), success=False))
        self.cli("release", "--reason", "Done with handoff")
        withdrawn = self.work / "after-release"
        self.assertEqual(self.cli("input-file", manifest, "argument.md", "--output",
                                  str(withdrawn), success=False)["http"], 409)
        self.assertFalse(withdrawn.exists())
