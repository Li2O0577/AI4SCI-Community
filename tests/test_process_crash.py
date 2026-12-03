"""Kill actual isolated processes at two persistence boundaries in a disposable project."""
import multiprocessing
import os
import signal
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from research import jobs, store
from research.checker import TARGET


def die_while_sealing(state, token, body, pipe):
    original = store.Context.put

    def interrupt(ctx, kind, data):
        saved = original(ctx, kind, data)
        if kind == "manifest":
            pipe.send({"written_kind":kind})
            signal.pause()
        return saved

    with patch.object(store.Context, "put", interrupt):
        store.dispatch(state, token, "lab", "submit", body, "same-submit")


def die_after_taking_job(state, token, job, pipe):
    ticket, _ = jobs.take(state, "lab", token, job)
    pipe.send(ticket)
    signal.pause()


class ProcessCrash(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.state=self.root/"science"
        store.initialize(self.state,"Crash drill")
        store.project_add(self.state,"lab")
        self.tokens={}
        for role in ("lead","member","reviewer","verifier"):
            path=self.root/role
            store.grant(self.state,"lab",role,role,path,3600)
            self.tokens[role]=path.read_text().strip()

    def call(self, role, op, body, key=None):
        return store.dispatch(self.state,self.tokens[role],"lab",op,body,key or store.uid())

    def crash_at_marker(self, fn, *args):
        context=multiprocessing.get_context("spawn")
        receiver,sender=context.Pipe(duplex=False)
        proc=context.Process(target=fn,args=(*args,sender))
        proc.start()
        sender.close()
        try:
            self.assertTrue(receiver.poll(10),"Child did not reach critical section")
            marker=receiver.recv()
            proc.kill()
            proc.join(10)
            self.assertEqual(proc.exitcode,-signal.SIGKILL)
            return marker
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()
            receiver.close()

    def test_interrupted_submit_and_verifier_reassignment(self):
        revision=self.call("lead","publish",{"task":"crash","title":"Demo","statement":TARGET,
            "acceptance":"Independent exact witness and separate semantic review.","demo":True})["revision"]
        ticket=self.call("member","claim",{"revision":revision})
        body={**ticket,"files":{"witness.json":'{"n":0}',"argument.md":"Exact value one."},
              "statement":"Counterexample at zero.","scope":"one witness","ai_disclosure":"scripted drill"}
        marker=self.crash_at_marker(die_while_sealing,self.state,self.tokens["member"],body)
        self.assertEqual(marker["written_kind"],"manifest")
        history=self.call("member","history",{})["records"]
        self.assertFalse(any(r["kind"] in ("manifest","claim","report") for r in history))
        sent=self.call("member","submit",body,"same-submit")
        self.assertEqual(sent,self.call("member","submit",body,"same-submit"))
        job=self.call("reviewer","check-queue",{"claim":sent["claim"]})["job"]
        old=self.crash_at_marker(die_after_taking_job,self.state,self.tokens["verifier"],job)
        self.assertEqual(self.call("reviewer","check-status",{"job":job})["state"],"running")
        # Advance the recorded deadline instead of waiting for a wall-clock timeout.
        with store.transaction(self.state) as (db,_):
            db.execute("UPDATE verifier_jobs SET deadline=0 WHERE id=?", (job,))
        result=jobs.work_once(self.state,"lab",self.tokens["verifier"],job)
        self.assertEqual(result["outcome"],"pass")
        self.assertEqual(result["starts"],2)
        with self.assertRaises(store.Error) as stale:
            jobs.finish(self.state,"lab",self.tokens["verifier"],old,{})
        self.assertEqual(stale.exception.code,"stale_job")
        history=self.call("member","history",{})["records"]
        for kind in ("manifest","claim","report"):
            self.assertEqual(sum(r["kind"]==kind for r in history),1)
        self.assertFalse(any(r["kind"]=="decision" for r in history))
