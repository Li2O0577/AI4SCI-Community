"""Exercise a separately copied BYO member adapter against a genuine loopback HTTP service."""
import argparse
import base64
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from research.client import ApiError, call
from research.verification import TARGET
from scripts.demo import PROJECT, ROOT, Session, server, setup


def run(root):
    state, tokens = setup(root)
    # Only the member adapter and stateless HTTP transport are distributed.
    client = root / "member-machine"
    client.mkdir()
    for name in ("runner/__main__.py", "runner/__init__.py", "research/client.py", "research/__init__.py"):
        destination = client / name
        destination.parent.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / name, destination)
    secret = secrets.token_urlsafe(32)
    token_file = client / "delegated.token"
    with os.fdopen(os.open(token_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as output:
        output.write(secret)
    (client / "witness").write_bytes(b'{"n":0}')
    (client / "argument").write_text("At 0 the exact expression equals one.", encoding="utf8")
    (client / "raw").write_bytes(bytes(range(256)))
    (client / "metadata.json").write_text(json.dumps({"statement": "One counterexample at 0",
        "scope": "the frozen predicate on this integer", "ai_disclosure": "scripted teaching demo"}))
    selected = ["--metadata", "metadata.json", "--text", "witness.json=witness",
                "--text", "argument.md=argument", "--binary", "sample.bin=raw"]
    steps = []
    with server(state) as base:
        api = Session(base, tokens, [])
        scopes = ["claim", "bundle", "submit", "late"]
        api.request("member", "delegate", {"agent": "byo-member-runner", "scopes": scopes,
                    "ttl_seconds": 300, "token_sha256": hashlib.sha256(secret.encode()).hexdigest()})

        def invoke(work, args, expected=None):
            process = subprocess.run([sys.executable, "-m", "runner", "--url", base,
                "--token-file", "delegated.token", "--project", PROJECT, "--work", work, *args],
                cwd=client, env={k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "RESEARCH_TOKEN"}},
                capture_output=True, text=True, timeout=20)
            if expected is not None:
                if process.returncode != 1:
                    raise ValueError(f"Expected HTTP {expected} denial of {args[0]}")
                error = json.loads(process.stderr)
                if error.get("http") != expected:
                    raise ValueError(f"Unexpected runner error for {args[0]}: {error}")
                steps.append({"command": args[0], "http": expected, "reason": error["code"]})
                return error
            if process.returncode:
                raise ValueError(f"Adapter {args[0]} failed: {process.stderr}")
            steps.append({"command": args[0], "result": "ok"})
            return json.loads(process.stdout)

        def publish(task, lifetime):
            return api.request("lead", "publish", {"task": task, "title": "BYO adapter demo", "demo": True,
                    "kind": "counterexample", "statement": TARGET, "acceptance": "One exact witness; then semantic review",
                    "lease_seconds": lifetime})["revision"]

        rev = publish("remote-member", 120)
        first = invoke("successful", ["claim", rev])
        again = invoke("successful", ["claim", rev])
        assert first["attempt"] == again["attempt"]
        submit = invoke("successful", ["submit", *selected])
        # Remove the locally received receipt to model lost delivery to the local caller.
        (client / "successful/submit-receipt.json").unlink()
        retry = invoke("successful", ["retry"])
        assert retry == submit
        checked = api.request("reviewer", "check", {"claim": submit["claim"]})
        assert checked["outcome"] == "pass"
        try:
            call(base, secret, PROJECT, "review", {"claim": submit["claim"]})
        except ApiError as denied:
            assert (denied.status, denied.code) == (403, "scope_denied")
            steps.append({"credential": "active_delegation", "action": "review", "http": denied.status})
        else:
            raise ValueError("Delegated credential reached review endpoint")
        short = publish("short-member", 1)
        expiring = invoke("expired", ["claim", short])
        time.sleep(max(0, expiring["expires_at"] - time.time()) + 0.1)
        invoke("expired", ["submit", *selected], expected=409)
        late = invoke("expired", ["submit", "--late", *selected])
        assert invoke("expired", ["retry", "--late"]) == late
        invoke("revoked", ["claim", rev])
        api.request("member", "undelegate", {"agent": "byo-member-runner"})
        invoke("revoked", ["submit", *selected], expected=401)
        invoke("successful", ["retry"], expected=401)
        exported = api.request("observer", "export")
        rows = {r["id"]: r for r in exported["records"]}
        scientific = rows[submit["claim"]]
        assert scientific["actor"] == "byo-member-runner" and scientific["owner"] == "demo-demonstration-member"
        assert rows[late["claim"]]["data"]["submission_mode"] == "late"
        sample = rows[submit["manifest"]]["data"]["files"]["sample.bin"]
        assert base64.b64decode(sample["base64"]) == bytes(range(256))
        assert len([r for r in rows.values() if r["kind"] == "claim"]) == 2
        # No credential in the portable work folder or exported research evidence.
        assert secret not in json.dumps(exported)
        for work in ["successful", "expired", "revoked"]:
            for file in (client / work).iterdir():
                assert secret not in file.read_text(encoding="utf8")
    return {"schema": "research.member-adapter-smoke/v1", "observed_utc": datetime.now(UTC).isoformat(),
            "teaching_only": True, "transport": "Real HTTP; server and copied member CLI in distinct OS processes",
            "distributed_files": ["runner/__main__.py", "runner/__init__.py", "research/client.py", "research/__init__.py"],
            "owner": scientific["owner"], "delegated_actor": scientific["actor"], "scopes": scopes,
            "fixed_revision": rev, "attempt": first["attempt"], "scientific_claim": submit["claim"],
            "late_claim": late["claim"], "claim_count_after_retries": 2, "binary_sha256": sample["sha256"],
            "reviewer_machine_check": checked["outcome"], "steps": steps}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--evidence", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="research-runner-") as temporary:
        result = run(Path(temporary))
    output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.evidence:
        args.evidence.write_text(output, encoding="utf8")
    print(output)
