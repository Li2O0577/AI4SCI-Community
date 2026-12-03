"""Exercise both non-default credit options in the authenticated synthesis form."""
import argparse
import json
from pathlib import Path
import tempfile

from playwright.sync_api import expect, sync_playwright

from research import store
from scripts.seed_topics import Exercise
from tests.browser_walkthrough import local_service


def exercise(page, url, tokens):
    project = "parity-lab"
    fixture = Exercise(url, project, tokens)
    source = fixture.publish("parity", "模拟整数反例")
    claim = fixture.submit(source, fixture.reason, fixture.witness)["claim"]
    fixture.adopt(claim, fixture.check(claim, "pass"), "独立角色在共享控制的演练中核对了整数见证。")
    revision = fixture.publish("explain", "模拟综合任务", kind="synthesis",
                               statement="说明整数见证的适用范围。", required_claims=[claim])

    page.goto(url)
    page.get_by_label("项目标识", exact=True).fill(project)
    page.get_by_label("访问令牌", exact=True).fill(tokens["member"])
    page.get_by_role("button", name="打开工作台").click()
    page.get_by_role("button", name="研究综合", exact=True).click()
    rows = []
    for kind, label in (("proof", "证明论证"), ("reproduction", "复现")):
        ticket = fixture.act("member", "claim", revision=revision)
        page.get_by_role("button", name="提交综合论证", exact=True).click()
        form = page.locator("#content form")
        for field, value in (
            ("综合任务的领取回执 JSON", json.dumps(ticket)),
            ("综合报告 argument.md", "固定整数反例 n=0 直接反驳全称命题。"),
            ("综合主张", "该命题有整数反例。"),
            ("适用范围", "所引用命题的整数域"),
            ("上下游定义、量词及条件的兼容性分析", "两个命题采用相同的奇偶定义和整数域。"),
            ("人工与 AI 贡献披露", "共享控制的模拟身份。"),
        ):
            form.get_by_label(field, exact=True).fill(value)
        form.get_by_label("贡献类型", exact=True).select_option(kind)
        with page.expect_response(lambda r: r.url.endswith("/submit")) as sent:
            form.get_by_role("button", name="提交综合论证", exact=True).click()
        response = sent.value
        assert response.ok, (response.status, response.json())
        result = response.json()
        observed = response.request.post_data_json.get("contribution_kind")
        stored = fixture.act("observer", "record", kind="contribution", id=result["contribution"])["data"]
        assert (observed, stored.get("contribution_kind")) == (kind, kind), (
            kind, observed, stored.get("contribution_kind"), result["contribution"])
        assert (stored["claim"], stored["revision"], stored["attempt"]) == (
            result["claim"], revision, ticket["attempt"])
        progress = fixture.act("member", "my-result", claim=result["claim"])
        assert progress["verification"]["outcome"] == "unchecked"
        assert progress["review"]["review"] is None and progress["adoption"]["status"] == "proposed"
        page.get_by_role("button", name="贡献台账", exact=True).click()
        card = page.get_by_role("article").filter(has_text=result["claim"])
        expect(card.get_by_role("heading", name=label, exact=True)).to_be_visible()
        rows.append({"selection": kind, "http": observed, "stored": stored["contribution_kind"],
                     "ledger": label, "claim": result["claim"], "contribution": result["contribution"]})
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="Use a locally installed Chromium executable")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as driver:
        root = Path(tmp)
        state = root / "state"
        store.initialize(state, "模拟贡献类型验收")
        store.project_add(state, "parity-lab")
        tokens = {}
        for role in ("lead", "member", "reviewer", "integrator", "observer"):
            key = root / f"{role}.token"
            store.grant(state, "parity-lab", role, role, key, 600)
            tokens[role] = key.read_text().strip()
        with local_service(state) as url:
            browser = driver.chromium.launch(executable_path=args.chromium)
            try:
                rows = exercise(browser.new_page(), url, tokens)
                print(json.dumps({"classification": "scripted demonstration", "browser": browser.version,
                                  "synthesis_form": rows}, ensure_ascii=False, indent=2))
            finally:
                browser.close()


if __name__ == "__main__":
    main()
