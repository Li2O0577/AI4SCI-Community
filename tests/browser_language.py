"""Switch language in a live scientific project, including existing forms and research records."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from research import community_admin, store
from research.client import call
from scripts.demo import server


def publish_fixture(url, tokens):
    def rpc(role, action, **body):
        return call(url, tokens[role], "pilot", action, body)

    # Each name is also a built-in Chinese UI label. They are authored data in this fixture.
    revision = rpc("lead", "publish", task="observations", title="任务列表", statement="研究路线",
                   acceptance="记录", contract={"outputs": [{"path": "note.txt", "format": "text"}]})["revision"]
    proposal = rpc("lead", "plan-propose", previous=None, key="question",
                   node={"type": "problem", "title": "研究路线"}, rationale="Initial question")
    plan = rpc("lead", "plan-decide", proposal=proposal["proposal"], decision="approve", rationale="Reviewed")
    rpc("admin", "topic-configure", name="社区管理", summary="任务列表", goal="研究路线", scope="试点",
        roadmap=["公开任务"], maintainers=["维护者"], participation={"version": "1", "steps": ["参与说明"]},
        visibility="public", demo=False, records=[revision, plan["plan"]], files={}, previous=None)
    return revision


def switch(page, language):
    picker = page.locator("select[data-language-select]")
    expect(picker).to_be_visible()
    picker.select_option(language)
    expect(page.locator("html")).to_have_attribute("lang", language)
    expect(picker).to_have_value(language)


def public_views(page, url):
    page.goto(url + "/topics")
    expect(page.locator("html")).to_have_attribute("lang", "zh-CN")
    expect(page.get_by_role("heading", name="科研专题目录")).to_be_visible()
    picker = page.locator("select[data-language-select]")
    expect(picker).to_have_accessible_name("Language / 语言")
    switch(page, "en")
    expect(page.get_by_role("heading", name="科研专题目录")).to_have_count(0)
    page.get_by_role("link", name="社区管理", exact=True).click()
    expect(page.locator("main h1")).to_have_text("社区管理")
    route = page.locator('#navigation a[href="#map"]')
    expect(route).to_have_text("Research map")
    route.click()
    search = page.get_by_role("searchbox", name="Find a research node")
    search.fill("研究路线")
    search.press("Enter")
    selected = page.locator('.map-node[data-key="question"]')
    expect(selected).to_have_attribute("aria-pressed", "true")
    switch(page, "zh-CN")
    expect(route).to_have_text("研究路线")
    expect(page.get_by_role("searchbox", name="查找研究节点")).to_have_value("研究路线")
    expect(page.locator(".map-detail h3")).to_have_text("研究路线")
    expect(selected).to_have_attribute("aria-pressed", "true")
    switch(page, "en")
    page.reload()
    expect(route).to_have_text("Research map")
    expect(page.locator("html")).to_have_attribute("lang", "en")
    page.locator('#navigation a[href="#guide"]').click()
    expect(page.get_by_text("Install and verify the client", exact=True)).to_be_visible()
    plain_text = page.get_by_role("link", name="Plain-text guide")
    expect(plain_text).to_have_attribute("href", "/v1/topics/pilot/guide.txt?lang=en")
    expect(page.locator("main li", has_text="参与说明")).to_be_visible()
    switch(page, "zh-CN")
    expect(page.get_by_text("安装与核对", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="纯文本参与指南")).to_have_attribute("href", "/v1/topics/pilot/guide.txt")
    switch(page, "en")


def member_view(page, url, token, revision):
    page.goto(url)
    expect(page.locator("html")).to_have_attribute("lang", "en")
    form = page.locator("#connect")
    form.locator("[name=project]").fill("pilot")
    form.locator("[name=token]").fill(token)
    form.get_by_role("button").click()
    expect(page.locator("#title")).to_have_text("Tasks")
    expect(page.locator("article h3")).to_have_text("任务列表")
    search = page.get_by_role("searchbox", name="Search tasks")
    search.fill("任务列表")
    search.focus()
    switch(page, "zh-CN")
    expect(page.locator("#title")).to_have_text("任务")
    search = page.get_by_role("searchbox", name="检索任务")
    expect(search).to_have_value("任务列表")
    expect(search).to_be_focused()
    # A second tab only changes the language preference. The active session and text cursor stay put.
    other = page.context.new_page()
    other.goto(url + "/topics")
    switch(other, "en")
    expect(page.locator("#title")).to_have_text("Tasks")
    expect(page.get_by_role("searchbox", name="Search tasks")).to_be_focused()
    other.close()
    page.get_by_role("button", name="Claim this version").click()
    expect(page.locator("input[name=revision]")).to_have_value(revision)
    with page.expect_response("**/claim") as response:
        page.get_by_role("button", name="Claim a work slot", exact=True).click()
    assert response.value.ok
    ticket = response.value.json()
    switch(page, "zh-CN")
    switch(page, "en")
    attempts = call(url, token, "pilot", "my-attempts", {"revision": revision, "active": True})["attempts"]
    assert [a["attempt"] for a in attempts] == [ticket["attempt"]]


def admin_view(page, url, operator):
    page.goto(url + "/community-admin")
    expect(page).to_have_title("Community administration")
    page.get_by_label("Community operator token").fill(operator)
    page.get_by_role("button", name="Sign in", exact=True).click()
    expect(page.locator("#community")).to_have_text("社区管理")
    expect(page.locator("#refresh")).to_be_enabled()
    page.get_by_text("Project members and applications", exact=True).click()
    admission = page.locator("#admission [name=mode]")
    admission.select_option("public")
    draft = page.locator("#service [name=id]")
    draft.fill("draft-for-later")
    switch(page, "zh-CN")
    expect(draft).to_have_value("draft-for-later")
    expect(admission).to_have_value("public")
    expect(admission.locator("option:checked")).to_have_text("开放申请")
    switch(page, "en")
    expect(admission.locator("option:checked")).to_have_text("Open for applications")
    with page.expect_response("**/membership-policy") as response:
        page.get_by_role("button", name="Save admission policy").click()
    assert response.value.ok and response.value.request.post_data_json["mode"] == "public"
    snapshot = page.request.post(url + "/v1/community/project-status",
                                 headers={"Authorization": "Bearer " + operator}, data={"project": "pilot"})
    assert snapshot.ok and snapshot.json()["membership"]["policy"]["mode"] == "public"
    monitor = page.locator("#executor-monitor")
    monitor.locator("summary").click()
    checks = monitor.locator("#monitor-checks")
    empty_message = "No validation checks match this filter."
    expect(checks).to_have_text(empty_message)
    switch(page, "zh-CN")
    expect(checks).to_contain_text("没有验证检查")
    expect(monitor).to_have_attribute("open", "")
    switch(page, "en")
    expect(checks).to_have_text(empty_message)
    expect(monitor.get_by_label("Validation check status")).to_have_value("all")


def restricted_storage(browser, url):
    # Browsers can deny both reads and writes to localStorage.
    with browser.new_context() as context:
        context.add_init_script("""Object.defineProperty(window, 'localStorage', {
            get() { throw new DOMException('Storage denied', 'SecurityError'); }
        })""")
        page = context.new_page()
        page.goto(url + "/community-admin")
        switch(page, "en")
        expect(page.get_by_label("Community operator token")).to_be_visible()
        page.reload()
        expect(page.get_by_label("社区运维令牌")).to_be_visible()
        expect(page.locator("html")).to_have_attribute("lang", "zh-CN")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    args = parser.parse_args()
    with TemporaryDirectory() as directory, sync_playwright() as pw:
        root = Path(directory)
        state = root / "state"
        store.initialize(state, "社区管理")
        store.project_add(state, "pilot")
        tokens = {}
        for role in ("admin", "member", "lead"):
            path = root / role
            store.grant(state, "pilot", role, role, path, 1800)
            tokens[role] = path.read_text().strip()
        community_admin.issue_operator(state, "operator", root / "operator")
        operator = (root / "operator").read_text().strip()
        with server(state) as url:
            revision = publish_fixture(url, tokens)
            with pw.chromium.launch(executable_path=args.chromium) as browser:
                context = browser.new_context(locale="en-US")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                public_views(page, url)
                member_view(page, url, tokens["member"], revision)
                admin_view(page, url, operator)
                storage = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
                assert operator not in storage and tokens["member"] not in storage
                assert not errors, errors
                context.close()
                restricted_storage(browser, url)
    print("Language switching preserved the research records, draft state, credentials and protocol values.")


if __name__ == "__main__":
    main()
