"""Create two explicitly simulated topic communities in a new private workspace."""
import argparse
import hashlib
import json
import os
import secrets
import shlex
from pathlib import Path

from research import store
from research.checker import TARGET
from research.client import call
from scripts.demo import require, server, write_json
from scripts.topic_git_fixture import LocalPullRequest


CONFIGS = Path(__file__).resolve().parents[1] / "examples" / "topics"
PROJECTS = ("modular-lab", "parity-lab")
ROLES = {"admin": "admin", "lead": "lead", "member": "member", "replicator": "member",
         "reviewer": "reviewer", "integrator": "integrator", "observer": "observer"}
CREDITS = {"lead": "任务负责人", "member": "贡献成员", "replicator": "复算成员",
           "reviewer": "审阅成员", "integrator": "整合成员"}


class Exercise:
    """Collect exact IDs returned by the API for the operator's explicit publication."""
    def __init__(self, url, project, tokens):
        self.url = url
        self.project = project
        self.tokens = tokens
        self.selected = set()
        self.files = {}
        self.modular = project == "modular-lab"
        self.contract = ({"kind": "modular_counterexample",
                          "parameters": {"coefficients": [1, 0, 1], "modulus": 3, "residue": 1}}
                         if self.modular else {"kind": "counterexample", "statement": TARGET})
        self.reason = ("取 n=1，1+n²=2，模 3 余 2，与声称的余数 1 不同。"
                       if self.modular else "取 n=0，n(n+1)+1=1，模 2 余 1，是奇数。")
        self.witness = {"n": 1} if self.modular else {"n": 0, "claimed_value": 1}
        self.scope = "整数域；当前固定命题和证据中明确给出的见证。"

    def act(self, role, action, **body):
        return call(self.url, self.tokens[role], self.project, action, body)

    def publish(self, task, title, *, visible=True, **fields):
        spec = {**self.contract, "task": task, "title": title, "demo": True, "reserve_bytes": 4096,
                "acceptance": "按固定命题交付整数见证和可读论证。检查器核算该整数，审阅者复核量词和适用范围。",
                **fields}
        if spec["kind"] == "synthesis":
            spec.pop("parameters", None)
        revision = self.act("lead", "publish", **spec)["revision"]
        if visible:
            self.selected.add(revision)
        return revision

    def submit(self, revision, reason, witness, *, role="member", visible=True,
               kind="counterexample", private_file=False, scope=None, **fields):
        ticket = self.act(role, "claim", revision=revision)
        files = {"argument.md": reason}
        if witness is not None:
            files["witness.json"] = json.dumps(witness)
        approved_files = list(files)
        if private_file:
            files["work-notes.txt"] = f"PRIVATE-{self.project}-work-notes"
        result = self.act(role, "submit", **ticket, files=files, statement=reason, scope=scope or self.scope,
                          contribution_kind=kind, ai_disclosure="模拟成员使用本地算术，未调用外部模型。",
                          **fields)
        if visible:
            self.selected.update([ticket["attempt"], result["claim"], result["manifest"], result["contribution"]])
            self.files[result["manifest"]] = approved_files
        return result

    def check(self, claim, expected):
        result = self.act("reviewer", "check", claim=claim)
        require(result["outcome"] == expected, f"Expected {expected}, observed {result['outcome']}")
        self.selected.add(result["report"])
        return result["report"]

    def review(self, claim, report, verdict, rationale, scope=None):
        result = self.act("reviewer", "review", claim=claim, report=report, verdict=verdict,
                          rationale=rationale, scope=scope or self.scope, relationship="教学身份由同一脚本控制。",
                          independence="shared_control")
        self.selected.add(result["review"])
        return result["review"]

    def adopt(self, claim, report, rationale, scope=None):
        review = self.review(claim, report, "support", rationale, scope)
        decision = self.act("integrator", "decide", claim=claim, review=review, decision="adopted",
                            rationale="演示整合者按已审阅的固定范围采纳本项贡献。")["decision"]
        self.selected.add(decision)
        return decision

    def run(self, config, state, folder):
        source = self.publish("source", "检验二次式的模三猜想" if self.modular else "核验整数奇偶证书")
        wrong = {"n": 0} if self.modular else {"n": 0, "claimed_value": 2}
        failed = self.submit(source, "模拟首稿：检验初选证书。", wrong)
        fail_report = self.check(failed["claim"], "fail")
        fix_review = self.review(failed["claim"], fail_report, "revise",
                                 "请重算余数并选择不同的见证。" if self.modular else "请补交修正后的 claimed_value。")
        corrected = self.submit(source, f"补件（对应审阅 {fix_review}）：{self.reason}", self.witness,
                                private_file=True)
        correct = corrected["claim"]
        report = self.check(correct, "pass")
        self.adopt(correct, report, self.reason)

        # A second participant enters a separately computed result for the pinned materials.
        statement = "模拟复算记录：" + self.reason
        binding = {}
        github_receipt = {}
        local_pr = None
        if not self.modular:
            statement += " GitHub 合入状态来自本机模拟对端。"
            local_pr = LocalPullRequest(state, folder, self.witness, statement)
            pinned = self.act("lead", "github-bind", repository_id=local_pr.repo_id,
                              issue=local_pr.issue_number, pr=local_pr.pr_number)
            self.selected.add(pinned["source"])
            binding = {"source": pinned["source"]}
            github_receipt = {"github_source": pinned["source"], "github_head": pinned["head_sha"],
                              "provider": "local simulated issue and PR; local Git merge; no external calls"}
        repeat_revision = self.publish("replicate", "按固定材料复算见证", **binding,
                                      input_manifests=[{"revision": source, "manifest": corrected["manifest"]}])
        replicate = self.submit(repeat_revision, statement, self.witness, role="replicator", kind="reproduction")
        repeat_report = self.check(replicate["claim"], "pass")
        if local_pr:
            local_pr.merge()
            # Register local projection intent only. The seed never sends a Check.
            effect = self.act("integrator", "github-project-check", report=repeat_report)
            github_receipt["github_check_intent"] = effect["effect"]

        conclusion = ("单个反例否定题设的全称同余命题。" if self.modular else
                      "对任意整数 n，n 与 n+1 中恰有一项为偶数，所以 n(n+1) 为偶数，加一后为奇数。")
        synth = self.publish("synthesis", "综合反例的量词范围" if self.modular else "由奇偶分类给出一般论证",
                             kind="synthesis", statement=conclusion, required_claims=[correct],
                             acceptance="引用固定上游证据并核对适用域。机器检查引用结构；推理内容由审阅者复核。")
        synthesis_scope = "整数域中的该全称命题；机器仅检查引用关系，归纳范围及论证由模拟审阅者核对。"
        integrated = self.submit(synth, conclusion, None, kind="synthesis" if self.modular else "proof",
                                 scope=synthesis_scope, assumptions=["n 取整数值。"], compatibility="上下游采用同一整数域与表达式。",
                                 open_gaps=[])
        synth_report = self.check(integrated["claim"], "pass")
        self.adopt(integrated["claim"], synth_report, "已按整数范围逐句核对：" + conclusion, synthesis_scope)

        if self.modular:
            self.review(correct, report, "oppose", "模拟异议：请补充见证的来源披露；据此前提开展的综合需复核。")

        first = self.publish("find-another", "寻找第二个有效见证")
        available = self.publish("find-another", "寻找第二个有效见证 · 修订二", parent=first,
                                 acceptance="提交一份有明确整数见证的证书，并说明复算方法。")
        occupied = self.publish("occupied", "核查负整数见证", lease_seconds=86400)
        ticket = self.act("replicator", "claim", revision=occupied)
        self.selected.add(ticket["attempt"])
        self.act("replicator", "block", **ticket, reason="模拟成员正在核对负整数见证的手算记录。")
        closed = self.publish("closed-task", "已结束的见证征集")
        self.act("lead", "task-state", revision=closed, state="closed", previous=None, reason="本轮模拟征集已截止。")
        budget = self.publish("large-task", "提交含复算表的扩展材料", reserve_bytes=96000)
        self.act("admin", "budget-set", cap=48000)

        # Deliberately withhold a complete task, its claim, and an attachment of an otherwise public result.
        private = self.publish("private-notebook", f"PRIVATE-{self.project}-unpublished", visible=False)
        hidden = self.submit(private, f"PRIVATE-{self.project}-unpublished", self.witness, visible=False)
        # Include only events linked to explicitly selected attempts and public impact triggers/targets.
        records = self.act("observer", "export", include_checker_sources=False)["records"]
        for row in records:
            data = row["data"]
            if ((row["kind"] == "attempt_event" and data["attempt"] in self.selected)
                    or (row["kind"] == "impact" and data["trigger"] in self.selected
                        and data["target"] in self.selected and data["source"] in self.selected)):
                self.selected.add(row["id"])
        receipt = self.act("admin", "topic-configure", **config, records=sorted(self.selected),
                           files=self.files, previous=None,
                           credits={f"demo-{role}": f"{label}（模拟）" for role, label in CREDITS.items()})
        return {"configuration": receipt["configuration"], "source_revision": source,
                "source_claim": correct, "source_manifest": corrected["manifest"], "failed_claim": failed["claim"],
                "supplement_review": fix_review, "replication_revision": repeat_revision,
                "replication_claim": replicate["claim"], **github_receipt,
                "synthesis_revision": synth, "synthesis_claim": integrated["claim"], "available_revision": available,
                "superseded_revision": first, "occupied_revision": occupied, "closed_revision": closed,
                "budget_revision": budget, "private_revision": private, "private_claim": hidden["claim"]}


def seed(workspace):
    workspace = Path(workspace).absolute()
    workspace.mkdir(mode=0o700, parents=False, exist_ok=False)
    state = workspace / "state"
    store.initialize(state, "科研专题演示社区（所有身份和研究材料均为模拟）")
    receipt = {"classification": "scripted simulation; shared control", "projects": {}}
    with server(state) as url:
        for project in PROJECTS:
            store.project_add(state, project)
            folder = workspace / "credentials" / project
            folder.mkdir(mode=0o700, parents=True)
            tokens = {}
            for label, role in ROLES.items():
                path = folder / f"{label}.token"
                store.grant(state, project, "demo-" + label, role, path, 86400)
                tokens[label] = path.read_text().strip()
            # A one-hour member delegation makes the Agent instructions runnable on this disposable instance.
            # Only the digest leaves the client side; the bearer is never added to the public receipt.
            agent_token = secrets.token_urlsafe(32)
            with os.fdopen(os.open(folder / "agent.token", os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w") as out:
                out.write(agent_token + "\n")
            call(url, tokens["member"], project, "delegate", {
                "agent": "demo-agent", "ttl_seconds": 3600,
                "token_sha256": hashlib.sha256(agent_token.encode()).hexdigest(),
                "scopes": ["tasks", "bundle", "task-context", "claim", "heartbeat", "release",
                           "submit", "my-attempts", "my-result", "my-feedback"],
            })
            config = json.loads((CONFIGS / f"{project}.json").read_text(encoding="utf-8"))
            receipt["projects"][project] = Exercise(url, project, tokens).run(config, state, folder)
    write_json(workspace / "demo-index.json", receipt)
    return receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True, help="New directory under an existing parent.")
    args = parser.parse_args()
    try:
        seed(args.workspace)
    except FileExistsError:
        parser.exit(1, "Choose a new workspace. Existing or partially prepared demonstrations are preserved.\n")
    print("模拟专题已创建。在仓库根目录启动：")
    print("python3 -m research --state", shlex.quote(str(args.workspace.resolve() / "state")), "serve --port 8787")
    for project in PROJECTS:
        print("http://127.0.0.1:8787/topics/" + project)
