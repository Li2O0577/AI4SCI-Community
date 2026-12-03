"""Bounded empty probes across an actual two-project controller and SQLite service."""
import json
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
from research import async_validation, validation_controller
from tests import test_validation_pool


class ControllerIdleTests(unittest.TestCase):
    def test_idle_ceiling_keeps_a_slower_configured_interval(self):
        self.assertEqual(validation_controller.idle_delay(0,60,4),60)
        self.assertEqual(validation_controller.idle_delay(60,60,4),60)
        self.assertEqual(validation_controller.idle_delay(2,1,4),4)
        self.assertEqual(validation_controller.idle_delay(4,1,4),4)

    def test_progress_resets_only_the_busy_projects_idle_backoff(self):
        fixture = test_validation_pool.ValidationPoolTest("test_shared_capacity_project_isolation_and_independent_slots")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.grant("north","q")
        profiles = fixture.root/"projects.json"
        for project in ("p","q"):
            (fixture.root/(project+".token")).write_text(fixture.credentials[project,"north"])
        profiles.write_text(json.dumps({p:p+".token" for p in ("p","q")}))
        exchange,spool = fixture.root/"exchange",fixture.root/"spool"
        events = {"p":[], "q":[]}
        changed = threading.Condition()
        original = async_validation.take

        def observe(ctx,run,provider):
            result = original(ctx,run,provider)
            with changed:
                events[ctx.project].append((time.monotonic(),bool(result["request"])))
                changed.notify_all()
            return result

        def wait_for(callback):
            with changed:
                self.assertTrue(changed.wait_for(callback,timeout=16),events)

        command = [sys.executable,"-m","research.validation_controller","--url",fixture.url,
                   "--projects-file",str(profiles),"--rules-dir",str(fixture.rules_dir),
                   "--exchange",str(exchange),"--spool",str(spool),"--loop","--concurrency","2",
                   "--idle-max-interval","2"]
        # Leave the genuine rule request in flight to verify that opening the
        # next slot does not require the previous per-project idle timer.
        log = fixture.root/"controller.jsonl"
        with patch.object(async_validation,"take",side_effect=observe), log.open("w") as output:
            worker = subprocess.Popen(command,stdout=output,stderr=subprocess.DEVNULL)
            try:
                wait_for(lambda: all(len(rows)>=3 for rows in events.values()))
                for rows in events.values():
                    self.assertGreaterEqual(rows[2][0]-rows[1][0],1.9)
                fixture.check("p",("length",))
                wait_for(lambda: any(live for _,live in events["p"]) and not events["p"][-1][1])
                busy = next(t for t,live in events["p"] if live)
                self.assertTrue(any(t>=busy and not live for t,live in events["p"]))
                # The remote request precedes the process flushing its stdout result.
                wait_for(lambda: sum(t>busy for t,_ in events["p"])>=2)
                self.assertFalse(any(live for _,live in events["q"]))
                for (old,_),(new,_) in zip(events["q"][1:],events["q"][2:]):
                    self.assertGreaterEqual(new-old,1.9)
            finally:
                worker.terminate()
                worker.wait(timeout=6)
        entries = [json.loads(line) for line in log.read_text().splitlines()]
        p = [line for line in entries if line["project"]=="p"]
        admitted = next(i for i,line in enumerate(p) if line["status"]=="awaiting_executor")
        delays = [line["next_probe_seconds"] for line in p[admitted+1:] if line["status"]=="idle"]
        self.assertEqual(delays[0],1)
        only_idle = [line["next_probe_seconds"] for line in entries if line["project"]=="q" and line["status"]=="idle"]
        self.assertEqual(only_idle[:3],[1,2,2])
