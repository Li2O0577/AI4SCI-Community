"use strict";

const t = I18n.msg;
const main = document.getElementById("main");
const navigation = document.getElementById("navigation");
const project = location.pathname.split("/").filter(Boolean)[1] || "";
const projectPath = "/v1/topics/" + encodeURIComponent(project);
const pages = {
  home: t("专题主页", "Topic home"),
  map: t("研究路线", "Research map"),
  tasks: t("任务列表", "Task list"),
  activity: t("研究动态", "Research activity"),
  guide: t("参与说明", "Participation guide"),
};
const kinds = {
  counterexample: t("反例", "Counterexample"),
  modular_counterexample: t("模算术反例", "Modular counterexample"),
  proof: t("证明论证", "Proof"),
  reproduction: t("复现", "Reproduction"),
  review: t("审阅", "Review"),
  synthesis: t("综合", "Synthesis"),
  contribution: t("提交贡献", "Contribution"),
  research: t("研究", "Research"),
  publish: t("发布", "Publication"),
  revision: t("任务发布", "Task publication"),
  claim: t("成果提交", "Result submission"),
  report: t("机器报告", "Automated report"),
  decision: t("采纳决定", "Adoption decision"),
  attempt_event: t("尝试状态更新", "Attempt update"),
  task_state: t("协调状态更新", "Coordination update"),
  attempt: t("执行尝试", "Execution attempt"),
  reassessment: t("复核处置", "Reassessment"),
  objection_resolution: t("异议处置", "Objection resolution"),
};
const statuses = {
  published: t("已发布", "Published"),
  awaiting_validation: t("已提交 · 待公开验证", "Submitted · Awaiting published verification"),
  awaiting_review: t("已有验证 · 待公开审阅", "Verification recorded · Awaiting published review"),
  check_attention: t("验证需处理", "Verification needs attention"),
  awaiting_merge_observation: t("已采纳 · 待公开合入回执", "Adopted · Awaiting published merge receipt"),
  ready: t("开放", "Open"),
  closed: t("关闭", "Closed"),
  blocked: t("阻塞", "Blocked"),
  retired: t("已停用", "Retired"),
  running: t("进行中", "In progress"),
  released: t("已归还", "Returned"),
  expired: t("已过期", "Expired"),
  submitted: t("已提交", "Submitted"),
  completed: t("已完成", "Completed"),
  cancelled: t("已取消", "Cancelled"),
  queued: t("已排队", "Queued"),
  format_only: t("仅材料格式已核对", "File format checked"),
  pass: t("通过", "Passed"),
  fail: t("失败", "Failed"),
  skipped: t("跳过", "Skipped"),
  inconclusive: t("无法判断", "Inconclusive"),
  infra_error: t("执行环境故障", "Execution environment error"),
  support: t("支持", "Support"),
  revise: t("要求补件", "Changes requested"),
  oppose: t("反对", "Oppose"),
  proposed: t("尚未采纳", "Proposed"),
  adopted: t("已采纳", "Adopted"),
  rejected: t("拒绝", "Rejected"),
  deferred: t("暂缓", "Deferred"),
  adoption_retracted: t("采纳已撤回", "Adoption withdrawn"),
  needs_review: t("待复核", "Needs reassessment"),
  confirmed: t("已确认", "Confirmed"),
  planned: t("待同步", "Awaiting sync"),
  stale: t("版本已变化", "Version changed"),
  unknown: t("结果待对账", "Awaiting reconciliation"),
  merged: t("已合入", "Merged"),
  open: t("开放", "Open"),
  pending: t("待处理", "Pending"),
  sent: t("已发送", "Sent"),
  public: t("公开", "Public"),
  not_published: t("尚无公开的当前决定", "Current decision not published"),
  not_merged: t("尚未合入", "Not merged"),
  sending: t("发送中", "Sending"),
  manual: t("手工提交", "Manual submission"),
  independent: t("独立", "Independent"),
  shared_control: t("共享控制", "Shared control"),
};
const el = (tag, value, cls) => {
  const item = document.createElement(tag);
  if (value !== undefined && value !== null) I18n.text(item,value);
  if (cls) item.className = cls;
  return item;
};
function link(text, href, cls) {
  const a = el("a", text, cls);
  I18n.attr(a, "href", href);
  return a;
}
function route(type, id) {
  return "#" + type + (id ? "/" + encodeURIComponent(id) : "");
}
function workspace(revision) {
  const params = new URLSearchParams({project});
  if (revision) params.set("revision", revision);
  return "/#" + params;
}
function date(value) {
  if (!Number.isFinite(value)) return "";
  return I18n.date(value, {dateStyle:"medium", timeStyle:"short"});
}
function tagged(topic) {
  const line = el("div",undefined,"eyebrow");
  line.append(el("span",topic.project));
  if (topic.demo) line.append(el("span",t("演示专题", "Demo topic"),"demo"));
  return line;
}
function facts(entries) {
  const list = el("dl");
  for (const [name,value] of entries) {
    if (value === undefined || value === null || value === "") continue;
    const row = el("div",undefined,"fact");
    const dd = el("dd");
    I18n.append(dd,value);
    row.append(el("dt", name),dd); list.append(row);
  }
  return list;
}
function section(title, follow) {
  const box = el("section",undefined,"panel");
  const heading = el("div",undefined,"panel-title");
  heading.append(el("h2",title));
  if (follow) heading.append(follow);
  box.append(heading); return box;
}
function layout() {
  const columns = el("div",undefined,"columns");
  const body = el("div",undefined,"column"), side = el("div",undefined,"column");
  columns.append(body,side); return {columns,body,side};
}
function collection(items, render, empty) {
  const list = el("div");
  for (const item of items) list.append(render(item));
  if (!items.length) list.append(el("p",empty,"empty"));
  return list;
}
function ordered(items) {
  const list = el("ol");
  for(const item of items) list.append(el("li",item));
  return list;
}
function heading(title, description) {
  const head = el("header",undefined,"page-header");
  head.append(el("h1",title)); if (description) head.append(el("p",description,"literal"));
  return head;
}
function crumbs(topic) {
  const crumbs = el("div",undefined,"crumb");
  crumbs.append(link(t("专题目录", "Topic directory"),"/topics"),el("span","/"),link(topic.name,"#home"));
  if (topic.demo) crumbs.append(el("span",t("演示专题", "Demo topic"),"demo"));
  return crumbs;
}
function scopeBox(topic) {
  const aside = el("aside");
  aside.append(el("h2",t("专题信息", "About this topic")),facts([
    [t("维护者", "Maintainers"),I18n.join(topic.maintainers, "、", ", ")],[t("公开范围", "Publication scope"),topic.scope],
    [t("参与指南", "Participation guide"),link(topic.participation.version,"#guide")],
  ]));
  return aside;
}
function registry(items) {
  const contents = document.createDocumentFragment();
  contents.append(heading(t("科研专题目录", "Research topics")));
  const rows = el("div",undefined,"registry");
  for (const topic of items) {
    const card = el("article",undefined,"registry-card");
    const title = el("h2"), href = "/topics/"+encodeURIComponent(topic.project);
    title.append(link(topic.name,href));
    card.append(tagged(topic),title,el("p",topic.summary),link(t("查看专题", "View topic"),href)); rows.append(card);
  }
  if (!items.length) rows.append(el("p",t("当前没有公开专题。", "No topics have been published yet."),"empty"));
  contents.append(rows); return contents;
}
function indicator(availability) {
  if (!availability) return el("span",t("可领取性待查询", "Eligibility pending"),"pill");
  return el("span",availability.claimable ? t("可领取", "Available to claim") : t("暂不可领取", "Currently unavailable"),
            availability.claimable ? "pill go" : "pill hold");
}
function taskCard(task) {
  const article = el("article",undefined,"card");
  const title = el("h3"); title.append(link(task.title,route("task",task.id)));
  const meta = el("div",undefined,"pills meta");
  meta.append(indicator(task.claimability),el("span",kinds[task.kind] || task.kind),
              el("span",t("版本 {0}", "Version {0}", task.id.slice(0,8))));
  if(task.published_stage)meta.append(el("span",t("公开进展 · {0}", "Published progress · {0}", statuses[task.published_stage]||task.published_stage)));
  article.append(title,meta);
  const reasons = availabilityReasons(task.claimability);
  if (reasons.length) article.append(el("p",I18n.join(reasons, "；", "; "),"small"));
  return article;
}
function eventRow(item) {
  const row = el("article",undefined,"row"), h = el("h3");
  const href = item.claim ? route("result",item.claim) : item.revision ? route("task",item.revision) : null;
  const title = item.label || kinds[item.kind] || item.kind;
  I18n.append(h,href ? link(title,href) : title);
  row.append(h,el("p",I18n.join([kinds[item.kind] || item.kind,date(item.created)].filter(Boolean)),"meta")); return row;
}
function home(data) {
  const {topic} = data, page = document.createDocumentFragment(), hero = el("header",undefined,"hero");
  const actions = el("div",undefined,"actions");
  actions.append(link(t("查看研究任务", "Browse research tasks"),"#tasks","primary"),link(t("参与说明", "Participation guide"),"#guide","secondary"));
  const introduction=el("div",undefined,"intro");
  introduction.append(tagged(topic),el("h1",topic.name),el("p",topic.summary,"literal"),actions);
  const stats=el("dl",undefined,"hero-stats");
  for(const [label,number] of [[t("公开任务版本", "Published task versions"),data.counts.tasks],
      [t("当前可领取", "Available now"),data.tasks.filter(t=>t.claimability.claimable).length],[t("公开成果", "Published results"),data.counts.results]]){
    const metric=el("div"); metric.append(el("dt",label),el("dd",number)); stats.append(metric);
  }
  hero.append(introduction,stats);
  const {columns,body,side} = layout();
  const goals = section(t("研究目标", "Research goal")); goals.append(el("p",topic.goal,"literal"));
  const tasks = section(t("公开任务", "Public tasks"),link(t("查看全部（{0}）", "View all ({0})", data.counts.tasks),"#tasks"));
  tasks.append(collection(data.tasks.slice(0,4),taskCard,t("暂无已公开的任务版本。", "No task versions have been published yet.")));
  const roadmap = section(t("研究路线", "Research map"),link(t("查看依赖图", "View dependency graph"),"#map")); roadmap.append(ordered(topic.roadmap));
  const activity = section(t("近期动态", "Recent activity"),link(t("全部动态", "All activity"),"#activity"));
  activity.append(collection(data.activity.slice(0,4),eventRow,t("暂无已公开动态。", "No activity has been published yet.")));
  const collaboration=data.community||{};
  for(const p of collaboration.problems||[]){
    roadmap.append(el("h3",I18n.join([p.title, {partial:t("局部进展", "Partial progress"),resolved:t("已确认解决", "Resolved"),needs_review:t("待复核", "Needs reassessment"),reopened:t("重新开放", "Reopened") }[p.state]||p.state])),
      el("p",p.summary),el("p",t("剩余缺口 · {0}", "Open questions · {0}", p.gaps.length ? I18n.join(p.gaps, "；", "; ") : t("无", "None"))));
  }
  if(collaboration.discussions?.length){
    const notes=section(t("公开讨论与经验", "Public discussions and research notes"));
    for(const d of collaboration.discussions)notes.append(el("h3",d.title),el("p",d.text));
    side.append(notes);
  }
  const adopted=section(t("已采纳成果与贡献", "Adopted results and contributions"));
  adopted.append(collection(data.adopted_results||[], item=>{
    const row=el("article",undefined,"row"), title=el("h3");
    title.append(link(item.statement,route("result",item.id))); row.append(title);
    if(item.contributors.length) row.append(el("p",I18n.join(item.contributors, "、", ", "),"meta"));
    return row;
  },t("暂无已公开的当前采纳成果。", "No currently adopted results have been published.")));
  body.append(goals,tasks,roadmap,adopted); side.append(scopeBox(topic),activity);
  page.append(hero,columns); return page;
}
function taskList(data) {
  const group = el("div"), filters = el("div",undefined,"task-filters");
  group.append(heading(t("任务列表", "Task list"),t("公开任务版本 {0} 项", "Published task versions: {0}", data.counts.tasks)),filters);
  function field(title, control) {
    const label = el("label",title); I18n.attr(control,"aria-label",title);
    label.append(control); filters.append(label); return control;
  }
  function options(title, all, values, labels) {
    const select = field(title,el("select"));
    for(const [value,name] of [["",all],...values.map(key=>[key,labels[key]||key])]) {
      const opt=el("option",name); opt.value=value; select.append(opt);
    }
    return select;
  }
  const query=field(t("搜索任务", "Search tasks"),el("input")); query.type="search"; query.maxLength=240;
  const kindsInUse=[...new Set(data.tasks.map(task=>task.kind))].sort();
  const stages=[...new Set(data.tasks.map(task=>task.published_stage).filter(Boolean))].sort();
  const kind=options(t("任务类型", "Task type"),t("全部类型", "All types"),kindsInUse,kinds);
  const stage=options(t("公开进展", "Published progress"),t("全部进展", "All stages"),stages,statuses);
  const ready=options(t("领取状态", "Availability"),t("全部任务", "All tasks"),["yes","no"],{yes:t("可领取", "Available to claim"),no:t("暂不可领取", "Currently unavailable")});
  const count=el("p",undefined,"small"), cards=el("div"), more=el("button",t("显示更多任务", "Show more tasks"),"save-file");
  count.setAttribute("role","status"); more.type="button";
  group.append(count,cards,more);
  let matched=[], offset=0;
  function showPage() {
    const page=matched.slice(offset,offset+20);
    cards.append(...page.map(taskCard)); offset+=page.length;
    more.hidden=offset>=matched.length;
    I18n.text(count, matched.length ? t("已显示 {0} / {1} 项", "Showing {0} of {1}", offset, matched.length) : t("没有符合条件的公开任务。", "No public tasks match these filters."));
  }
  function filter() {
    const term=query.value.trim().toLocaleLowerCase();
    matched=data.tasks.filter(task=> (!kind.value||task.kind===kind.value) &&
      (!stage.value||task.published_stage===stage.value) &&
      (!ready.value||task.claimability.claimable===(ready.value==="yes")) &&
      [task.title,task.task,kinds[task.kind]||task.kind].join(" ").toLocaleLowerCase().includes(term));
    cards.replaceChildren(); offset=0; showPage();
  }
  more.onclick=showPage; query.oninput=filter;
  for(const select of [kind,stage,ready])select.onchange=filter;
  filter(); return group;
}
function experience(item) {
  const row = el("article",undefined,"row"), title = el("h3");
  const label = kinds[item.kind] || item.kind;
  I18n.append(title, item.claim ? link(label,route("result",item.claim)) : label);
  row.append(title);
  if (item.label && item.label !== item.kind) row.append(el("p",item.label));
  const provenance = [item.author];
  if (item.owner && item.owner !== item.author) provenance.push(t("责任人 {0}", "Responsible member: {0}", item.owner));
  provenance.push(date(item.created)); row.append(el("p",I18n.join(provenance.filter(Boolean)),"meta"));
  return row;
}
function taskView(task) {
  const page = document.createDocumentFragment(), {columns,body,side} = layout();
  const contract = section(t("交付与验收", "Deliverables and acceptance"));
  contract.append(facts([[t("交付物", "Deliverables"),I18n.join(task.outputs, "、", ", ")],[t("验收要求", "Acceptance criteria"),task.acceptance],
                          [t("验证方法", "Verification method"),task.method],[t("固定版本", "Pinned version"),el("code",task.id,"mono")],[t("合同摘要", "Contract digest"),el("code",task.digest,"mono")],[t("任务类型", "Task type"),kinds[task.kind] || task.kind]]));
  const deps = section(t("输入与必要依赖", "Inputs and prerequisites"));
  function inputRow(input) {
    const p = el("p",undefined,"row");
    if (input.claim) p.append(link(input.label,route("result",input.claim)));
    else if(input.revision) p.append(link(input.label,route("task",input.revision)));
    else p.append(document.createTextNode(input.label));
    return p;
  }
  deps.append(collection([...task.inputs,...task.dependencies],inputRow,t("暂无已公开输入或必要依赖。", "No inputs or prerequisites have been published.")));
  const results = section(t("成果与证据", "Results and evidence"));
  results.append(collection(task.results,item => {
    const row = el("article",undefined,"row"), title=el("h3");
    title.append(link(item.statement,route("result",item.id))); row.append(title);
    const files=el("span");
    (item.files||[]).forEach((file,index)=>{
      if(index) files.append(" · ");
      files.append(link(file,route("result",item.id)+"/file/"+encodeURIComponent(file)));
    });
    row.append(facts([[t("机器验证", "Automated verification"),statuses[item.outcome] || item.outcome],[t("检查摘要", "Check summary"),item.failure_reason],
      [t("人工审阅", "Human review"),statuses[item.verdict] || item.verdict],[t("审阅说明", "Review notes"),item.rationale],
      [t("可复用材料", "Reusable materials"),files.childNodes.length ? files : null]]));
    return row;
  },t("暂无已公开成果。", "No results have been published.")));
  const attempts = section(t("已有尝试", "Prior attempts"));
  attempts.append(collection(task.attempts, item => {
    const row = el("div",undefined,"row"); row.append(facts([
      [t("尝试", "Attempt"),el("code",item.id,"mono")],[t("执行状态", "Execution status"),statuses[item.status]||item.status],[t("记录时间", "Recorded"),date(item.created)],
      [t("说明", "Notes"),item.reason],[t("成果", "Result"),item.claim ? link(t("查看成果", "View result"),route("result",item.claim)) : null],
    ])); return row;
  },t("暂无已公开尝试。", "No attempts have been published.")));
  const credits = section(t("研究贡献", "Research contributions"));
  credits.append(collection(task.contributions, experience,t("暂无已公开的贡献记录。", "No contributions have been published.")));
  const eligibility = el("aside");
  eligibility.append(el("h2",t("任务领取", "Claim this task")),indicator(task.claimability),facts([
    [t("人工协调", "Coordination status"),statuses[task.coordination] || task.coordination],
    [t("可用槽位", "Available slots"),task.claimability?.available_slots],
    [t("总槽位", "Total slots"),task.resources.slots],[t("证据预留", "Reserved evidence space"),t("{0} 字节", "{0} bytes", task.resources.reserve_bytes)],
    [t("租约期限", "Lease duration"),t("{0} 秒", "{0} seconds", task.resources.lease_seconds)],
  ]));
  const reasons = availabilityReasons(task.claimability);
  if(reasons.length) {
    const notice=el("div",undefined,"notice");
    for(const [i,label] of reasons.entries()) {
      const line=el("p",label), r=task.claimability.reasons[i], claim=r.source_claim || r.claim;
      if(claim) line.append(" · ",link(t("上游成果", "Upstream result"),route("result",claim)));
      if(r.current_revision) line.append(" · ",link(t("查看当前版本", "View current version"),route("task",r.current_revision)));
      notice.append(line);
    }
    eligibility.append(notice);
  }
  const actions = el("div",undefined,"actions");
  actions.append(link(t("在工作台查看此版本", "Open this version in the workbench"),workspace(task.id),"primary"),link(t("参与说明", "Participation guide"),"#guide"));
  eligibility.append(actions);
  body.append(contract,deps,results,attempts,credits); side.append(eligibility);
  page.append(heading(task.title,task.statement),columns); return page;
}
function dispositionRows(title,items,render,empty) {
  const box = section(title);
  box.append(collection(items, item=>{
    const row=el("div",undefined,"row"); row.append(facts(render(item))); return row;
  },empty));
  return box;
}
function saveTextFile(file) {
  // Encode the approved string directly; preserve newlines, Unicode and the BOM if present.
  const bytes = typeof file.text==="string" ? new TextEncoder().encode(file.text) : Uint8Array.from(atob(file.base64),c=>c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type:"application/octet-stream"}));
  const anchor = document.createElement("a");
  anchor.href = url; anchor.download = file.name.split("/").pop();
  anchor.click(); setTimeout(()=>URL.revokeObjectURL(url),5000);
}
function resultView(result,topicData,selectedFile) {
  const page=document.createDocumentFragment(), {columns,body,side}=layout();
  const files = section(t("证据材料", "Evidence files"));
  files.append(collection(result.files,f=>{
    const row=el("article",undefined,"row"); row.tabIndex=-1;
    if(f.name===selectedFile) row.id="selected-evidence";
    row.append(el("h3",f.name),
      facts([[t("大小", "Size"),t("{0} 字节", "{0} bytes", f.size)],["SHA-256",el("code",f.sha256,"mono")]]));
    if(typeof f.text==="string"){
      const detail=el("details"); detail.open=f.name===selectedFile; detail.append(el("summary",t("阅读 {0}", "Read {0}", f.name)),el("pre",f.text)); row.append(detail);
    }
    if(typeof f.text==="string"||f.encoding==="base64"){
      const save=el("button",t("保存 {0}", "Save {0}", f.name),"save-file");
      save.type="button"; save.onclick=()=>saveTextFile(f); row.append(save);
    }
    return row;
  },t("暂无已授权公开的材料。", "No files have been approved for publication.")));
  const machine=dispositionRows(t("机器验证", "Automated verification"),result.machine,r=>[
    [t("检查结果", "Outcome"),statuses[r.outcome]||r.outcome],[t("方法", "Method"),r.method],[t("范围", "Scope"),r.scope],[t("限制", "Limitations"),r.limitations],
    [t("逐项检查", "Individual checks"),I18n.join((r.checks||[]).map(c=>I18n.join([statuses[c.outcome]||c.outcome,c.reason,c.scope].filter(Boolean))), "；", "; ")],
    [t("时间", "Time"),date(r.created)],[t("报告", "Report"),el("code",r.id,"mono")],
  ],t("暂无已公开报告。", "No reports have been published."));
  const reviews=dispositionRows(t("人工审阅", "Human review"),result.reviews,r=>[
    [t("意见", "Verdict"),statuses[r.verdict]||r.verdict],[t("独立性声明", "Independence statement"),statuses[r.independence_declaration]||r.independence_declaration],[t("范围", "Scope"),r.scope],[t("理由", "Rationale"),r.rationale],
    [t("时间", "Time"),date(r.created)],[t("审阅", "Review"),el("code",r.id,"mono")],
  ],t("暂无已公开审阅。", "No reviews have been published."));
  const decisions=dispositionRows(t("科研采纳", "Research adoption"),result.decisions,r=>[
    [t("历史决定", "Historical decision"),statuses[r.decision]||r.decision],[t("范围", "Scope"),r.scope],[t("理由", "Rationale"),r.rationale],[t("时间", "Time"),date(r.created)],
  ],t("暂无已公开决定。", "No decisions have been published."));
  decisions.insertBefore(el("p",t("当前状态 · {0}", "Current status · {0}", statuses[result.adoption]||result.adoption),"small"),decisions.lastChild);
  const github=section("GitHub");
  if(result.github.connected) {
    const binding=result.github;
    const observed={current:t("最近观察与固定版本一致", "Latest observation matches the pinned version"),stale:t("最近观察的版本已变化", "Observed version has changed"),unknown:t("未确认版本一致性", "Version match unconfirmed")};
    const merge=binding.freshness==="current" && binding.merge!=="unknown" ? statuses[binding.merge] : t("未确认", "Unconfirmed");
    const sync=result.machine.length===0 ? t("暂无已公开报告", "No published reports") :
      binding.sync==="unknown" ? t("尚无可确认的同步结果", "Sync result unconfirmed") : statuses[binding.sync] || binding.sync;
    github.append(facts([[t("固定 head SHA", "Pinned head SHA"),el("code",binding.head,"mono")],[t("版本观察", "Version observation"),observed[binding.freshness]],
      [t("观察时间", "Observed at"),binding.as_of>0 ? date(binding.as_of) : t("暂无观察时间", "No observation time recorded")],[t("报告同步", "Report sync"),sync],[t("对应 PR 合入状态", "PR merge status"),merge]]));
  } else if (!result.pr_observations?.length) github.append(el("p",t("暂无已公开的 GitHub 关联。", "No GitHub connection has been published."),"empty"));
  for (const observation of result.pr_observations || []) {
    const merged=observation.kind==="github_merge_receipt";
    github.append(el("h3",t("科研 PR #{0} · {1}", "Research PR #{0} · {1}", observation.pr, merged?t("合入观察", "Merge observation"):t("成果提交", "Result submission"))));
    const fields=[[t("提交 head SHA", "Submitted head SHA"),el("code",observation.head,"mono")],
      [t("目标 base SHA", "Target base SHA"),el("code",observation.base,"mono")],[t("观察时间", "Observed at"),date(observation.observed_at)]];
    if (merged) fields.push([t("观察到的 merge SHA", "Observed merge SHA"),el("code",observation.merge_sha,"mono")],
      [t("材料比对", "File comparison"),observation.comparison==="materials_matched"?t("一致", "Match"):t("存在差异", "Differences found")],
      [t("比对范围", "Comparison scope"),t("本次提交的文件和普通合并的双父提交", "Submitted files and the two parents of the merge commit")]);
    else fields.push([t("绑定范围", "Binding scope"),t("本次提交的文件与固定 head", "Submitted files and the pinned head")]);
    github.append(facts(fields));
  }
  const context=el("aside"); const task=topicData.tasks.find(t=>t.id===result.revision);
  context.append(el("h2",t("成果来源", "Result provenance")),facts([
    [t("任务版本", "Task version"),link(task?.title || result.revision,route("task",result.revision))],
    [t("主张版本", "Claim version"),el("code",result.id,"mono")],[t("任务合同", "Task contract"),kinds[result.kind]||result.kind],
    [t("范围", "Scope"),result.scope],[t("时间", "Time"),date(result.created)],
  ]));
  const credits=section(t("研究贡献", "Research contributions"));
  credits.append(collection(result.contributions,experience,t("暂无已公开贡献记录。", "No contributions have been published.")));
  body.append(files,machine,reviews,decisions,github); side.append(context,credits);
  page.append(heading(t("成果与证据", "Results and evidence"),result.statement),columns);return page;
}
function guide([documentation, english]) {
  if (documentation.project !== english.project || documentation.version !== english.version ||
      documentation.client.sha256 !== english.client.sha256 || documentation.instructions.length !== english.instructions.length) {
    throw I18n.error(t("参与指南已更新，请重新读取此页。", "The guide was updated. Reload this page to get the current version."));
  }
  // Treat the server-supplied strings as literal values, including any braces in commands or project names.
  const paired = (zh, en) => t("{0}", "{1}", zh, en);
  const group=el("div"), {columns,body,side}=layout();
  const steps=section(t("专题参与步骤", "How to participate")); steps.append(ordered(documentation.steps));
  const client=section(t("成员客户端", "Member client"));
  const release=documentation.client;
  const download=link(t("下载成员客户端", "Download member client"),release.url,"primary");
  download.download="ai4sci-member-"+release.version+".zip";
  client.append(facts([[t("客户端版本", "Client version"), release.version], [t("环境", "Runtime"), "Python "+release.python],
    [t("ZIP 字节数", "ZIP size in bytes"), release.size], ["SHA-256", el("code",release.sha256)]]),download);
  const manifest=el("details");
  manifest.append(el("summary",t("核对包内文件", "Verify the archive contents")));
  for(const file of release.files) manifest.append(el("p",t("{0} · {1} 字节", "{0} · {1} bytes", file.path, file.size)),el("code",file.sha256));
  client.append(manifest);
  const agent=section(t("交给自己的 Agent", "Use your own agent"));
  const prompt=t("社区地址 {0}\n{1}", "Community URL: {0}\n{1}", location.origin, paired(documentation.prompt, english.prompt));
  const copy=el("button",t("复制 Agent 提示词", "Copy agent prompt"),"save-file");
  const message=el("span",undefined,"small"); message.setAttribute("role","status");
  const promptText=el("pre",prompt);
  copy.type="button";
  copy.onclick=async()=>{
    try { await navigator.clipboard.writeText(String(prompt)); I18n.text(message,t("已复制", "Copied")); }
    catch {
      const range=document.createRange(); range.selectNodeContents(promptText);
      const selection=window.getSelection(); selection.removeAllRanges(); selection.addRange(range);
      I18n.text(message,t("已选中提示词，请使用系统复制命令", "Prompt selected. Use your system’s copy command."));
    }
  };
  agent.append(promptText,copy,message);
  const actions=el("div",undefined,"pills");
  actions.append(link(t("机器可读指南", "Machine-readable guide"),t("{0}/guide", "{0}/guide?lang=en", projectPath)),link(t("纯文本参与指南", "Plain-text guide"),t("{0}/guide.txt", "{0}/guide.txt?lang=en", projectPath)));
  agent.append(actions);
  const manual=section(t("从领取到修订", "From claiming a task to submitting a revision"));
  for (const [index, step] of documentation.instructions.entries()) {
    const translated=english.instructions[index];
    const part=el("details");
    part.append(el("summary",paired(step.title, translated.title)), el("p",paired(step.text, translated.text)),
                el("pre",paired(step.commands, translated.commands)));
    manual.append(part);
  }
  body.append(steps,manual);
  side.append(client,agent,link(t("申请加入专题", "Apply to join this topic"),workspace()+"&join=1","secondary"),link(t("打开成员工作台", "Open member workbench"),workspace(),"secondary"));
  group.append(heading(t("参与说明", "Participation guide"),t("指南版本 {0}", "Guide version {0}", documentation.version)),columns);
  return group;
}
function drawNav(current) {
  navigation.replaceChildren();
  if (!project) return;
  for(const [key,name] of Object.entries(pages)){
    const a=link(name,route(key)); if(key===current) a.setAttribute("aria-current","page");
    navigation.append(a);
  }
}
let pending;
async function read(path,signal) {
  let response;
  try {
    response=await fetch(path,{signal,credentials:"omit",redirect:"error",cache:"no-store"});
  } catch(error) {
    if (signal.aborted) throw error;
    throw I18n.error(t("无法连接专题服务，请检查网络后重试。", "Could not connect to the topic service. Check your connection and retry."));
  }
  if(!response.ok) {
    const message=response.status===404
      ? t("此内容未公开或不存在。", "This content is unavailable or has not been published.")
      : t("专题服务暂时不可用。", "The topic service is temporarily unavailable.");
    throw I18n.error(message);
  }
  try {
    return await response.json();
  } catch(error) {
    if (signal.aborted) throw error;
    throw I18n.error(t("未能读取完整的专题数据，请重新读取此页。", "Could not read the topic data. Retry this page."));
  }
}
async function render() {
  pending?.abort(); const request=new AbortController(); pending=request;
  main.setAttribute("aria-busy","true"); main.replaceChildren(el("p",t("正在读取专题…", "Loading topic…"),"empty"));
  const fragment=location.hash.slice(1);
  const [key="home",id,...extra]=fragment ? fragment.split("/") : [];
  drawNav(key==="task" || key==="result" ? "tasks" : key);
  document.getElementById("workbench").href=project ? workspace() : "/";
  try {
    if(!project){
      const data=await read("/v1/topics",request.signal);
      main.replaceChildren(registry(data.topics)); I18n.text(document.querySelector("title"),t("科研专题目录 · AI4SCI", "Research topics · AI4SCI"));
    } else {
      let selectedFile;
      if (key==="result" && extra.length===2 && extra[0]==="file" && extra[1]) selectedFile=decodeURIComponent(extra[1]);
      if((extra.length && !selectedFile) || (key==="task" || key==="result" ? !/^[0-9a-f]{32}$/.test(id || "") : id || !Object.hasOwn(pages,key))) {
        throw I18n.error(t("此内容未公开或不存在。", "This content is unavailable or has not been published."));
      }
      const detailPath=key==="task" ? "tasks" : key==="result" ? "results" : "";
      const [data,detail,researchDiagram]=await Promise.all([
        key==="guide" ? Promise.all([read(projectPath+"/guide",request.signal), read(projectPath+"/guide?lang=en",request.signal)]) : read(key==="map" ? projectPath+"/map" : projectPath,request.signal),
        detailPath ? read(projectPath+"/"+detailPath+"/"+id,request.signal) : Promise.resolve(null),
        key==="map" ? import("/research-map.js").then(module=>module.loadResearchDiagram()) : Promise.resolve(null)]);
      if (request.signal.aborted) return;
      let content;
      if(key==="home") content=home(data);
      if(key==="map"){
        const routes=data.community;
        content=el("div");
        content.append(heading(t("研究路线", "Research map"),data.topic.goal),researchDiagram({
          nodes:routes.nodes,premises:routes.scientific_links,materials:routes.material_links,problems:routes.problems,
          stages:new Map(routes.nodes.filter(n=>n.revision).map(n=>[n.revision,n.stage])),
          actions:{task:id=>link(t("查看公开任务", "View public task"),route("task",id)),result:(id,label)=>link(label,route("result",id))}
        }));
      }
      if(key==="tasks") content=taskList(data);
      if(key==="task") content=taskView(detail.task);
      if(key==="result") {
        if(selectedFile && !detail.result.files.some(f=>f.name===selectedFile)) throw I18n.error(t("此内容未公开或不存在。", "This content is unavailable or has not been published."));
        content=resultView(detail.result,data,selectedFile);
      }
      if(key==="guide") content=guide(data);
      if(key==="activity"){
        content=el("div");content.append(heading(t("研究动态", "Research activity")),
           collection(data.activity,eventRow,t("暂无已公开动态。", "No activity has been published yet.")));
      }
      const profile=key==="guide" ? data[0] : data.topic;
      document.documentElement.dataset.theme=profile.theme||"forest";
      main.replaceChildren(...(key==="home" ? [] : [crumbs(profile)]),content);
      const pageTitle = key==="task" ? detail.task.title : key==="result" ? t("成果与证据", "Results and evidence") : key==="home" ? profile.name : pages[key];
      I18n.text(document.querySelector("title"), key==="home" ? profile.name : I18n.join([pageTitle,profile.name]));
    }
    const selected=document.getElementById("selected-evidence");
    if (selected) { selected.focus({preventScroll:true}); selected.scrollIntoView(); }
    else { main.focus({preventScroll:true}); window.scrollTo(0,0); }
  } catch(error) {
    if(request.signal.aborted) return;
    const back=link(t("返回专题目录", "Back to research topics"),"/topics");
    const retry=el("button",t("重新读取此页", "Retry this page")); retry.type="button"; retry.onclick=render;
    main.replaceChildren(heading(t("无法查看此页", "Unable to load this page"),error.uiMessage || error.message),retry,back);
    I18n.text(document.querySelector("title"),t("无法查看此页 · AI4SCI", "Unable to load this page · AI4SCI"));
  } finally {
    if(!request.signal.aborted) main.setAttribute("aria-busy","false");
  }
}
window.addEventListener("hashchange",render);
render();
