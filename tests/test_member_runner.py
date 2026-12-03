"""Drive the separately distributed member CLI against a persistent HTTP service."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

from research import client, server, store
from research.verification import TARGET


ROOT = Path(__file__).resolve().parents[1]


class RunnerHTTP(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.state = root / "state"
        self.distribution = root / "member"
        self.work = self.distribution / "attempt"
        for filename in ("runner/__main__.py", "runner/__init__.py", "research/__init__.py", "research/client.py"):
            target = self.distribution / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / filename, target)
        store.initialize(self.state, "Simulated runner acceptance")
        store.project_add(self.state, "p")
        self.members = {}
        for role in ("lead", "member", "reviewer", "integrator"):
            path = root / f"{role}.token"
            store.grant(self.state, "p", role, role, path, 3600)
            self.members[role] = path.read_text().strip()

        self.http = server.make_server(self.state, port=0)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        thread = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.http.shutdown)
        self.token_file = root / "agent.token"
        self.delegate(["claim", "bundle", "submit"])
        self.revision = self.as_human("lead", "publish", {"task": "study", "title": "Simulation",
            "statement": TARGET, "acceptance": "Submit and explain one exact witness", "demo": True})["revision"]
        self.metadata = {"statement": "An integer counterexample", "scope": "n=0", "ai_disclosure": "Simulation"}
        (self.distribution / "argument").write_text("The witness yields one.")
        (self.distribution / "witness").write_text('{"n":0}')

    def as_human(self, role, action, body):
        return client.call(self.url, self.members[role], "p", action, body)

    def delegate(self, scopes):
        self.token = secrets.token_urlsafe(32)
        self.token_file.write_text(self.token)
        self.token_file.chmod(0o600)
        self.as_human("member", "delegate", {"agent": "simulated-helper", "token_sha256":
            hashlib.sha256(self.token.encode()).hexdigest(), "ttl_seconds": 300, "scopes": scopes})

    def cli(self, *args, success=True):
        run = subprocess.run([sys.executable, "-m", "runner", "--url", self.url, "--project", "p",
                              "--token-file", str(self.token_file), "--work", str(self.work), *args],
                             cwd=self.distribution, text=True, capture_output=True, timeout=15,
                             env={k:v for k,v in os.environ.items() if k not in ("PYTHONPATH","RESEARCH_TOKEN")})
        self.assertEqual(run.returncode, 0 if success else 1, run.stderr)
        return json.loads(run.stdout if success else run.stderr)

    def submit(self, success=True, **fields):
        (self.distribution / "metadata.json").write_text(json.dumps({**self.metadata, **fields}))
        return self.cli("submit", "--metadata", "metadata.json", "--text", "witness.json=witness",
                        "--text", "argument.md=argument", success=success)

    def database_state(self):
        with closing(store.connect(self.state / "control.db")) as db:
            return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                    for table in ("records", "workflow_attempts", "evidence_reservations", "requests", "audit", "outbox")}

    def assert_single_submission(self):
        with closing(store.connect(self.state / "control.db")) as db:
            for kind in ("claim", "contribution", "manifest"):
                self.assertEqual(db.execute("SELECT count(*) FROM records WHERE kind=?", (kind,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM evidence_reservations WHERE state='settled'").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='submit'").fetchone()[0], 1)

    def test_two_explicit_413_rejections_then_correct_and_replay(self):
        self.cli("claim", self.revision)
        before = self.database_state()
        for code, fields in [("self_check_too_large", {"self_check": {"summary": "x"*4096}}),
                             ("metadata_too_large", {"statement":"证"*8000, "scope":"证"*8000})]:
            error = self.submit(False, **fields)
            self.assertEqual((error["http"], error["code"]), (413, code))
            self.assertEqual(self.database_state(), before)
            self.assertFalse((self.work / "submit-request.json").exists())
        archives = [json.loads(path.read_text()) for path in self.work.glob("submit-rejected-*.json")]
        self.assertEqual(len(archives), 2)
        result = self.submit(self_check={"summary": "Confirmed by exact arithmetic"})
        self.assertEqual(self.cli("retry"), result)
        frozen = json.loads((self.work / "submit-request.json").read_text())
        self.assertEqual(len({r["key"] for r in [*archives, frozen]}), 3)
        self.assert_single_submission()

    def test_response_lost_after_commit_uses_original_body_and_key(self):
        self.cli("claim", self.revision)
        # Disconnect only after application dispatch has committed the real HTTP submission.
        class DropSubmitReply(self.http.RequestHandlerClass):
            def reply(self, status, data, *args):
                if self.path.endswith("/submit") and status == 200:
                    self.close_connection = True
                    return
                return super().reply(status, data, *args)
        original_handler = self.http.RequestHandlerClass
        self.http.RequestHandlerClass = DropSubmitReply
        try:
            self.submit(False)
        finally:
            self.http.RequestHandlerClass = original_handler
        self.assert_single_submission()
        path = self.work / "submit-request.json"
        original = path.read_bytes()
        self.assertFalse((self.work / "submit-receipt.json").exists())
        (self.distribution / "witness").write_text('{"n":1}')
        self.assertIn("Frozen request differs", self.submit(False)["error"])
        self.assertEqual(path.read_bytes(), original)
        receipt = self.cli("retry")
        self.assertEqual(receipt, self.cli("retry"))
        self.assertEqual(path.read_bytes(), original)
        with closing(store.connect(self.state / "control.db")) as db:
            row = db.execute("SELECT data FROM records WHERE id=?", (receipt["manifest"],)).fetchone()
            self.assertEqual(json.loads(row["data"])["files"]["witness.json"]["text"], '{"n":0}')
        self.assert_single_submission()


    def test_scoped_discovery_lifecycle_and_lease_receipts(self):
        self.assertEqual(self.cli("discover", success=False)["http"], 403)
        self.delegate(["tasks", "bundle", "claim", "heartbeat", "release", "submit", "my-attempts", "my-result"])
        listed = self.cli("discover", "--limit", "1")["tasks"][0]
        self.assertEqual(listed["id"], self.revision)
        self.assertTrue(listed["claimability"]["claimable"])
        self.assertEqual(self.cli("bundle", self.revision)["data"], listed["data"])
        claimed = self.cli("claim", self.revision)
        bundle = (self.work / "bundle.json").read_bytes()
        self.assertEqual(self.cli("claim", self.revision)["attempt"], claimed["attempt"])
        self.assertEqual((self.work / "bundle.json").read_bytes(), bundle)
        self.assertFalse(self.cli("bundle", self.revision)["claimability"]["claimable"])
        mine = self.cli("status", "--attempt", claimed["attempt"])["attempts"][0]
        self.assertEqual((mine["attempt"], mine["status"]), (claimed["attempt"], "running"))
        self.assertEqual(self.cli("heartbeat")["status"], "running")
        self.assertEqual(len(list(self.work.glob("heartbeat-*.json"))), 2)
        receipt = self.submit()
        pending = self.cli("result")
        self.assertEqual(pending["claim"], receipt["claim"])
        self.assertEqual(pending["verification"]["outcome"], "unchecked")
        self.assertIsNone(pending["adoption"]["decision"])
        self.as_human("reviewer", "check", {"claim":receipt["claim"]})
        checked = self.cli("result", "--claim", receipt["claim"])
        self.assertEqual(checked["verification"]["outcome"], "pass")
        self.assertIsNone(checked["review"]["review"])
        self.assertEqual(self.cli("status")["attempts"][0]["status"], "completed")
        self.work = self.distribution / "second"
        self.cli("claim", self.revision)
        self.assertEqual(self.cli("release", "--reason", "Member resource budget reached")["status"], "cancelled")
        self.assertEqual(self.cli("release", "--reason", "Member resource budget reached")["status"], "cancelled")
        with closing(store.connect(self.state / "control.db")) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE action='release'").fetchone()[0], 1)
        attempts = self.cli("status", "--limit", "1")
        self.assertEqual(attempts["attempts"][0]["status"], "cancelled")
        self.assertEqual(self.cli("status", "--cursor", attempts["next_cursor"])["attempts"][0]["status"], "completed")


    def test_long_task_rotation_pause_and_updates(self):
        scopes=["claim","bundle","block","release","heartbeat","discussion-updates","submit","my-feedback","my-validation"]
        self.delegate(scopes)
        ticket=self.cli("claim",self.revision)
        self.assertEqual(self.cli("pause","--reason","instrument unavailable")["status"],"blocked")
        self.delegate(scopes)
        monitor=self.cli("keepalive","--duration","3","--interval","1")
        self.assertGreaterEqual(monitor["renewals"],2)
        self.assertEqual((monitor["last"]["attempt"],monitor["last"]["status"]),(ticket["attempt"],"blocked"))
        self.assertEqual(self.cli("resume")["status"],"running")
        self.assertEqual(self.cli("pause","--reason","next measurement")["status"],"blocked")
        self.cli("resume")
        receipt=self.submit()
        notices=self.cli("updates","--claim",receipt["claim"])
        self.assertEqual(notices,json.loads((self.work/"updates.json").read_text()))
        self.assertEqual(notices["feedback"]["claim"],receipt["claim"])
        self.assertEqual(notices["discussions"]["items"],[])
        self.assertEqual(self.cli("keepalive","--duration","1",success=False)["code"],"stale_lease")

    def test_keepalive_reloads_rotated_token_after_lost_reply(self):
        scopes=["claim","bundle","submit","heartbeat"]
        self.delegate(scopes)
        ticket=self.cli("claim",self.revision)
        keys=[]
        case=self

        class RotateAfterFirstHeartbeat(self.http.RequestHandlerClass):
            def reply(self,status,data,*args):
                if status == 200 and self.path.endswith("/heartbeat"):
                    keys.append(self.headers["Idempotency-Key"])
                    if len(keys)==1:
                        case.delegate(scopes)
                        self.close_connection=True
                        return
                return super().reply(status,data,*args)

        self.http.RequestHandlerClass=RotateAfterFirstHeartbeat
        result=self.cli("keepalive","--duration","4","--interval","1")
        self.assertEqual(result["last"]["attempt"],ticket["attempt"])
        self.assertGreaterEqual(len(keys),2)
        self.assertEqual(keys[0],keys[1])
        self.assertEqual(len(list(self.work.glob("heartbeat-*.json"))),len(set(keys))+1)

    def test_weather_inputs_distinguish_contract_route_files_and_current_status(self):
        def publish(key,names,**extra):
            return self.as_human("lead","publish",{"task":key,"title":key,"statement":"Coastal weather series",
                "acceptance":"Provide the requested file", "contract":{"outputs":[{"path":n,"format":"text"}
                for n in names]},**extra})["revision"]
        def submit_weather(revision,files):
            ticket=self.as_human("member","claim",{"revision":revision})
            return self.as_human("member","submit",{**ticket,"statement":"Sensor inputs","scope":"Station A",
                                                   "ai_disclosure":"Fixture","files":files})
        def node(key,revision,**extra):
            plan=self.as_human("lead","research-map",{})["plan"]
            proposal=self.as_human("lead","plan-propose",{"key":key,"previous":plan,"rationale":"Station handoff",
                      "node":{"type":"task","title":key,"revision":revision,**extra}})["proposal"]
            self.as_human("lead","plan-decide",{"proposal":proposal,"decision":"approve","rationale":"Scope confirmed"})

        calibration=publish("calibration",["units.txt"])
        guide=submit_weather(calibration,{"units.txt":"millimeters"})
        readings=publish("readings",["station/rain.txt","field-notes.txt"])
        values={"station/rain.txt":"18","field-notes.txt":"private notes"}
        use=publish("daily-summary",["summary.txt"],input_manifests=[{"revision":calibration,"manifest":guide["manifest"]}])
        node("series",readings)
        node("analysis",use,depends_on=["series"],handoffs={"series":{"condition":"submitted","files":["station/rain.txt"]}})
        self.delegate(["task-context"])
        unavailable=self.cli("inputs",use)
        self.assertEqual(unavailable["route_handoffs"][0]["blocked"],"awaiting_upstream_submission")
        self.assertEqual(unavailable["download_state"],"review_required")
        first=submit_weather(readings,values)
        preview=self.cli("inputs",use)
        self.assertEqual((preview["mode"],preview["download_state"]),("preview","claim_first"))
        self.assertIsNone(preview["contract_materials"][0]["files"])
        self.assertEqual([f["name"] for f in preview["route_handoffs"][0]["files"]],["station/rain.txt"])
        self.assertNotIn("private notes",str(preview))
        self.assertFalse((self.work/"context-preview.json").exists())
        self.delegate(["claim","submit","bundle","task-context","input-file","material-file"])
        claimed=self.cli("claim",use)
        fixed=self.cli("inputs")
        self.assertEqual(fixed["attempt"],claimed["attempt"])
        self.assertEqual(fixed["input_snapshot"],json.loads((self.work/"ticket.json").read_text())["input_snapshot"])
        self.assertEqual(fixed["route_handoffs"][0]["submission"],first["claim"])
        for item,expected in ((fixed["contract_materials"][0],b"millimeters"),(fixed["route_handoffs"][0],b"18")):
            descriptor,=item["files"]
            self.cli(*descriptor["download_args"])
            filename=descriptor["download_args"][2]
            self.assertEqual((self.distribution/filename).read_bytes(),expected)
        self.assertNotIn("field-notes.txt",str(fixed))
        self.delegate(["task-context","submit"])
        command=fixed["route_handoffs"][0]["files"][0]["download_args"].copy()
        command[2]="unavailable.txt"
        self.assertEqual(self.cli(*command,success=False)["http"],403)
        second=submit_weather(readings,{**values,"station/rain.txt":"19"})
        historic=self.cli("inputs")
        self.assertEqual(historic["download_state"],"review_required")
        self.assertEqual(historic["input_digest"],fixed["input_digest"])
        self.assertEqual(historic["route_handoffs"][0]["submission"],first["claim"])
        self.assertNotIn("download_args",str(historic))
        self.assertEqual(self.cli("inputs",use)["route_handoffs"][0]["submission"],second["claim"])

    def test_existing_ticket_context_and_feedback_pages_are_durable(self):
        self.cli("claim", self.revision)
        self.assertFalse((self.work / "context-preview.json").exists())
        self.assertEqual(self.cli("context", success=False)["http"], 403)
        self.delegate(["task-context", "submit", "my-feedback"])
        ticket = json.loads((self.work / "ticket.json").read_text())
        context = self.cli("context")
        self.assertEqual((context["attempt"], context["input_digest"]), (ticket["attempt"], ticket["input_digest"]))
        self.assertEqual(json.loads((self.work / "context-fixed.json").read_text()), context)
        claim = self.submit()["claim"]
        report = self.as_human("reviewer", "check", {"claim": claim})["report"]
        reviews = []
        for i in range(5):
            review = self.as_human("reviewer", "review", {
                "claim": claim, "report": report, "verdict": "revise", "rationale": f"Review detail {i}",
                "requested_changes": f"Supply intermediate calculation {i}", "scope": "One integer",
                "relationship": "Scripted acceptance", "independence": "shared_control"})
            reviews.append(review["review"])
        first = self.cli("feedback")
        self.assertIsNotNone(first["next_cursor"])
        second = self.cli("feedback", "--cursor", first["next_cursor"])
        self.assertIsNone(second["next_cursor"])
        received = first["open_objections"] + second["open_objections"]
        self.assertEqual([item["review"] for item in received], list(reversed(reviews)))
        self.assertEqual(received[-1]["requested_changes"], "Supply intermediate calculation 0")
        self.assertEqual(self.cli("feedback"), first)
        files = list(self.work.glob(f"feedback-{claim}-*.json"))
        self.assertEqual(len(files), 2)
        self.assertCountEqual([json.loads(path.read_text()) for path in files], [first, second])
