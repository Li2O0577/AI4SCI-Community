"""Run a project-scoped external check and follow it from the reviewer's real browser."""
import argparse
import base64
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
import os

from playwright.sync_api import expect, sync_playwright

from research import client, jobs, store
from scripts.install_async_validator import install
from tests.browser_walkthrough import local_service


def exercise(browser, url, state, tokens, sha):
    page = browser.new_page()
    page.goto(url)
    page.get_by_label("项目标识",exact=True).fill("service-demo")
    page.get_by_label("访问令牌",exact=True).fill(tokens["lead"])
    page.get_by_role("button",name="打开工作台",exact=True).click()
    page.get_by_role("button",name="通用合同与模板",exact=True).click()
    page.get_by_text("配置交付物与验证规则",exact=True).click()
    page.get_by_label("交付文件名",exact=True).fill("observations.json")
    page.get_by_label("文件格式",exact=True).select_option("json")
    page.get_by_role("button",name="添加交付物",exact=True).click()
    page.get_by_label("交付文件名",exact=True).nth(1).fill("total.txt")
    page.get_by_label("领域验证器",exact=True).first.select_option(label="sample-total 1")
    page.get_by_label("外部服务可读取的其他交付文件（逗号分隔）",exact=True).first.fill("total.txt")
    page.get_by_role("button",name="应用合同配置",exact=True).click()
    form=page.locator("#content form").first
    for field,value in [("任务标识","service-sum"),("任务名称","模拟样本汇总"),("研究目标","核对样本和"),("验收标准","两个材料的值经验证机比对")]:
        form.get_by_label(field,exact=True).fill(value)
    with page.expect_response(lambda r:r.url.endswith("/publish")) as sent:
        form.get_by_role("button",name="发布通用研究任务",exact=True).click()
    assert sent.value.ok, sent.value.json()
    revision=sent.value.json()["revision"]
    def call(role,action,**body):
        return client.call(url,tokens[role],"service-demo",action,body)
    ticket=call("member","claim",revision=revision)
    claim=call("member","submit",**ticket,scope="样本",statement="样本和等于文件中的统计量",ai_disclosure="模拟角色",
               files={"observations.json":"[2,5,7]","total.txt":"14"})["claim"]
    page.get_by_role("button",name="退出项目",exact=True).click()
    page.get_by_label("项目标识",exact=True).fill("service-demo")
    page.get_by_label("访问令牌",exact=True).fill(tokens["reviewer"])
    page.get_by_role("button",name="打开工作台",exact=True).click()
    page.get_by_role("button",name="验证与审阅",exact=True).click()
    page.get_by_role("button",name="检查此主张",exact=True).click()
    with page.expect_response(lambda r:r.url.endswith("/check")) as sent:
        page.locator("#content form").get_by_role("button",name="运行固定检查器",exact=True).click()
    assert sent.value.ok, sent.value.json()
    job=sent.value.json()["job"]
    expect(page.get_by_text("状态 · running",exact=True)).to_be_visible()
    request=call("ci-lab","validation-take",provider="independent",run="sample-sum/1")
    assert set(request["request"]["files"]) == {"observations.json","total.txt"}
    binding={"id":request["request"]["id"],"request_sha256":request["request_sha256"],"run":"sample-sum/1"}
    # A separately authenticated trusted service recomputes the value from the actual bytes.
    def raw(name):
        return base64.b64decode(call("ci-lab","validation-file",**binding,path=name)["base64"])
    total=sum(json.loads(raw("observations.json")))
    call("ci-lab","validation-progress",**binding,percent=80,log="已按材料重算")
    call("ci-lab","validation-finish",**binding,result={"outcome":"pass" if total==int(raw("total.txt")) else "fail",
        "reason":str(total),"scope":"sample","limitations":"no inference","rule_sha256":sha})
    done=jobs.work_once(state,"service-demo",tokens["local-worker"])
    assert done["job"]==job and done["outcome"]=="pass"
    page.get_by_role("button",name="刷新验证进展",exact=True).click()
    expect(page.get_by_text("状态 · completed",exact=True)).to_be_visible()
    assert call("member","my-result",claim=claim)["adoption"]["status"]=="proposed"
    return {"project":"service-demo","revision":revision,"claim":claim,"job":job,"report":done["report"],
            "demonstration":True,"sum":total,"research_adoption":"proposed"}


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--chromium")
    args=ap.parse_args()
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as p:
        root=Path(temp)
        state=root/"state"
        store.initialize(state,"模拟外部服务浏览器验收")
        store.project_add(state,"service-demo")
        tokens={}
        for actor,role in [("member","member"),("lead","lead"),("reviewer","reviewer"),("ci-lab","verifier"),("local-worker","verifier")]:
            path=root/(actor+".token")
            store.grant(state,"service-demo",actor,role,path,600)
            tokens[actor]=path.read_text().strip()
        directory=root/"validators"
        sha=store.digest(Path(__file__).read_bytes())
        install(directory,"sample-total","1","independent","ci-lab",sha,60)
        with patch.dict(os.environ,AI4SCI_VALIDATORS=str(directory)), local_service(state) as url:
            browser=p.chromium.launch(executable_path=args.chromium)
            try:
                print(json.dumps(exercise(browser,url,state,tokens,sha)))
            finally:
                browser.close()


if __name__ == "__main__":
    main()
