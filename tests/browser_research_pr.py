"""Maintainer maps an identity, expert publishes a PR contract, integrator hands off a real merge."""
import argparse
import json

from playwright.sync_api import expect, sync_playwright

from tests.browser_platform import click, login, submit
from tests.test_research_pr import ResearchPR


def run(chromium=None):
    fixture = ResearchPR()
    try:
        fixture.setUp()
        with sync_playwright() as driver:
            browser = driver.chromium.launch(executable_path=chromium)
            admin = login(browser,fixture.url,"lab",fixture.tokens["admin"])
            click(admin,"GitHub")
            admin.get_by_label("项目责任成员").fill("analyst")
            admin.get_by_label("GitHub 用户数字 ID（撤销时留空）").fill("92")
            mapped = submit(admin,"核准或撤销成员 GitHub 身份","github-member-map")
            assert mapped["user_id"] == 92
            lead = login(browser,fixture.url,"lab",fixture.tokens["lead"])
            click(lead,"通用合同与模板")
            lead.get_by_text("配置交付物与验证规则",exact=True).click()
            lead.get_by_text("通过科研仓库 PR 提交",exact=True).click()
            lead.get_by_label("仓库 owner/name").fill("lab/research")
            lead.get_by_label("GitHub 仓库数字 ID").fill("12")
            lead.get_by_label("必需检查（每项 App数字ID:检查名，逗号分隔）").fill("17:Counts")
            lead.get_by_label("交付文件名").fill("counts.csv")
            lead.get_by_label("文件格式").select_option("csv")
            lead.get_by_label("允许公开 Fork").check()
            click(lead,"应用合同配置")
            for label,value in (("任务标识","estuary"),("任务名称","河口计数"),("研究目标","整理数据"),("验收标准","核对材料")):
                lead.get_by_label(label,exact=True).fill(value)
            fixture.revision = submit(lead,"发布通用研究任务","publish")["revision"]
            fixture.claim()
            data = "site,count\nDelta,8\n"
            fixture.remote.push(data)
            fixture.sync()
            submission = fixture.submit(data)
            review = fixture.call("reviewer","review",claim=submission["claim"],verdict="support",scope="one site",
                                  rationale="Checked field log",relationship="simulation")["review"]
            fixture.call("integrator","decide",claim=submission["claim"],review=review,decision="adopted",rationale="Only Delta")
            integrator = login(browser,fixture.url,"lab",fixture.tokens["integrator"])
            click(integrator,"GitHub")
            click(integrator,"检查合并条件")
            expect(integrator.get_by_text("可交接受保护合并",exact=True)).to_be_visible()
            handoff = submit(integrator,"确认合并交接","github-merge-handoff")
            merged = fixture.remote.merge()
            fixture.sync()
            click(integrator,"GitHub")
            card = integrator.get_by_role("article").filter(has_text="科研提交 · PR #2")
            expect(card.get_by_text(merged,exact=True)).to_be_visible()
            expect(card.get_by_text("materials_matched",exact=True)).to_be_visible()
            result = {"browser":browser.version,"participants":"simulated","github":"local fixture backed by Git",
                      "task":fixture.revision,"head":fixture.remote.head,"merge":merged,"handoff":handoff["handoff"]}
            browser.close()
            return result
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    print(json.dumps(run(parser.parse_args().chromium),indent=2))
