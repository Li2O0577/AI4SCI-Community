"""Run a three-claim teaching synthesis, withdraw its premise, inspect actual effects."""

import argparse
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError

from research.verification import TARGET
from scripts.demo import Session, encode, indexed, require, server, setup, sha, write_json


def run(api):
    def contribute(task, sources):
        synthesis = bool(sources)
        revision = api.request("lead", "publish", {
            "task": task, "demo": True, "kind": "synthesis" if synthesis else "counterexample",
            "statement": "Explain the cited counterexample in the stated integer domain." if synthesis else TARGET,
            "title": "教学示例 " + task, "required_claims": sources, "reserve_bytes": 4096,
            "acceptance": "引用固定证据，核对整数域和量词，列出遗留问题；由审阅人判断论证是否成立。",
        })["revision"]
        ticket = api.request("member", "claim", {"revision": revision})
        files = {"argument.md": "在整数域，见证 n=0 使给定式子的结果等于 1，所以它是奇数。"}
        if not synthesis:
            files["witness.json"] = '{"n":0}'
        submitted = api.request("member", "submit", {**ticket, "files": files,
                                "statement": "n=0 反驳了所给全称命题。", "scope": "整数；给定表达式。",
                                "ai_disclosure": "同一脚本驱动教学数据。", "assumptions": ["整数运算"],
                                "compatibility": "上下游使用相同的整数域、表达式与量词。", "open_gaps": []})
        claim = submitted["claim"]
        checked = api.request("reviewer", "check", {"claim": claim})
        require(checked["outcome"] == "pass", "Demonstration check failed")
        review = api.request("reviewer", "review", {"claim": claim, "report": checked["report"],
                             "verdict": "support", "scope": "所引用的整数命题及该见证。",
                             "relationship": "所有教学身份由同一脚本控制。", "independence": "shared_control",
                             "rationale": "演示语义审阅：声明中的表达式、整数域和见证相符。"})["review"]
        decision = api.request("integrator", "decide", {"claim": claim, "review": review,
                               "decision": "adopted", "rationale": "依照教学任务所给范围采纳。"})["decision"]
        return {"revision": revision, "claim": claim, "report": checked["report"], "review": review,
                "decision": decision}

    a = contribute("source", [])
    b = contribute("first-synthesis", [a["claim"]])
    c = contribute("second-synthesis", [b["claim"]])
    active = api.request("member", "claim", {"revision": c["revision"]})
    before = indexed(api.request("observer", "export"))
    withdrawn = api.request("integrator", "withdraw", {
        "claim": a["claim"], "decision": a["decision"],
        "rationale": "人为注入演示更正：要求重新复核上游材料。"})
    after = indexed(api.request("observer", "export"))
    impacts = [after[i]["data"] for i in withdrawn["impacts"]]
    paths = {impact["target"]: impact["path"] for impact in impacts}
    require(paths[c["claim"]] == [a["claim"], b["claim"], c["claim"]], "Incomplete impact path")
    require(paths[active["attempt"]] == [a["claim"], b["claim"], active["attempt"]],
            "Missing effect on the active attempt")
    prior_ids = [entry["decision"] for entry in (a, b, c)]
    require(all(before[i] == after[i] for i in prior_ids), "Historical decisions changed")
    queue = api.request("reviewer", "queue")["items"]
    dispositions = {entry["claim"]: entry["adoption"] for entry in queue}
    require(dispositions[c["claim"]] == "needs_review", "Dependent scientific state not flagged")
    try:
        api.request("integrator", "decide", {"claim": c["claim"], "review": c["review"],
                    "previous": c["decision"], "decision": "adopted", "rationale": "演示阻断旧证据晋级。"})
    except RuntimeError as exc:
        require(isinstance(exc.__cause__, HTTPError) and exc.__cause__.code == 409,
                "Adoption blocked for an unexpected reason")
        rejected_code = exc.__cause__.code
    else:
        raise RuntimeError("Downstream claim was adopted after a necessary premise was withdrawn")
    return {"checkpoint": "M2-synthesis-withdrawal", "result": "pass", "through": "actual loopback HTTP",
            "teaching_only": True, "checked_at_utc": datetime.now(UTC).isoformat(),
            "source": a, "first_synthesis": b, "second_synthesis": c, "withdrawal": withdrawn["decision"],
            "impacts": impacts, "current_adoption": dispositions, "blocked_re_adoption_http": rejected_code,
            "historical_decisions_before_sha256": sha(encode([before[i] for i in prior_ids])),
            "historical_decisions_after_sha256": sha(encode([after[i] for i in prior_ids]))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="ai4sci-synthesis-") as temp:
        state, tokens = setup(Path(temp))
        with server(state) as base:
            evidence = run(Session(base, tokens, []))
    if args.evidence:
        write_json(args.evidence, evidence)
    print(json.dumps(evidence, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
