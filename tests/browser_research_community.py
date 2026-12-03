"""Empty simulated sediment-count community. Real browser, HTTP, CI controller and Git objects."""
import argparse
import base64
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright

from research import github, store
from research.client import call
from scripts.demo import administer, server
from scripts.install_async_validator import install
from tests.browser_platform import click, login, make_node, submit
from tests.local_research_pr import ResearchRemote, contract


PROJECT = "sediments"
RULE = """import csv, json, sys
with open(sys.argv[1], newline="") as stream:
    rows = list(csv.DictReader(stream))
ok = len(rows) == 1 and rows[0]["site"] == "A" and int(rows[0]["count"]) > 0
print(json.dumps({"outcome": "pass" if ok else "fail", "reason": "Validated site A and positive count",
                  "scope": "count and site of one submitted observation", "limitations": "No field sampling verification"}))
"""


def read_url(url):
    with urlopen(url, timeout=10) as response:
        return json.load(response)


def run_json(command, **kwargs):
    result = subprocess.run(command, capture_output=True, text=True, timeout=45, **kwargs)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)


def publish(page, key, title, data):
    click(page, "通用合同与模板")
    template = {"key": key, "title": title+"模板", "schema": "research.template/v1", "contract": data}
    page.get_by_label("模板文件内容", exact=True).fill(json.dumps(template, ensure_ascii=False))
    submit(page, "保存或导入模板", "template-save")
    click(page, "通用合同与模板")
    for label, value in (("任务标识", key), ("任务名称", title), ("研究目标", "核对单个样点的沉积物计数"),
                         ("验收标准", "限定样点和样品，保留采样局限")):
        page.get_by_label(label, exact=True).fill(value)
    page.get_by_label("固定模板", exact=True).select_option(label=template["title"])
    return submit(page, "发布通用研究任务", "publish")["revision"]


def verify_job(root, url, state, claim, head, run, rpc):
    job = rpc("reviewer", "check-queue", claim=claim)["job"]
    work = root / ("service-"+str(run))
    worker = [sys.executable, "-m", "research.jobs", "--state", state, "--project", PROJECT,
              "--token-file", root/"worker", "--once"]
    assert run_json(worker)["job"] == job
    ci = [sys.executable, "-m", "research.ci_service", "--url", url, "--project", PROJECT, "--provider", "jenkins",
          "--work", work, "--token-file", root/"ci"]
    env = dict(os.environ, JOB_NAME="simulated/counts", BUILD_NUMBER=str(run))
    admitted = run_json(ci+["take"], env=env)
    # The controller loses its working directory after taking the service request.
    # The same pipeline run reopens its durable assignment and recovers the files.
    if run == 1:
        work.rename(root / "interrupted-controller")
        recovered = run_json(ci+["take"], env=env)
        assert recovered == admitted
    receipt = json.loads((work/"receipt.json").read_bytes())
    request = receipt["request"]
    assert request["source"]["head_sha"] == head
    assert request["subject"]["claim"] == claim
    run_json(ci+["progress", "--percent", "50", "--log", "Reading committed counts"], env=env)
    observed = rpc("agent", "my-validation", claim=claim)["jobs"][0]
    assert observed["state"] == "running" and observed["services"][0]["progress"] == 50
    result = run_json([sys.executable, "-I", root/"rule.py", work/"inputs"/"counts.csv"])
    (work/"result.json").write_text(json.dumps(result))
    run_json(ci+["finish", "--rule", root/"rule.py", "--result", work/"result.json"], env=env)
    run_json(worker)
    final = rpc("reviewer", "check-status", job=job)
    assert final["outcome"] == result["outcome"]
    return {"job": job, "request": admitted["id"], "request_sha256": admitted["request_sha256"],
            "source_head": head, "report": final["report"], "outcome": final["outcome"]}


def exercise(root, chromium):
    state = root/"state"
    administer(state, "init", "--community", "模拟沉积观测社区")
    administer(state, "project", PROJECT)
    roles = {"admin":"admin", "lead":"lead", "field":"member", "reviewer":"reviewer",
             "editor":"integrator", "worker":"verifier", "ci":"verifier"}
    tokens = {}
    for who, role in roles.items():
        administer(state, "member", PROJECT, who, role, "--token-file", str(root/who))
        tokens[who] = (root/who).read_text().strip()
    remote = ResearchRemote(root)
    private, webhook = root/"app-key", root/"webhook"
    for path in (private, webhook):
        path.touch(mode=0o600)
    webhook.write_text(secrets.token_hex(32))
    github.configure(state, PROJECT, "lab/research", 12, 42, 3, private, webhook)
    rule = root/"rule.py"
    rule.write_text(RULE)
    registry = root/"validators"
    os.environ["AI4SCI_VALIDATORS"] = str(registry)
    install(registry, "field-count", "1", "jenkins", "ci", hashlib.sha256(rule.read_bytes()).hexdigest(), 120)
    with server(state) as url, sync_playwright() as pw:
        browser = pw.chromium.launch(**({"executable_path": chromium} if chromium else {}))

        def rpc(who, action, **body):
            return call(url, tokens[who], PROJECT, action, body)

        admin=login(browser,url,PROJECT,tokens["admin"])
        click(admin,"成员与身份")
        admin.get_by_label("加入方式",exact=True).select_option("public")
        submit(admin,"设置社区加入方式","membership-policy")
        member=browser.new_page()
        member.goto(url+"/#project="+PROJECT+"&join=1")
        member.get_by_label("新成员标识").fill("owner")
        member.get_by_label("申请说明").fill("复核沉积观测")
        admission=submit(member,"登记加入请求",PROJECT)
        assert admission["state"]=="pending"
        tokens["owner"]=member.get_by_label("个人登录令牌",exact=True).input_value()
        click(admin,"成员与身份")
        submit(admin,"审核申请 · owner","membership-review")
        member.get_by_text("查询成员申请",exact=True).click()
        member.get_by_label("申请时的个人令牌").fill(tokens["owner"])
        assert submit(member,"查询申请状态","status")["state"]=="approved"
        click(member,"打开工作台")
        click(member,"成员与身份")
        submit(member,"生成一次性离线恢复码","recovery-code-set")
        recovery=member.get_by_label("离线恢复码（与登录令牌分开保管）").input_value()
        member.close()
        member=browser.new_page()
        member.goto(url+"/#project="+PROJECT)
        member.get_by_text("使用离线恢复码找回账号",exact=True).click()
        member.get_by_label("需要恢复的成员标识").fill("owner")
        member.get_by_label("一次性恢复码",exact=True).fill(recovery)
        # Drop once before the server receives the operation, then after SQLite commits it.
        attempted_tokens = []
        def lose_recovery_reply(route):
            attempted_tokens.append(route.request.post_data_json["token_sha256"])
            if len(attempted_tokens) == 2:
                response = route.fetch()
                assert response.ok, response.status
            route.abort("connectionreset")
        member.route("**/join/*/recover", lose_recovery_reply, times=2)
        for _ in range(2):
            with member.expect_event("requestfailed", predicate=lambda req: req.url.endswith("/recover")):
                click(member,"生成新登录令牌并恢复")
        assert len(set(attempted_tokens)) == 1
        candidate = member.get_by_label("新登录令牌（请先保存）").input_value()
        click(member,"生成新登录令牌并恢复")
        expect(member.get_by_text("恢复成功。登录后重新设置恢复码并按需委托 Agent。",exact=True)).to_be_visible()
        tokens["owner"]=member.get_by_label("新登录令牌（请先保存）").input_value()
        assert tokens["owner"] == candidate
        click(member,"打开工作台")
        click(member,"成员与身份")
        member.get_by_label("Agent 授权模板",exact=True).select_option("read")
        expect(member.get_by_role("checkbox",name="tasks",exact=True)).to_be_checked()
        member.get_by_label("委托有效期",exact=True).select_option("28800")
        scopes=["task-search","bundle","task-context","input-file","my-offers","task-respond","claim",
                "submit","my-feedback","github-my-pr","my-validation","my-result",
                "upload-begin","upload-part","upload-status","upload-discard"]
        for scope in scopes:
            member.get_by_role("checkbox",name=scope,exact=True).check()
        member.get_by_label("Agent 标识",exact=True).fill("field-assistant")
        submit(member,"创建或换发 Agent 凭据","delegate")
        tokens["agent"]=member.get_by_label("Agent 私有令牌",exact=True).input_value()
        credentials = root/"agent"
        credentials.touch(mode=0o600)
        credentials.write_text(tokens["agent"])
        member.close()
        admin.close()
        rpc("admin", "github-member-map", member="owner", user_id=91)
        page = login(browser, url, PROJECT, tokens["lead"])
        field = publish(page, "field-data", "封存样点观测", {
            "storage":"filesystem", "max_bytes":2097152,
            "outputs":[{"path":"field.txt","format":"text"},{"path":"detector.bin","format":"binary"}]})
        policy = contract()
        policy["checks"] = [{"id":"field-count","version":"1","artifact":"counts.csv"}]
        counts = publish(page, "count-study", "复核样点计数", policy)
        click(page, "研究路线")
        make_node(page, "沉积样点问题")
        make_node(page, "采样观测", "task", "沉积样点问题", "封存样点观测")
        page.close()
        graph = rpc("lead", "research-map")
        problem = next(k for k,n in graph["nodes"].items() if n["type"] == "problem")
        source = next(k for k,n in graph["nodes"].items() if n.get("revision") == field)
        proposal = rpc("lead", "plan-propose", previous=graph["plan"], key="counts", rationale="读已采纳的样点记录",
                       node={"type":"task","title":"计数分析","parent":problem,"revision":counts,"depends_on":[source],
                             "handoffs":{source:{"condition":"adopted","files":["field.txt"]}}})["proposal"]
        plan = rpc("lead","plan-decide", proposal=proposal, decision="approve", rationale="核对科研交接")["plan"]
        settings = dict(name="沉积样点协作（模拟）", summary="单地点现场记录", goal="复核样点 A", scope="仅明确选择的资料",
                        roadmap=["登记样点","复核计数"], maintainers=["模拟科研组"], visibility="public", demo=True,
                        participation={"version":"1", "steps":["先读合同和指定的固定输入"]}, records=[field, counts],
                        files={})
        cfg = rpc("admin","topic-configure",previous=None,**settings)["configuration"]
        guide = read_url(url+"/v1/topics/"+PROJECT+"/guide")
        with urlopen(url+guide["client"]["url"]) as response:
            archive = response.read()
        assert hashlib.sha256(archive).hexdigest() == guide["client"]["sha256"]
        dist = root/"portable-member"
        with ZipFile(io.BytesIO(archive)) as z:
            z.extractall(dist)

        def member(work, *args):
            return run_json([sys.executable,"-m","runner","--url",url,"--project",PROJECT,"--token-file",credentials,
                             "--work",work,*args], cwd=dist, env={k:v for k,v in os.environ.items()
                                                                  if k not in {"PYTHONPATH","RESEARCH_TOKEN"}})

        assert not member(root/"inspect","search","--query","复核样点","--claimable")["tasks"]
        text = "A: one labelled particle\n"
        detector = bytes(range(256))*4608
        rpc("lead","task-offer",revision=field,actor="field",reason="封存观测原件")
        uploader=login(browser,url,PROJECT,tokens["field"])
        click(uploader,"分派与资源")
        submit(uploader,"回应指派 · 封存样点观测","task-respond")
        for name,fmt,raw in (("field.txt","text",text.encode()),("detector.bin","binary",detector)):
            uploader.get_by_label(name+" · "+fmt,exact=True).set_input_files(
                {"name":name,"mimeType":"application/octet-stream","buffer":raw})
        for label,value in (("成果摘要","封存现场记录"),("适用范围","样点 A"),("参与人与工具分工","模拟贡献者")):
            uploader.get_by_label(label,exact=True).fill(value)
        parts=[]
        uploader.on("response",lambda r: parts.append(r.status) if r.url.endswith("/upload-part") else None)
        sealed=submit(uploader,"封存并提交成果","submit")
        assert parts == [200]*5,parts
        uploader.close()
        review_body = dict(relationship="同一演练控制多个独立授权角色",independence="shared_control",scope="仅样点 A")
        field_review = rpc("reviewer","review",claim=sealed["claim"],verdict="support",rationale="核对封存资料",**review_body)["review"]
        field_decision = rpc("editor","decide",claim=sealed["claim"],review=field_review,decision="adopted",rationale="允许下游使用")["decision"]
        assert member(root/"inspect","search","--query","复核样点","--claimable")["tasks"][0]["revision"] == counts
        reports = []
        attempts = []
        previous_claim = change = None
        for i, value in enumerate([-1,1], start=1):
            work = root / ("attempt-"+str(i))
            offer = rpc("lead","task-offer",revision=counts,actor="field-assistant",reason="核对样点")["offer"]
            member(work,"context",counts)
            attempts.append(member(work,"accept",offer)["attempt"])
            edge = member(work,"context")["execution"]["prerequisites"][0]
            assert edge["submission"] == sealed["claim"] and edge["decision"] == field_decision
            out = root/("input-"+str(i))
            member(work,"input-file",edge["manifest"],"field.txt","--output",out,"--resume")
            assert out.read_text() == text and [f["name"] for f in edge["files"]] == ["field.txt"]
            remote.marker = attempts[-1]
            head = remote.push(f"site,count\nA,{value}\n")
            event = store.canonical({"installation":{"id":42},"repository":{"id":12},"action":"synchronize",
                                     "pull_request":{"number":2,"head":{"sha":head}}})
            headers = {"Content-Type":"application/json","X-GitHub-Event":"pull_request","X-GitHub-Delivery":"case-"+str(i),
                       "X-Hub-Signature-256":"sha256="+hmac.new(webhook.read_bytes(),event,hashlib.sha256).hexdigest()}
            for duplicate in (False,True):
                with urlopen(Request(url+"/hooks/github",event,headers)) as response:
                    assert bool(json.load(response).get("duplicate")) == duplicate
            assert not github.sync(state,[("pr",2)],api=remote)["errors"]
            meta = work/"meta.json"
            meta.write_text(json.dumps({"statement":"复核样点 A 的粒子计数","scope":"单样点","ai_disclosure":"演练 Agent"}))
            revision = ["--revision-of", previous_claim, "--responds-to", change] if change else []
            submission = member(work,"submit-pr","--repository",remote.clone,"--pr","2",
                                "--head",head,"--base",remote.base,"--metadata",meta,"--chunked",*revision)
            assert member(work,"retry") == submission
            claim = submission["claim"]
            checks = verify_job(root,url,state,claim,head,i,rpc)
            assert member(work,"validation")["jobs"][0]["report"] == checks["report"]
            reports.append({"attempt":attempts[-1],"claim":claim,**checks})
            assert checks["outcome"] == ("fail" if i==1 else "pass")
            if i == 1:
                previous_claim = claim
                change = rpc("reviewer","review",claim=claim,report=checks["report"],verdict="revise",rationale="负数不符合计数合同",
                             requested_changes="更正带负号的计数并核对原始现场记录",**review_body)["review"]
                assert member(work,"feedback")["review"]["review"] == change
                assert not member(work,"pr-status")["ready"]
        review = rpc("reviewer","review",claim=claim,report=checks["report"],verdict="support",rationale="修订与现场记录相符",**review_body)["review"]
        decision = rpc("editor","decide",claim=claim,review=review,decision="adopted",rationale="采纳单样点结果")["decision"]
        ready = member(work,"pr-status")
        assert ready["ready"] and ready["decision"] == decision
        rpc("editor","github-merge-handoff",claim=claim,decision=decision,head=head,base=remote.base)
        merged = remote.merge()
        assert not github.sync(state,[("pr",2)],api=remote)["errors"]
        receipt = member(work,"pr-status")["merge_receipt"]
        assert receipt["merge_sha"] == merged and receipt["result"] == "materials_matched"
        assert rpc("lead","problem-status")["problems"][0]["state"] == "open"
        integrated = rpc("editor","problem-integrate", plan=plan,node=problem,state="partial",claims=[claim],
                         gaps=["需要更多独立样点"],summary="已完成样点 A",previous=None)["integration"]
        settings["records"] += [claim,submission["manifest"],submission["contribution"],checks["report"],review,decision,plan,integrated]
        observations = rpc("admin","topic-candidates",kind="github_merge_receipt")["items"]
        selected_merge = next(item["id"] for item in observations if item["links"]["claim"] == claim)
        settings["records"].extend([submission["github_submission"],selected_merge])
        settings["files"] = {submission["manifest"]:["counts.csv"]}
        rpc("admin","topic-configure",previous=cfg,**settings)
        page = browser.new_page()
        page.goto(url+"/topics/"+PROJECT)
        expect(page.get_by_text("已完成样点 A",exact=True)).to_be_visible()
        page.goto(url+"/topics/"+PROJECT+"#result/"+claim)
        expect(page.get_by_text("科研 PR #2 · 合入观察",exact=True)).to_be_visible()
        expect(page.get_by_text(merged,exact=True)).to_be_visible()
        page.close()
        browser.close()
    with server(state) as url:
        public = read_url(url+"/v1/topics/"+PROJECT)
        assert public["community"]["problems"][0]["state"] == "partial"
        assert rpc("editor","github-merge-readiness",claim=claim)["merge_receipt"] == receipt
        rpc("editor","withdraw",claim=sealed["claim"],decision=field_decision,rationale="模拟撤回现场记录")
        assert not rpc("owner","task-search",query="复核样点",claimable=True)["tasks"]
        downstream = rpc("agent","my-result",claim=claim)["adoption"]
        public = read_url(url+"/v1/topics/"+PROJECT)
        public_claim = read_url(url+"/v1/topics/"+PROJECT+"/results/"+claim)["result"]
        assert downstream == {"status":"needs_review","needs_review":True,"decision":decision},downstream
        archive = rpc("lead","export")
        assert archive["claim_validity"][claim]["needs_review"]
        assert public_claim["adoption"] == "needs_review"
        assert public["community"]["problems"][0]["state"] == "needs_review"
        assert next(t for t in public["tasks"] if t["id"] == counts)["published_stage"] == "needs_review"
        rpc("owner","undelegate",agent="field-assistant")
        from research.client import ApiError
        try:
            rpc("agent","github-my-pr",claim=claim)
        except ApiError as exc:
            assert exc.status in (401,403)
        else:
            raise AssertionError("Revoked Agent accessed its submission")
    return {"community":"simulated; local Git + simulated GitHub/Jenkins endpoints", "project":PROJECT,
            "joined_application":admission["application"],"browser_upload_parts":len(parts),
            "downstream_after_withdrawal":downstream,"public_integration_after_withdrawal":public["community"]["problems"][0]["state"],
            "guide":guide["version"], "archive_sha256":guide["client"]["sha256"], "upstream":sealed["claim"],
            "upstream_filesystem_bytes":len(detector)+len(text.encode()), "task":counts,"checks":reports,"revise_review":change,
            "decision":decision,"integration":integrated,"problem":"partial","merge":receipt,"restart":True,
            "withdrawal_blocked_claim":True,"revocation_checked":True, "interrupted_controller_recovered":True,
            "duplicate_webhook_suppressed":True}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--chromium")
    ap.add_argument("--evidence",type=Path)
    args = ap.parse_args()
    with tempfile.TemporaryDirectory(prefix="research-community-") as directory:
        result = exercise(Path(directory),args.chromium)
    output = json.dumps(result,ensure_ascii=False,indent=2)
    if args.evidence:
        args.evidence.write_text(output+"\n")
    print(output)


if __name__ == "__main__":
    main()
