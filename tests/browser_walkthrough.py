"""Optional browser acceptance: python3 -m tests.browser_walkthrough --chromium /path/to/chrome."""
import argparse
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Thread

from research import store
from research.server import make_server


@contextmanager
def local_service(state):
    server = make_server(state, "127.0.0.1", 0)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def walkthrough(page, url, tokens):
    page.goto(url)
    page.set_default_timeout(10000)

    def click(name):
        page.get_by_role("button", name=name, exact=True).click()

    def fill(label, value):
        page.get_by_label(label, exact=True).fill(value)

    def login(role):
        if page.get_by_role("button", name="退出项目").is_visible():
            click("退出项目")
        fill("项目标识", "teaching")
        fill("访问令牌", tokens[role])
        click("打开工作台")
        page.get_by_role("heading", name="任务", exact=True).wait_for()

    def submit(action, button):
        with page.expect_response(lambda r: r.url.endswith("/" + action)) as event:
            page.locator("#content form").get_by_role("button", name=button, exact=True).click()
        response = event.value
        result = response.json()
        assert response.ok, (action, response.status, result)
        return result

    login("lead")
    click("发布新版本")
    fill("任务标识", "teaching")
    fill("标题", "教学：整数反例")
    fill("研究命题", "For every integer n, n*(n+1)+1 is even.")
    fill("验收要求", "提交整数见证和论证，记录适用范围")
    revision = submit("publish", "发布任务版本")["revision"]

    login("member")
    click("领取此版本")
    ticket = submit("claim", "领取执行槽")
    assert ticket["revision"] == revision
    click("提交材料")
    fill("见证文件 witness.json", '{"n":0}')
    fill("论证文件 argument.md", "0 × 1 + 1 等于 1。")
    fill("提交的学术主张", "0 是该命题的反例")
    fill("主张的适用范围", "此整数见证")
    fill("人工与 AI 参与说明", "教学自动化")
    claim = submit("submit", "提交证据")["claim"]

    login("reviewer")
    click("验证与审阅")
    click("检查此主张")
    checked = submit("check", "运行固定检查器")
    assert checked["outcome"] == "pass", checked
    click("审阅队列")
    click("审阅此报告")
    fill("实际审阅范围", "n=0 的反例")
    fill("与贡献者的关系及独立性披露", "同一人控制的教学账号")
    fill("判断依据", "核对固定命题及计算结果")
    page.get_by_role("combobox", name="独立性声明").select_option("shared_control")
    review = submit("review", "保存审阅意见")["review"]

    login("integrator")
    click("验证与审阅")
    click("处理决定")
    page.get_by_role("combobox", name="决定").select_option("adopted")
    fill("决定理由", "本次教学演示采纳该反例")
    decision = submit("decide", "记录决定")["decision"]
    click("历史与导出")
    click("生成导出")
    with page.expect_download() as downloaded:
        click("下载完整 JSON")
    records = json.loads(Path(downloaded.value.path()).read_text())["records"]
    index = {record["id"]: record for record in records}
    assert all(key in index for key in (revision, claim, checked["report"], review, decision))
    assert index[review]["data"]["independence_declaration"] == "shared_control"
    files = index[index[claim]["data"]["manifest"]]["data"]["files"]
    assert set(files) == {"argument.md", "witness.json"}
    assert all(hashlib.sha256(entry["text"].encode()).hexdigest() == entry["sha256"]
               for entry in files.values())

    click("验证与审阅")
    page.get_by_text("查看检查报告", exact=True).click()
    page.get_by_text("被检查命题", exact=True).wait_for()
    page.get_by_text("检查使用的材料", exact=True).click()
    page.get_by_text("阅读 witness.json", exact=True).click()
    page.get_by_text('{"n":0}', exact=True).wait_for()

    login("lead")
    click("多项式反例任务")
    fill("任务标识", "modular")
    fill("任务标题", "多项式模 3 教学任务")
    fill("验收条件", "整数见证和说明")
    fill("多项式系数（从常数项起，以逗号分隔）", "1,1")
    fill("模数（2 至 1000000）", "3")
    fill("待反驳的余数", "0")
    modular = submit("publish", "发布整数多项式反例任务")["revision"]
    click("研究综合")
    click("发布综合任务")
    fill("综合任务标识", "synthesis")
    fill("综合任务标题", "整理整数反例")
    fill("总问题与综合目标", "整合已采纳反例及其适用条件")
    fill("综合验收条件", "固定引用，核对符号和范围")
    fill("必要的上游主张 ID（每行一个）", claim)
    synthesis_revision = submit("publish", "发布人工综合任务")["revision"]
    login("member")
    page.get_by_role("article").filter(has_text="整理整数反例").get_by_role("button", name="领取此版本").click()
    assert submit("claim", "领取执行槽")["revision"] == synthesis_revision
    click("研究综合")
    click("提交综合论证")
    fill("综合报告 argument.md", "上游的整数见证也适用于这里所用的全称命题。")
    fill("综合主张", "此全称命题有整数反例。")
    fill("适用范围", "固定版本的整数命题")
    fill("上下游定义、量词及条件的兼容性分析", "上下游采用相同的整数和奇偶定义。")
    fill("人工与 AI 贡献披露", "同一脚本模拟成员操作。")
    synthesis_claim = submit("submit", "提交综合论证")["claim"]
    login("integrator")
    click("采纳决定")
    click("撤回")
    fill("主张版本 ID", claim)
    fill("当前采纳决定 ID", decision)
    fill("撤回的科学理由与边界", "教学故障演练：上游需要重新核对条件。")
    withdrawn = submit("withdraw", "撤回采纳")
    assert len(withdrawn["impacts"]) == 1
    click("研究综合")
    click("待复核影响")
    panel = page.get_by_role("article").filter(has_text=synthesis_claim)
    panel.get_by_text("处理此项影响", exact=True).click()
    fill("处理理由", "重新提交综合主张并复查固定引用")
    reassessed = submit("reassess", "记录影响复核")
    assert reassessed["disposition"] == "requires_revision"

    login("admin")
    assert not page.get_by_role("button", name="采纳决定", exact=True).is_visible()
    click("运行额度")
    fill("新启动次数额度", "20")
    assert submit("check-budget-set", "设置验证器额度")["limit"] == 20
    page.get_by_text("20 次", exact=True).wait_for()
    login("observer")
    assert not page.get_by_role("button", name="发布新版本", exact=True).is_visible()
    click("研究综合")
    page.get_by_text("综合论证", exact=True).first.wait_for()
    click("GitHub")
    page.get_by_text("当前项目尚无 GitHub 同步记录。", exact=False).wait_for()
    click("运行额度")
    page.get_by_text("20 次", exact=True).wait_for()
    assert not page.get_by_role("button", name="设置验证器额度", exact=True).is_visible()
    page.set_viewport_size({"width": 375, "height": 812})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    click("退出项目")
    assert not page.locator("#workspace").is_visible()
    assert page.evaluate("Object.keys(localStorage).length + Object.keys(sessionStorage).length") == 0
    return {"kind": "scripted-browser-demonstration", "project": "teaching", "roles": list(tokens),
            "subject": claim, "revision": revision, "review": review, "decision": decision,
            "report": checked["report"], "check": checked["outcome"],
            "adoption": index[decision]["data"]["decision"], "relationship": "shared_control",
            "download": downloaded.value.suggested_filename, "records_at_first_adoption": len(records),
            "modular_revision": modular, "synthesis_revision": synthesis_revision,
            "synthesis_claim": synthesis_claim, "withdrawal": withdrawn["decision"],
            "impact": withdrawn["impacts"][0], "reassessment": reassessed["reassessment"],
            "verifier_start_limit_after_change": 20, "observer_sees_write_controls": False,
            "files_verified": sorted(files), "viewport_no_horizontal_overflow": 375,
            "token_entries_in_web_storage_after_signout": 0}


def main():
    from playwright.sync_api import sync_playwright

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium", type=str, help="Explicit Chromium executable, otherwise use Playwright's")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory, sync_playwright() as playwright:
        base = Path(directory)
        state = base / "state"
        store.initialize(state, "教学社区")
        store.project_add(state, "teaching")
        tokens = {}
        for role in ("lead", "member", "reviewer", "integrator", "admin", "observer"):
            token_file = base / role
            store.grant(state, "teaching", role, role, token_file, 600)
            tokens[role] = token_file.read_text().strip()
        errors = []
        with local_service(state) as url:
            browser = playwright.chromium.launch(headless=True, executable_path=args.chromium,
                                                args=["--disable-dev-shm-usage", "--disable-gpu"])
            page = browser.new_page(accept_downloads=True)
            page.on("pageerror", lambda error: errors.append(str(error)))
            result = walkthrough(page, url, tokens)
            assert not errors, errors
            print(json.dumps({**result, "browser": browser.version, "uncaught_js_errors": errors}, indent=2))
            browser.close()


if __name__ == "__main__":
    main()
