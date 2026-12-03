import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from research import client, ops, server, store


class ServiceBoundary(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state=Path(tmp.name)/"state"
        store.initialize(self.state,"Service boundary")
        store.project_add(self.state,"a")
        for actor in ("admin","observer"):
            token_path=Path(tmp.name)/actor
            store.grant(self.state,"a",actor,actor,token_path,3600)
            setattr(self,actor,token_path.read_text().strip())

    def test_fresh_readiness_and_thread_admission_recovers(self):
        httpd=server.make_server(self.state,"127.0.0.1",0)
        httpd.slots=threading.BoundedSemaphore(1)
        thread=threading.Thread(target=httpd.serve_forever,daemon=True)
        thread.start()
        base="http://127.0.0.1:"+str(httpd.server_address[1])
        try:
            httpd.slots.acquire()
            try:
                with self.assertRaises(HTTPError) as busy:
                    urlopen(base+"/ready",timeout=3)
                self.assertEqual(busy.exception.code,503)
            finally:
                httpd.slots.release()
            with urlopen(base+"/ready",timeout=3) as ready:
                self.assertTrue(json.load(ready)["ready"])
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join()

    def test_server_writer_admission_keeps_http_io_independent(self):
        from concurrent.futures import ThreadPoolExecutor

        with server.make_server(self.state, "127.0.0.1", 0) as httpd:
            waiting = threading.Event()
            writer = threading.Lock()
            class ObservedLock:
                def acquire(self, timeout):
                    waiting.set()
                    return writer.acquire(timeout=timeout)

                def release(self):
                    writer.release()
            httpd.writer_gate = ObservedLock()
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = "http://127.0.0.1:" + str(httpd.server_port)
            try:
                with ThreadPoolExecutor(1) as pool:
                    with writer:
                        future = pool.submit(client.call, base, self.observer, "a", "identity")
                        self.assertTrue(waiting.wait(3))
                        self.assertFalse(future.done())
                        with urlopen(base + "/app.js", timeout=3) as response:
                            self.assertEqual(response.status, 200)
                    self.assertEqual(future.result(timeout=3)["role"], "observer")
                with self.assertRaises(client.ApiError):
                    client.call(base, self.observer, "a", "publish", {})
                self.assertEqual(client.call(base, self.observer, "a", "identity")["role"], "observer")
            finally:
                httpd.shutdown()
                thread.join()

    def test_denials_do_not_record_secrets_or_materials(self):
        for _ in range(2):
            with self.assertRaises(store.Error):
                store.dispatch(self.state,self.observer,"a","publish",{"statement":"sensitive"},"sample")
        records=store.dispatch(self.state,self.admin,"a","access-audit",{})["denials"]
        self.assertEqual(len(records),1)
        self.assertEqual(records[0]["count"],2)
        self.assertNotIn(self.observer,json.dumps(records))
        self.assertNotIn("sensitive",json.dumps(records))

    def test_restore_probe_does_not_fence_active_service(self):
        backup=self.state.parent/"backup"
        receipt=ops.backup(self.state,backup)
        result=ops.check_backup(backup,self.state/"authority.db")
        self.assertFalse(result["activated"])
        self.assertNotEqual(result["generation"],receipt["generation"])
        self.assertEqual(store.dispatch(self.state,self.observer,"a","identity",{})["role"],"observer")
