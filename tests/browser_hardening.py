"""Exercise late live HTTP responses, failed reads and a full-size approved map in Chromium."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright
from research import community_admin, configuration, organization, store
from research.client import call
from scripts.demo import server
from tests.browser_platform import click, login
from tests.screenshot_evidence import capture


def project_switch(browser, url, state, operator):
    page = browser.new_page()
    page.goto(url + "/community-admin")
    page.get_by_label("社区运维令牌").fill(operator)
    click(page, "登录")
    expect(page.locator("#members")).to_contain_text("lead")
    page.clock.install()
    project = page.get_by_label("当前项目")
    admission = page.get_by_label("加入方式")
    page.get_by_text("项目成员与加入审批", exact=True).click()
    # Retain a real older snapshot of A while A->B->A and an external write complete.
    held = []
    def delay(route):
        if route.request.post_data_json["project"] == "alpha" and not held:
            response=route.fetch()
            policy=response.json()["membership"]["policy"]
            assert response.ok and policy["mode"]!="public"
            held.append((route,response))
            community_admin.dispatch(state, operator, "membership-policy", {
                "project":"alpha", "mode":"public", "previous":policy["version"]}, store.uid())
        else:
            route.continue_()
    page.route("**/project-status", delay)
    project.select_option("beta")
    expect(page.locator("#members")).to_contain_text("beta-only")
    project.select_option("alpha")
    expect(page.locator("#members")).to_be_empty()
    expect(admission).to_be_disabled()
    page.clock.fast_forward(2600)
    expect(page.locator("#status")).to_contain_text("alpha 的状态读取较慢")
    expect(page.locator("#status")).to_contain_text("「刷新」")
    project.select_option("beta")
    expect(page.locator("#members")).to_contain_text("beta-only")
    project.select_option("alpha")
    expect(admission).to_have_value("public")
    assert len(held) == 1
    with page.expect_request_finished(lambda request: request == held[0][0].request):
        held[0][0].fulfill(response=held[0][1])
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    expect(admission).to_have_value("public",timeout=500)
    page.unroute("**/project-status", delay)
    page.route("**/project-status", lambda route: route.abort())
    project.select_option("beta")
    expect(page.locator("#status")).to_contain_text("请检查网络")
    expect(page.locator("#queue")).to_contain_text("刷新重试")
    expect(page.locator("#members")).not_to_contain_text("lead")
    expect(admission).to_be_disabled()
    expect(page.locator("#grant [name=actor]")).to_have_value("")
    expect(page.locator("#grant button")).to_be_disabled()
    page.unroute("**/project-status")
    stalled = []
    page.route("**/project-status", lambda route: stalled.append(route), times=1)
    with page.expect_request("**/project-status"):
        click(page, "刷新")
    page.clock.fast_forward(15100)
    expect(page.locator("#status")).to_contain_text("读取超时")
    expect(page.locator("#grant button")).to_be_disabled()
    stalled[0].abort()
    click(page, "刷新")
    expect(page.locator("#members")).to_contain_text("beta-only")
    expect(admission).to_be_enabled()
    page.get_by_text("新建项目",exact=True).click()
    create=page.locator("#create")
    def create_project(name):
        create.get_by_label("项目标识",exact=True).fill(name)
        create.get_by_label("首位项目管理员标识").fill("manager")
        create.get_by_role("button").click()
    def drop_committed(route):
        response=route.fetch()
        assert response.ok
        route.abort()
    page.route("**/project-create",drop_committed,times=1)
    create_project("lost")
    expect(page.locator("#status")).to_contain_text("操作结果尚未确认")
    create_project("other")
    expect(project).to_have_value("other")
    create_project("lost")
    expect(project).to_have_value("lost")
    receipt=page.locator("#credential").inner_text()
    credential=receipt.rsplit("：",1)[1]
    identity=call(url,credential,"lost","identity",{})
    assert (identity["project"],identity["actor"],identity["role"])==("lost","manager","admin")
    assert "lost" in receipt
    # The project selector is updated before refresh finishes reading members and history.
    # Rotate an idle session only after the whole creation handler confirms completion.
    expect(page.locator("#status")).to_have_text("项目已建立。")
    next_token=state.parent/"operator-new"
    community_admin.issue_operator(state,"operator",next_token)
    with page.expect_response("**/community/overview") as refreshed:
        click(page,"刷新")
    assert refreshed.value.status==403
    expect(page.get_by_label("社区运维令牌")).to_be_visible()
    expect(page.locator("#status")).to_contain_text("凭据已失效")
    expect(page.locator("#members")).to_be_empty()
    expect(page.locator("#credential")).to_be_empty()

    # Rotate the replacement while a real project read is in flight. Its own 403
    # must immediately clear the workspace without a second click on a hidden button.
    page.get_by_label("社区运维令牌").fill(next_token.read_text().strip())
    click(page,"登录")
    expect(page.locator("#status")).to_have_text("已连接。")
    def rotate_before_read(route):
        assert route.request.post_data_json["project"]=="beta"
        community_admin.issue_operator(state,"operator",state.parent/"operator-final")
        route.continue_()
    page.route("**/project-status",rotate_before_read,times=1)
    with page.expect_response("**/project-status") as switched:
        project.select_option("beta")
    assert switched.value.status==403
    expect(page.get_by_label("社区运维令牌")).to_be_visible()
    expect(page.locator("#status")).to_contain_text("凭据已失效")
    expect(page.locator("#members")).to_be_empty()
    page.close()


def large_map(browser, url, tokens, screenshots=None):
    # The configuration preflight and import validate the same node limit as expert approvals.
    count = organization.MAX_PLAN_NODES
    nodes = {"root": {"type":"problem", "title":"模拟研究问题"}}
    tasks = {}
    for i in range(1, count):
        key = f"leaf-{i}"
        nodes[key] = {"type":"route", "title":f"模拟候选路线 {i}", "parent":"root"}
        if 1 <= i <= 24:
            tasks[key] = {"title":f"模拟任务 {i:02}", "statement":"运行通用验收样例", "acceptance":"核对材料",
                          "question":"trial", "contract":{"outputs":[{"path":"result.txt","format":"text"}]}}
            nodes[key] = {"type":"task", "title":tasks[key]["title"], "task":key,
                          "parent":"leaf-25", "depends_on":[f"leaf-{i-1}"] if i>1 else []}
    nodes["leaf-25"]["title"]="观测"*145
    nodes["leaf-28"]["title"]="东组材料整理"
    for key, parent in (("leaf-26", "root"), ("leaf-27", "leaf-28"), ("leaf-29", "leaf-28")):
        nodes[key].update(title="模拟复核", parent=parent)
    package = {"format":configuration.FORMAT,"questions":{"trial":{"title":"模拟问题","scope":"本地",
               "success_criteria":"核对结果"}},"templates":{},"tasks":tasks,"nodes":nodes,"rules":[]}
    request = {"package":package,"bindings":{}}
    preview = call(url, tokens["admin"], "alpha", "config-preview", request)
    assert preview["ready"],preview
    call(url,tokens["admin"],"alpha","config-import",{**request,"digest":preview["digest"]})
    snapshot = call(url,tokens["lead"],"alpha","research-map",{})
    assert len(snapshot["nodes"]) == count
    page = login(browser,url,"alpha",tokens["lead"])
    page.set_viewport_size({"width":390,"height":780})
    page.route("**/research-map.css",lambda route:route.abort(),times=1)
    click(page,"研究路线")
    click(page,"重新读取研究路线")
    graph = page.get_by_role("group", name="交互式研究依赖图")
    expect(graph.locator(".map-node")).to_have_count(count)
    expect(graph.locator(".edge-hierarchy")).to_have_count(count-1)
    expect(graph.locator(".edge-material")).to_have_count(23)
    expect(page.locator("[name^=condition_]")).to_have_count(0)
    click(page,"适应视图")
    size = page.locator(".map-viewport").evaluate("""e => ({
        viewport:[e.clientWidth,e.clientHeight], content:[e.scrollWidth,e.scrollHeight],
        documentWidth:document.documentElement.scrollWidth, screen:window.innerWidth})""")
    assert all(b<=a+1 for a,b in zip(size["viewport"],size["content"])),size
    assert size["documentWidth"]==size["screen"],size
    chooser = page.get_by_label("选择研究节点", exact=True)
    # One diagram stop works for 512 nodes, including after a selection or redraw.
    root = graph.locator("[data-key=root]")
    click(page, "适应视图")
    page.keyboard.press("Tab")
    expect(root).to_be_focused()
    page.keyboard.press("End")
    last = graph.locator(".map-node:focus")
    last_key = last.get_attribute("data-key")
    expect(chooser).to_have_value(last_key)
    expect(page.locator(".map-detail h3")).to_have_text(nodes[last_key]["title"])
    assert page.locator(".map-tools output").inner_text() == "100%"
    page.keyboard.press("ArrowUp")
    expect(last).not_to_have_attribute("data-key", last_key)
    page.keyboard.press("ArrowDown")
    expect(last).to_have_attribute("data-key", last_key)
    page.keyboard.press("Home")
    expect(root).to_be_focused()
    page.keyboard.press("Tab")
    expect(page.get_by_role("button", name="折叠子节点")).to_be_focused()
    expect(graph.locator("[tabindex='0']")).to_have_count(1)
    chooser.select_option(f"leaf-{count-1}")
    expect(page.locator(".map-detail h3")).to_have_text(nodes[f"leaf-{count-1}"]["title"])
    chooser.select_option("root")
    click(page,"折叠子节点")
    expect(graph.locator(".map-node")).to_have_count(1)
    search = page.get_by_role("searchbox", name="查找研究节点")
    search.fill("模拟复核")
    choices = chooser.locator("option[value]:not([value=''])")
    expect(choices).to_have_count(3)
    labels = choices.all_text_contents()
    assert len(set(labels)) == len(labels) and any(nodes["root"]["title"] in label for label in labels), labels
    chooser.select_option("leaf-27")
    expect(graph.locator(".map-node")).to_have_count(count)
    expect(page.locator(".map-detail")).to_contain_text(nodes["leaf-28"]["title"])
    expect(graph.locator("[data-key=leaf-27]")).to_have_attribute("aria-pressed", "true")
    search.fill("不存在的模拟名称")
    expect(chooser.locator("option")).to_have_text("没有匹配的节点")
    search.fill(nodes["leaf-28"]["title"])
    expect(choices).to_have_count(3)
    search.fill(nodes["leaf-25"]["title"])
    expect(choices).to_have_count(25)
    search.fill(nodes["leaf-24"]["title"])
    search.press("Enter")
    expect(chooser).to_have_value("leaf-24")
    expect(page.locator(".map-detail h3")).to_have_text(nodes["leaf-24"]["title"])
    search.fill("")
    chooser.select_option("root")
    click(page,"折叠子节点")
    click(page,"展开子节点")
    expect(graph.locator(".map-node")).to_have_count(count)
    # Pinning survives the independent publication of a new head for the same task.
    old=snapshot["nodes"]["leaf-24"]["revision"]
    updated=call(url,tokens["lead"],"alpha","publish",{"task":"leaf-24","parent":old,"title":"模拟任务 24",
        "statement":"修订后的实验步骤","acceptance":"复核","contract":tasks["leaf-24"]["contract"]})["revision"]
    assert old!=updated
    click(page,"研究路线")
    page.get_by_label("选择研究节点",exact=True).select_option("leaf-24")
    click(page,"修改此节点")
    expect(page.get_by_label("对应任务版本",exact=True)).to_have_value(old)
    expect(page.locator("[name^=condition_]")).to_have_count(1)
    page.close()
    call(url,tokens["admin"],"alpha","topic-configure",{"name":"大型模拟专题","summary":"浏览器验收",
        "goal":"检查路线","scope":"合成记录","roadmap":["计划","核对"],"maintainers":["模拟维护者"],
        "participation":{"version":"1","steps":["选择公开任务"]},"visibility":"public","demo":True,
        "records":[snapshot["plan"],*(node["revision"] for node in snapshot["nodes"].values() if "revision" in node)],
        "files":{},"previous":None})
    public=browser.new_page(viewport={"width":390,"height":780})
    public.route("**/research-map.css",lambda route:route.abort(),times=1)
    public.goto(url+"/topics/alpha#map")
    click(public,"重新读取此页")
    # Public projection only shows the explicitly published revisions, including the historical pin.
    public_graph=public.get_by_role("group",name="交互式研究依赖图")
    expect(public_graph.locator(".map-node")).to_have_count(count)
    public.close()
    print(f"Approved map: {count} nodes, {count-1} hierarchy and 23 material edges; mobile fit {size}.")
    member_tasks(browser,url,tokens,snapshot["nodes"]["leaf-1"]["revision"],screenshots)


def member_tasks(browser,url,tokens,revision,screenshots=None):
    token=tokens["alpha-only"]
    context=browser.new_context(viewport={"width":390,"height":780})
    # A generic workspace can authenticate even when the optional example is offline.
    context.route("**/templates/math",lambda route:route.abort())
    page=login(context,url,"alpha",token)
    cards=page.locator("#content article")
    expect(cards).to_have_count(20)
    seen=set(cards.locator("h3").all_text_contents())
    click(page,"下一页任务")
    expect(cards).to_have_count(4)
    assert not seen.intersection(cards.locator("h3").all_text_contents())
    page.route("**/task-search",lambda route:route.abort(),times=1)
    click(page,"上一页任务")
    click(page,"重试读取任务")
    expect(cards).to_have_count(20)
    ticket=call(url,token,"alpha","claim",{"revision":revision})
    page.route("**/my-attempts",lambda route:route.abort(),times=1)
    click(page,"我的工作")
    click(page,"重新读取个人记录")
    expect(page.locator("#content")).to_contain_text("模拟任务 01")
    with page.expect_response(lambda response:response.url.endswith("/heartbeat")) as heartbeat:
        click(page,"续租")
    assert heartbeat.value.ok
    expect(page.get_by_role("button",name="继续提交成果")).to_be_visible()
    capture(page, screenshots, "member-workbench", tokens.values())
    page.get_by_text("归还任务",exact=True).click()
    page.get_by_label("归还原因",exact=True).fill("模拟成员已经结束本次工作")
    click(page,"确认归还")
    expect(page.locator("#content")).to_contain_text("已归还")
    row=call(url,token,"alpha","my-attempts",{"attempt":ticket["attempt"]})["attempts"][0]
    assert row["status"] in ("cancelled","released") and not row.get("ticket"),row["status"]
    call(url,tokens["admin"],"alpha","membership-revoke",{"actor":"alpha-only","previous_role":"member"})
    click(page,"任务")
    expect(page.get_by_label("访问令牌",exact=True)).to_be_visible()
    expect(page.locator("#status")).to_contain_text("凭据已失效")
    expect(page.locator("#content")).to_be_empty()
    context.close()


def monitor(browser,screenshots=None):
    from tests.test_validation_pool import ValidationPoolTest
    fixture=ValidationPoolTest()
    fixture.setUp()
    try:
        # The high-priority check remains eligible through several five-second browser polls.
        fixture.check(rules=("length",),priority=100)
        for _ in range(10):
            fixture.check()
        credential=fixture.root/"operator"
        community_admin.issue_operator(fixture.state,"operator",credential)
        page=browser.new_page()
        page.goto(fixture.url+"/community-admin")
        page.get_by_label("社区运维令牌").fill(credential.read_text().strip())
        click(page,"登录")
        # The catalogue is populated while the initial project and history reads are still pending.
        expect(page.locator("#work")).to_be_visible()
        expect(page.locator("#connect [name=token]")).to_have_value("")
        expect(page.locator("#catalog")).to_contain_text("north")
        secrets = [credential.read_text().strip(), *fixture.credentials.values()]
        capture(page, screenshots, "community-admin", secrets)
        page.locator("#executor-monitor > summary").click()
        cards=page.locator("#monitor-checks article")
        expect(cards).to_have_count(20)
        click(page,"下一页")
        expect(cards).to_have_count(1)
        click(page,"上一页")
        expect(cards).to_have_count(20)
        held=[]
        def hold_first(route):
            if held: route.continue_()
            else: held.append(route)
        page.route("**/validation-monitor",hold_first)
        page.get_by_label("验证检查状态").select_option("active")
        expect(page.get_by_role("button",name="下一页",include_hidden=True)).to_be_hidden()
        page.wait_for_function("document.querySelector('#executor-monitor [role=status]').textContent.includes('正在读取')")
        held[0].abort()
        expect(page.locator("#executor-monitor [role=status]")).to_contain_text("请检查网络。请点击「刷新运行状态」重试")
        page.unroute("**/validation-monitor",hold_first)
        # The next timer tick must recover the failed filter. It reads again from SQLite.
        ticket=fixture.poll("north","simulated-browser-job")
        expect(cards).to_have_count(1,timeout=9000)
        assert ticket["request"]["job"] in [c["job"] for c in fixture.http("reviewer","validation-monitor",group="active")["checks"]]
        expect(cards.first).to_contain_text(ticket["request"]["check"]["id"])
        capture(page, screenshots, "executor-monitor", secrets, section=page.locator("#executor-monitor"))
        # A request which never receives headers must not leave polling permanently busy.
        page.clock.install()
        stalled=[]
        page.route("**/validation-monitor",lambda route:stalled.append(route),times=1)
        with page.expect_request("**/validation-monitor"):
            click(page,"刷新运行状态")
        page.clock.fast_forward(2600)
        expect(page.locator("#executor-monitor [role=status]")).to_contain_text("可以点击「刷新运行状态」")
        page.clock.fast_forward(12500)
        expect(page.locator("#executor-monitor [role=status]")).to_contain_text("超时")
        stalled[0].abort()
        click(page,"刷新运行状态")
        expect(cards).to_have_count(1)
        page.close()
    finally:
        fixture.doCleanups()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    parser.add_argument("--screenshots",type=Path)
    parser.add_argument("--case",choices=("switch","map","monitor"))
    args=parser.parse_args()
    with TemporaryDirectory() as directory, sync_playwright() as pw:
        state=Path(directory)/"state"
        store.initialize(state,"Simulated acceptance")
        tokens={}
        for project in ("alpha","beta"):
            store.project_add(state,project)
            for actor,role in [("admin","admin"),("lead","lead"),(project+"-only","member")]:
                path=Path(directory)/(project+"-"+actor)
                store.grant(state,project,actor,role,path,1800)
                if project=="alpha": tokens[actor]=path.read_text().strip()
        credential=Path(directory)/"operator"
        community_admin.issue_operator(state,"operator",credential)
        with server(state) as url:
            browser=pw.chromium.launch(executable_path=args.chromium)
            try:
                if args.case in (None,"switch"): project_switch(browser,url,state,credential.read_text().strip())
                if args.case in (None,"map"): large_map(browser,url,tokens,args.screenshots)
                if args.case in (None,"monitor"): monitor(browser,args.screenshots)
            finally:
                browser.close()


if __name__=="__main__":
    main()
