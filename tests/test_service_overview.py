import unittest

from tests.test_verification import ResearchFixture


class ServiceOverview(ResearchFixture, unittest.TestCase):
    def test_project_admin_reads_only_observed_service_health(self):
        path = self.state.parent / "admin.token"
        self.store.grant(self.state, "p", "operator", "admin", path, 600)
        self.tokens["admin"] = path.read_text().strip()
        state = self.call("admin", "service-overview")
        self.assertTrue(state["database_ready"])
        self.assertFalse(state["github"]["registered"])
        self.assertEqual(state["queue"]["activity"], "idle")
        self.assertTrue(state["validators"])
        for worker in state["workers"]:
            self.assertFalse(worker["worker"]["available"])
            self.assertNotIn("token", str(worker))
        with self.assertRaises(self.store.Error):
            self.call("member", "service-overview")
