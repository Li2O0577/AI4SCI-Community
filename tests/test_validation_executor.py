import os
import subprocess
import sys
import time
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from research import store, validation_executor as executor


class ExecutorTests(unittest.TestCase):
    def test_pinned_exchange_restart_and_changed_installation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            inputs = root / "files"
            inputs.mkdir()
            material = b"12"
            (inputs / "total").write_bytes(material)
            rule = root / "rule.py"
            rule.write_text("import json, sys\nfrom pathlib import Path\n"
                            "print(json.dumps({'outcome': 'pass', 'sum': int((Path(sys.argv[1]) / 'total').read_text())}))")
            req = {"service": {"rule_sha256": store.digest(rule.read_bytes()), "timeout_seconds": 2},
                   "files": {"total": {"sha256": store.digest(material), "size": len(material)}}}
            key = store.digest(store.canonical(req))
            receipt = {"request": req, "request_sha256": key}
            exchange = root / "exchange"
            exchange.mkdir()
            job = executor.stage(exchange, receipt, inputs)
            self.assertEqual(executor.stage(exchange, receipt, inputs), job)
            executor.execute_one(job, rule)
            result = json.loads((job / "result.json").read_bytes())
            self.assertEqual(result, {"request_sha256": key, "result": {"outcome": "pass", "sum": 12}})
            rule.write_text("raise SystemExit(1)")
            executor.execute_one(job, rule)
            self.assertEqual(json.loads((job / "result.json").read_bytes())["result"]["outcome"], "infra_error")

    def test_rule_timeout_cancellation_and_bounded_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rule = "import time; time.sleep(60)"
            self.assertEqual(executor.execute(rule, root, 0.1)["reason"], "Rule execution timed out")
            self.assertIsNone(executor.execute(rule, root, 5, cancelled=lambda: True))
            self.assertEqual(executor.execute("print('x'*20000)", root, 2)["outcome"], "infra_error")
            self.assertEqual(executor.execute("raise ValueError()", root, 2)["outcome"], "infra_error")

    def offer(self, root, number, rule, timeout=5, material=None):
        rules = root / "rules"
        exchange = root / "jobs"
        files = root / f"source-{number}"
        for directory in (rules, exchange, files):
            directory.mkdir(exist_ok=True)
        raw = rule.encode()
        digest = store.digest(raw)
        (rules / (digest + ".py")).write_bytes(raw)
        data = (material or str(number)).encode()
        (files / "value").write_bytes(data)
        request = {"id": str(number), "project": ("east", "west")[number % 2],
                   "service": {"rule_sha256": digest, "timeout_seconds": timeout},
                   "files": {"value": {"size": len(data), "sha256": store.digest(data)}}}
        job = executor.stage(exchange, {"request": request, "request_sha256": store.digest(store.canonical(request))}, files)
        return job

    def command(self, root, slots):
        return [sys.executable, "-m", "research.validation_executor", "--exchange", str(root / "jobs"),
                "--rules-dir", str(root / "rules"), "--concurrency", str(slots)]

    def test_bounded_process_overlap_and_isolated_input_files(self):
        rule = ("import os,time,json,sys\nfrom pathlib import Path\n"
                "inputs=Path(sys.argv[1]); start=time.monotonic(); total=sum(i*i for i in range(65000))\n"
                "time.sleep(.4); print(json.dumps({'pid':os.getpid(),'start':start,'end':time.monotonic(),"
                "'value':(inputs/'value').read_text(),'total':total}))")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            jobs = [self.offer(root, i, rule) for i in range(3)]
            subprocess.run(self.command(root, 2), check=True, timeout=12)
            results = [json.loads((job / "result.json").read_bytes()) for job in jobs]
            self.assertEqual([r["request_sha256"] for r in results], [job.name for job in jobs])
            runs = [r["result"] for r in results]
            self.assertEqual([r["value"] for r in runs], ["0", "1", "2"])
            self.assertEqual(len({r["pid"] for r in runs}), 3)
            self.assertEqual({r["total"] for r in runs}, {91539554177500})
            peak = max(sum(r["start"] <= item["start"] < r["end"] for r in runs) for item in runs)
            self.assertEqual(peak, 2)
            self.assertEqual(list((root / "jobs" / ".executor-work").iterdir()), [])
            self.assertTrue(all(not (job / "running.json").exists() for job in jobs))

    def test_environment_limits_and_faults_leave_healthy_siblings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sibling = root / "private"
            sibling.write_text("private")
            rule = (f"from pathlib import Path\nimport json,resource,socket,sys\n"
                    f"try:\n Path({str(sibling)!r}).read_bytes()\nexcept OSError:\n external=False\nelse:\n external=True\n"
                    "try:\n socket.socket()\nexcept OSError:\n networking=False\nelse:\n networking=True\n"
                    "try:\n bytearray(128<<20)\nexcept MemoryError:\n limited=True\nelse:\n limited=False\n"
                    "try:\n (Path(sys.argv[1])/'output').write_text('data')\nexcept OSError:\n writable=False\nelse:\n writable=True\n"
                    "print(json.dumps({'external':external,'networking':networking,'limited':limited,'writable':writable}))")
            healthy = self.offer(root, 0, rule)
            failed = self.offer(root, 1, "raise RuntimeError()")
            timed = self.offer(root, 2, "import time; time.sleep(6)", timeout=1)
            subprocess.run(self.command(root, 3), check=True, timeout=12)
            def report(job):
                return json.loads((job / "result.json").read_bytes())["result"]
            self.assertEqual(report(healthy), {"external": False, "networking": False, "limited": True, "writable": False})
            self.assertEqual(report(failed)["reason"], "Rule process failed")
            self.assertEqual(report(timed)["reason"], "Rule execution timed out")

    def test_executor_loss_terminates_rule_and_resumes_same_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            job = self.offer(root, 0, "import time; time.sleep(1.5); print('{\"outcome\":\"pass\"}')")
            proc = subprocess.Popen(self.command(root, 1))
            try:
                # Inspect this executor's descendants while the rule is alive.
                running = []
                until = time.monotonic() + 6
                while time.monotonic() < until and not running:
                    by_parent = {}
                    for path in Path("/proc").glob("[0-9]*/stat"):
                        try:
                            fields = path.read_text().rsplit(") ", 1)[1].split()
                        except (OSError, ValueError, IndexError):
                            continue
                        by_parent.setdefault(int(fields[1]), []).append(int(path.parent.name))
                    descendants = list(by_parent.get(proc.pid, []))
                    for pid in descendants:
                        descendants.extend(by_parent.get(pid, []))
                        try:
                            command = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                            if (b"python" in Path(os.fsdecode(command[0])).name.encode()
                                    and any(c.endswith((b"/run-rule.py", b"/rule_runtime.py")) for c in command)):
                                running.append(pid)
                        except OSError:
                            pass
                    if not running:
                        time.sleep(.02)
                self.assertTrue(running)
                proc.kill()
                proc.wait(4)
                until = time.monotonic() + 4
                for pid in running:
                    path = Path(f"/proc/{pid}/stat")
                    while path.exists():
                        try:
                            state = path.read_text().rsplit(") ", 1)[1].split()[0]
                        except (FileNotFoundError, ProcessLookupError):
                            break
                        if state == "Z":
                            break
                        self.assertLess(time.monotonic(), until, "Rule survived loss of executor")
                        time.sleep(.02)
                self.assertFalse((job / "result.json").exists())
            finally:
                proc.kill()
                proc.wait()
            subprocess.run(self.command(root, 1), check=True, timeout=8)
            result = json.loads((job / "result.json").read_bytes())
            self.assertEqual((result["request_sha256"], result["result"]["outcome"]), (job.name, "pass"))
            self.assertEqual(list((root / "jobs" / ".executor-work").iterdir()), [])

    def test_executor_rejects_oversubscribed_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "self").mkdir()
            (root / "self" / "cgroup").write_text("0::/instance/service\n")
            (root / "meminfo").write_text("MemAvailable: 8000000 kB\n")
            group = root / "cgroup" / "instance"
            group.mkdir(parents=True)
            (group / "memory.max").write_text(str(256 << 20))
            (group / "pids.max").write_text("32")
            executor.local_budget(2, 64, proc=root, base=group.parent)
            with self.assertRaisesRegex(ValueError, "MiB"):
                executor.local_budget(3, 64, proc=root, base=group.parent)


    def test_request_is_invisible_to_restart_observers_until_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = self.offer(root, 0, "print('{}')")
            original = Path.rename
            observations = []
            def observe_before_publish(pending, target):
                self.assertTrue((pending / "request.json").exists())
                observations.append([p.parent for p in first.parent.glob("*/request.json")])
                self.assertEqual(executor.published_folders(first.parent), [first])
                return original(pending, target)
            with patch.object(Path, "rename", observe_before_publish):
                second = self.offer(root, 1, "print('{}')")
            self.assertEqual(observations, [[first]])
            self.assertEqual(set(executor.published_folders(first.parent)), {first, second})

    def test_interrupted_staging_is_rebuilt_or_retired_with_its_attempt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = self.offer(root, 0, "print('{}')")
            req = json.loads((folder / "request.json").read_bytes())
            ticket = {"request": req, "request_sha256": folder.name}
            # Power loss before rename leaves this request's private partial tree.
            interrupted = folder.with_name(".stage-" + folder.name)
            folder.rename(interrupted)
            (interrupted / "inputs" / "value").write_text("partial")
            folder = executor.stage(folder.parent, ticket, root / "source-0")
            self.assertFalse(interrupted.exists())
            self.assertEqual((folder / "inputs" / "value").read_bytes(), b"0")
            folder.rename(interrupted)
            executor.retire(folder.parent, folder.name)
            self.assertFalse(interrupted.exists())
            self.assertFalse(folder.exists())
            protected = root / "outside"
            protected.mkdir()
            marker = protected / "keep"
            marker.write_text("private")
            folder.symlink_to(protected, target_is_directory=True)
            interrupted.write_text("partial")
            executor.retire(folder.parent, folder.name)
            self.assertFalse(folder.is_symlink())
            self.assertFalse(interrupted.exists())
            self.assertEqual(marker.read_text(), "private")
