"""Exercise the M1 user journey against two successive HTTP server processes."""

import argparse
import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "demonstration"
SECONDARY = "separate-demo-project"
ROLES = ("lead", "member", "reviewer", "integrator", "observer")
HTTP = build_opener(ProxyHandler({}))


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def command(state, *args):
    return [sys.executable, "-m", "research", "--state", str(state), *args]


def administer(state, *args):
    # Success output is unnecessary here. Credentials are read only from private files.
    subprocess.run(command(state, *args), cwd=ROOT, stdout=subprocess.DEVNULL, check=True)


def setup(work):
    state = work / "state"
    administer(state, "init", "--community", "Demonstration research community")
    tokens = {}
    for project, roles in ((PROJECT, ROLES), (SECONDARY, ("member",))):
        administer(state, "project", project)
        for role in roles:
            actor = f"demo-{project}-{role}"
            token_file = work / f"{actor}.token"
            administer(state, "member", project, actor, role, "--token-file", str(token_file))
            require(token_file.stat().st_mode & 0o077 == 0, "Token file permissions are too broad")
            tokens[project, role] = token_file.read_text().strip()
    return state, tokens


@contextmanager
def server(state):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(command(state, "serve", "--port", str(port)),
                            cwd=ROOT, stdout=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 10
        while True:
            require(proc.poll() is None, f"API exited during startup ({proc.returncode})")
            try:
                with HTTP.open(base + "/ready", timeout=1) as response:
                    if response.status == 200:
                        break
            except (URLError, TimeoutError):
                pass
            require(time.monotonic() < deadline, "API readiness deadline exceeded")
            time.sleep(0.05)
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class Session:
    def __init__(self, base, tokens, observations):
        self.base = base
        self.tokens = tokens
        self.observations = observations

    def request(self, role, action, payload=None, *, key=None, denied=False, project=PROJECT,
                identity_project=PROJECT):
        req = Request(f"{self.base}/v1/p/{project}/{action}", data=encode(payload or {}),
                      headers={"Content-Type": "application/json",
                               "Authorization": "Bearer " + self.tokens[identity_project, role],
                               "Idempotency-Key": key or uuid.uuid4().hex}, method="POST")
        try:
            with HTTP.open(req, timeout=15) as response:
                result = json.load(response)
        except HTTPError as exc:
            detail = exc.read(3000).decode("utf-8", errors="replace")
            if denied and exc.code in (401, 403, 404):
                self.observations.append({"action": action, "role": role, "http": exc.code,
                                          "target": project, "credential_project": identity_project})
                return
            raise RuntimeError(f"{role} {action} returned HTTP {exc.code}: {detail}") from exc
        require(not denied, f"{role} unexpectedly succeeded at {action}")
        return result


def indexed(result):
    return {record["id"]: record for record in result["records"]}


def exercise(api):
    from research.verification import TARGET

    task = {"task": "tutorial-integer-parity", "kind": "counterexample", "title": "教学演示：整数奇偶反例",
            "statement": TARGET, "acceptance": "交付整数见证和可读论证；精确复算并经语义审阅后再决定采纳。",
            "parent": None, "required_claims": [], "demo": True}
    rev1 = api.request("lead", "publish", task)["revision"]
    baseline = api.request("member", "bundle", {"revision": rev1})
    original_ticket = api.request("member", "claim", {"revision": rev1})
    rev2 = api.request("lead", "publish", dict(task, parent=rev1,
                       acceptance=task["acceptance"] + " 修订二要求说明适用域。"))["revision"]
    require(rev1 != rev2, "Second publication did not mint a revision")
    original = api.request("member", "bundle", {"revision": rev1})
    require({k: v for k, v in original.items() if k != "claimability"} ==
            {k: v for k, v in baseline.items() if k != "claimability"},
            "Published task version changed after revision")
    require("superseded_revision" in {r["code"] for r in original["claimability"]["reasons"]},
            "Old task version still offers new leases")
    api.request("member", "bundle", {"revision": rev1}, project=PROJECT,
                identity_project=SECONDARY, denied=True)
    api.request("observer", "claim", {"revision": rev2}, denied=True)
    files = {"witness.json": '{"n":0}', "argument.md": "教学示例。n = 0 时，n(n+1)+1 = 1，为奇数。"}
    submission = dict(original_ticket, files=files, statement="整数 n=0 是该全称命题的反例。",
                      scope="整数命题在指定见证 n=0 处的结果。",
                      ai_disclosure="脚本生成教学材料；未调用外部模型。")
    result = api.request("member", "submit", submission, key="demo-submit-v1")
    require(api.request("member", "submit", submission, key="demo-submit-v1") == result,
            "Retry changed the sealed submission")
    require(result["revision"] == rev1, "Submitted claim drifted to the new revision")
    claim = result["claim"]
    self_check = api.request("member", "check", {"claim": claim})
    report = api.request("reviewer", "check", {"claim": claim})
    require(report["outcome"] == "pass", "Exact counterexample did not validate")
    before_review = indexed(api.request("observer", "history"))
    require(before_review[self_check["report"]]["data"]["provenance"] == "author_self_check",
            "Author check lost its provenance")
    exact_report = before_review[report["report"]]["data"]
    require(exact_report["checks"][0]["measurements"] == {"n": 0, "value": 1, "remainder_mod_2": 1},
            "Checker failed to record the actual counterexample calculation")
    require(exact_report["revision"] == rev1 and exact_report["manifest"] == result["manifest"],
            "Checker reported against the wrong subject")
    require(exact_report["limitations"] and exact_report["method"] and exact_report["checks"][0]["scope"],
            "Checker report does not state method, scope and limitations")
    require(not any(x["kind"] == "decision" for x in before_review.values()),
            "Checking a witness implicitly created a decision")
    review_body = {"claim": claim, "report": report["report"], "verdict": "support",
                   "scope": submission["scope"], "rationale": "精确复算覆盖 n=0；证书反驳了任务所述全称命题。",
                   "independence": "shared_control",
                   "relationship": "教学脚本在同一台机器操作不同演示账号；未进行真人独立复核。"}
    api.request("member", "review", review_body, denied=True)
    review = api.request("reviewer", "review", review_body)["review"]
    decision_body = {"claim": claim, "review": review, "decision": "adopted",
                     "rationale": "教学决定：仅就版本一发布的命题采纳 n=0 这一反例。"}
    api.request("member", "decide", decision_body, denied=True)
    decision_id = api.request("integrator", "decide", decision_body)["decision"]
    export = api.request("observer", "export")
    records = indexed(export)
    expected_ids = [rev1, rev2, original_ticket["attempt"], result["manifest"], claim,
                    result["contribution"], report["report"], review, decision_id]
    require(all(key in records for key in expected_ids), "Export lost a research record")
    require(records[claim]["data"]["revision"] == rev1, "Exported claim's task version is wrong")
    require(records[claim]["data"]["manifest"] == result["manifest"], "Claim lost its manifest binding")
    manifest_files = records[result["manifest"]]["data"]["files"]
    for name, original in files.items():
        metadata = manifest_files[name]
        raw = metadata["text"].encode()
        require(original.encode() == raw and metadata["sha256"] == sha(raw) and metadata["size"] == len(raw),
                f"Cannot recover submitted bytes: {name}")
    payload = encode(export)
    for token in api.tokens.values():
        require(token.encode() not in payload, "Export contains a credential")
    details = {"revisions": [rev1, rev2], "executed_revision": rev1, "attempt": original_ticket["attempt"],
               "claim": claim, "contribution": result["contribution"], "manifest": result["manifest"],
               "files": {name: item["sha256"] for name, item in manifest_files.items()},
               "self_check": self_check["report"], "report": report["report"], "outcome": report["outcome"],
               "measurements": exact_report["checks"][0]["measurements"], "method": exact_report["method"],
               "checker_sha256": exact_report["checker_sha256"], "limitations": exact_report["limitations"],
               "review": review,
               "decision": decision_id}
    return export, details


def run(work, export_path):
    state, tokens = setup(work)
    denials = []
    with server(state) as base:
        export, details = exercise(Session(base, tokens, denials))
    with server(state) as restarted:
        recovered = Session(restarted, tokens, denials).request("observer", "export")
    before, after = indexed(export), indexed(recovered)
    require(before == after, "Immutable research records changed across process restart")
    if export_path:
        write_json(export_path, recovered)
    return {"checkpoint": "M1", "classification": "scripted teaching demonstration",
            "checked_at_utc": datetime.now(UTC).isoformat(), "result": "pass",
            "transport": "HTTP on loopback using two successive API server processes",
            "software": {"python": sys.version.split()[0], "platform": sys.platform},
            "assertions": ["two immutable task revisions", "submission pinned to earlier revision",
                           "retry returns same submission", "exact integer witness checked by trusted code",
                           "no decision after checker pass", "separate review and adoption actions",
                           "cross-project access and unauthorized actions denied",
                           "recoverable UTF-8 evidence bytes with matching SHA-256",
                           "export contains no issued bearer token", "research records survive service restart"],
            "scope": "One counterexample to a teaching proposition. All roles driven by the same operator.",
            "objects": details, "denials": denials, "record_count": len(after),
            "research_records_sha256_before_restart": sha(encode(before)),
            "research_records_sha256_after_restart": sha(encode(after)),
            "export_canonical_json_sha256": sha(encode(recovered))}


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as temp:
        json.dump(data, temp, ensure_ascii=False, indent=2)
        temp.write("\n")
        name = temp.name
    os.replace(name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, help="Save the successful acceptance record as JSON")
    parser.add_argument("--export", type=Path, help="Save the complete research export as JSON")
    parser.add_argument("--workspace", type=Path,
                        help="Keep the demo database and private tokens in a NEW directory")
    args = parser.parse_args()
    if args.workspace:
        args.workspace = args.workspace.resolve()
        args.workspace.mkdir(mode=0o700, parents=True, exist_ok=False)
        evidence = run(args.workspace, args.export)
    else:
        with tempfile.TemporaryDirectory(prefix="ai4sci-m1-") as work:
            evidence = run(Path(work), args.export)
    if args.evidence:
        write_json(args.evidence, evidence)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
