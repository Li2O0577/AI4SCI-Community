"""Read or submit the disposable Compose acceptance case through the HTTPS API."""
import argparse
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
import zipfile

from research.checker import TARGET
from research.client import call


WITNESS = '{"n":0}'


def handoff(endpoint, directory, revision, request):
    """Exercise the image's anonymous package over TLS from a client with one action."""
    request("admin", "topic-configure", name="Compose handoff", summary="Simulated delivery exercise",
            goal="Check the packaged member runner", roadmap=["Discover the published exercise"],
            maintainers=["Simulated maintainer"], participation={"version": "1.0", "steps": ["Discover one task"]},
            scope="One demonstration task", demo=True, visibility="public", records=[revision],
            files={}, previous=None)
    with urlopen(endpoint + "/v1/topics/pilot/guide", timeout=20) as response:
        guide = json.load(response)
    client = guide["client"]
    assert guide["project"] == "pilot" and guide["version"] == "1.0"
    assert client["url"] == f"/v1/member-client/{client['sha256']}.zip"
    with urlopen(endpoint + client["url"], timeout=20) as response:
        blob = response.read()
    assert hashlib.sha256(blob).hexdigest() == client["sha256"] and len(blob) == client["size"]
    expected = {"runner/__init__.py", "runner/__main__.py", "research/__init__.py", "research/client.py"}
    release = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        root = Path(temp)
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            assert sorted(archive.namelist()) == sorted(expected | {"MANIFEST.json"})
            manifest = json.loads(archive.read("MANIFEST.json"))
            assert manifest["version"] == client["version"] and manifest["files"] == client["files"]
            assert sorted(f["path"] for f in manifest["files"]) == sorted(expected)
            for item in manifest["files"]:
                content = archive.read(item["path"])
                assert len(content) == item["size"] and hashlib.sha256(content).hexdigest() == item["sha256"]
                assert content == (release / item["path"]).read_bytes()
                archive.extract(item["path"], root)
        token = secrets.token_urlsafe(32)
        request("member", "delegate", agent="compose-agent", scopes=["tasks"], ttl_seconds=120,
                token_sha256=hashlib.sha256(token.encode()).hexdigest())
        with os.fdopen(os.open(root / "agent.token", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(token)
        proc = subprocess.run([sys.executable, "-ES", "-m", "runner", "--url", endpoint,
                               "--token-file", "agent.token", "--project", "pilot", "--work", "work", "discover"],
                              cwd=root, capture_output=True, text=True, timeout=30, check=True,
                              env={**{k: os.environ[k] for k in ("SSL_CERT_FILE",) if k in os.environ},
                                   "NO_PROXY": "*"})
        assert revision in [item["id"] for item in json.loads(proc.stdout)["tasks"]]
    return {"archive_sha256": client["sha256"], "client_version": client["version"],
            "verified_source_files": len(expected), "discovered": revision}


def run(action, endpoint, directory):
    def request(role, operation, **payload):
        token = (directory / (role + ".token")).read_text().strip()
        return call(endpoint, token, "pilot", operation, payload)

    if action == "files":
        probe = request("admin", "service-overview")
        assert probe["database_ready"] and probe["project"] == "pilot"
        size = 3 * 1024 * 1024
        raw = os.urandom(size)
        spec = {"outputs":[{"path":"observation.bin","format":"binary"}],
                "max_bytes":size, "max_files":1, "storage":"filesystem"}
        revision = request("lead","publish",task="field-observation",title="Field material",
                           statement="Archive this simulated observation.",acceptance="Human review.",contract=spec)["revision"]
        ticket = request("member","claim",revision=revision)
        claim = request("member","submit",**ticket,statement="Simulated field record",scope="Deployment check",
                        ai_disclosure="Script", files={"observation.bin":{"encoding":"base64","base64":base64.b64encode(raw).decode()}})
        receipt = {"sha256":hashlib.sha256(raw).hexdigest(), "size":size, "manifest":claim["manifest"],
                   "settled":request("admin", "budget")["settled"]}
        (directory / "file-receipt.json").write_text(json.dumps(receipt))
    if action in {"files", "files-restart"}:
        receipt = json.loads((directory / "file-receipt.json").read_text())
        observed = hashlib.sha256()
        total, offset = 0, 0
        while offset is not None:
            data = request("member","material-file",manifest=receipt["manifest"],name="observation.bin",offset=offset)
            assert data["offset"] == total and data["sha256"] == receipt["sha256"]
            block = base64.b64decode(data["base64"],validate=True)
            observed.update(block)
            total += len(block)
            offset = data["next_offset"]
        assert total == receipt["size"] and observed.hexdigest() == receipt["sha256"]
        assert request("admin", "budget")["settled"] == receipt["settled"]
        return {"filesystem":receipt, "phase":action}

    if action == "controller":
        contract = {"outputs":[{"path":"observations.json","format":"json"},{"path":"total.txt","format":"text"}],
                    "checks":[{"id":"fixed-sample","version":"1","artifact":"observations.json",
                               "artifacts":["observations.json","total.txt"]}]}
        revision = request("lead","publish",task="measure",title="Recompute the observations",statement="Check total",
                           acceptance="Validate both inputs and review",contract=contract)["revision"]
        ticket = request("member","claim",revision=revision)
        claim = request("member","submit",**ticket,statement="Recorded total",scope="three samples",ai_disclosure="fixture",
                        files={"observations.json":"[2,3,7]","total.txt":"12"})["claim"]
        job = request("reviewer","check-queue",claim=claim)["job"]
        deadline = time.monotonic()+120
        while time.monotonic()<deadline:
            status = request("reviewer","check-status",job=job)
            if status["state"] not in {"queued","running"}:
                break
            time.sleep(1)
        assert status.get("outcome")=="pass",status
        report = request("reviewer","record",kind="report",id=status["report"])["data"]
        check = report["checks"][1]
        assert check["execution_record"]["actor"]=="controller" and check["measurements"]["sum"]==12
        review = request("reviewer","review",claim=claim,report=status["report"],verdict="support",
                         scope="three samples",rationale="Checked both files",relationship="simulated roles")["review"]
        decision = request("integrator","decide",claim=claim,review=review,decision="adopted",rationale="Scoped total")
        return {"network":"TLS across Docker bridge","sum":12,"job":job,"report":status["report"],
                "run":check["execution_record"]["run"],"request_sha256":check["execution_record"]["request_sha256"],
                "decision":decision["decision"]}
    if action == "research":
        spec = {"outputs":[{"path":"sample.csv","format":"csv"},{"path":"raw.bin","format":"binary"}],
                "storage":"compressed","checks":[{"id":"oscillator-energy","version":"1","artifact":"sample.csv"}]}
        rev = request("lead","publish",task="energy",title="Sampled oscillator",statement="Measure drift",
                      acceptance="Declared tolerance and review",contract=spec)["revision"]
        ticket = request("member","claim",revision=rev)
        result = request("member","submit",**ticket,statement="Two equal energies",scope="Two times",
                         ai_disclosure="Simulated execution",files={"sample.csv":"t,x,v\n0,1,0\n1,0,1\n",
                         "raw.bin":{"encoding":"base64","base64":"AP8="}})
        job = request("reviewer","check-queue",claim=result["claim"])["job"]
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            status=request("reviewer","check-status",job=job)
            if status["state"] not in ("queued","running"):
                break
            time.sleep(1)
        assert status.get("outcome")=="pass", status
        report=request("reviewer","record",kind="report",id=status["report"])["data"]
        assert report["checks"][1]["measurements"]["max_absolute_drift"]==0 and report["worker"]=="checker-service"
        review=request("reviewer","review",claim=result["claim"],report=status["report"],scope="two samples",
                       verdict="support",relationship="scripted roles",rationale="Checked the measured drift")["review"]
        decision=request("integrator","decide",claim=result["claim"],review=review,decision="adopted",rationale="Scoped")
        return {"revision":rev,"claim":result["claim"],"plugin":report["checks"][1]["id"],
                "measurement":report["checks"][1]["measurements"],"adoption":decision["disposition"]}
    receipt = directory / "case.json"
    if action == "submit":
        revision = request("lead", "publish", task="container-check", title="Deployment exercise",
                           statement=TARGET, acceptance="Supply a scoped integer counterexample.")["revision"]
        ticket = request("member", "claim", revision=revision)
        subject = request("member", "submit", **ticket, statement="Zero refutes the target.",
                          scope="Integer witness zero", ai_disclosure="Scripted deployment exercise.",
                          files={"witness.json": WITNESS, "argument.md": "At zero the value is one."})
        job = request("reviewer", "check-queue", claim=subject["claim"])["job"]
        queued = request("reviewer", "check-status", job=job)
        budget = request("reviewer", "check-budget")
        assert (queued["state"], queued["starts"], budget["reserved"], budget["settled"]) == ("queued", 0, 1, 0)
        assert "report" not in queued
        frozen = {"revision": revision, "claim": subject["claim"], "manifest": subject["manifest"], "job": job}
        receipt.write_text(json.dumps(frozen))
        return {"queued": frozen, "budget": budget}

    frozen = json.loads(receipt.read_text())
    if action == "handoff":
        return handoff(endpoint, directory, frozen["revision"], request)
    job = request("reviewer", "check-status", job=frozen["job"])
    if action == "wait":
        deadline = time.monotonic() + 60
        while job["state"] in {"queued", "running"}:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Verifier did not complete job {job['job']}: {job['state']}")
            time.sleep(1)
            job = request("reviewer", "check-status", job=frozen["job"])
    assert (job["state"], job["starts"], job["outcome"]) == ("completed", 1, "pass")
    budget = request("reviewer", "check-budget")
    assert (budget["reserved"], budget["settled"], budget["unit"]) == (0, 1, "authorized_verifier_start")
    exported = request("reviewer", "export")
    report, = [r for r in exported["records"] if r["kind"] == "report"]
    data = report["data"]
    assert report["id"] == job["report"]
    assert all(data[key] == value for key, value in frozen.items())
    assert (data["worker"], data["requester"]) == ("checker-service", "reviewer")
    assert data["witness_sha256"] == hashlib.sha256(WITNESS.encode()).hexdigest()
    assert data["checks"][0]["measurements"] == {"n": 0, "value": 1, "remainder_mod_2": 1}
    ledger, = exported["modules"]["jobs"]["start_ledger"]
    assert ledger["job"] == frozen["job"]
    return {"frozen": frozen, "report": report["id"], "worker": data["worker"],
            "measurements": data["checks"][0]["measurements"], "budget": budget,
            "report_sha256": hashlib.sha256(json.dumps(report, sort_keys=True).encode()).hexdigest()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("submit", "handoff", "files", "files-restart", "wait", "verify","research","controller"))
    parser.add_argument("endpoint")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.action, args.endpoint, args.directory), sort_keys=True))
