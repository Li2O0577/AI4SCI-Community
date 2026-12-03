"""Run a private project's correction cycle with a separately distributed member CLI."""
import argparse
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

from research.client import ApiError, call
from research.verification import TARGET
from scripts.demo import HTTP, PROJECT, ROOT, SECONDARY, Session, administer, encode, indexed, server, setup, sha


DISTRIBUTION = ("runner/__main__.py", "runner/__init__.py", "research/client.py", "research/__init__.py")
SCOPES = ["tasks", "bundle", "task-context", "claim", "submit", "my-result", "my-feedback"]
OWNER = "demo-synthesis-author"
AGENT = "demo-synthesis-agent"
SCOPE = "The supplied witness n=0 over the integers."
REQUEST = "Show the substitution n=0 and the remainder modulo 2, then identify the universal quantifier it refutes."
RELATIONSHIP = "Simulated colleagues under one test controller; restricted relationship disclosure."
PRIVATE_NOTE = "Unreleased donor scratch work; not granted as an input."


def delegate(api, actor, scopes):
    token = secrets.token_urlsafe(32)
    api.request("author", "delegate", {"agent": actor, "scopes": scopes, "ttl_seconds": 600,
                                      "token_sha256": sha(token.encode())})
    return token


def member_client(folder, url, token):
    for name in DISTRIBUTION:
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    with os.fdopen(os.open(folder / "delegate.token", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
        f.write(token)

    def run(work, *args, rejected=None):
        cmd = [sys.executable, "-m", "runner", "--project", PROJECT, "--url", url,
               "--token-file", "delegate.token", "--work", work, *args]
        proc = subprocess.run(cmd, cwd=folder, env={"PATH": os.defpath, "HOME": str(folder),
                              "PYTHONNOUSERSITE": "1", "NO_PROXY": "127.0.0.1"},
                              text=True, capture_output=True, timeout=30)
        if rejected:
            assert proc.returncode == 1, f"Expected rejection for {args[0]}"
            reason = json.loads(proc.stderr)
            assert (reason["http"], reason["code"]) == rejected, reason
            return reason
        if proc.returncode:
            raise RuntimeError(f"Member command {args[0]} failed: {proc.stderr}")
        return json.loads(proc.stdout)

    return run


def review(api, claim, report, verdict, rationale, **details):
    return api.request("reviewer", "review", {"claim": claim, "report": report, "verdict": verdict,
                       "scope": SCOPE, "rationale": rationale, "independence": "shared_control",
                       "relationship": RELATIONSHIP, **details})["review"]


def adopt(api, claim, review_id, previous=None):
    return api.request("integrator", "decide", {"claim": claim, "review": review_id,
                       "decision": "adopted", "previous": previous, "rationale": "Adopt for the supplied integer witness only."})["decision"]


def prerequisite(api):
    revision = api.request("lead", "publish", {"task": "donor-counterexample", "title": "Teaching witness",
                           "kind": "counterexample", "statement": TARGET, "demo": True,
                           "acceptance": "Exhibit one integer and verify its remainder."})["revision"]
    ticket = api.request("member", "claim", {"revision": revision})
    receipt = api.request("member", "submit", {**ticket, "statement": "Zero yields the odd integer one.",
                          "scope": SCOPE, "ai_disclosure": "Scripted donor.",
                          "files": {"witness.json": '{"n":0}', "argument.md": "0(0+1)+1 = 1.",
                                    "scratch.txt": PRIVATE_NOTE}})
    checked = api.request("reviewer", "check", {"claim": receipt["claim"]})
    assert checked["outcome"] == "pass"
    support = review(api, receipt["claim"], checked["report"], "support", "The integer witness satisfies the contract.")
    decision = adopt(api, receipt["claim"], support)
    return {**receipt, "attempt": ticket["attempt"], "report": checked["report"], "review": support,
            "decision": decision}


def denial(case, url, token, project, action, payload):
    try:
        call(url, token, project, action, payload)
    except ApiError as exc:
        assert exc.status in (401, 403, 404), (action, exc.status, exc.code)
        return {"case": case, "action": action, "project": project, "http": exc.status, "code": exc.code}
    raise AssertionError(f"Unexpectedly authorized {action} in {project}")


def exercise(root):
    state, staff_tokens = setup(root)
    owner_file = root / "owner.token"
    administer(state, "member", PROJECT, OWNER, "member", "--token-file", str(owner_file))
    staff_tokens[PROJECT, "author"] = owner_file.read_text().strip()
    client = root / "member-machine"
    with server(state) as url:
        api = Session(url, staff_tokens, [])
        with HTTP.open(url + "/v1/topics") as response:
            assert json.load(response) == {"topics": []}
        source = prerequisite(api)
        rev = api.request("lead", "publish", {"task": "private-synthesis", "kind": "synthesis",
                          "title": "Explain the adopted witness", "statement": "Explain the supplied integer counterexample.",
                          "required_claims": [source["claim"]], "demo": True, "reserve_bytes": 8192,
                          "acceptance": "State the exact quantified implication of the witness."})["revision"]

        secret = delegate(api, AGENT, SCOPES)
        sibling = delegate(api, "demo-sibling", ["task-context", "my-feedback"])
        legacy = delegate(api, "demo-legacy", ["bundle", "my-result"])
        run = member_client(client, url, secret)
        # The lead's contract is unchanged, while the source obtains a fresh adoption receipt.
        stale = run("stale-preview", "context", rev)
        earlier_decision = source["decision"]
        source["decision"] = adopt(api, source["claim"], source["review"], previous=earlier_decision)
        run("stale-preview", "claim", rev, rejected=(409, "context_changed"))
        unchanged = indexed(api.request("observer", "export"))
        assert [r["id"] for r in unchanged.values() if r["kind"] == "attempt"] == [source["attempt"]]
        assert not (client / "stale-preview/ticket.json").exists()

        available = run("first", "discover")
        assert any(row["id"] == rev and row["claimability"]["claimable"] for row in available["tasks"])
        bundle = run("first", "bundle", rev)
        assert bundle["data"]["required_claims"] == [source["claim"]] and not bundle["input_materials"]
        preview = run("first", "context", rev)
        run("first", "claim", rev)
        ticket = json.loads((client / "first/ticket.json").read_text())
        fixed = run("first", "context")
        assert stale["input_digest"] != preview["input_digest"]
        assert preview["input_digest"] == fixed["input_digest"] == ticket["input_digest"]
        assert fixed["input_snapshot"] == ticket["input_snapshot"] and fixed["attempt"] == ticket["attempt"]
        assert fixed["revision"] == rev and fixed["revision_digest"] == bundle["data"]["digest"]
        saved = json.loads((client / "first/context-fixed.json").read_text())
        assert saved["scientific_premises"] == fixed["scientific_premises"] and saved["attempt"] == fixed["attempt"]
        assert not fixed["material_inputs"] and len(fixed["scientific_premises"]) == 1
        premise = fixed["scientific_premises"][0]
        assert premise["claim"]["id"] == source["claim"] and premise["claim"]["scope"] == SCOPE
        assert premise["report"]["id"] == source["report"] and premise["report"]["limitations"]
        assert premise["review"]["id"] == source["review"] and premise["decision"]["id"] == source["decision"]
        assert premise["review"]["rationale"] and premise["decision"]["rationale"]
        assert PRIVATE_NOTE not in json.dumps(fixed) and RELATIONSHIP not in json.dumps(fixed)
        statement = premise["claim"]["statement"]
        metadata = {"statement": statement, "scope": premise["claim"]["scope"],
                    "ai_disclosure": "Scripted constrained member CLI in a private demonstration.",
                    "compatibility": "The same expression and integer domain as the adopted claim.",
                    "assumptions": ["Ordinary integer arithmetic."], "open_gaps": []}
        (client / "metadata.json").write_text(json.dumps(metadata))
        (client / "argument").write_text(statement)
        files = ("--metadata", "metadata.json", "--text", "argument.md=argument")
        first = run("first", "submit", *files)
        first_check = api.request("reviewer", "check", {"claim": first["claim"]})
        assert first_check["outcome"] == "pass"
        rationale = "The synthesis gives the right witness but omits the intermediate computation."
        revise = review(api, first["claim"], first_check["report"], "revise", rationale, requested_changes=REQUEST)
        feedback = run("first", "feedback")
        assert feedback["claim"] == first["claim"] and feedback["manifest"] == first["manifest"]
        assert feedback["verification"]["report"] == first_check["report"]
        assert feedback["verification"]["limitations"] and any(c.get("scope") and c.get("reason")
                                                              for c in feedback["verification"]["checks"])
        assert feedback["review"]["review"] == revise and feedback["review"]["report"] == first_check["report"]
        assert feedback["review"]["rationale"] == rationale and feedback["review"]["requested_changes"] == REQUEST
        assert revise in [item["review"] for item in feedback["open_objections"]]
        assert RELATIONSHIP not in json.dumps(feedback)

        denied = [
            denial("other-project", url, secret, SECONDARY, "task-context", {"revision": rev}),
            denial("other-members-attempt", url, secret, PROJECT, "task-context", {"attempt": source["attempt"]}),
            denial("other-members-feedback", url, secret, PROJECT, "my-feedback", {"claim": source["claim"]}),
            denial("sibling-agent-attempt", url, sibling, PROJECT, "task-context", {"attempt": ticket["attempt"]}),
            denial("sibling-agent-feedback", url, sibling, PROJECT, "my-feedback", {"claim": first["claim"]}),
            denial("missing-context-scope", url, legacy, PROJECT, "task-context", {"revision": rev}),
            denial("missing-feedback-scope", url, legacy, PROJECT, "my-feedback", {"claim": first["claim"]}),
            denial("private-manifest", url, secret, PROJECT, "record", {"id": source["manifest"], "kind": "manifest"}),
            denial("project-history", url, secret, PROJECT, "history", {}),
            denial("author-review", url, secret, PROJECT, "review", {"claim": first["claim"]}),
            denial("author-decision", url, secret, PROJECT, "decide", {"claim": first["claim"]}),
        ]
        before = indexed(api.request("observer", "export"))
        snapshot = before[ticket["input_snapshot"]]["data"]
        assert snapshot["inputs"]["required_claims"] == [source["claim"]]
        assert sha(encode(snapshot["inputs"])) == fixed["input_digest"]
        assert before[source["claim"]]["owner"] != before[first["claim"]]["owner"]

        run("correction", "context", rev)
        acquired = run("correction", "claim", rev)
        assert acquired["attempt"] != ticket["attempt"]
        updated_text = (statement + "\nIn response to: " + feedback["review"]["requested_changes"]
                        + "\nAt n=0, 0(0+1)+1=1, which has remainder 1 modulo 2. "
                        "This single odd value refutes the claim that every integer input yields an even value.")
        (client / "argument").write_text(updated_text)
        corrected = run("correction", "submit", "--revision-of", feedback["claim"], "--responds-to", revise, *files)
        assert corrected["claim"] != first["claim"] and corrected["manifest"] != first["manifest"]
        assert run("correction", "retry") == corrected
        initial_status = run("correction", "result")
        assert initial_status["adoption"]["status"] == "proposed" and initial_status["verification"]["report"] is None
        final_check = api.request("reviewer", "check", {"claim": corrected["claim"]})
        assert final_check["outcome"] == "pass" and final_check["report"] != first_check["report"]
        final_review = review(api, corrected["claim"], final_check["report"], "support",
                              "The revision explains the requested substitution, remainder and quantifier.")
        final_decision = adopt(api, corrected["claim"], final_review)
        final_feedback = run("correction", "feedback")
        assert final_feedback["revision_of"] == first["claim"] and final_feedback["responds_to"] == [revise]
        assert final_feedback["adoption"]["decision"] == final_decision
        assert final_feedback["review"]["review"] == final_review
        assert final_feedback["verification"]["report"] == final_check["report"]

        after = indexed(api.request("observer", "export"))
        retained = [first["claim"], first["manifest"], first_check["report"], revise]
        assert all(before[key] == after[key] for key in retained)
        old_hash = sha(encode([before[k] for k in retained]))
        new = after[corrected["claim"]]
        assert (new["actor"], new["owner"]) == (AGENT, OWNER)
        assert new["data"]["revision_of"] == first["claim"] and new["data"]["responds_to"] == [revise]
        assert after[corrected["manifest"]]["data"]["files"]["argument.md"]["text"] == updated_text
        assert {after[key]["actor"] for key in (final_review, final_decision)}.isdisjoint({AGENT, OWNER})
        assert after[final_review]["actor"] != after[final_decision]["actor"]
        assert len([r for r in after.values() if r["kind"] == "claim"]) == 3
        for name in ("first", "correction"):
            for file in (client / name).glob("*.json"):
                data = file.read_text()
                assert all(token not in data for token in [secret, sibling, legacy, *staff_tokens.values()])
    return {"schema": "research.private-member-revision/v1", "observed_utc": datetime.now(UTC).isoformat(),
            "classification": "Simulated participants under shared control; no research GitHub App endpoint.",
            "transport": "Separate distributed member CLI and HTTP server processes backed by SQLite.",
            "public_topics": [], "stale_preview": {"http": 409, "code": "context_changed", "old_decision": earlier_decision,
            "input_digest": stale["input_digest"], "lease_created": False}, "project": PROJECT, "delegated_actor": AGENT, "owner": OWNER,
            "scopes": SCOPES, "source": source, "revision": rev, "fixed_input_snapshot": ticket["input_snapshot"],
            "input_digest": ticket["input_digest"], "old_attempt": ticket["attempt"], "old": first,
            "first_report": first_check["report"], "first_check_diagnostics": feedback["verification"]["checks"],
            "review_rationale": rationale, "revision_requested": revise, "requested_changes": REQUEST,
            "new_attempt": acquired["attempt"], "new": corrected, "new_report": final_check["report"],
            "new_check_outcome": final_check["outcome"], "method": final_feedback["verification"]["method"],
            "limitations": final_feedback["verification"]["limitations"], "review": final_review, "decision": final_decision,
            "old_claim_manifest_report_review_sha256_before_after": old_hash, "access_denials": denied}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="research-private-revision-") as tmp:
        receipt = exercise(Path(tmp))
    output = json.dumps(receipt, indent=2, ensure_ascii=False) + "\n"
    if args.evidence:
        args.evidence.write_text(output, encoding="utf8")
    print(output, end="")
