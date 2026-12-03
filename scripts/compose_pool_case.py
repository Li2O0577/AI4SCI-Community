"""Measure actual rule process overlap and receipt settlement through the deployed HTTP API."""
import argparse
import json
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, build_opener

from research import client, store


SERVICE = "pilot-shared-pool"
PROJECTS = ("pool-east", "pool-west")
RULE = """import hashlib, json, os, sys, time
from pathlib import Path
start = time.monotonic_ns()
cpu_start = time.process_time_ns()
data = json.loads((Path(sys.argv[1]) / "sample.json").read_bytes())
values = data["values"]
value = REDUCE_VALUES
material = json.dumps(values).encode() * 256
iterations = 0
while time.monotonic_ns() - start < 4_000_000_000:
    checksum = hashlib.sha256(material).hexdigest()
    iterations += 1
print(json.dumps({"outcome": "pass", "scope": "Fixed simulated sample",
    "reason": "Recomputed the stated statistic", "limitations": "Deployment acceptance only",
    "measurements": {"fixture": data["fixture"], "value": value, "pid": os.getpid(),
        "begin_ns": start, "end_ns": time.monotonic_ns(), "cpu_ns": time.process_time_ns() - cpu_start,
        "iterations": iterations, "sha256": checksum}}))
"""
RULES = {"sum": RULE.replace("REDUCE_VALUES", "sum(values)").encode(),
         "squares": RULE.replace("REDUCE_VALUES", "sum(value * value for value in values)").encode()}


def prepare(directory):
    directory.mkdir(mode=0o755, parents=True, exist_ok=True)
    directory.chmod(0o755)
    for raw in RULES.values():
        path = directory / (store.digest(raw) + ".py")
        path.write_bytes(raw)
        path.chmod(0o444)


def register(url, root):
    endpoint = urlsplit(url)
    if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
            or endpoint.password is not None or endpoint.query or endpoint.fragment):
        raise ValueError("Supply the deployed HTTPS endpoint without credentials, query or fragment")
    token = (root / "operator.token").read_text().strip()
    def operator(action, body):
        req = Request(url.rstrip("/") + "/v1/community/" + action, store.canonical(body), headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json", "Idempotency-Key": store.uid()})
        with build_opener(client.NoRedirect()).open(req, timeout=15) as res:
            return json.load(res)
    operator("service-save", {"id": SERVICE, "kind": "independent", "protocol": "research.validation-service/v2",
                             "version": "1", "previous": 0, "capacity": 2, "resources": {"cpu": 2},
                             "rules": [{"id": name, "version": "1", "formats": ["json"], "resources": {"cpu": 1},
                                        "environment": "pilot-python", "rule_sha256": store.digest(raw)}
                                       for name, raw in RULES.items()]})
    for project in PROJECTS:
        operator("service-grant", {"service": SERVICE, "project": project, "actor": "verifier", "previous": 0, "capacity": 1})


def run(url, root):
    register(url, root)
    tokens = {(project, role): (root / f"{project}-{role}.token").read_text().strip()
              for project in PROJECTS for role in ("lead", "member", "reviewer")}
    def rpc(project, role, action, **body):
        return client.call(url, tokens[project, role], project, action, body)

    pending = {}
    for index, (project, name) in enumerate(((PROJECTS[0], "sum"), (PROJECTS[1], "squares"), (PROJECTS[0], "squares"))):
        fixture = "simulated-sample-" + str(index)
        values = [2, 3, 5 + index]
        contract = {"outputs": [{"path": "sample.json", "format": "json"}],
                    "checks": [{"id": name, "version": "1", "artifact": "sample.json",
                                "scheduling": {"rule_sha256": store.digest(RULES[name]), "environment": "pilot-python",
                                               "resources": {"cpu": 1}, "timeout_seconds": 150, "queue_timeout_seconds": 180}}]}
        revision = rpc(project, "lead", "publish", task=fixture, title="Simulated pool acceptance",
                       statement="Compute the sample statistic", acceptance="Pinned rule and scoped review",
                       contract=contract)["revision"]
        lease = rpc(project, "member", "claim", revision=revision)
        claim = rpc(project, "member", "submit", **lease, statement="Fixed sample", scope="Deployment exercise",
                    ai_disclosure="Simulated member", files={"sample.json": json.dumps({"fixture": fixture, "values": values})})
        job = rpc(project, "reviewer", "check-queue", claim=claim["claim"])["job"]
        pending[job] = (project, name, fixture, values)

    completed = []
    deadline = time.monotonic() + 180
    while pending:
        for job, (project, name, fixture, values) in list(pending.items()):
            status = rpc(project, "reviewer", "check-status", job=job)
            if status["state"] in ("queued", "running"):
                continue
            assert status.get("outcome") == "pass" and status["starts"] == 1, (project, job, status)
            checks = rpc(project, "reviewer", "record", kind="report", id=status["report"])["data"]["checks"]
            check = next(row for row in checks if row["id"] == name)
            receipt = check["execution_record"]
            grant = receipt["assignment"]
            assert (receipt["actor"], receipt["provider"], grant["id"]) == ("verifier", "independent", SERVICE)
            assert grant["rule"]["rule_sha256"] == check["rule_sha256"] == store.digest(RULES[name])
            assert grant["reserved"] == {"cpu": 1}
            runtime = check["environment"]["executor"]
            assert runtime["environment"] == "pilot-python" and runtime["isolation"] in ("landlock", "bubblewrap")
            measurement = check["measurements"]
            assert measurement["fixture"] == fixture and measurement["iterations"] > 0 and measurement["cpu_ns"] > 0
            expected = sum(values) if name == "sum" else sum(i * i for i in values)
            assert measurement["value"] == expected
            assert measurement["sha256"] == store.digest(json.dumps(values).encode() * 256)
            completed.append({"project": project, "job": job, "rule": name, "run": receipt["run"],
                              "request_sha256": receipt["request_sha256"], "runtime": runtime, **measurement})
            del pending[job]
        if pending:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Pool reports did not settle for {list(pending)}")
            time.sleep(.4)

    assert all(len({r[k] for r in completed}) == 3 for k in ("pid", "run", "request_sha256"))
    overlaps = [(min(a["end_ns"], b["end_ns"]) - max(a["begin_ns"], b["begin_ns"]), a["project"] == b["project"])
                for i, a in enumerate(completed) for b in completed[:i]]
    assert all(ns <= 0 for ns, same in overlaps if same), "Project exceeded its single slot"
    cross_overlap = max(ns for ns, same in overlaps if not same)
    peak = max(sum(r["begin_ns"] <= point["begin_ns"] < r["end_ns"] for r in completed) for point in completed)
    assert cross_overlap > 0 and peak == 2, (overlaps, completed)
    for project in PROJECTS:
        registry = rpc(project, "reviewer", "project-services")
        binding = next(r for r in registry["services"] if r["id"] == SERVICE)
        usage = next(r for r in registry["activity"] if r["service"] == SERVICE)["usage"]
        assert (binding["capacity"], binding["project_capacity"]) == (2, 1)
        assert usage["active"] == 0 and usage["reserved"] == {}
        assert usage["completed"] == sum(r["project"] == project for r in completed)
        budget = rpc(project, "reviewer", "check-budget")
        assert budget["reserved"] == 0 and budget["settled"] == usage["completed"]
    return {"dataset": "three controlled simulated validation jobs", "configured_service_capacity": 2,
            "per_project_capacity": 1, "measured_peak_rule_processes": peak,
            "cross_project_overlap_ms": round(cross_overlap / 1e6, 3), "no_active_reservations": True,
            "jobs": completed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("directory", type=Path)
    acceptance = commands.add_parser("run")
    acceptance.add_argument("url")
    acceptance.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.directory)
    else:
        json.dump(run(args.url, args.directory), sys.stdout)
        print()
