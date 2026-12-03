"""Follow public topic links with a fresh anonymous Chromium context and a real database."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

from playwright.sync_api import expect, sync_playwright

from research.client import call
from scripts.demo import ROOT
from scripts.seed_topics import seed
from tests.browser_walkthrough import local_service
from tests.screenshot_evidence import capture


def follow(page, suffix):
    link = page.locator(f'a[href$="{suffix}"]').first
    expect(link).to_be_visible()
    link.click()
    expect(page).to_have_url(re.compile(re.escape(suffix) + "$"))


def member_handoff(page, home, revision, token, project):
    page.goto(home + "#task/" + revision)
    page.get_by_role("link", name="在工作台查看此版本").click()
    expect(page.get_by_label("项目标识", exact=True)).to_have_value(project)
    urls = []
    def observe(request):
        urls.append(request.url)
    page.on("request", observe)
    try:
        page.get_by_label("访问令牌", exact=True).fill(token)
        page.get_by_role("button", name="打开工作台").click()
        expect(page.get_by_label("任务版本 ID", exact=True)).to_have_value(revision)
        page.get_by_role("button", name="领取与提交").click()
        expect(page.get_by_label("固定任务版本 ID", exact=True)).to_have_value(revision)
        with page.expect_response(lambda response: response.url.endswith("/claim")) as claimed:
            page.get_by_role("button", name="领取执行槽").click()
        assert claimed.value.ok
        ticket = claimed.value.json()
        assert ticket["revision"] == revision
        page.get_by_role("button", name="释放执行槽", exact=True).click()
        page.get_by_label("释放原因", exact=True).fill("模拟专题浏览器验收完成，本人归还槽位。")
        with page.expect_response(lambda response: response.url.endswith("/release")) as released:
            page.locator("#content form").get_by_role("button", name="释放执行槽").click()
        assert released.value.ok and released.value.json()["attempt"] == ticket["attempt"]
        page.get_by_role("button", name="退出项目", exact=True).click()
        assert urls and token not in page.url and all(token not in url for url in urls)
        return ticket["attempt"]
    finally:
        page.remove_listener("request", observe)


def topic_journey(page, base, workspace, project, evidence, foreign, screenshots=None):
    config = json.loads((ROOT / "examples" / "topics" / f"{project}.json").read_text())
    prefix = f"{base}/v1/topics/{project}"
    home = f"{base}/topics/{project}"

    def public(path):
        reply = page.request.get(prefix + path)
        assert reply.ok, (path, reply.status)
        return reply.json()

    receipt = {
        "project": project, "published_revision": evidence["source_revision"],
        "published_claim": evidence["source_claim"], "private_lookups": [],
    }
    page.goto(base + "/topics")
    follow(page, "/topics/" + project)
    expect(page.get_by_role("heading", name=config["name"], exact=True)).to_be_visible()
    expect(page.locator("main")).to_contain_text(config["goal"])
    expect(page.locator("main")).to_contain_text("模拟")
    if screenshots:
        credentials = [p.read_text().strip() for p in (workspace / "credentials").rglob("*.token")]
        capture(page, screenshots, "public-topic", credentials)
    follow(page, "#tasks")
    expect(page.get_by_role("heading", name="任务列表", exact=True)).to_be_visible()
    search = page.get_by_role("searchbox", name="搜索任务")
    search.fill("empty-result-2c719b")
    expect(page.locator("main")).to_contain_text("没有符合条件的公开任务")
    search.fill("")
    matching = page.get_by_label("领取状态", exact=True)
    matching.select_option("yes")
    expect(page.locator("article").filter(has=page.locator(".pill.hold"))).to_have_count(0)
    matching.select_option("")
    if screenshots:
        expect(page.locator("article").first).to_be_visible()
        capture(page, screenshots, "task-hall", credentials)
    task_states = {}
    for field, code, label in (
        ("occupied_revision", "slot_busy", "执行槽已被占用"),
        ("budget_revision", "budget_exhausted", "平台证据额度不足"),
        ("closed_revision", "task_unavailable", "维护者已关闭"),
        ("superseded_revision", "superseded_revision", "已有更新的任务版本"),
    ):
        identifier = evidence[field]
        card = page.locator("article").filter(has=page.locator(f'a[href$="#task/{identifier}"]'))
        expect(card).to_contain_text(label)
        actual = public("/tasks/" + identifier)["task"]["claimability"]
        assert not actual["claimable"] and code in [reason["code"] for reason in actual["reasons"]]
        task_states[field] = code
    receipt["unavailable_reasons"] = task_states
    follow(page, "#task/" + evidence["source_revision"])
    task = public("/tasks/" + evidence["source_revision"])["task"]
    expect(page.get_by_role("heading", name=task["title"], exact=True)).to_be_visible()
    failed = next(row for row in task["results"] if row["id"] == evidence["failed_claim"])
    assert failed["outcome"] == "fail" and failed["verdict"] == "revise"
    expect(page.locator("main")).to_contain_text(failed["failure_reason"])
    expect(page.locator("main")).to_contain_text(failed["rationale"])
    expect(page.locator("main")).to_contain_text("要求补件")
    follow(page, "#result/" + evidence["source_claim"] + "/file/witness.json")
    result = public("/results/" + evidence["source_claim"])["result"]
    for label in ("机器验证", "人工审阅", "科研采纳", "GitHub"):
        expect(page.locator("main")).to_contain_text(label)
    witness = next(item for item in result["files"] if item["name"] == "witness.json")
    expect(page.locator("main")).to_contain_text("witness.json")
    expect(page.locator("main")).to_contain_text(witness["sha256"])
    observer = (workspace / "credentials" / project / "observer.token").read_text().strip()
    manifest = call(base, observer, project, "record", {"id": evidence["source_manifest"], "kind": "manifest"})
    original = manifest["data"]["files"]["witness.json"]
    assert witness["sha256"] == hashlib.sha256(original["text"].encode()).hexdigest()
    published_filenames = {item["name"] for item in result["files"]}
    assert "work-notes.txt" in manifest["data"]["files"] and "work-notes.txt" not in published_filenames
    expect(page.get_by_text(original["text"], exact=True)).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("button", name="保存 witness.json", exact=True).click()
    saved = download.value
    assert saved.suggested_filename == "witness.json"
    assert hashlib.sha256(Path(saved.path()).read_bytes()).hexdigest() == witness["sha256"]
    expect(page.get_by_role("button", name="保存 work-notes.txt")).to_have_count(0)
    receipt["witness_sha256"] = witness["sha256"]
    follow(page, "#activity")
    expect(page.get_by_role("heading", name="研究动态", exact=True)).to_be_visible()
    expect(page.locator(f'main a[href$="#result/{evidence["source_claim"]}"]').first).to_be_visible()
    follow(page, "#guide")
    expect(page.locator("main")).to_contain_text(config["participation"]["version"])
    expect(page.locator("main")).to_contain_text("release")

    # A member can retrieve this immutable private object; the public API withholds it.
    private = call(base, observer, project, "record", {"id": evidence["private_revision"], "kind": "revision"})
    assert private["id"] == evidence["private_revision"]
    for path in ("/tasks/" + evidence["private_revision"], "/results/" + evidence["private_claim"],
                 "/tasks/" + foreign["source_revision"], "/results/" + foreign["source_claim"]):
        response = page.request.get(prefix + path)
        assert response.status == 404
        assert evidence["private_revision"] not in response.text()
        receipt["private_lookups"].append(response.status)
    page.goto(home + "#result/" + evidence["private_claim"])
    expect(page.get_by_role("heading", name="无法查看此页")).to_be_visible()
    page.goto(home + "#tasks")
    follow(page, "#task/" + evidence["synthesis_revision"])
    if project == "modular-lab":
        expect(page.locator("main")).to_contain_text("上游必要主张待复核")
        expect(page.locator("main")).to_contain_text("异议")
        why = public("/tasks/" + evidence["synthesis_revision"])["task"]["claimability"]
        assert not why["claimable"]
        assert any(r["code"] == "dependency_needs_review" for r in why["reasons"])
    else:
        follow(page, "#result/" + evidence["synthesis_claim"])
        expect(page.locator("main")).to_contain_text("证明")
        proof = public("/results/" + evidence["synthesis_claim"])["result"]
        assert any(c["kind"] == "proof" for c in proof["contributions"])
        assert [m["method"] for m in proof["machine"]] == ["synthesis-reference-audit/v1"]
        expect(page.locator("main")).to_contain_text(proof["machine"][0]["limitations"])
        expect(page.locator("main")).not_to_contain_text("形式证明通过")
        receipt["proof_check_method"] = proof["machine"][0]["method"]
        follow(page, "#tasks")
        follow(page, "#task/" + evidence["replication_revision"])
        follow(page, "#result/" + evidence["replication_claim"])
        replication = public("/results/" + evidence["replication_claim"])["result"]
        binding = replication["github"]
        assert binding["head"] == evidence["github_head"] and binding["freshness"] == "current"
        assert binding["merge"] == "merged" and binding["sync"] == "planned"
        assert replication["machine"][0]["outcome"] == "pass" and replication["decisions"] == []
        for detail in ("待同步", "已合入", binding["head"], "尚无公开的当前决定"):
            expect(page.locator("main")).to_contain_text(detail)
        receipt["simulated_pr"] = {"fixed_head":binding["head"], "merge":binding["merge"],
                                   "check_projection":binding["sync"], "machine":"pass",
                                   "published_decisions":len(replication["decisions"])}


    # Exercise a live admission change through a role-bearing API. Public refresh
    # must pick up the new reason without revealing the operator's private note.
    lead = (workspace / "credentials" / project / "lead.token").read_text().strip()
    available = evidence["available_revision"]
    if project == "parity-lab":
        member = (workspace / "credentials" / project / "member.token").read_text().strip()
        receipt["member_claim_and_release"] = member_handoff(page, home, available, member, project)
    assert public("/tasks/" + available)["task"]["claimability"]["claimable"]
    call(base, lead, project, "task-state", {"revision": available, "state": "closed",
                                            "reason": f"PRIVATE-{project}-unpublished", "previous": None})
    page.goto(home + "#task/" + available)
    expect(page.locator("main")).to_contain_text("维护者已关闭、阻塞或停用此任务")
    availability = public("/tasks/" + available)["task"]["claimability"]
    assert not availability["claimable"]
    assert "task_unavailable" in [r["code"] for r in availability["reasons"]]
    return receipt


def run(chromium=None, screenshots=None):
    with tempfile.TemporaryDirectory(prefix="topic-browser-") as folder:
        workspace = Path(folder) / "community"
        index = seed(workspace)["projects"]
        snapshots = []
        with local_service(workspace / "state") as url, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=chromium)
            try:
                page = browser.new_page(viewport={"width": 1230, "height": 880})
                page.set_default_timeout(8000)
                errors, responses = [], []
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                def record_public_body(request):
                    if "/v1/topics" in request.url:
                        response = request.response()
                        if response is not None and response.ok:
                            responses.append(response.text())

                page.on("requestfinished", record_public_body)
                for project, other in (("modular-lab", "parity-lab"), ("parity-lab", "modular-lab")):
                    snapshots.append(topic_journey(page, url, workspace, project, index[project], index[other],
                                                   screenshots if project == "modular-lab" else None))
                assert not errors, errors
                assert responses
                for raw in responses:
                    for project, ids in index.items():
                        for hidden in (f"PRIVATE-{project}-unpublished", f"PRIVATE-{project}-work-notes",
                                       "work-notes.txt", ids["private_claim"], ids["private_revision"]):
                            assert hidden not in raw, "Private research data exposed to anonymous visitor"
                page.set_viewport_size({"width": 390, "height": 844})
                page.goto(url + "/topics/parity-lab#tasks")
                expect(page.get_by_role("heading", name="任务列表", exact=True)).to_be_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                admin = (workspace / "credentials/parity-lab/admin.token").read_text().strip()
                current = call(url, admin, "parity-lab", "topic-configuration", {})
                settings = {k:v for k,v in current["settings"].items() if k != "generation"}
                call(url, admin, "parity-lab", "topic-configure",
                     {**settings, "visibility":"private", "previous":current["configuration"]})
                page.reload()
                expect(page.get_by_role("heading", name="无法查看此页")).to_be_visible()
                listed = page.request.get(url + "/v1/topics").json()["topics"]
                assert [item["project"] for item in listed] == ["modular-lab"]
                return {"classification":"scripted demonstration participants", "browser": browser.version,
                        "backend":"live HTTP and SQLite", "topics":snapshots, "mobile_width":390,
                        "remaining_public_projects_after_unpublish":[item["project"] for item in listed]}
            finally:
                browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    output = json.dumps(run(args.chromium, args.screenshots), ensure_ascii=False, indent=2) + "\n"
    if args.evidence:
        args.evidence.write_text(output, encoding="utf8")
    print(output, end="")
