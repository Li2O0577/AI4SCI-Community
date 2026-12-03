"""Exercise a copied member-only client on a freshly configured demonstration topic."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from research.client import ApiError, call
from scripts.demo import ROOT, server
from scripts.seed_topics import seed


def exercise(root):
    workspace = root / "community"
    scenario = seed(workspace)["projects"]["parity-lab"]
    revision = scenario["available_revision"]
    reviewer = (workspace / "credentials/parity-lab/reviewer.token").read_text().strip()
    credential = workspace / "credentials/parity-lab/agent.token"
    agent = credential.read_text().strip()
    client = root / "member-machine"
    for name in ("runner/__main__.py", "runner/__init__.py", "research/client.py", "research/__init__.py"):
        target = client / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(ROOT / name, target)
    shutil.copy(credential, client / "agent.token")
    project = "parity-lab"
    with server(workspace / "state") as url:

        def run(work, *args):
            proc = subprocess.run(
                [sys.executable, "-m", "runner", "--url", url, "--token-file", "agent.token",
                 "--project", project, "--work", work, *args],
                cwd=client, capture_output=True, text=True, timeout=30,
                env={"PATH": os.defpath, "HOME": str(client), "PYTHONNOUSERSITE": "1",
                     "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"},
            )
            if proc.returncode:
                raise RuntimeError(f"runner {args[0]}: {proc.stderr}")
            return json.loads(proc.stdout)

        listing = run("work", "discover", "--limit", "100")
        item = next(task for task in listing["tasks"] if task["id"] == revision)
        assert item["claimability"]["claimable"]
        bundle = run("work", "bundle", revision)
        assert bundle["data"]["kind"] == "counterexample" and bundle["id"] == revision

        ticket = run("work", "claim", revision)
        attempt = ticket["attempt"]
        assert run("work", "heartbeat")["status"] == "running"
        mine = run("work", "status", "--attempt", attempt)["attempts"]
        assert [(row["attempt"], row["status"]) for row in mine] == [(attempt, "running")]
        (client / "witness").write_text('{"n":0}')
        (client / "argument").write_text("At n=0 the stated expression evaluates to the odd integer 1.")
        (client / "metadata.json").write_text(json.dumps({
            "statement": "0 is a counterexample to the fixed teaching conjecture.",
            "scope": "This integer witness.", "ai_disclosure": "Scripted topic-runner demonstration.",
        }))
        receipt = run("work", "submit", "--metadata", "metadata.json", "--text", "witness.json=witness",
                      "--text", "argument.md=argument")
        checked = call(url, reviewer, project, "check", {"claim": receipt["claim"]})
        assert checked["outcome"] == "pass"
        result = run("work", "result")
        assert result["claim"] == receipt["claim"] and result["manifest"] == receipt["manifest"]
        assert result["verification"]["outcome"] == "pass" and result["adoption"]["status"] == "proposed"
        assert result["review"]["review"] is None
        assert run("work", "retry") == receipt
        mine = run("work", "status", "--attempt", attempt)["attempts"]
        assert len(mine) == 1 and mine[0]["claims"] == [receipt["claim"]]

        for other_project, action, body in [
            (project, "my-result", {"claim": scenario["source_claim"]}),
            (project, "review", {"claim": receipt["claim"]}), (project, "decide", {"claim": receipt["claim"]}),
            ("modular-lab", "tasks", {}),
        ]:
            try:
                call(url, agent, other_project, action, body)
            except ApiError as error:
                assert error.status in (401, 403, 404), (action, error.status)
            else:
                raise AssertionError(f"Delegation unexpectedly authorized {other_project} {action}")

        next_ticket = run("return", "claim", revision)
        returned = run("return", "release", "--reason", "Simulated member has reached its local time limit.")
        assert returned["status"] == "cancelled"
        second = run("return", "status", "--attempt", next_ticket["attempt"])["attempts"]
        assert second[0]["status"] == "cancelled"
        assert all((client / "work" / f).is_file() for f in (
            "bundle.json", "claim-request.json", "ticket.json", "submit-request.json", "submit-receipt.json"))
        for path in (client / "work").glob("*.json"):
            assert agent not in path.read_text()
    return {"classification": "shared-control demonstration", "transport": "copied runner / HTTP / SQLite",
            "project": project, "revision": revision, "attempt": attempt, "claim": receipt["claim"],
            "machine_outcome": result["verification"]["outcome"], "adoption": result["adoption"]["status"],
            "second_attempt": next_ticket["attempt"], "second_status": returned["status"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="topic-runner-") as tmp:
        result = exercise(Path(tmp))
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.evidence:
        args.evidence.write_text(output, encoding="utf8")
    print(output, end="")
