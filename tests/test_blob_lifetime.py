"""Object cleanup and recovery are serialized with writers and preserve shared material."""
from concurrent.futures import ThreadPoolExecutor
import os
from threading import Event
import unittest
from unittest.mock import patch

from research import blobstore, ops, store
from tests import test_blobstore


class BlobLifetime(unittest.TestCase):
    setUp = test_blobstore.MaterialStoreTests.setUp
    call = test_blobstore.MaterialStoreTests.call

    def test_collect_waits_for_failed_seal_and_preserves_prior_deduplicated_object(self):
        revision=self.call("lead","publish",{"task":"records","title":"Archives","statement":"Survey",
            "acceptance":"Check the selected material.","contract":{"storage":"filesystem","max_files":4,
            "outputs":[{"path":"data.md","format":"markdown"}]}})["revision"]
        def work():
            return {**self.call("member","claim",{"revision":revision}),"files":{"data.md":"approved"},
                    "statement":"Samples","scope":"Local archive","ai_disclosure":"simulated"}
        first=self.call("member","submit",work())
        shared=self.state/"blobs"/"field"/store.digest(b"approved")
        self.assertEqual(shared.read_bytes(),b"approved")
        self.assertEqual(os.stat(shared).st_mode & 0o077,0)
        self.assertEqual(os.stat(shared.parent).st_mode & 0o077,0)
        another=work()
        another["files"]["second.dat"]="uncommitted"
        waiting=Event()
        let_seal_finish=Event()
        def fail_after_write(ctx, package):
            packed=real_seal(ctx,package)
            self.assertEqual(set(packed["files"]),set(another["files"]))
            waiting.set()
            self.assertTrue(let_seal_finish.wait(4))
            raise store.Error("fixture_interruption","Interrupted before manifest commit",409)
        real_seal=blobstore.seal
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(blobstore,"seal",fail_after_write):
            failed=pool.submit(store.dispatch,self.state,self.tokens["member"],"field","submit",another,"fixed-request-key")
            self.assertTrue(waiting.wait(4))
            gc_started=Event()
            def collect():
                gc_started.set()
                return ops.collect_blobs(self.state)
            collecting=pool.submit(collect)
            self.assertTrue(gc_started.wait(4))
            let_seal_finish.set()
            with self.assertRaisesRegex(store.Error,"Interrupted"):
                failed.result(timeout=6)
            collecting.result(timeout=6)
        self.assertEqual(set(shared.parent.iterdir()),{shared})
        self.assertEqual(self.call("member","material-file",{"manifest":first["manifest"],"name":"data.md"})["sha256"],shared.name)
        second=self.call("member","submit",another,"fixed-request-key")
        self.assertNotEqual(first["manifest"],second["manifest"])
        self.assertEqual(len(list(shared.parent.iterdir())),2)
        self.assertEqual(self.call("admin","budget")["settled"],len(b"approved")*2+len(b"uncommitted"))
        self.call("admin","material-withdraw",{"manifest":first["manifest"],"reason":"Withdraw first submission"})
        self.assertEqual(self.call("member","material-file",{"manifest":second["manifest"],"name":"data.md"})["sha256"],shared.name)
