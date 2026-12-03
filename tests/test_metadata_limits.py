"""Resource admission and chronological paging through the real HTTP entry point."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import tempfile
import threading
import unittest

from research import client, server, store
from research.verification import TARGET


class MetadataTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.state = Path(workspace.name)
        store.initialize(self.state, "HTTP quota fixture")
        store.project_add(self.state, "p")
        self.tokens = {}
        for role in ("admin", "lead", "member"):
            path = self.state / (role + ".token")
            store.grant(self.state, "p", role, role, path, 3600)
            self.tokens[role] = path.read_text().strip()
        http = server.make_server(self.state, port=0)
        thread = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        self.addCleanup(http.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(http.shutdown)
        self.http = http
        self.url = f"http://127.0.0.1:{http.server_port}"
        self.revision = self.call("lead", "publish", {"task":"q", "title":"Test", "statement":TARGET,
                                                     "acceptance":"Exact finite predicate."})["revision"]
        self.ticket = self.call("member", "claim", {"revision":self.revision})
        self.sub = {**self.ticket, "statement":"Counterexample", "scope":"One witness", "ai_disclosure":"Test",
                    "files":{"argument.md":"Reason", "witness.json":'{"n":0}'}}

    def call(self, role, action, body=None, key=None):
        return client.call(self.url, self.tokens[role], "p", action, body, key)

    def snapshot(self):
        with closing(store.connect(self.state / "control.db")) as db:
            return {t: [tuple(row) for row in db.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                    for t in ("records", "workflow_attempts", "evidence_reservations", "requests", "audit", "outbox")}

    def test_structured_self_check_utf8_byte_boundary_and_atomic_errors(self):
        report = {"summary": "证" * 1360}
        report["summary"] += "x" * (4096 - len(store.canonical(report)))
        self.assertEqual(len(store.canonical(report)), 4096)
        before = self.snapshot()
        for value, status in [({**report, "summary": report["summary"] + "x"}, 413),
                              ({"summary":["nested"]}, 422), ({"outcome":"pass"}, 422),
                              ({"summary":"Details", "artifact":"missing.json"}, 422)]:
            with self.subTest(value_type=str(value)[:20]):
                with self.assertRaises(client.ApiError) as failure:
                    self.call("member", "submit", dict(self.sub, self_check=value), "metadata")
                self.assertEqual(failure.exception.status, status)
                self.assertEqual(self.snapshot(), before)
        result = self.call("member", "submit", dict(self.sub, self_check=report), "metadata")
        for route in ("record", "history", "export"):
            data = self.call("member", route, {"kind":"claim","id":result["claim"]} if route=="record" else {})
            record = data if route == "record" else next(r for r in data["records"] if r["id"] == result["claim"])
            self.assertEqual(record["data"]["self_check"], report)
        evidence = self.call("member", "budget")
        self.assertEqual(evidence["settled"], sum(len(x.encode()) for x in self.sub["files"].values()))
        self.assertGreater(evidence["submission_metadata"]["settled"], 4096)

    def test_aggregate_metadata_and_field_limits(self):
        before = self.snapshot()
        bad_inputs = [("submit", "member", dict(self.sub, never_a_field=True), 422),
                      ("submit", "member", dict(self.sub, scope="证"*8192, ai_disclosure="证"*8192), 413),
                      ("question-publish", "lead", {"question_key":"x", "title":"T", "scope":"T",
                       "success_criteria":"T", "assumptions":["x"]*65}, 422)]
        for route, role, body, status in bad_inputs:
            with self.subTest(route=route):
                with self.assertRaises(client.ApiError) as err:
                    self.call(role, route, body)
                self.assertEqual(err.exception.status, status)
                self.assertEqual(self.snapshot(), before)

    def test_record_budget_admission_after_legacy_data(self):
        first = self.call("member", "submit", dict(self.sub, self_check="small author note"), "first")
        # Simulate an already persisted pre-hardening field. Its original bytes must survive.
        with store.transaction(self.state) as (db, _):
            db.execute("UPDATE records SET data=json_set(data,'$.self_check',json(?)) WHERE id=?",
                       (json.dumps({"old_unrestricted":["old" * 2000]}), first["claim"]))
        initial = self.call("member", "budget")["submission_metadata"]
        self.call("admin", "metadata-budget-set", {"cap": initial["settled"]})
        before = self.snapshot()
        manual = {k:self.sub[k] for k in ("files","statement","scope","ai_disclosure","revision")}
        with self.assertRaises(client.ApiError) as err:
            self.call("member", "manual", manual)
        self.assertEqual((err.exception.status, err.exception.code), (409,"metadata_budget_exhausted"))
        self.assertEqual(before, self.snapshot())
        legacy = self.call("member", "export")["records"]
        self.assertEqual(next(r for r in legacy if r["id"] == first["claim"])["data"]["self_check"],
                         {"old_unrestricted":["old" * 2000]})
        self.call("admin", "metadata-budget-set", {"cap": initial["settled"]+20000})
        self.assertIn("claim", self.call("member", "manual", manual))

    def test_concurrent_record_budget_no_double_admission(self):
        manual = {k:self.sub[k] for k in ("files","statement","scope","ai_disclosure","revision")}
        self.call("member", "manual", manual)
        one = self.call("member", "budget")["submission_metadata"]["settled"]
        self.call("admin", "metadata-budget-set", {"cap": 2*one})
        def submit(_):
            try:
                return self.call("member", "manual", manual)["claim"]
            except client.ApiError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(submit, range(2)))
        self.assertEqual(results.count("metadata_budget_exhausted"), 1)
        self.assertEqual(self.call("member","budget")["submission_metadata"]["settled"], 2*one)

    def test_pages_order_cursor_scope_and_writes_between_pages(self):
        claim = self.call("member", "submit", self.sub)["claim"]
        historical = list(reversed(self.call("member","history", {"include_checker_sources":False})["records"]))
        listing = self.call("member", "history", {"limit":2,"order":"desc"})
        records = list(listing["records"])
        self.call("member","claim",{"revision":self.revision})
        while listing["next_cursor"]:
            listing = self.call("member","history",{"limit":2,"order":"desc","cursor":listing["next_cursor"]})
            records.extend(listing["records"])
        self.assertEqual(records, historical)
        self.assertEqual(self.call("member","queue",{"limit":1})["items"][0]["claim"], claim)
        for route, args in [("history",{"limit":0}), ("queue",{"limit":1,"cursor":self.revision}),
                            ("history",{"limit":1,"cursor":"not-found"})]:
            with self.assertRaises(client.ApiError) as err:
                self.call("member",route,args)
            self.assertEqual(err.exception.status, 422)

    def test_one_full_export_per_server_and_released_after_failure(self):
        with self.http.export_slot:
            with self.assertRaises(client.ApiError) as err:
                self.call("member","export")
            self.assertEqual((err.exception.status, err.exception.code), (503, "export_busy"))
            self.assertTrue(self.call("member","history", {"limit":2})["records"])
        with self.assertRaises(client.ApiError):
            self.call("member","export", {"limit":2})
        self.assertIn("exchange", self.call("member","export"))

    def test_legacy_large_unpaged_list_is_explicit_and_single_large_row_readable(self):
        with store.transaction(self.state) as (db, _):
            # Preserve pre-hardening text verbatim. A new write could not supply this metadata.
            oversized = json.dumps({"scope":"prefix" * 120000})
            for i in range(7):
                db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?)",
                           (store.uid(), "p", "old_annotation", "lead", "lead", i, oversized))
        with self.assertRaises(client.ApiError) as err:
            self.call("member","history")
        self.assertEqual((err.exception.status, err.exception.code), (413,"pagination_required"))
        page = self.call("member","history", {"limit":25,"order":"desc"})
        self.assertEqual(len(page["records"]), 1)
        self.assertEqual(len(page["records"][0]["data"]["scope"]), 720000)
        self.assertIsNotNone(page["next_cursor"])

    def test_request_metadata_exact_utf8_boundary_is_admitted(self):
        body = dict(self.sub, statement="证"*5000, scope="证"*5000, ai_disclosure="")
        encoded = store.canonical({k:v for k,v in body.items() if k != "files"})
        body["ai_disclosure"] = "x" * (32768 - len(encoded))
        before = self.snapshot()
        with self.assertRaises(client.ApiError) as err:
            self.call("member","submit", dict(body, ai_disclosure=body["ai_disclosure"]+"x"), "edge")
        self.assertEqual((err.exception.code,err.exception.status), ("metadata_too_large",413))
        self.assertEqual(self.snapshot(), before)
        claim = self.call("member","submit",body, "edge")["claim"]
        exported = self.call("member","export")["records"]
        self.assertEqual(next(r for r in exported if r["id"] == claim)["data"]["statement"], body["statement"])
