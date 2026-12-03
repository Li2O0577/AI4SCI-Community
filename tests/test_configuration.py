"""Portable configuration is exercised through two independently initialized HTTP services."""
import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from research import client, configuration_cli, server, store


class ConfigurationTransfer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tokens, self.urls = {}, {}
        for project in ("origin", "replica"):
            state = self.root / project
            store.initialize(state, project + " community")
            store.project_add(state, project)
            for role in ("admin", "lead", "member"):
                path = state / (role + ".token")
                store.grant(state, project, project + "-" + role, role, path, 600)
                self.tokens[project, role] = path.read_text().strip()
            http = server.make_server(state, "127.0.0.1", 0)
            thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            self.addCleanup(http.server_close)
            self.addCleanup(thread.join)
            self.addCleanup(http.shutdown)
            self.urls[project] = f"http://127.0.0.1:{http.server_port}"

    def call(self, project, op, body=None, role="admin"):
        return client.call(self.urls[project], self.tokens[project, role], project, op, body)

    def seed(self):
        project = "origin"
        q = self.call(project, "question-publish", {"question_key": "purpose", "title": "Survey",
                      "scope": "Declared survey boundary", "success_criteria": "Review sampling limits"}, "lead")["question"]
        contract = {"domain": "fieldwork", "outputs": [{"path": "observations.csv", "format": "csv"}],
                    "owner": "origin-lead", "review_rules": "Review sampling limitations", "tags": ["fieldwork"]}
        template = self.call(project, "template-save", {"key": "survey", "title": "Survey material",
                             "contract": contract}, "lead")["template"]
        tasks = {}
        for key in ("observe", "interpret"):
            tasks[key] = self.call(project, "publish", {"task": key, "title": key, "statement": "Study samples",
                                   "acceptance": "Describe limits", "template": template, "question": q}, "lead")["revision"]
        plan = None
        nodes = {"question": {"type": "problem", "title": "Survey", "question": q},
                 "observe": {"type": "task", "parent": "question", "revision": tasks["observe"], "title": "Collect"},
                 "interpret": {"type": "task", "parent": "question", "revision": tasks["interpret"], "title": "Interpret",
                               "depends_on": ["observe"], "handoffs": {"observe": {"condition": "adopted", "files": ["observations.csv"]}}}}
        for key, node in nodes.items():
            p = self.call(project, "plan-propose", {"previous": plan, "key": key, "node": node, "rationale": "Design"}, "lead")
            plan = self.call(project, "plan-decide", {"proposal": p["proposal"], "decision": "approve",
                             "rationale": "Approved design"}, "lead")["plan"]
        self.call(project, "topic-configure", {"previous": None, "name": "Survey community", "summary": "Survey",
                  "goal": "Study samples", "scope": "Region", "demo": True, "visibility": "public",
                  "maintainers": ["source-private-person"], "roadmap": ["Collect", "Interpret"], "participation": {
                  "version": "v1", "steps": ["Apply for access", "Review sampling notes"]}, "records": [tasks["observe"]],
                  "files": {}, "credits": {"origin-member": "Source alias"}})
        self.call(project, "membership-policy", {"previous": None, "mode": "invite"})
        self.call(project, "resource-limit", {"limits": {"hours": 20}})
        self.call(project, "resource-limit", {"revision": tasks["observe"], "limits": {"hours": 5}})
        ticket = self.call(project, "claim", {"revision": tasks["observe"]}, "member")
        self.call(project, "submit", {**ticket, "statement": "Observed samples", "scope": "Local",
                  "ai_disclosure": "Test", "files": {"observations.csv": "id,note\n7,PRIVATE-MATERIAL\n"}}, "member")
        inventory = self.call(project, "config-inventory")["selection"]
        package = self.call(project, "config-export", {"selection": inventory})["package"]
        return package, tasks, ticket

    def test_http_migration_rebuilds_references_without_runtime_or_identity(self):
        pkg, tasks, ticket = self.seed()
        encoded = json.dumps(pkg)
        for private in [*self.tokens.values(), *tasks.values(), ticket["attempt"], "source-private-person",
                        "Source alias", "PRIVATE-MATERIAL", "origin-member", "origin-lead"]:
            self.assertNotIn(private, encoded)
        target = "replica"
        with self.assertRaises(client.ApiError) as denied:
            self.call(target, "config-preview", {"package": pkg}, "member")
        self.assertEqual(denied.exception.status, 403)
        preview = self.call(target, "config-preview", {"package": pkg})
        self.assertTrue(preview["ready"], preview)
        self.assertFalse(self.call(target, "research-map")["nodes"])
        self.assertIsNone(self.call(target, "membership-admin")["policy"]["version"])
        receipt = self.call(target, "config-import", {"package": pkg, "digest": preview["digest"]})
        replay = self.call(target, "config-import", {"package": pkg, "digest": preview["digest"]})
        self.assertEqual(receipt["receipt"], replay["receipt"])
        self.assertTrue(replay["already_imported"])
        nodes = self.call(target, "research-map")["nodes"]
        local = nodes["observe"]["revision"]
        self.assertNotEqual(local, tasks["observe"])
        self.assertEqual(nodes["interpret"]["handoffs"], pkg["nodes"]["interpret"]["handoffs"])
        self.assertEqual(self.call(target, "membership-admin")["policy"]["mode"], "invite")
        settings = self.call(target, "topic-configuration")["settings"]
        self.assertEqual((settings["visibility"], settings["files"], settings["records"]), ("private", {}, []))
        with self.assertRaises(client.ApiError):
            self.call(target, "claim", {"revision": nodes["interpret"]["revision"]}, "member")
        result = self.call(target, "claim", {"revision": local}, "member")
        self.assertTrue(result["attempt"])
        reexport = self.call(target, "config-export", {"selection": self.call(target, "config-inventory")["selection"]})
        self.assertEqual(pkg, reexport["package"])

    def test_preflight_missing_services_atomic_failure_and_conflicts(self):
        pkg, _, _ = self.seed()
        initial = {"package": pkg}
        p = self.call("replica", "config-preview", initial)
        self.assertTrue(p["ready"], p)
        broken = copy.deepcopy(pkg)
        broken["nodes"]["interpret"]["depends_on"] = ["missing-node"]
        broken["nodes"]["interpret"].pop("handoffs")
        body = {"package": broken}
        bad = self.call("replica", "config-preview", body)
        self.assertFalse(bad["ready"])
        with self.assertRaises(client.ApiError):
            self.call("replica", "config-import", {**body, "digest": bad["digest"]})
        self.assertFalse(self.call("replica", "config-inventory")["selection"]["templates"])
        spec = copy.deepcopy(pkg)
        spec["templates"]["survey"]["contract"]["checks"] = [{"id": "inventory-check", "version": "9", "artifact": "observations.csv"}]
        spec["rules"] = [{"id": "inventory-check", "version": "9", "rule_sha256": "f"*64}]
        miss = self.call("replica", "config-preview", {"package": spec})
        self.assertFalse(miss["ready"])
        self.assertIn("inventory-check", str(miss["missing_services"]))
        duplicate = copy.deepcopy(spec)
        duplicate["tasks"]["observe"].pop("template")
        duplicate["tasks"]["observe"]["contract"] = duplicate["templates"]["survey"]["contract"]
        grouped = self.call("replica", "config-preview", {"package": duplicate})
        self.assertEqual(len(grouped["missing_services"]), 1)
        self.assertEqual(grouped["service_requirements"][0]["objects"],
                         ["tasks/interpret", "tasks/observe", "templates/survey"])
        # Local deployment of a pinned rule unblocks import; preview must never execute the file.
        from hashlib import sha256
        script = b'raise RuntimeError("Should never execute on import")\n'
        path = self.root / "rules"
        path.mkdir()
        (path / "inventory-check--9.py").write_bytes(script)
        with patch.dict("os.environ", AI4SCI_VALIDATORS=str(path)):
            mismatch = self.call("replica", "config-preview", {"package": spec})
            self.assertIn("Different installed content", str(mismatch["missing_services"]))
            spec["rules"][0]["rule_sha256"] = sha256(script).hexdigest()
            match = self.call("replica", "config-preview", {"package": spec})
            self.assertTrue(match["ready"], match)
        with self.assertRaises(client.ApiError):
            self.call("replica", "config-import", {"package": spec, "digest": p["digest"]})
        self.call("replica","question-publish", {"question_key": "purpose", "title": "Retain", "scope": "Local",
                  "success_criteria": "Local"}, "lead")
        latest = self.call("replica", "config-preview", initial)
        self.assertIn("questions/purpose", latest["conflicts"])
        with self.assertRaises(client.ApiError):
            self.call("replica", "config-import", {**initial, "digest": p["digest"]})
        for item in [{"format": "research.archive/v1"}, {**pkg, "roles": ["admin"]},
                     {**pkg, "questions": {"x": {"title": "x", "password": "sensitive"}}}]:
            self.assertFalse(self.call("replica", "config-preview", {"package": item})["ready"])

    def test_frozen_template_export_after_revocation_requires_new_target_grant(self):
        from research import service_registry

        rule = {"id": "instrument", "version": "1", "rule_sha256": "b" * 64}
        def configure(project):
            with store.transaction(self.root / project) as (db, meta):
                service_registry.save(db, meta, "operator", {"id": "laboratory", "kind": "independent",
                    "version": "1", "protocol": "research.validation-service/v2", "previous": 0, "rules": [rule]})
                return service_registry.grant(db, meta, "operator", {"project": project, "service": "laboratory",
                    "actor": "instrument-service", "previous": 0})

        configure("origin")
        contract = {"outputs": [{"path": "sample.csv", "format": "csv"}], "checks": [
            {"id": rule["id"], "version": "1", "artifact": "sample.csv", "scheduling": {"rule_sha256": rule["rule_sha256"]}}]}
        template = self.call("origin", "template-save", {"key": "survey", "title": "Instrument", "contract": contract},
                             "lead")["template"]
        self.call("origin", "publish", {"task": "survey", "title": "Survey", "statement": "Collect data",
                  "acceptance": "Inspect signed inputs", "template": template}, "lead")
        selection = {"templates": ["survey"], "tasks": ["survey"]}
        expected = self.call("origin", "config-export", {"selection": selection})["package"]
        with store.transaction(self.root / "origin") as (db, meta):
            service_registry.grant(db, meta, "operator", {"project": "origin", "service": "laboratory",
                "actor": "instrument-service", "previous": 1, "active": False})
        pkg = self.call("origin", "config-export", {"selection": selection})["package"]
        self.assertEqual(pkg, expected)
        self.assertEqual(pkg["rules"], [rule])
        preview = self.call("replica", "config-preview", {"package": pkg})
        self.assertFalse(preview["ready"])
        self.assertTrue(preview["missing_services"])
        with self.assertRaises(client.ApiError):
            self.call("replica", "config-import", {"package": pkg, "digest": preview["digest"]})
        configure("replica")
        ready = self.call("replica", "config-preview", {"package": pkg})
        self.assertTrue(ready["ready"], ready)
        self.assertTrue(self.call("replica", "config-import", {"package": pkg, "digest": ready["digest"]})["receipt"])

    def test_existing_project_repository_authorization_required(self):
        from research import github
        from tests.local_research_pr import contract
        key, secret = self.root / "operator-test-key", self.root / "operator-test-hook"
        key.touch(mode=0o600)
        secret.touch(mode=0o600)
        secret.write_bytes(b"x" * 32)
        github.configure(self.root / "origin", "origin", "lab/research", 12, 42, 3, key, secret)
        self.call("origin", "publish", {"task": "survey", "title": "Survey", "statement": "Collect counts",
                 "acceptance": "Review counts", "contract": contract()}, "lead")
        pkg = self.call("origin", "config-export", {"selection": {"tasks": ["survey"]}})["package"]
        github_policy = pkg["tasks"]["survey"]["contract"]["github"]
        slot = github_policy["repository_slot"]
        self.assertFalse({"repository", "repository_id"} & github_policy.keys())
        self.assertNotIn("lab/research", json.dumps(pkg))
        self.assertEqual(github_policy["required_checks"], [{"name": "Counts", "app_id": 17}])
        blocked = self.call("replica", "config-preview", {"package": pkg})
        self.assertIn(slot, str(blocked["missing_services"]))
        bindings = {slot: {"repository": "field/local", "repository_id": 77}}
        body = {"package": pkg, "bindings": bindings}
        self.assertFalse(self.call("replica", "config-preview", body)["ready"])
        github.configure(self.root / "replica", "replica", "field/local", 77, 543, 8, key, secret)
        options = self.call("replica", "config-inventory")["repositories"]
        self.assertEqual(options, [{"repository": "field/local", "repository_id": 77}])
        wrong_slug = {slot: {"repository": "elsewhere/private", "repository_id": 77}}
        self.assertFalse(self.call("replica", "config-preview", {"package": pkg, "bindings": wrong_slug})["ready"])
        ready = self.call("replica", "config-preview", body)
        self.assertTrue(ready["ready"], ready)
        self.call("replica", "config-import", {**body, "digest": ready["digest"]})
        table = self.call("replica", "tasks")["tasks"]
        imported = table[0]["data"]["contract"]["github"]
        self.assertEqual(imported["repository_id"], 77)
        self.assertEqual(imported["repository"], "field/local")
        self.assertEqual(imported["required_checks"], github_policy["required_checks"])
        self.assertIn("modules", self.call("replica", "export"))

    def test_cli_pack_and_web_assets(self):
        pkg, _, _ = self.seed()
        file = self.root / "one.json"
        opts = ["--url", self.urls["origin"], "--project", "origin", "--token-file", str(self.root / "origin" / "admin.token")]
        self.assertEqual(configuration_cli.main(opts + ["export", str(file), "--all"]), 0)
        self.assertEqual(json.loads(file.read_text()), pkg)
        collection, output = self.root / "community.json", self.root / "extracted.json"
        self.assertEqual(configuration_cli.main(["pack", str(collection), "--topic", "survey="+str(file)]), 0)
        self.assertEqual(configuration_cli.main(["unpack", str(collection), "survey", str(output)]), 0)
        self.assertEqual(json.loads(output.read_text()), pkg)
        from urllib.request import urlopen
        with urlopen(self.urls["origin"] + "/configuration.js") as response:
            self.assertIn(b"config-import", response.read())
