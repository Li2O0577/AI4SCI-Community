"""Exercise publication, restricted member handoff and withdrawal from an empty deployment."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile

from playwright.sync_api import expect, sync_playwright

from scripts.demo import administer, server
from tests.publication_member import (INITIAL_STATEMENT as FIRST, NewMember, PRIVATE_NOTE, REVISED_STATEMENT as REVISED,
                                     SUPPLEMENT as REQUEST, TITLE as TASK, preauthorize)


PROJECT = "square-residues"
NAME = "平方数模三见证研究（模拟）"
SUPPORT = "代入、余数和全称量词边界均已核对。"
LATER = "追加复算：从原整数定义重新算得余数 1。"
DECISION = "采纳本任务的固定反例和适用范围。"


def click(page, label):
    page.get_by_role("button", name=label, exact=True).click()


def post(page, action, button, status=200):
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/" + action)) as event:
        click(page, button)
    reply = event.value
    data = reply.json()
    assert reply.status == status, (action, reply.status, data)
    return data


def login(browser, base, token):
    page = browser.new_page()
    page.set_default_timeout(10000)
    page.goto(base)
    page.get_by_label("项目标识", exact=True).fill(PROJECT)
    page.get_by_label("访问令牌", exact=True).fill(token)
    click(page, "打开工作台")
    expect(page.get_by_role("heading", name="任务", exact=True)).to_be_visible()
    return page


def publish_task(lead):
    click(lead, "多项式反例任务")
    for label, value in {
        "任务标识": "square-mod-three", "任务标题": TASK, "验收条件": "以整数见证和逐步运算反驳全称命题。",
        "多项式系数（从常数项起，以逗号分隔）": "0,0,1",
        "模数（2 至 1000000）": "3", "待反驳的余数": "0",
    }.items():
        lead.get_by_label(label, exact=True).fill(value)
    return post(lead, "publish", "发布整数多项式反例任务")["revision"]


def configure(editor):
    for label, value in {
        "专题名称": NAME, "专题简介": "用可重复的整数运算研究平方剩余。全部参与者和研究材料为模拟。",
        "研究目标": "检验每个整数的平方是否都被三整除。", "研究路线（每行一步）": "选取见证\n复算余数\n审阅量词范围",
        "维护者署名（每行一人）": "平方剩余维护组（模拟）", "指南版本": "1.0.0",
        "参与步骤（每行一步）": "阅读固定命题、合同与验收方法\n计算见证并保存论证\n按反馈修订并重新送审",
        "公开范围说明": "仅发布逐项选择的任务版本、科研记录及证据文件。",
    }.items():
        editor.get_by_label(label, exact=True).fill(value)
    editor.get_by_label("专题可见性", exact=True).select_option("public")
    editor.get_by_label("演示专题", exact=True).check()


def find_candidate(editor, kind, description):
    editor.get_by_label("记录类型", exact=True).select_option(kind)
    editor.get_by_label("查找研究记录", exact=True).fill(description)
    post(editor, "topic-candidates", "查找")
    card = editor.locator("article.publication-record").filter(has_text=description)
    expect(card).to_have_count(1)
    return card


def select_record(editor, kind, description):
    card = find_candidate(editor, kind, description)
    card.get_by_role("checkbox", name="公开这条记录", exact=True).check()
    return card


def preview(editor):
    response = post(editor, "topic-preview", "预览发布")
    expect(editor.get_by_text("匿名访客预览", exact=True)).to_be_visible()
    return response


def confirm(editor, *, withdraw=False, conflict=False):
    return post(editor, "topic-configure", "确认撤下专题" if withdraw else "确认发布", 409 if conflict else 200)


def visitor_json(visitor, base, path="", status=200):
    response = visitor.request.get(base + "/v1/topics/" + PROJECT + path)
    assert response.status == status, (path, response.status)
    return response.json()


def queue_action(page, statement, button):
    click(page, "验证与审阅")
    card = page.locator("article.entry").filter(has_text=statement)
    expect(card).to_have_count(1)
    card.get_by_role("button", name=button, exact=True).click()


def review(page, statement, verdict, rationale, check=True):
    report = None
    if check:
        queue_action(page, statement, "检查此主张")
        report = post(page, "check", "运行固定检查器")
        assert report["outcome"] == "pass"
    queue_action(page, statement, "审阅此报告")
    page.get_by_label("实际审阅范围", exact=True).fill("整数 n=1 下的平方与除以三的余数。")
    page.get_by_label("与贡献者的关系及独立性披露", exact=True).fill("模拟复核者与成员均由验收装置控制。")
    page.get_by_label("独立性声明", exact=True).select_option("shared_control")
    page.get_by_label("意见", exact=True).select_option(verdict)
    page.get_by_label("判断依据", exact=True).fill(rationale)
    if verdict == "revise":
        page.get_by_label("具体补件要求", exact=True).fill(REQUEST)
    return post(page, "review", "保存审阅意见")["review"], report


def authorize_decision(integrator):
    queue_action(integrator, REVISED, "处理决定")
    integrator.get_by_label("决定", exact=True).select_option("adopted")
    integrator.get_by_label("决定理由", exact=True).fill(DECISION)
    return post(integrator, "decide", "记录决定")["decision"]


def open_editor(browser, base, token):
    editor = login(browser, base, token)
    click(editor, "专题发布")
    expect(editor.get_by_label("专题名称", exact=True)).to_be_visible()
    return editor


def exercise(browser, root, screenshot=None):
    state = root / "state"
    administer(state, "init", "--community", "平方剩余合作社（模拟）")
    administer(state, "project", PROJECT)
    tokens = {}
    for actor, role in (("editor", "admin"), ("second-editor", "admin"), ("lead", "lead"),
                        ("owner", "member"), ("reviewer", "reviewer"), ("integrator", "integrator")):
        path = root / (actor + ".token")
        administer(state, "member", PROJECT, "demo-" + actor, role, "--token-file", str(path))
        tokens[actor] = path.read_text().strip()
    configurations = []
    with server(state) as base:
        visitor = browser.new_page()
        reviewer = login(browser, base, tokens["reviewer"])
        expect(reviewer.get_by_role("button", name="专题发布", exact=True)).to_have_count(0)
        lead = login(browser, base, tokens["lead"])
        revision = publish_task(lead)
        editor = open_editor(browser, base, tokens["editor"])
        configure(editor)
        select_record(editor, "revision", TASK)
        home_preview = preview(editor)
        assert home_preview["visible"] and home_preview["projection"]["counts"] == {"tasks": 1, "results": 0}
        assert visitor.request.get(base + "/v1/topics").json()["topics"] == []
        visitor_json(visitor, base, status=404)
        configurations.append(confirm(editor)["configuration"])
        assert visitor_json(visitor, base) == home_preview["projection"]

        visitor.goto(base + "/topics/" + PROJECT)
        expect(visitor.get_by_role("heading", name=NAME, exact=True)).to_be_visible()
        agent_token = root / "delegate.token"
        preauthorize(base, PROJECT, tokens["owner"], agent_token)
        member = NewMember(root / "new-member", base, PROJECT, agent_token)
        member.install(visitor)
        first = member.submit_first()
        negative, first_report = review(reviewer, FIRST, "revise", "说明还缺计算与量词。")
        revised = member.read_and_revise()
        positive, second_report = review(reviewer, REVISED, "support", SUPPORT)
        integrator = login(browser, base, tokens["integrator"])
        decision = authorize_decision(integrator)
        member.verify_adopted()
        assert revised["revision_of"] == first["claim"] and negative in revised["responds_to"]
        result_path = "/results/" + revised["claim"]

        for kind, label in (("claim", REVISED), ("report", REVISED), ("review", SUPPORT), ("decision", DECISION)):
            select_record(editor, kind, label)
        card = select_record(editor, "manifest", REVISED)
        card.get_by_role("checkbox", name="公开文件 witness.json", exact=True).check()
        expect(card.get_by_role("checkbox", name="公开文件 work-notes.txt", exact=True)).not_to_be_checked()
        scoped = preview(editor)
        assert scoped["projection"]["counts"] == {"tasks": 1, "results": 1}
        details = post(editor, "topic-preview", "预览任务 · " + TASK)
        assert [r["statement"] for r in details["projection"]["task"]["results"]] == [REVISED]
        selected = post(editor, "topic-preview", "预览成果 · " + REVISED)["projection"]["result"]
        assert [f["name"] for f in selected["files"]] == ["witness.json"]
        assert PRIVATE_NOTE not in json.dumps(selected, ensure_ascii=False)
        if screenshot:
            stage = editor.locator("section.stage")
            expect(stage.get_by_role("heading", name=REVISED, exact=True)).to_be_visible()
            stage.screenshot(path=screenshot)
        visitor_json(visitor, base, result_path, 404)
        configurations.append(confirm(editor)["configuration"])
        result = visitor_json(visitor, base, result_path)["result"]
        assert result == selected
        assert [x["name"] for x in result["files"]] == ["witness.json"]
        assert result["files"][0]["sha256"] == hashlib.sha256(result["files"][0]["text"].encode()).hexdigest()
        assert [r["id"] for r in result["reviews"]] == [positive]
        assert [r["id"] for r in result["machine"]] == [second_report["report"]]
        assert result["adoption"] == "adopted" and result["decisions"][0]["id"] == decision
        visitor_json(visitor, base, "/results/" + first["claim"], 404)
        assert "work-notes.txt" not in json.dumps(result)
        later_review, _ = review(reviewer, REVISED, "support", LATER, check=False)
        assert visitor_json(visitor, base, result_path)["result"]["reviews"] == result["reviews"]
        select_record(editor, "review", LATER)
        add_review = preview(editor)
        assert later_review in add_review["diff"]["records"]["added"]
        configurations.append(confirm(editor)["configuration"])
        with_later = visitor_json(visitor, base, result_path)["result"]
        assert [r["id"] for r in with_later["reviews"]] == [positive, later_review]

        second_editor = open_editor(browser, base, tokens["second-editor"])
        editor.get_by_label("专题简介", exact=True).fill("模拟维护者甲的并发草稿。")
        preview(editor)
        second_editor.get_by_label("专题简介", exact=True).fill("模拟维护者乙核定的版本。")
        preview(second_editor)
        configurations.append(confirm(second_editor)["configuration"])
        conflict = confirm(editor, conflict=True)
        assert conflict["error"] == "topic_head_changed"
        expect(editor.get_by_text("发布版本冲突", exact=True)).to_be_visible()
        expect(editor.get_by_label("专题简介", exact=True)).to_have_value("模拟维护者甲的并发草稿。")
        click(editor, "载入最新配置，放弃这份草稿")
        expect(editor.get_by_label("专题简介", exact=True)).to_have_value("模拟维护者乙核定的版本。")
        persisted = visitor_json(visitor, base, result_path)

    with server(state) as base:
        assert visitor_json(visitor, base, result_path) == persisted
        assert visitor_json(visitor, base)["topic"]["summary"] == "模拟维护者乙核定的版本。"
        editor = open_editor(browser, base, tokens["editor"])
        find_candidate(editor, "manifest", REVISED).get_by_role("checkbox", name="公开文件 witness.json", exact=True).uncheck()
        withdrawals = preview(editor)
        assert any(f["name"] == "witness.json" for f in withdrawals["diff"]["files"]["removed"])
        configurations.append(confirm(editor)["configuration"])
        no_file = visitor_json(visitor, base, result_path)["result"]
        assert no_file["files"] == [] and len(no_file["reviews"]) == 2
        find_candidate(editor, "review", LATER).get_by_role("checkbox", name="公开这条记录", exact=True).uncheck()
        single = preview(editor)
        assert later_review in single["diff"]["records"]["removed"]
        configurations.append(confirm(editor)["configuration"])
        assert [r["id"] for r in visitor_json(visitor, base, result_path)["result"]["reviews"]] == [positive]
        editor.get_by_label("专题可见性", exact=True).select_option("private")
        withdrawn = preview(editor)
        assert not withdrawn["visible"] and withdrawn["projection"] is None
        configurations.append(confirm(editor, withdraw=True)["configuration"])
        visitor_json(visitor, base, result_path, 404)
        visitor_json(visitor, base, "/guide", 404)
        assert visitor.request.get(base + "/v1/topics").json()["topics"] == []
    with server(state) as base:
        visitor_json(visitor, base, status=404)
        visitor_json(visitor, base, result_path, 404)
        visitor_json(visitor, base, "/guide.txt", 404)
    return {
        "classification": "Simulated shared-control participants; real CLI, Chromium, HTTP, SQLite and modular checker.",
        "project": PROJECT, "topic": NAME, "browser": browser.version, "observed_utc": datetime.now(timezone.utc).isoformat(),
        "task": revision, "roles": sorted(tokens), "guide_version": "1.0.0", "member": member.evidence,
        "scientific_records": {"first": first["claim"], "first_report": first_report["report"], "revise": negative,
                               "revision": revised["claim"], "report": second_report["report"], "support": positive,
                               "decision": decision, "later_review": later_review},
        "configuration_history": configurations, "conflict": {"http": 409, "code": conflict["error"]},
        "anonymous": {"initial": 404, "unselected_first_claim": 404, "approved_files": ["witness.json"],
                      "approved_file_sha256": result["files"][0]["sha256"], "unselected_file": "work-notes.txt",
                      "result_equals_authenticated_preview": result == selected,
                      "review_count_before_explicit_grant": 1, "reviews_after_grant": 2, "reviews_after_removal": 1,
                      "files_after_removal": 0, "withdrawn_result": 404, "withdrawn_guide": 404},
        "restart_checks": ["published result and concurrent winner persisted", "withdrawn topic, result and guide stayed unavailable"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="Path to a Chromium executable")
    parser.add_argument("--evidence", type=Path, help="Save the credential-free acceptance receipt")
    parser.add_argument("--screenshot", type=Path, help="Save the authenticated publication preview with simulated data")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="research-third-topic-") as temp, sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=args.chromium)
        try:
            receipt = exercise(browser, Path(temp), args.screenshot)
        finally:
            browser.close()
    output = json.dumps(receipt, ensure_ascii=False, indent=2)
    if args.evidence:
        args.evidence.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
