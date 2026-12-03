"""Run the configuration migration from two independent admin browser sessions."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from research import community_admin, github, github_connections, store
from tests.local_research_pr import contract
from .browser_platform import click, login
from .test_configuration import ConfigurationTransfer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", help="Use an installed Chromium instead of the Playwright browser")
    args = parser.parse_args()
    fixture = ConfigurationTransfer()
    try:
        fixture.setUp()
        fixture.seed()
        key, secret = fixture.root / "key", fixture.root / "hook"
        key.touch(mode=0o600)
        secret.touch(mode=0o600)
        secret.write_bytes(b"x" * 32)
        github.configure(fixture.root / "origin", "origin", "lab/research", 12, 42, 3, key, secret)
        state = fixture.root / "replica"
        store.project_add(state, "other")
        github.configure(state, "replica", "field/legacy", 76, 543, 8, key, secret)
        operator = fixture.root / "operator"
        community_admin.issue_operator(state, "operator", operator)
        token = operator.read_text().strip()
        for name, project, repo_id in (("local", "replica", 77), ("unrelated", "other", 78)):
            github_connections.profile(state, name, "field/" + name, repo_id, 543, 8, key, secret)
            community_admin.dispatch(state, token, "service-save", {
                "id": name, "kind": "github", "protocol": "github-app/v1", "version": "1", "capacity": 1,
                "config_ref": name, "credential_ref": name, "previous": 0}, store.uid())
            community_admin.dispatch(state, token, "service-grant", {
                "project": project, "service": name, "actor": name + "-sync", "capacity": 1, "previous": 0}, store.uid())
        fixture.call("origin", "publish", {"task": "git-survey", "title": "Survey PR", "statement": "Collect counts",
                    "acceptance": "Review counts", "contract": contract()}, "lead")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=args.chromium)
            try:
                origin = login(browser, fixture.urls["origin"], "origin", fixture.tokens["origin", "admin"])
                click(origin, "配置迁移")
                expect(origin.get_by_role("heading", name="导出配置")).to_be_visible()
                for check in origin.get_by_role("checkbox").all():
                    check.check()
                click(origin, "检查所选配置")
                with origin.expect_download() as artifact:
                    click(origin, "下载配置包")
                portable = Path(fixture.root / "project.json")
                artifact.value.save_as(portable)
                replica = login(browser, fixture.urls["replica"], "replica", fixture.tokens["replica", "admin"])
                click(replica, "配置迁移")
                replica.get_by_label("配置包", exact=True).set_input_files(portable)
                target = replica.get_by_label("目标仓库", exact=True)
                expect(target.get_by_role("option", name="field/legacy", exact=True)).to_have_count(1)
                expect(target.get_by_role("option", name="field/unrelated", exact=True)).to_have_count(0)
                target.select_option(label="field/local")
                click(replica, "预览目标项目")
                expect(replica.get_by_text("可以导入", exact=True)).to_be_visible()
                click(replica, "确认在本项目导入")
                expect(replica.get_by_text("导入完成，回执", exact=False)).to_be_visible()
                click(replica, "预览目标项目")
                expect(replica.get_by_text("已导入相同配置", exact=True)).to_be_visible()
                tasks = fixture.call("replica", "tasks")["tasks"]
                bound = next(task["data"]["contract"]["github"] for task in tasks if task["data"]["task"] == "git-survey")
                assert (bound["repository"], bound["repository_id"]) == ("field/local", 77)
                nodes = fixture.call("replica", "research-map")["nodes"]
                assert nodes["interpret"]["depends_on"] == ["observe"]
                assert fixture.call("replica", "topic-configuration")["settings"]["visibility"] == "private"
            finally:
                browser.close()
        print("PASS: two project administrators exported, previewed, imported and replayed one research configuration")
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
