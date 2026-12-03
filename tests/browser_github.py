"""Chromium checks of persisted GitHub comparison receipts with a local GitHub fixture."""
import argparse
import json

from playwright.sync_api import sync_playwright

from research import github_compare
from tests.browser_walkthrough import local_service
from tests.test_github import GitHubTest


def run(chromium=None):
    fixture = GitHubTest()
    try:
        fixture.setUp()
        report = fixture.prepared_report(project_check=False)
        remote = fixture.remote
        remote.mergeable = True
        remote.merge_sha = "a" * 40
        equal = github_compare.compare(fixture.state, report, "candidate", api=remote)
        remote.merged = True
        remote.merge_sha = "b" * 40
        remote.files["argument.md"] += " correction at merge"
        different = github_compare.compare(fixture.state, report, "merged", api=remote)
        with local_service(fixture.state) as url, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=chromium)
            page = browser.new_page()
            try:
                page.goto(url)
                page.get_by_label("项目标识", exact=True).fill("lab")
                page.get_by_label("访问令牌", exact=True).fill(fixture.tokens["member"])
                page.get_by_role("button", name="打开工作台").click()
                page.get_by_role("button", name="GitHub", exact=True).click()
                for heading, wording, receipt in (
                    ("合并候选材料对比", "清单内文件字节一致", equal),
                    ("实际合入材料对比", "清单内文件存在差异", different),
                ):
                    article = page.get_by_role("article").filter(has_text=heading)
                    for value in (wording, receipt["data"]["commit"], "观察时间（UTC）", "2 / 2",
                                  "未执行仓库构建或科学复核。"):
                        article.get_by_text(value).wait_for()
                    article.get_by_text("查看对比凭据").click()
                    article.get_by_text(receipt["id"], exact=True).wait_for()
                return {"browser": browser.version, "github_transport": "local fixture",
                        "backend": "real HTTP and SQLite", "outcomes_displayed": ["equivalent", "different"]}
            finally:
                browser.close()
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    print(json.dumps(run(parser.parse_args().chromium), indent=2))
