"""Scoped human workbench continuation after a lost browser session."""
from pathlib import Path
import unittest

from research import store
from tests.test_verification import ResearchFixture


class MemberWorkbench(ResearchFixture, unittest.TestCase):
    def test_only_live_own_lease_after_selected_feedback_can_resume(self):
        filename = Path(self.tmp.name) / "other-member.token"
        store.grant(self.state, "p", "other-member", "member", filename, 600)
        self.tokens["other-member"] = filename.read_text().strip()
        first = self.call("member", "claim", revision=self.revision)
        report = self.call("reviewer", "check", claim=self.subject)["report"]
        review = self.review(self.subject, report)
        query = {"revision": self.revision, "active": True, "after_review": review, "limit": 1}
        self.assertEqual(self.call("member", "my-attempts", **query)["attempts"], [])
        self.assertEqual(self.call("other-member", "my-attempts", revision=self.revision, active=True)["attempts"], [])
        with self.assertRaises(store.Error):
            self.call("other-member", "my-attempts", **query)
        self.call("member", "release", **first, reason="Read the review")
        second = self.call("member", "claim", revision=self.revision)
        rows = self.call("member", "my-attempts", **query)["attempts"]
        self.assertEqual([a["ticket"] for a in rows], [second])
        renewed = self.call("member", "heartbeat", **rows[0]["ticket"], preserve_status=True)
        self.assertEqual(renewed["attempt"], second["attempt"])
        self.call("member", "release", **rows[0]["ticket"], reason="Return")
        self.assertEqual(self.call("member", "my-attempts", **query)["attempts"], [])
        page1 = self.call("member", "my-attempts", revision=self.revision, limit=1)
        page2 = self.call("member", "my-attempts", revision=self.revision, limit=1, cursor=page1["next_cursor"])
        self.assertNotIn("ticket", page2["attempts"][0])
        self.assertNotEqual(page1["attempts"][0]["attempt"], page2["attempts"][0]["attempt"])

    def test_latest_scientific_progress_filters_one_project_revision_and_its_cursor(self):
        latest = self.submit()
        rows = self.call("member", "queue", revision=self.revision, limit=1, order="desc")
        self.assertEqual([r["claim"] for r in rows["items"]], [latest])
        self.assertEqual(rows["next_cursor"], latest)
        prior = self.call("member", "queue", revision=self.revision, cursor=latest, limit=1, order="desc")
        self.assertEqual([r["claim"] for r in prior["items"]], [self.subject])
        other = self.call("lead", "publish", task="another", title="Different task", acceptance="Evaluate",
                          statement="Independent question", contract={"outputs":[{"path":"report.md","format":"markdown"}]})["revision"]
        self.assertEqual(self.call("member", "queue", revision=other, limit=1)["items"], [])
        with self.assertRaises(store.Error):
            self.call("member", "queue", revision=other, cursor=latest, limit=1)
        agent_token = Path(self.tmp.name) / "discovery-agent"
        store.grant(self.state, "p", "reader", "member", agent_token, 600, owner="member", scopes=["task-search"])
        self.tokens["reader"] = agent_token.read_text().strip()
        cards = self.call("reader", "task-search", workbench=True)["tasks"]
        self.assertTrue(cards)
        self.assertFalse(any("summary" in row or "coordination" in row or "requirements" in row for row in cards))
        with self.assertRaises(store.Error) as denied:
            self.call("reader", "queue", revision=self.revision, limit=1)
        self.assertEqual(denied.exception.status, 403)
