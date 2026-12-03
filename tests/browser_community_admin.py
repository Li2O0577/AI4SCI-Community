"""Operate two projects, shared service grants and admission from an empty live deployment."""
import argparse
import re
from pathlib import Path
import tempfile
from playwright.sync_api import sync_playwright, expect
from research import community_admin, store
from scripts.demo import server


def exercise(browser, url, operator):
    page=browser.new_page()
    page.goto(url+"/community-admin")
    page.get_by_label("社区运维令牌").fill(operator)
    page.get_by_role("button",name="登录",exact=True).click()
    expect(page.get_by_role("heading",name="Cloud community")).to_be_visible()
    page.get_by_text("新建项目",exact=True).click()
    for project in ("records","streams"):
        page.get_by_label("项目标识",exact=True).fill(project)
        page.get_by_label("首位项目管理员标识").fill("manager")
        page.get_by_role("button",name="建立项目并生成管理员凭据").click()
        expect(page.locator("#project")).to_have_value(project)
        handoff = page.locator("#credential")
        expect(handoff).to_contain_text(project)
        secret = re.search(r"[a-f0-9]{64}$", handoff.inner_text()).group()
        identity = page.request.post(f"{url}/v1/p/{project}/identity",
                                     headers={"Authorization": f"Bearer {secret}"}, data={})
        assert identity.ok
        who = identity.json()
        assert (who["project"], who["actor"], who["role"]) == (project, "manager", "admin")
        assert page.request.post(url + "/v1/community/overview",
                                 headers={"Authorization": f"Bearer {secret}"}, data={}).status == 403

    page.get_by_label("服务标识").fill("shared")
    page.get_by_label("总并发名额").fill("2")
    page.get_by_role("button",name="添加规则").click()
    page.get_by_label("规则标识").fill("instrument")
    page.get_by_label("版本",exact=True).fill("2")
    page.get_by_label("规则 SHA-256").fill("d"*64)
    page.get_by_label("输入格式（逗号分隔）").fill("csv,json")
    page.get_by_role("button",name="保存服务",exact=True).click()
    expect(page.locator("#catalog")).to_contain_text("shared")
    for project in ("streams","records"):
        page.get_by_label("当前项目").select_option(project)
        expect(page.locator("#members")).to_contain_text("manager")
        page.get_by_label("本项目执行身份").fill(project+"-verifier")
        page.get_by_role("button",name="保存授权").click()
        expect(page.locator("#grants")).to_contain_text(project+"-verifier")
    page.locator("#executor-monitor > summary").click()
    expect(page.locator("#monitor-services")).to_contain_text("records · 预留 0 / 1")
    expect(page.locator("#monitor-services")).to_contain_text("streams · 预留 0 / 1")
    expect(page.locator("#monitor-checks")).to_contain_text("没有验证检查")
    page.locator("#executor-monitor > summary").click()
    page.get_by_label("授权状态").select_option("false")
    page.get_by_role("button",name="保存授权").click()
    expect(page.locator("#grants")).to_contain_text("已撤销")
    page.get_by_label("当前项目").select_option("streams")
    expect(page.locator("#grants")).to_contain_text("已授权")
    page.get_by_text("项目成员与加入审批",exact=True).click()
    page.get_by_label("加入方式").select_option("public")
    page.get_by_role("button",name="保存加入方式").click()
    expect(page.locator("#status")).to_have_text("项目成员设置已保存。")
    page.get_by_text("配置变更记录",exact=True).click()
    expect(page.locator("#history")).to_contain_text("service-grant")
    page.get_by_role("button",name="退出管理").click()
    expect(page.get_by_label("社区运维令牌")).to_be_visible()
    page.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as root, sync_playwright() as pw:
        state=Path(root)/"state"
        store.initialize(state,"Cloud community")
        secret=Path(root)/"operator.token"
        community_admin.issue_operator(state,"operator",secret)
        browser=pw.chromium.launch(executable_path=args.chromium,args=["--disable-dev-shm-usage"])
        with server(state) as url:
            exercise(browser,url,secret.read_text().strip())
        browser.close()
        print("Multi-project community administration passed in Chromium.")
