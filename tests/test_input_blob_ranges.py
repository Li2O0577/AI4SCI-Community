"""Receive a multi-MiB upstream file without decoding unrelated objects for every HTTP range."""
import base64
import hashlib
import os
import time
from threading import Thread
import unittest
from unittest.mock import patch

from research import blobstore, client
from research.server import make_server
from tests.test_verification import ResearchFixture


class InputBlobRanges(ResearchFixture, unittest.TestCase):
    def test_file_selection_large_leased_read_and_changed_disk_object(self):
        server = self.enterContext(make_server(self.state, port=0))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval":0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = "http://127.0.0.1:" + str(server.server_port)
        def rpc(role, action, **body):
            return client.call(url, self.tokens[role], "p", action, body)
        def node(key, revision, **spec):
            old = rpc("lead", "research-map")["plan"]
            plan = rpc("lead", "plan-propose", previous=old, key=key, rationale="simulation",
                       node={"type":"task", "title":key,"revision":revision, **spec})
            rpc("lead","plan-decide",proposal=plan["proposal"],rationale="Checked sources",decision="approve")
        raw = os.urandom(2*1024*1024 + 3)
        sha = hashlib.sha256(raw).hexdigest()
        revision = rpc("lead","publish",task="collect",title="Field observations",statement="Record raw samples",
                       acceptance="Archive samples",contract={"storage":"filesystem","max_bytes":len(raw)+100,
                       "outputs":[{"path":"samples.bin","format":"binary"},{"path":"private.txt","format":"text"}]})["revision"]
        t = rpc("member","claim",revision=revision)
        submitted = rpc("member","submit",**t,statement="Samples collected",scope="Simulated site",ai_disclosure="fixture",
                        files={"samples.bin":{"encoding":"base64","base64":base64.b64encode(raw).decode()},"private.txt":"private"})
        derived = rpc("lead","publish",task="index",title="Index",statement="Assess samples",acceptance="Curator decision",
                      contract={"outputs":[{"path":"notes.md","format":"markdown"}]})["revision"]
        node("source",revision)
        node("down",derived,depends_on=["source"],handoffs={"source":{"condition":"submitted","files":["samples.bin"]}})
        token = self.state.parent / "collector"
        self.store.grant(self.state,"p","collector","member",token,300,"member",["input-file","claim","task-context"])
        self.tokens["agent"] = token.read_text().strip()
        with patch.object(blobstore,"unpack",side_effect=AssertionError("whole-folder expansion during a selected file read")):
            blobstore.verify_object.cache_clear()
            start = time.monotonic()
            ticket = rpc("agent","claim",revision=derived)
            args = {"attempt":ticket["attempt"],"manifest":submitted["manifest"]}
            saved = bytearray()
            while True:
                chunk = rpc("agent","input-file",**args,name="samples.bin",offset=len(saved))
                self.assertEqual((chunk["input_snapshot"],chunk["sha256"]), (ticket["input_snapshot"],sha))
                saved.extend(base64.b64decode(chunk["base64"],validate=True))
                if chunk["next_offset"] is None:
                    break
            elapsed = time.monotonic() - start
            self.assertEqual(bytes(saved),raw)
            self.assertEqual(blobstore.verify_object.cache_info().misses,1)
            with self.assertRaises(client.ApiError) as hidden:
                rpc("agent","input-file",**args,name="private.txt")
            self.assertEqual(hidden.exception.status,404)
            path = self.state/"blobs"/"p"/sha
            with path.open("r+b") as handle:
                handle.seek(-1,2)
                handle.write(bytes([raw[-1]^1]))
            # Same length, corrupted OUTSIDE the requested first page.
            with self.assertRaises(client.ApiError) as changed:
                rpc("agent","input-file",**args,name="samples.bin",offset=0)
            self.assertEqual(changed.exception.code,"input_unavailable")
            print(f"{len(saved)} bytes; 33 scoped HTTP ranges and claim in {elapsed:.3f}s; one cold full-object hash")

    def test_handoff_can_select_an_entire_declared_large_file_set(self):
        names = [f"record-{i}.txt" for i in range(64)]
        upstream = self.call("lead", "publish", task="batch", title="Batch", statement="List the samples",
                             acceptance="Review bundle", contract={"storage":"filesystem", "max_files":64,
                             "outputs":[{"path":n, "format":"text"} for n in names]})["revision"]
        lease = self.call("member","claim",revision=upstream)
        self.call("member","submit",**lease, statement="64 label records", scope="Simulated batch",
                  ai_disclosure="fixture",files={n:str(i) for i,n in enumerate(names)})
        downstream = self.call("lead","publish",task="crosscheck",title="Index", statement="Compare labels",
                               acceptance="Review table",contract={"outputs":[{"path":"result.csv","format":"csv"}]})["revision"]
        current = None
        for key, revision, edge in (("up",upstream,{}),("down",downstream,{"depends_on":["up"],
                                      "handoffs":{"up":{"condition":"submitted","files":names}}})):
            change = self.call("lead","plan-propose",key=key,previous=current,rationale="Fixed batch",
                               node={"type":"task","title":key,"revision":revision,**edge})
            current = self.call("lead","plan-decide", proposal=change["proposal"],decision="approve",rationale="Review")["plan"]
        attempt = self.call("member","claim",revision=downstream)
        fixed, = self.call("member","task-context",attempt=attempt["attempt"])["execution"]["prerequisites"]
        self.assertEqual([f["name"] for f in fixed["files"]],names)
