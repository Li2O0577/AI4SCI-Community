"""Three independent topics in one fresh deployment. All participants are simulated."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import secrets
import tempfile
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from research import exchange, store
from research.client import call
from scripts.demo import server
from tests.screenshot_evidence import capture


DOMAINS={
    "geometry":("数学证明研究","端点情形的证明核查","proof.md","markdown","A direct finite proof for the declared case."),
    "dynamics":("计算物理实验","振子采样能量漂移","trajectory.csv","csv","t,x,v\n0,1,0\n1,0,1\n"),
    "archives":("文献研究","对馆藏目录进行交叉核查","catalog.json","json",'{"sources":2}'),
}


def click(page,label):
    page.get_by_role("button",name=label,exact=True).click()


def submit(page,button,action):
    with page.expect_response(lambda r:r.url.endswith("/"+action) and r.request.method=="POST") as event:
        click(page,button)
    response=event.value
    assert response.ok,(action,response.status,response.text())
    return response.json()


def login(browser,url,project,token):
    page=browser.new_page()
    page.goto(url)
    page.get_by_label("项目标识",exact=True).fill(project)
    page.get_by_label("访问令牌",exact=True).fill(token)
    click(page,"打开工作台")
    expect(page.get_by_role("heading",name="任务",exact=True)).to_be_visible()
    return page


def make_node(lead,title,kind="problem",parent=None,task=None,material_source=None):
    lead.get_by_label("节点名称",exact=True).fill(title)
    lead.get_by_label("节点类别",exact=True).select_option(kind)
    if parent:
        lead.get_by_label("所属问题或路线",exact=True).select_option(label=parent)
    if task:
        lead.get_by_label("对应任务版本",exact=True).select_option(label=task)
    if material_source:
        upstream, filename = material_source
        lead.get_by_label("等待哪些任务完成",exact=True).select_option(label=upstream)
        lead.get_by_label(upstream+" · 交接条件",exact=True).select_option("adopted")
        lead.get_by_label(upstream+" · 允许下游下载的交付物",exact=True).select_option(filename)
    lead.get_by_label("提案理由",exact=True).fill("模拟专家划定研究范围")
    submit(lead,"提出拆分方案","plan-propose")
    lead.get_by_label("审批说明",exact=True).fill("任务和完成标准清楚")
    result=submit(lead,"处理拆分提案","plan-decide")
    expect(lead.locator(".research-tree").first).to_contain_text(title)
    return result["plan"]


def check_interactive_map(page, root, target):
    graph = page.get_by_role("group", name="交互式研究依赖图")
    expect(graph).to_be_visible()
    # A horizontal SVG path has a zero-height geometric box despite its visible stroke.
    assert graph.locator(".edge-hierarchy").first.evaluate("path => path.getTotalLength() > 0 && getComputedStyle(path).stroke !== 'none'")
    expect(graph.locator(".edge-material")).to_have_count(1)
    expect(graph.locator(".edge-premise")).to_have_count(1)
    graph.get_by_role("button", name=target, exact=True).press("Enter")
    panel = page.locator(".map-detail")
    expect(panel).to_contain_text("执行材料依赖 · 上游")
    expect(panel).to_contain_text("科学前提 · 上游")
    page.get_by_label("选择研究节点",exact=True).select_option(label=root)
    click(page, "折叠子节点")
    expect(graph.locator(".map-node")).to_have_count(1)
    click(page, "展开子节点")
    expect(graph.get_by_role("button", name=target, exact=True)).to_be_visible()
    click(page, "放大")
    expect(page.get_by_label("研究图缩放比例")).to_have_text("125%")
    click(page, "适应视图")


def add_integration_backlog(rpc):
    revision=rpc("lead","publish",task="independent-notes",title="独立核查记录",statement="登记一次核查",
                 acceptance="复核记录",contract={"outputs":[{"path":"note.txt","format":"text"}]})["revision"]
    for i in range(126):
        ticket=rpc("member","claim",revision=revision)
        claim=rpc("member","submit",**ticket,statement=f"核查记录 {i}",scope="一条记录",
                  ai_disclosure="模拟成员",files={"note.txt":str(i)})["claim"]
        if i < 25:
            review=rpc("reviewer","review",claim=claim,verdict="support",scope="一条记录",relationship="模拟身份",
                       rationale="复核当前记录",independence="shared_control")["review"]
            rpc("integrator","decide",claim=claim,review=review,decision="adopted",rationale="限于此条记录")


def exercise(browser,url,project,tokens, screenshots=None):
    def rpc(role,action,**body):
        return call(url,tokens[role],project,action,body)
    def public(path=""):
        with urlopen(url+"/v1/topics/"+project+path) as response:
            return json.load(response)
    name,title,filename,fmt,content=DOMAINS[project]
    contract={"domain":name,"outputs":[{"path":filename,"format":fmt}],"fields":{"locally_defined":"custom"}}
    if project=="archives":
        contract["storage"]="compressed"
        contract["outputs"][0]["schema"]={"type":"object","required":["sources"],"properties":{"sources":{"type":"integer"}}}
        contract["outputs"].append({"path":"catalog.bin","format":"binary"})
    if project=="dynamics":
        contract["checks"]=[{"id":"oscillator-energy","version":"1","artifact":filename}]
    lead=login(browser,url,project,tokens["lead"])
    click(lead,"通用合同与模板")
    template={"key":"study","title":title+"模板","schema":"research.template/v1","contract":contract}
    lead.get_by_label("模板文件内容",exact=True).fill(json.dumps(template,ensure_ascii=False))
    if project=="geometry":
        lead.get_by_label("任务合同 JSON",exact=True).fill(json.dumps(contract,ensure_ascii=False))
        lead.get_by_text("配置交付物与验证规则",exact=True).click()
        lead.get_by_label("研究领域",exact=True).fill(name)
        lead.get_by_label("交付文件名",exact=True).first.fill(filename)
        lead.get_by_label("文件格式",exact=True).first.select_option(fmt)
        lead.get_by_label("材料存储",exact=True).select_option("filesystem")
        lead.get_by_label("每次交付字节限额",exact=True).fill("3145728")
        lead.get_by_label("每次交付文件数限额",exact=True).fill("64")
        click(lead,"应用合同配置")
    tid=submit(lead,"保存或导入模板","template-save")["template"]
    if project=="geometry":
        saved=rpc("lead","template-export",template=tid)["contract"]
        assert (saved["storage"],saved["max_files"],saved["max_bytes"])==("filesystem",64,3145728)
        assert saved["domain"] == name and saved["fields"] == contract["fields"]
    click(lead,"通用合同与模板")
    lead.get_by_label("任务标识",exact=True).fill("field-study")
    lead.get_by_label("任务名称",exact=True).fill(title)
    lead.get_by_label("研究目标",exact=True).fill("按冻结的研究范围交付 "+title)
    lead.get_by_label("验收标准",exact=True).fill("核对材料的内容、范围与来源")
    lead.get_by_label("固定模板",exact=True).select_option(label=template["title"])
    revision=submit(lead,"发布通用研究任务","publish")["revision"]
    click(lead,"研究路线")
    root=name+"主问题"
    make_node(lead,root)
    make_node(lead,"可复核路线","route",root)
    plan=make_node(lead,title,"task","可复核路线",title)
    problem=next(k for k,n in rpc("lead","research-map")["nodes"].items() if n["type"]=="problem")
    claim_files={filename:content}
    binary={"encoding":"base64","base64":"AP+AAQ=="}
    if project=="archives":
        claim_files["catalog.bin"]=binary
    body={"statement":"完成 "+title,"scope":"仅限本次材料","ai_disclosure":"脚本模拟成员及模型，无外部科研参与者"}
    agent="member"
    if project=="dynamics":
        token=secrets.token_urlsafe(32)
        rpc("member","delegate",agent="assistant",ttl_seconds=300,token_sha256=hashlib.sha256(token.encode()).hexdigest(),
            scopes=["claim","submit","my-feedback","task-respond","discussion-post","knowledge-search"])
        tokens["assistant"]=token
        agent="assistant"
    offer=rpc("lead","task-offer",revision=revision,actor=agent,reason="资源匹配")
    if project=="archives":
        member=login(browser,url,project,tokens["member"])
        click(member,"分派与资源")
        submit(member,"回应指派 · "+title,"task-respond")
        for entry in contract["outputs"]:
            path=entry["path"]
            raw=content.encode() if path==filename else base64.b64decode(binary["base64"])
            member.get_by_label(path+" · "+entry["format"],exact=True).set_input_files(
                {"name":path,"mimeType":"application/octet-stream","buffer":raw})
        for label,field in (("成果摘要","statement"),("适用范围","scope"),("参与人与工具分工","ai_disclosure")):
            member.get_by_label(label,exact=True).fill(body[field])
        result=submit(member,"封存并提交成果","submit")
        member.close()
    else:
        ticket=rpc(agent,"task-respond",offer=offer["offer"],answer="accept")["ticket"]
        if project=="dynamics":
            initial=rpc(agent,"submit",**ticket,files={filename:"t,x,v\n0,1,0\n1,0,2\n"},**body)
            failed=rpc("reviewer","check",claim=initial["claim"])
            assert failed["outcome"]=="fail"
            change=rpc("reviewer","review",claim=initial["claim"],report=failed["report"],scope="sample",
                       relationship="simulated",rationale="The drift exceeds the tolerance",verdict="revise")
            assert rpc(agent,"my-feedback",claim=initial["claim"])["review"]["review"]==change["review"]
            ticket=rpc(agent,"claim",revision=revision)
            body.update(revision_of=initial["claim"],responds_to=[change["review"]])
        result=rpc(agent,"submit",**ticket,files=claim_files,**body)
    claim=result["claim"]
    review_body=dict(claim=claim,scope="已检查当前材料",relationship="不同角色，由同一测试装置控制",
                     verdict="support",rationale="对照合同核查材料",independence="shared_control")
    if project=="dynamics":
        check=rpc("reviewer","check",claim=claim)
        assert check["outcome"]=="pass"
        review_body["report"]=check["report"]
    if project=="geometry":
        reviewer=login(browser,url,project,tokens["reviewer"])
        click(reviewer,"验证与审阅")
        click(reviewer,"直接人工审阅")
        for label,key in (("实际审阅范围","scope"),("与贡献者的关系及独立性披露","relationship"),("判断依据","rationale")):
            reviewer.get_by_label(label,exact=True).fill(review_body[key])
        review=submit(reviewer,"保存审阅意见","review")["review"]
        reviewer.close()
    else:
        review=rpc("reviewer","review",**review_body)["review"]
    report=rpc("reviewer","record",kind="review",id=review)["data"]["report"]
    decision=rpc("integrator","decide",claim=claim,review=review,decision="adopted",rationale="接受固定范围")["decision"]
    assert rpc("lead","problem-status")["problems"][0]["state"]=="open"
    note=rpc(agent,"discussion-post",anchor={"kind":"revision","id":revision},category="negative",title="失败经验",
             text="记录已排除的办法和观察范围")["post"]
    derived=rpc("lead","discussion-derive",post=note,kind="revision",spec={"task":"followup","title":"后续核查",
                "statement":"复核失败记录","acceptance":"说明局限","template":tid,"required_claims":[claim]})["target"]
    assert rpc("lead","knowledge-search",category="negative",subject=derived)["items"][0]["id"]==note
    downstream={}
    if project=="dynamics":
        click(lead,"研究路线")
        plan = make_node(lead, "另一成员的复核", "task", root, "后续核查", material_source=(title, filename))
        check_interactive_map(lead, root, "另一成员的复核")
        lead.get_by_label("选择研究节点",exact=True).select_option(label="另一成员的复核")
        click(lead, "修改此节点")
        expect(lead.get_by_label("节点名称",exact=True)).to_have_value("另一成员的复核")
        expect(lead.get_by_label("稳定标识",exact=True)).not_to_be_editable()
        lead.get_by_label("所属问题或路线",exact=True).select_option(label="可复核路线")
        lead.get_by_label("提案理由",exact=True).fill("模拟审阅后调整所属研究路线")
        submit(lead,"提出修改","plan-propose")
        assert rpc("lead","research-map")["plan"] == plan
        lead.get_by_label("审批说明",exact=True).fill("保留已约定的交接和科学前提")
        plan = submit(lead,"处理拆分提案","plan-decide")["plan"]
        application=rpc("colleague","task-apply",revision=derived,reason="Independent resource provider")
        offer2=rpc("lead","task-offer",revision=derived,actor="colleague",application=application["application"],reason="Independent")
        second=rpc("colleague","task-respond",offer=offer2["offer"],answer="accept")["ticket"]
        studied=rpc("colleague","task-context",attempt=second["attempt"])
        assert studied["execution"]["prerequisites"][0]["submission"]==claim
        assert studied["scientific_premises"][0]["claim"]["id"]==claim
        transfer = studied["execution"]["prerequisites"][0]
        file = rpc("colleague", "input-file", attempt=second["attempt"], manifest=transfer["manifest"], name=filename)
        assert base64.b64decode(file["base64"]) == content.encode() and transfer["decision"] == decision
        assert file["sha256"] == hashlib.sha256(content.encode()).hexdigest()
        confirmation=rpc("colleague","submit",**second,files=claim_files,statement="Independent sample verification",
                         scope="two samples",ai_disclosure="simulated separate member")
        downstream={"input_file_sha256":file["sha256"],"input_manifest":transfer["manifest"],"actor":"colleague","revision":derived,"claim":confirmation["claim"],"attempt":second["attempt"]}
    if project=="geometry":
        add_integration_backlog(rpc)
    editor=login(browser,url,project,tokens["integrator"])
    click(editor,"研究路线")
    editor.get_by_label("研究问题",exact=True).select_option(problem)
    picker=editor.get_by_label("采纳的来源",exact=True)
    editor.get_by_label("综合结论与依据",exact=True).fill("完成一个局部任务")
    if project=="geometry":
        expect(picker.locator("option")).to_have_count(25)
        newest=picker.select_option(index=0)[0]
        click(editor,"加载更多已采纳成果")
        expect(picker.locator("option")).to_have_count(26)
        expect(picker).to_have_values([newest])
        expect(editor.get_by_label("综合结论与依据",exact=True)).to_have_value("完成一个局部任务")
    picker.select_option(claim)
    editor.get_by_label("剩余缺口（每行一项）",exact=True).fill("仍需独立扩大样本")
    outcome=submit(editor,"整合研究成果","problem-integrate")["integration"]
    integrated=rpc("lead","record",kind="problem_integration",id=outcome)["data"]
    assert integrated["plan"]==plan and [s["claim"] for s in integrated["sources"]]==[claim]
    if project=="geometry":
        click(editor,"研究讨论")
        click(editor,"成果检索")
        card=editor.locator("article").filter(has=editor.get_by_role("heading",name="核查记录 125",exact=True))
        card.get_by_role("button",name="查看相关讨论").click()
        newest=rpc("lead","results-search",query="核查记录 125")["items"][0]["id"]
        expect(editor.get_by_label("关联研究对象",exact=True)).to_have_value("claim:"+newest)
        editor.get_by_label("讨论标题",exact=True).fill("关于这条核查记录")
        editor.get_by_label("讨论内容",exact=True).fill("请核对本次记录的范围。")
        discussion=submit(editor,"发表讨论","discussion-post")["post"]
        saved=rpc("lead","record",kind="discussion",id=discussion)["data"]
        assert saved["anchor"]=={"kind":"claim","id":newest}
    editor.close()
    if downstream and screenshots:
        click(lead, "研究路线")
        lead.get_by_label("选择研究节点").select_option(label=root)
        lead.locator(".map-viewport").scroll_into_view_if_needed()
        capture(lead, screenshots, "research-route-workbench", tokens.values())
    selected=[revision,result["manifest"],result["contribution"],claim,review,report,decision,plan,note,outcome]
    publication=dict(name=name,summary="跨学科验收（模拟身份）",goal=title,scope="仅公开选择的材料",
        roadmap=["研究","复核"],maintainers=["模拟维护者"],participation={"version":"1","steps":["阅读任务合同"]},
        visibility="public",demo=True,records=selected,files={result["manifest"]:list(claim_files)},previous=None)
    release=rpc("admin","topic-configure",**publication)["configuration"]
    homepage=public()
    assert homepage["counts"]=={"tasks":1,"results":1}
    assert homepage["community"]["problems"][0]["state"]=="partial"
    assert public("/results/"+claim)["result"]["adoption"]=="adopted"
    view=browser.new_page()
    view.goto(url+"/topics/"+project)
    expect(view.get_by_text("完成一个局部任务",exact=True)).to_be_visible()
    view.get_by_role("link",name="查看依赖图").click()
    view.get_by_label("筛选研究节点状态").select_option("partial")
    expect(view.locator(".map-node")).to_have_count(1)
    view.get_by_role("button",name=root,exact=True).click()
    expect(view.locator(".map-detail")).to_contain_text("仍需独立扩大样本")
    expect(view.get_by_role("link",name=body["statement"],exact=True)).to_have_attribute("href", "#result/"+claim)
    if downstream:
        assert not public("/map")["community"]["scientific_links"]
        assert derived not in json.dumps(homepage["community"])
        rpc("admin","topic-configure",**{**publication,"records":[*selected,derived],"previous":release})
        view.reload()
        check_interactive_map(view, root, "另一成员的复核")
        view.get_by_label("选择研究节点").select_option(label="另一成员的复核")
        expect(view.get_by_role("link",name="查看公开任务")).to_have_attribute("href", "#task/"+derived)
        expect(view.locator(".map-detail")).not_to_contain_text(filename)
        if screenshots:
            capture(view, screenshots, "research-route", tokens.values())
        view.set_viewport_size({"width":390,"height":844})
        expect(view.get_by_label("筛选研究节点状态")).to_be_visible()
        assert view.evaluate("document.documentElement.scrollWidth <= innerWidth")
        click(view, "放大")
        viewport=view.locator(".map-viewport")
        viewport.evaluate("el => el.scrollLeft = 0")
        pos=viewport.bounding_box()
        start=(pos["x"]+pos["width"]-30,pos["y"]+pos["height"]-15)
        view.mouse.move(*start)
        view.mouse.down()
        view.mouse.move(start[0]-110,start[1],steps=5)
        view.mouse.up()
        assert viewport.evaluate("el => el.scrollLeft") > 30
    view.close()
    if downstream:
        withdrawn=rpc("integrator","withdraw",claim=claim,decision=decision,rationale="Exercise upstream correction")
        assert rpc("lead","problem-status")["problems"][0]["state"]=="needs_review"
        assert not rpc("colleague","bundle",revision=derived)["claimability"]["claimable"]
        assert rpc("colleague","my-result",claim=downstream["claim"])["adoption"]["needs_review"]
        assert public()["community"]["problems"][0]["state"]=="needs_review"
        downstream["withdrawal"]=withdrawn["decision"]
        downstream["after_withdrawal"]="needs_review"
    data=rpc("lead","export")
    audit=exchange.inspect(data,True)
    lead.close()
    return {"topic":project,"domain":name,"template":tid,"plan":plan,"revision":revision,"claim":claim,
            "actor":agent,"report":report,"outcome":rpc("lead","record",kind="report",id=report)["data"]["aggregate_outcome"],
            "adoption":decision,"conclusion_at_publication":"partial","dependent_execution":downstream,"followup":derived,"negative_result":note,
            "public_counts":homepage["counts"],"files":list(claim_files),"exchange":audit["integrity"],
            "receipt_sha256":audit["receipt_sha256"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chromium")
    parser.add_argument("--evidence",type=Path)
    parser.add_argument("--screenshots", type=Path, help="Save the simulated, public research map from Chromium")
    args=parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temp,sync_playwright() as pw:
        root=Path(temp);state=root/"state"
        store.initialize(state,"Three-domain acceptance")
        tokens={}
        for project in DOMAINS:
            store.project_add(state,project)
            tokens[project]={}
            for role in ("admin","lead","member","reviewer","integrator","colleague"):
                path=root/(project+role)
                store.grant(state,project,role,"member" if role=="colleague" else role,path,1800)
                tokens[project][role]=path.read_text().strip()
        browser=pw.chromium.launch(executable_path=args.chromium,args=["--disable-dev-shm-usage"])
        with server(state) as url:
            rows=[exercise(browser,url,p,tokens[p],args.screenshots) for p in DOMAINS]
        with server(state) as url:
            with urlopen(url+"/v1/topics") as res:
                assert len(json.load(res)["topics"])==3
        evidence={"classification":"simulated participants; real browser, HTTP, SQLite, plugin and restart",
                  "chromium":browser.version,"restart_verified":True,"topics":rows}
        browser.close()
    rendered=json.dumps(evidence,indent=2,ensure_ascii=False)
    print(rendered)
    if args.evidence:
        args.evidence.write_text(rendered+"\n")


if __name__=="__main__":
    main()
