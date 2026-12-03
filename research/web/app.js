"use strict";
const byId = (name) => document.getElementById(name);
const node = (tag, value, cls) => {
  const e = document.createElement(tag);
  if (value !== undefined) I18n.text(e, value);
  if (cls) e.className = cls;
  return e;
};
const button = (title, click, cls) => {
  const e = node("button",title,cls); e.type = "button"; e.onclick = click; return e;
};
const pretty = (data) => JSON.stringify(data, null, 2);
const pages = {
  people: I18n.msg("成员与身份", "Members and access"),
  tasks: I18n.msg("任务", "Tasks"),
  organization: I18n.msg("研究路线", "Research map"),
  coordination: I18n.msg("分派与资源", "Assignments and resources"),
  community: I18n.msg("研究讨论", "Research discussion"),
  member: I18n.msg("我的工作", "My work"),
  deliver: I18n.msg("领取与提交", "Claim and submit"),
  review: I18n.msg("验证与审阅", "Verification and review"),
  decisions: I18n.msg("采纳决定", "Adoption decisions"),
  history: I18n.msg("历史与导出", "History and export"),
  integration: I18n.msg("研究综合", "Research synthesis"),
  github: "GitHub",
  operations: I18n.msg("运行额度", "Resource limits"),
  publisher: I18n.msg("专题发布", "Topic publication"),
  configuration: I18n.msg("配置迁移", "Configuration transfer"),
};
let session = null;
let fields = {};

let view = 0;
function status(message, bad=false) {
  I18n.text(byId("status"), message);
  byId("status").classList.toggle("bad",bad);
}
async function workbenchFetch(url, options) {
  try {
    return await fetch(url,options);
  } catch (err) {
    if (!(err instanceof TypeError)) throw err;
    throw I18n.error(I18n.msg("无法连接社区服务，请检查网络后重试。", "Could not reach the community service. Check your connection and try again."));
  }
}
function responseError(response, data) {
  const code = data.error || response.status;
  const reason = data.message || I18n.msg("请求失败", "Request failed.");
  const label = response.status === 403
    ? I18n.msg("权限不足 · {0} · {1}", "Access denied · {0} · {1}",code,reason)
    : I18n.join([code,reason]);
  return Object.assign(I18n.error(label),{code:data.error,httpStatus:response.status});
}
async function api(action, body={}, key=crypto.randomUUID(), signal) {
  const s = session;
  if (!s) throw I18n.error(I18n.msg("请先进入项目", "Sign in to a project first."));
  const response = await workbenchFetch("/v1/p/"+encodeURIComponent(s.project)+"/"+action,{
    method:"POST", credentials:"omit", cache:"no-store", redirect:"error",
    headers:{"Authorization":"Bearer "+s.token,"Content-Type":"application/json","Idempotency-Key":key},
    body:JSON.stringify(body),signal
  });
  const data = await response.json();
  if (s !== session) throw I18n.error(I18n.msg("当前会话已退出", "This session has ended."));
  if(response.status===401 && data.error==="unauthorized"){
    leave();
    byId("connect").elements.project.value=s.project;
    status(I18n.msg("项目凭据已失效，请使用当前凭据重新登录。", "Your project credential is no longer valid. Sign in with a current credential."),true);
    throw I18n.error(I18n.msg("项目凭据已失效", "Project credential has expired."));
  }
  if (!response.ok) throw responseError(response,data);
  return data;
}
function details(label, value) {
  const d=node("details"); d.append(node("summary",label),node("pre",pretty(value))); return d;
}
function download(name, data) {
  const url=URL.createObjectURL(new Blob([pretty(data)],{type:"application/json"}));
  const a=node("a"); a.download=name; a.href=url; a.click(); setTimeout(()=>URL.revokeObjectURL(url),5000);
}
function formField([name,label,type,value="",choices]){
  const tag=type.startsWith("long") ? "textarea" : choices ? "select" : "input";
  const input=node(tag);
  if (choices) for(const choice of choices) {
    const [value, label] = Array.isArray(choice) ? choice : [choice, choice];
    const opt=node("option", label); opt.value=value; input.append(opt);
  }
  if(tag==="input") input.type=type==="number" ? "number" : "text";
  if(type.startsWith("multi")){
    input.multiple=true;
    for(const option of input.options)option.selected=value.includes(option.value);
  }else input.value=value;
  input.required=!type.endsWith("?"); input.autocomplete="off";
  input.name=name; I18n.attr(input,"aria-label",label);
  const wrap=node("label",label); wrap.append(input);
  return wrap;
}
function actionForm(title, spec, build, endpoint, after) {
  const group=node("section");
  group.append(node("h2",title));
  const form=node("form"); const controls={};
  for(const field of spec){
    const label=formField(field);
    form.append(label); controls[field[0]]=label.lastElementChild;
  }
  const go=node("button",title); go.type="submit"; form.append(go); group.append(form);
  const out=node("div"); group.append(out);
  let lastBody="", lastKey="";
  form.onsubmit=async (ev)=>{
    ev.preventDefault(); if (go.disabled) return;
    const here=view;
    try{
      go.disabled=true;
      const vals=Object.fromEntries(Object.entries(controls).map(([k,i])=>[k,i.multiple?[...i.selectedOptions].map(o=>o.value):i.value]));
      const body=build(vals); const encoded=JSON.stringify(body);
      if(encoded!==lastBody){lastBody=encoded;lastKey=crypto.randomUUID();}
      const data=await api(typeof endpoint==="function"?endpoint():endpoint,body,lastKey);
      if(here!==view) return;
      if(after) after(data);
      const result=details(I18n.msg("查看记录与标识", "View record and identifiers"),data); result.open=true;
      out.replaceChildren(result); status(I18n.msg("{0}已完成", "Completed: {0}",title));
    }catch(e){if(here===view)status(e.uiMessage || e.message,true);}
    finally{go.disabled=false;}
  };
  return group;
}
function tabs(entries) {
  const opts=byId("options"); opts.replaceChildren();
  const bar=node("div",undefined,"toolbar");
  for(const [name,render] of entries) bar.append(button(name,()=>{
    ++view; byId("content").replaceChildren(); status(""); render();
  },"secondary"));
  opts.append(bar);
}
function put(...elements){byId("content").append(...elements);}
function useRevision(id,kind){fields.revision=id;fields.selectedKind=kind;openPage("deliver");}
function showAdmission(admission) {
  const reasons = availabilityReasons(admission);
  const state = admission.claimable ? I18n.msg("可领取", "Available to claim") : I18n.msg("暂不可领取", "Currently unavailable");
  return node("p", reasons.length
    ? I18n.msg("当前可领取性 · {0} · {1}", "Availability · {0} · {1}",state,I18n.join(reasons,"；","; "))
    : I18n.msg("当前可领取性 · {0}", "Availability · {0}",state));
}
function readBundle(){
  put(actionForm(I18n.msg("查看固定任务包", "View pinned task bundle"),[["revision",I18n.msg("任务版本 ID", "Task version ID"),"text",fields.revision||""]],
    v=>v,"bundle",r=>{
      const b=button(I18n.msg("下载任务包", "Download task bundle"),()=>download("task-bundle.json",r),"secondary");
      byId("content").append(showAdmission(r.claimability),b);
    }));
}
function publishForm(){
  const form=actionForm(I18n.msg("发布任务版本", "Publish task version"),[
    ["task",I18n.msg("任务标识", "Task identifier"),"text"],["parent",I18n.msg("父版本 ID（首次发布留空）", "Parent version ID (leave blank for the first version)"),"text?"],
    ["title",I18n.msg("标题", "Title"),"text"],["statement",I18n.msg("研究命题", "Research statement"),"long"],
    ["acceptance",I18n.msg("验收要求", "Acceptance criteria"),"long"],["source",I18n.msg("固定 GitHub 来源 ID（可选）", "Pinned GitHub source ID (optional)"),"text?",fields.source||""]
  ],v=>({...v,kind:"counterexample",demo:true,source:v.source||null,parent:v.parent||null,required_claims:[]}),"publish",r=>{fields.revision=r.revision;});
  put(form);
  const statement=form.querySelector("[name=statement]");
  fetch("/templates/math",{cache:"no-store"}).then(response=>response.ok ? response.json() : null).then(template=>{
    if(template && statement.isConnected && !statement.value) statement.value=template.statement;
  }).catch(()=>{}); // This example is optional. The author can enter a statement directly.
}
async function taskList(){
  const here=view, form=node("form"), search=node("input"), available=node("input"), kind=node("select");
  const filter=node("label",I18n.msg("仅可领取", "Claimable only")), cards=node("div"), navigation=node("div",undefined,"toolbar");
  search.type="search";I18n.attr(search,"placeholder",I18n.msg("任务、领域、能力或工具", "Tasks, fields, skills or tools"));search.maxLength=240;
  I18n.attr(search,"aria-label",I18n.msg("检索任务", "Search tasks"));available.type="checkbox";filter.append(available);
  I18n.attr(kind,"aria-label",I18n.msg("任务类型", "Task type"));
  for(const [value,title] of [["",I18n.msg("全部类型", "All types")],
    ["research",I18n.msg("通用科研", "General research")],
    ["synthesis",I18n.msg("研究综合", "Research synthesis")],
    ["counterexample",I18n.msg("反例", "Counterexample")],
    ["modular_counterexample",I18n.msg("模运算反例", "Modular arithmetic counterexample")]]){
    const option=node("option",title);option.value=value;kind.append(option);
  }
  const submit=node("button",I18n.msg("检索任务", "Search tasks"));form.className="task-filters";form.append(search,kind,filter,submit);
  put(form,cards,navigation);
  const cursors=[null];let sequence=0,timer;
  async function load(reset=false){
    if(here!==view)return;
    if(reset)cursors.splice(1);
    const sequenceAtRequest=++sequence;
    cards.replaceChildren(node("p",I18n.msg("正在读取任务…", "Loading tasks…")));navigation.replaceChildren();
    try{
      const cursor=cursors.at(-1);
      const data=await api("task-search",{workbench:true,limit:20,query:search.value.trim(),
        kind:kind.value,claimable:available.checked,...(cursor?{cursor}:{})});
      if(here!==view||sequenceAtRequest!==sequence)return;
      cards.replaceChildren();
      for(const r of data.tasks){
        const summary=r.summary||{}, req=r.requirements||{}, coord=r.coordination;
        const card=node("article",undefined,"entry");
        const resources=Object.entries(req.resources||{}).map(([key,value])=>key+" × "+value);
        card.append(node("h3",summary.demo?I18n.msg("演示 · {0}", "Demo · {0}",r.title):r.title));
        if(summary.statement)card.append(node("p",summary.statement));
        card.append(facts([[I18n.msg("验收要求", "Acceptance criteria"),summary.acceptance],[I18n.msg("领域", "Field"),r.domain],
            [I18n.msg("难度", "Difficulty"),({introductory:I18n.msg("入门", "Introductory"),intermediate:I18n.msg("进阶", "Intermediate"),advanced:I18n.msg("高级", "Advanced")})[req.difficulty]],
            [I18n.msg("能力要求", "Required skills"),req.eligibility?.length ? I18n.join(req.eligibility,"、",", ") : undefined],
              [I18n.msg("所需工具", "Required tools"),req.tools?.length ? I18n.join(req.tools,"、",", ") : undefined],
            [I18n.msg("资源需求", "Resource requirements"),resources.length ? I18n.join(resources,"、",", ") : undefined],
            [I18n.msg("标签", "Tags"),r.tags?.length ? I18n.join(r.tags,"、",", ") : undefined]]),showAdmission(r.claimability));
        const states={ready:I18n.msg("开放", "Open"),blocked:I18n.msg("受阻", "Blocked"),closed:I18n.msg("关闭", "Closed"),retired:I18n.msg("停用", "Retired")};
        if(coord)card.append(node("p", coord.reason
          ? I18n.msg("任务协调状态 · {0} · {1}", "Task status · {0} · {1}",states[coord.state]||coord.state,coord.reason)
          : I18n.msg("任务协调状态 · {0}", "Task status · {0}",states[coord.state]||coord.state)));
        if(coord&&session.role==="lead"){
          const panel=node("details");panel.append(node("summary",I18n.msg("更改任务协调状态", "Change task status")),actionForm(I18n.msg("保存协调决定", "Save task status"),[
            ["state",I18n.msg("新状态", "New status"),"text","closed",Object.entries(states)],["reason",I18n.msg("决定理由", "Reasons for the decision"),"long"]
          ],v=>({...v,revision:r.revision,previous:coord.event}),"task-state",()=>openPage("tasks")));card.append(panel);
        }
        const actions=node("div",undefined,"toolbar");
        if(r.summary&&session.role==="member"&&r.claimability.claimable)actions.append(button(I18n.msg("领取此版本", "Claim this version"),()=>useRevision(r.revision,r.kind)));
        if(r.summary)actions.append(button(I18n.msg("查看讨论", "View discussion"),()=>openRecordDiscussion("revision",r.revision,r.title),"secondary"),
          button(I18n.msg("下载任务包", "Download task bundle"),async()=>{try{
            const bundle=await api("bundle",{revision:r.revision});if(here===view)download("task-"+r.revision+".json",bundle);
          }catch(e){if(here===view)status(e.uiMessage || e.message,true);}},"secondary"));
        if(r.summary)card.append(actions,taskMaterials(r.revision),taskProgress(r.revision));
        card.append(details(I18n.msg("版本与输入", "Version and inputs"),r));cards.append(card);
      }
      if(!data.tasks.length)cards.append(node("p",I18n.msg("没有符合条件的任务。", "No tasks match these filters.")));
      if(cursors.length>1)navigation.append(button(I18n.msg("上一页任务", "Previous tasks"),()=>{cursors.pop();load();},"secondary"));
      if(data.next_cursor)navigation.append(button(I18n.msg("下一页任务", "Next tasks"),()=>{cursors.push(data.next_cursor);load();},"secondary"));
    }catch(e){if(here===view&&sequenceAtRequest===sequence){
      cards.replaceChildren(node("p",e.uiMessage || e.message,"bad"),button(I18n.msg("重试读取任务", "Retry loading tasks"),()=>load(),"secondary"));
    }}
  }
  search.oninput=()=>{++sequence;clearTimeout(timer);timer=setTimeout(()=>load(true),250);};
  kind.onchange=available.onchange=()=>{clearTimeout(timer);load(true);};
  form.onsubmit=ev=>{ev.preventDefault();clearTimeout(timer);load(true);};
  await load();
}

function taskProgress(revision){
  const panel=node("details"), content=node("div");let loaded=false;
  panel.append(node("summary",I18n.msg("最近一次提交的科研进展", "Latest submission status")),content);
  panel.ontoggle=async()=>{
    if(!panel.open||loaded)return;
    loaded=true;content.replaceChildren(node("p",I18n.msg("正在读取成果记录…", "Loading submission records…")));
    try{
      const {items}=await api("queue",{revision,order:"desc",limit:1});
      const item=items[0];
      if(!item){content.replaceChildren(node("p",I18n.msg("此版本暂无已提交的成果。", "No work has been submitted for this version yet.")));return;}
      const stage=item.needs_review?I18n.msg("待复核", "Needs reassessment"):item.decision?(memberStates[item.disposition]||item.disposition):
        item.review?I18n.msg("等待整合决定", "Awaiting an integration decision"):item.report||item.manual_review?I18n.msg("待审阅", "Awaiting review"):I18n.msg("待验证", "Awaiting verification");
      content.replaceChildren(facts([[I18n.msg("成果", "Result"),item.statement_excerpt],[I18n.msg("贡献者", "Contributor"),item.author],[I18n.msg("进展", "Progress"),stage],
        [I18n.msg("验证", "Verification"),memberStates[item.outcome]||item.outcome]]));
      if(item.review)content.append(recordDetail(I18n.msg("查看审阅意见", "View review"),"review",item.review));
      if(item.decision)content.append(recordDetail(I18n.msg("查看采纳决定", "View adoption decision"),"decision",item.decision));
    }catch(e){loaded=false;content.replaceChildren(node("p",e.uiMessage || e.message,"bad"));}
  };
  return panel;
}

function taskMaterials(revision,attempt=null){
  const panel=node("details"), content=node("div");let loaded=false;
  panel.append(node("summary",I18n.msg("前置材料与交付要求", "Inputs and deliverables")),content);
  panel.ontoggle=async()=>{
    if(!panel.open||loaded)return;
    loaded=true;content.replaceChildren(node("p",I18n.msg("正在读取固定任务包…", "Loading the pinned task bundle…")));
    try{
      const [bundle,context]=await Promise.all([api("bundle",{revision}),
        attempt?api("task-context",{attempt}):Promise.resolve(null)]);
      content.replaceChildren();
      for(const output of bundle.data.contract?.outputs||[])content.append(node("p",
        I18n.msg("{0} · {1} · {2}", "{0} · {1} · {2}",output.required===false?I18n.msg("可选交付", "Optional output"):I18n.msg("必需交付", "Required output"),output.path,output.format)));
      let count=0;
      for(const material of bundle.input_materials||[]){
        for(const [name,entry] of Object.entries(material.files||{})){
          ++count;const save=button(I18n.msg("下载 {0}", "Download {0}",name),async()=>{
            save.disabled=true;
            try{
              if(typeof entry.text==="string" || typeof entry.base64==="string")saveArtifact(name,entry);
              else await downloadTaskMaterial(material.manifest,name,entry);
            }catch(e){status(e.uiMessage || e.message,true);}finally{save.disabled=false;}
          },"secondary");content.append(save);
        }
      }
      for(const edge of context?.execution?.prerequisites||[]){
        for(const file of edge.files||[]){
          count++;
          const save=button(I18n.msg("下载交接材料 {0}", "Download handoff file {0}",file.name),async()=>{
            save.disabled=true;
            try{await downloadTaskMaterial(edge.manifest,file.name,file,attempt);}
            catch(e){status(e.uiMessage || e.message,true);}finally{save.disabled=false;}
          },"secondary");content.append(save);
        }
      }
      if(!count)content.append(node("p",attempt?I18n.msg("此任务没有可下载的固定材料。", "There are no pinned files available to download for this task."):I18n.msg("此版本没有单独固定的材料文件。", "This version has no separately pinned files.")));
    }catch(e){loaded=false;content.replaceChildren(node("p",e.uiMessage || e.message,"bad"));}
  };
  return panel;
}

async function downloadTaskMaterial(manifest,name,entry,attempt=null){
  const bytes=new Uint8Array(entry.size);
  for(let offset=0;offset<bytes.length;){
    const part=attempt?await api("input-file",{manifest,name,offset,attempt}):
      await api("material-file",{manifest,name,offset,limit:Math.min(512*1024,bytes.length-offset)});
    const chunk=Uint8Array.from(atob(part.base64),c=>c.charCodeAt(0));
    if(part.offset!==offset||part.sha256!==entry.sha256||!chunk.length||chunk.length>bytes.length-offset)
      throw I18n.error(I18n.msg("下载片段与固定材料不匹配", "The downloaded chunk does not match the recorded file."));
    bytes.set(chunk,offset);offset+=chunk.length;
  }
  const digest=await byteDigest(bytes);
  if(digest!==entry.sha256)throw I18n.error(I18n.msg("下载内容的摘要与固定材料不一致", "The downloaded file does not match its recorded digest."));
  const url=URL.createObjectURL(new Blob([bytes]));const link=node("a");
  link.href=url;link.download=name.split("/").pop();link.click();setTimeout(()=>URL.revokeObjectURL(url),5000);
}

function claimForm(){
  put(actionForm(I18n.msg("领取执行槽", "Claim a work slot"),[["revision",I18n.msg("固定任务版本 ID", "Pinned task version ID"),"text",fields.revision||""]],
    v=>v,"claim",r=>{
      const kind=fields.revision===r.revision?fields.selectedKind:null;
      fields.ticket=r;fields.revisionLink=null;fields.revision=r.revision;
      put(button(I18n.msg("按验收要求提交成果", "Submit work against the acceptance criteria"),()=>openMemberUpload(r,kind)));
    }));
}
function submissionTicket(raw){
  const ticket=JSON.parse(raw);
  return ticket.attempt===fields.ticket?.attempt?{...ticket,...(fields.revisionLink||{})}:ticket;
}
function submitForm(){
  put(actionForm(I18n.msg("提交证据", "Submit evidence"),[
    ["ticket",I18n.msg("领取回执 JSON", "Claim receipt JSON"),"long",fields.ticket?pretty(fields.ticket):""],
    ["witness",I18n.msg("见证文件 witness.json", "Witness file (witness.json)"),"long"],["argument",I18n.msg("论证文件 argument.md", "Argument file (argument.md)"),"long"],
    ["statement",I18n.msg("提交的学术主张", "Research claim"),"long"],["scope",I18n.msg("主张的适用范围", "Scope of the claim"),"text"],
    ["ai_disclosure",I18n.msg("人工与 AI 参与说明", "Human and AI contributions"),"text"],
    ["contribution_kind",I18n.msg("贡献类型", "Contribution type"),"text","counterexample",[["counterexample",I18n.msg("反例", "Counterexample")],["reproduction",I18n.msg("复现", "Reproduction")]]]
  ],v=>({...submissionTicket(v.ticket),statement:v.statement,scope:v.scope,ai_disclosure:v.ai_disclosure,contribution_kind:v.contribution_kind,
    files:{"witness.json":v.witness,"argument.md":v.argument}}),"submit",r=>{fields.claim=r.claim;fields.ticket=null;fields.revisionLink=null;}));
}
function checkForm(){
  put(actionForm(I18n.msg("运行固定检查器", "Run pinned checker"),[["claim",I18n.msg("主张版本 ID", "Claim version ID"),"text",fields.claim||""]],v=>v,"check",
    r=>{fields.report=r.report;
      if(!r.report && r.job){
        const progress=node("div");
        const read=async()=>{try{
          const data=await api("check-status",{job:r.job});fields.report=data.report;
          progress.replaceChildren(node("p",I18n.msg("状态 · {0}", "Status · {0}",data.state)));
          for(const check of data.services||[]){
            const item=node("div");
            item.append(node("p",I18n.msg("{0} · {1} · {2}% · {3} · 尝试 {4}", "{0} · {1} · {2}% · {3} · Attempt {4}",
              check.name,check.state,check.progress,check.actor||I18n.msg("等待服务", "Waiting for a service"),check.attempt||1)));
            if(check.deadline)item.append(node("p",I18n.msg("截止 {0}", "Due {0}",I18n.date(check.deadline,{dateStyle:"medium",timeStyle:"medium"}))));
            if(check.log||check.reason)item.append(node("p",check.log||check.reason));
            const control=(label,action)=>button(label,async()=>{
              try{await api(action,{job:r.job,id:check.id});await read();}
              catch(e){status(e.uiMessage || e.message,true);}
            });
            if(data.reason==="awaiting_services"){
              if(check.cancel_available)item.append(control(I18n.msg("取消此项检查", "Cancel this check"),"validation-cancel"));
              if(check.retry_available)item.append(control(I18n.msg("重试此项检查", "Retry this check"),"validation-retry"));
            }
            progress.append(item);
          }
          progress.append(details(I18n.msg("服务、运行和诊断", "Services, runs and diagnostics"),data));
        }catch(e){status(e.uiMessage || e.message,true);}};
        put(button(I18n.msg("刷新验证进展", "Refresh verification status"),read));put(progress);read();
      }
    }));
}
function reviewForm(){
  put(actionForm(I18n.msg("保存审阅意见", "Save review"),[["claim",I18n.msg("主张版本 ID", "Claim version ID"),"text",fields.claim||""],
    ["report",I18n.msg("验证报告 ID", "Verification report ID"),"text?",fields.report||""],["verdict",I18n.msg("意见", "Verdict"),"text","support",["support","revise","oppose"]],
    ["scope",I18n.msg("实际审阅范围", "Scope of the review"),"long"],
      ["independence",I18n.msg("独立性声明", "Independence declaration"),"text","unknown",["unknown","shared_control","independent"]],
      ["relationship",I18n.msg("与贡献者的关系及独立性披露", "Relationship to the contributor and independence disclosure"),"text"],
    ["rationale",I18n.msg("判断依据", "Rationale"),"long"],["requested_changes",I18n.msg("具体补件要求", "Requested changes"),"long?"]],
    v=>{if(!v.requested_changes.trim())delete v.requested_changes;return v;},"review",r=>{fields.review=r.review;}));
}
function decideForm(){
  put(actionForm(I18n.msg("记录决定", "Record decision"),[["claim",I18n.msg("主张版本 ID", "Claim version ID"),"text",fields.claim||""],
    ["review",I18n.msg("审阅记录 ID", "Review record ID"),"text",fields.review||""],["decision",I18n.msg("决定", "Decision"),"text","deferred",["deferred","adopted","rejected"]],
    ["previous",I18n.msg("上一决定 ID（首次留空）", "Previous decision ID (leave blank for the first decision)"),"text?"],
      ["rationale",I18n.msg("决定理由", "Reasons for the decision"),"long"]],v=>({...v,previous:v.previous||null}),"decide"));
}
async function records(action,label,cursor){
  const here=view;
  try{
    const paged=action==="history" || action==="queue";
    const options=paged ? {limit:25,order:"desc"} : {};
    if(cursor)options.cursor=cursor;
    const data=await api(action,options); if(here!==view)return;
    if(renderPilotData(action,data))return;
    if(action==="export")put(button(I18n.msg("下载完整 JSON", "Download full JSON"),()=>download(session.project+"-research.json",data)));
    if(action==="queue"){
      if(!data.items.length)put(node("p",I18n.msg("暂无待检查的主张。", "There are no claims waiting to be checked.")));
      for(const item of data.items){
        const card=node("article",undefined,"entry");
        card.append(node("h3",item.statement_excerpt || I18n.msg("科研主张", "Research claim")),
          node("p",item.author+" · "+item.claim,"id"),
          node("p", item.revision_of
            ? I18n.msg("修订成果 · 检查 {0}　采纳 {1}", "Revision · Check: {0} · Adoption: {1}",item.outcome,item.disposition)
            : I18n.msg("检查 {0}　采纳 {1}", "Check: {0} · Adoption: {1}",item.outcome,item.disposition)),
          details(I18n.msg("记录与引用", "Records and references"),item));
        card.append(recordDetail(I18n.msg("主张与证据", "Claim and evidence"),"claim",item.claim));
        if(item.report)card.append(recordDetail(I18n.msg("查看检查报告", "View check report"),"report",item.report));
        if(item.review)card.append(recordDetail(I18n.msg("审阅意见与独立性", "Review and independence"),"review",item.review));
        if(item.decision)card.append(recordDetail(I18n.msg("查看采纳理由", "View adoption rationale"),"decision",item.decision));
        const route=(page,render)=>{fields.claim=item.claim;fields.report=item.report;fields.review=item.review;
          openPage(page); ++view;byId("content").replaceChildren(); render();};
        if(session.role==="reviewer")card.append(button(I18n.msg("检查此主张", "Check this claim"),()=>route("review",checkForm),"secondary"));
        if(session.role==="reviewer" && item.manual_review && !item.report)card.append(button(I18n.msg("直接人工审阅", "Review manually"),()=>route("review",reviewForm),"secondary"));
        if(session.role==="reviewer" && item.report)card.append(button(I18n.msg("审阅此报告", "Review this report"),()=>route("review",reviewForm),"secondary"));
        if(session.role==="integrator" && item.review)card.append(button(I18n.msg("处理决定", "Make a decision"),()=>route("decisions",decideForm),"secondary"));
        put(card);
      }
    }else if(Array.isArray(data.records)){
      for(const r of paged ? data.records : data.records.slice().reverse())put(details(I18n.msg("{0} · {1}", "{0} · {1}",r.kind||I18n.msg("记录", "Record"),r.id),r));
      if(!data.records.length)put(node("p",I18n.msg("当前项目暂无研究记录。", "No research records have been added to this project yet.")));
      if(action==="export")put(details(label,data));
    }else{const d=details(label,data); d.open=true; put(d);}
    if(paged && data.next_cursor){
      const older=button(I18n.msg("更早的记录", "Older records"),()=>{
        older.remove(); records(action,label,data.next_cursor);
      },"secondary");
      put(older);
    }
  }catch(e){if(here===view)status(e.uiMessage || e.message,true);}
}
function lines(value) {
  return value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
}
function synthesisTask(){
  put(actionForm(I18n.msg("发布人工综合任务", "Publish a synthesis task for contributors"),[
    ["task",I18n.msg("综合任务标识", "Synthesis task identifier"),"text"],["title",I18n.msg("综合任务标题", "Synthesis task title"),"text"],
    ["statement",I18n.msg("总问题与综合目标", "Research question and synthesis objective"),"long"],["acceptance",I18n.msg("综合验收条件", "Synthesis acceptance criteria"),"long"],
    ["claims",I18n.msg("必要的上游主张 ID（每行一个）", "Required upstream claim IDs (one per line)"),"long"],
    ["parent",I18n.msg("被修订的综合任务版本 ID（可选）", "Version ID of the synthesis task being revised (optional)"),"text?"]],
    v=>({task:v.task,title:v.title,statement:v.statement,acceptance:v.acceptance,
      kind:"synthesis",required_claims:lines(v.claims),parent:v.parent||null}),"publish",
    r=>{fields.revision=r.revision;}));
}
function synthesisSubmit(){
  put(actionForm(I18n.msg("提交综合论证", "Submit synthesis"),[
    ["ticket",I18n.msg("综合任务的领取回执 JSON", "Synthesis claim receipt JSON"),"long",fields.ticket?pretty(fields.ticket):""],
    ["argument",I18n.msg("综合报告 argument.md", "Synthesis report (argument.md)"),"long"],["statement",I18n.msg("综合主张", "Synthesis claim"),"long"],["scope",I18n.msg("适用范围", "Scope"),"text"],
    ["compatibility",I18n.msg("上下游定义、量词及条件的兼容性分析", "How the definitions, quantifiers and conditions fit together"),"long"],
    ["assumptions",I18n.msg("使用的假设（每行一项）", "Assumptions (one per line)"),"long?"],["gaps",I18n.msg("未解决的问题（每行一项）", "Open questions (one per line)"),"long?"],
    ["ai_disclosure",I18n.msg("人工与 AI 贡献披露", "Human and AI contribution disclosure"),"text"],
    ["contribution_kind",I18n.msg("贡献类型", "Contribution type"),"text","synthesis",[["synthesis",I18n.msg("综合", "Synthesis")],
      ["proof",I18n.msg("证明论证", "Proof")],
      ["reproduction",I18n.msg("复现", "Reproduction")]]]],
    v=>({...submissionTicket(v.ticket),statement:v.statement,scope:v.scope,ai_disclosure:v.ai_disclosure,
      contribution_kind:v.contribution_kind,compatibility:v.compatibility,
      assumptions:lines(v.assumptions),open_gaps:lines(v.gaps),
      files:{"argument.md":v.argument}}),"submit",r=>{fields.claim=r.claim;fields.ticket=null;fields.revisionLink=null;}));
}
function modularTask(){
  put(actionForm(I18n.msg("发布整数多项式反例任务", "Publish an integer polynomial counterexample task"),[
    ["task",I18n.msg("任务标识", "Task identifier"),"text"],["title",I18n.msg("任务标题", "Task title"),"text"],["acceptance",I18n.msg("验收条件", "Acceptance criteria"),"long"],
    ["coefficients",I18n.msg("多项式系数（从常数项起，以逗号分隔）", "Polynomial coefficients (comma-separated, constant term first)"),"text"],
    ["modulus",I18n.msg("模数（2 至 1000000）", "Modulus (2 to 1,000,000)"),"number"],["residue",I18n.msg("待反驳的余数", "Residue to disprove"),"number"],
    ["source",I18n.msg("固定 GitHub 来源 ID（可选）", "Pinned GitHub source ID (optional)"),"text?",fields.source||""],
    ["parent",I18n.msg("父版本 ID（可选）", "Parent version ID (optional)"),"text?"]],
    v=>({task:v.task,title:v.title,kind:"modular_counterexample",acceptance:v.acceptance,
      parent:v.parent||null,source:v.source||null,parameters:{
        coefficients:JSON.parse("["+v.coefficients+"]"),modulus:Number(v.modulus),residue:Number(v.residue)
      }}),"publish",r=>{fields.revision=r.revision;}));
}
function withdrawForm(){
  put(actionForm(I18n.msg("撤回采纳", "Withdraw adoption"),[["claim",I18n.msg("主张版本 ID", "Claim version ID"),"text"],["decision",I18n.msg("当前采纳决定 ID", "Current adoption decision ID"),"text"],
    ["rationale",I18n.msg("撤回的科学理由与边界", "Research rationale and scope of withdrawal"),"long"]],v=>v,"withdraw"));
}
function githubBind(){
  put(actionForm(I18n.msg("绑定已同步的 Issue 与 PR", "Link a synced issue and pull request"),[["repository_id",I18n.msg("仓库数值 ID", "Numeric repository ID"),"number"],
    ["issue",I18n.msg("Issue 编号", "Issue number"),"number"],["pr",I18n.msg("PR 编号", "PR number"),"number"]],
    v=>({repository_id:Number(v.repository_id),issue:Number(v.issue),pr:Number(v.pr)}),
    "github-bind",r=>{fields.source=r.source;}));
}
function githubProjection(){
  put(actionForm(I18n.msg("登记检查报告投影", "Register a check report projection"),[["report",I18n.msg("验证报告 ID", "Verification report ID"),"text",fields.report||""]],
    v=>v,"github-project-check"));
}
function releaseForm(){
  put(actionForm(I18n.msg("释放执行槽", "Return work slot"),[["ticket",I18n.msg("待释放任务的领取回执 JSON", "Claim receipt JSON for the task to return"),"long",fields.ticket?pretty(fields.ticket):""],
    ["reason",I18n.msg("释放原因", "Reason for returning"),"text"]],v=>({...JSON.parse(v.ticket),reason:v.reason}),"release"));
}
function openPage(page){
  ++view; status(""); I18n.text(byId("title"),pages[page]);
  const nav=byId("nav"); nav.replaceChildren();
  for(const [id,title] of Object.entries(pages)){
    if(id==="people" && !["admin","member","lead","integrator","reviewer","observer"].includes(session.role))continue;
    if(id==="member" && session.role!=="member")continue;
    if(id==="configuration" && session.role!=="admin")continue;
    if(id==="publisher" && session.role!=="admin")continue;
    if((id==="deliver" && session.role!=="member") || (id==="decisions" && session.role!=="integrator"))continue;
    const b=button(title,()=>openPage(id));if(id===page)b.setAttribute("aria-current","page");nav.append(b);
  }
  byId("content").replaceChildren(); byId("options").replaceChildren();
  const role=session.role;
  if(page==="configuration" && role==="admin")configurationDesk();
  if(page==="people")peopleDesk();
  if(page==="organization")planDesk();
  if(page==="coordination")coordinationDesk();
  if(page==="community"){
    tabs([[I18n.msg("讨论与失败经验", "Discussion and negative results"),()=>forumDesk()],[I18n.msg("成果检索", "Search results"),()=>resultDesk()]]);
    forumDesk();
  }
  if(page==="member")memberDesk();
  if(page==="tasks"){
    const entries=[[I18n.msg("任务版本", "Task versions"),taskList],[I18n.msg("查看任务包", "View task bundle"),readBundle]];
    if(role==="lead")entries.push([I18n.msg("通用合同与模板", "Task contracts and templates"),contractDesk],
      [I18n.msg("发布新版本", "Publish new version"),publishForm],
      [I18n.msg("多项式反例任务", "Polynomial counterexample task"),modularTask]);
    tabs(entries);taskList();
  }
  if(page==="deliver"){
    tabs([[I18n.msg("领取", "Claim"),claimForm],
      [I18n.msg("按合同上传", "Upload required files"),uploadContract],
      [I18n.msg("提交材料", "Submit materials"),submitForm],
      [I18n.msg("释放执行槽", "Return work slot"),releaseForm]]);
    claimForm();
  }
  if(page==="review"){
    const entries=[[I18n.msg("审阅队列", "Review queue"),()=>records("queue",I18n.msg("审阅队列", "Review queue"))]];
    if(role==="reviewer" || role==="member")entries.push([I18n.msg("运行检查", "Run check"),checkForm]);
    if(role==="reviewer")entries.push([I18n.msg("填写意见", "Write a review"),reviewForm]);
    tabs(entries);records("queue",I18n.msg("审阅队列", "Review queue"));
  }
  if(page==="decisions"){
    tabs([[I18n.msg("采纳、暂缓或拒绝", "Adopt, defer or reject"),decideForm],
      [I18n.msg("撤回", "Withdraw"),withdrawForm],
      [I18n.msg("撤回影响", "Effects of withdrawal"),()=>records("impacts",I18n.msg("撤回影响", "Effects of withdrawal"))]]);
    decideForm();
  }
  if(page==="integration"){
    const entries=[[I18n.msg("贡献台账", "Contribution ledger"),()=>records("ledger",I18n.msg("贡献台账", "Contribution ledger"))],
      [I18n.msg("待复核影响", "Impacts pending reassessment"),()=>records("impacts",I18n.msg("待复核影响", "Impacts pending reassessment"))]];
    if(role==="lead")entries.push([I18n.msg("发布综合任务", "Publish synthesis task"),synthesisTask]);
    if(role==="member")entries.push([I18n.msg("提交综合论证", "Submit synthesis"),synthesisSubmit]);
    tabs(entries);records("ledger",I18n.msg("贡献台账", "Contribution ledger"));
  }
  if(page==="github"){
    const entries=[[I18n.msg("同步状态", "Sync status"),()=>records("github-status",I18n.msg("GitHub 状态", "GitHub status"))]];
    if(role==="lead")entries.push([I18n.msg("关联 Issue 与 PR", "Link an issue and pull request"),githubBind]);
    if(role==="integrator")entries.push([I18n.msg("登记报告投影", "Register report projection"),githubProjection]);
    tabs(entries);records("github-status",I18n.msg("GitHub 状态", "GitHub status"));
  }
  if(page==="publisher" && role==="admin")openPublisher();
  if(page==="operations")showBudgets();
  if(page==="history"){tabs([[I18n.msg("历史记录", "History"),()=>records("history",I18n.msg("历史记录", "History"))],
    [I18n.msg("生成导出", "Create export"),()=>records("export",I18n.msg("完整研究记录与证据", "Full research records and evidence"))]]);records("history",I18n.msg("历史记录", "History"));}
}
function leave(){
  ++view;session=null;fields={};
  if(typeof clearJoin==="function")clearJoin();
  byId("workspace").hidden=true;byId("leave").hidden=true;byId("login").hidden=false;
  byId("nav").replaceChildren();byId("options").replaceChildren();byId("content").replaceChildren();
  I18n.text(byId("current"),"");byId("connect").reset(); status("");
}
const entry = new URLSearchParams(location.hash.slice(1));
const entryProject = entry.get("project") || "";
const entryRevision = entry.get("revision") || "";
if (/^[a-zA-Z0-9_.-]{1,128}$/.test(entryProject)) byId("connect").elements.project.value=entryProject;
byId("leave").onclick=leave;
byId("connect").onsubmit=async(ev)=>{
  ev.preventDefault();const form=ev.target;const btn=form.querySelector("button");
  const s={project:form.project.value.trim(),token:form.token.value.trim()};
  session=s;btn.disabled=true;
  try{
    const identity=await api("identity");
    if(session!==s)return;
    s.actor=identity.actor;s.role=identity.role;
    form.token.value="";byId("login").hidden=true;byId("workspace").hidden=false;byId("leave").hidden=false;
    I18n.text(byId("current"),identity.community+" / "+s.project+" · "+identity.actor+" ("+identity.role+")");openPage("tasks");
    if (entryProject===s.project && /^[0-9a-f]{32}$/.test(entryRevision)) {
      fields.revision=entryRevision; ++view; byId("content").replaceChildren(); readBundle();
    }
  }catch(e){if(session===s){session=null;status(e.uiMessage || e.message,true);}}finally{btn.disabled=false;}
};
