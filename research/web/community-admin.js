"use strict";
const adminMsg = I18n.msg;
const byId = id => document.getElementById(id);
const element = (tag, value) => {
  const node = document.createElement(tag);
  if (value !== undefined) I18n.text(node, value);
  return node;
};
const option = (value, label = value) => {
  const item = element("option", label);
  item.value = value;
  return item;
};
const roles = {
  admin: adminMsg("管理员", "Administrator"), lead: adminMsg("研究负责人", "Research lead"),
  reviewer: adminMsg("审阅者", "Reviewer"), integrator: adminMsg("整合者", "Integrator"),
  member: adminMsg("成员", "Member"), observer: adminMsg("观察者", "Observer"),
};
const pending = new Map();
let token = "", summary, detail, session = 0, projectRead = 0, historyRead = 0, next;
function message(content, error = false) {
  I18n.text(byId("status"), content);
  byId("status").classList.toggle("bad", error);
}
function run(fn) {
  return async event => {
    event?.preventDefault();
    const submit = event?.type === "submit" ? event.submitter || event.target.querySelector("button[type=submit],button:not([type])") : null;
    if (submit?.disabled) return;
    if (submit) submit.disabled = true;
    try { await fn(); } catch (err) { message(err.uiMessage || err.message, true); }
    finally {
      if (submit && (detail || !["admission","grant"].includes(event.target.id))) submit.disabled = false;
    }
  };
}
function secret() {
  return Array.from(crypto.getRandomValues(new Uint8Array(32)), n => n.toString(16).padStart(2,"0")).join("");
}
async function api(action, body = {}, write = false, signal) {
  const credential=token;
  const headers = {"Content-Type":"application/json", Authorization:"Bearer "+credential};
  const signature = JSON.stringify([action, body]);
  const priorKey=pending.get(signature);
  if (write) {
    if (!priorKey) pending.set(signature,secret());
    headers["Idempotency-Key"] = pending.get(signature);
  }
  let res, data;
  try {
    res = await fetch("/v1/community/"+action,{method:"POST",headers,body:JSON.stringify(body),cache:"no-store",signal});
    data = await res.json();
  } catch (error) {
    if (signal?.aborted) throw error;
    const reason = error instanceof SyntaxError ? adminMsg("服务响应无法读取。", "Could not read the service response.") : adminMsg("无法连接社区服务，请检查网络。", "Could not reach the community service. Check your connection.");
    if (write) throw I18n.error(adminMsg("{0}操作结果尚未确认，请保持原内容并重新提交。", "{0} The outcome is unknown. Submit the same information again.", reason));
    const recovery = {"validation-monitor":adminMsg("请点击「刷新运行状态」重试。", "Select Refresh status to try again."), "validation-diagnostic":adminMsg("请重新打开诊断与历史回执。", "Reopen diagnostics and receipt history.")};
    throw I18n.error(adminMsg("{0}{1}", "{0} {1}", reason, recovery[action] || (byId("work").hidden ? adminMsg("请再次点击「登录」。", "Select Sign in again.") : adminMsg("请点击「刷新」重试。", "Select Refresh to try again."))));
  }
  if (data.error==="operator_required" && credential===token && !byId("work").hidden) {
    token=""; byId("work").hidden=true;
    window.history.replaceState(null,"",location.pathname+"#reauth");
    location.reload();
  }
  if (!res.ok) {
    if(!priorKey && res.status>=400 && res.status<500) pending.delete(signature);
    const hints = {401:adminMsg("凭据无效，请重新登录。", "Your credential is invalid. Sign in again."),403:adminMsg("当前凭据无权执行此操作，请核对身份和授权。", "This credential lacks permission. Check your identity and access."),
      409:adminMsg("当前状态与请求冲突，请刷新并核对后再操作。", "The request conflicts with the current state. Refresh and check before trying again."),422:adminMsg("请检查填写的参数。", "Check the values you entered.")};
    const hint = hints[res.status] || adminMsg("社区服务请求失败，请核对配置或稍后重试。", "The request failed. Check the configuration or try again later.");
    throw Object.assign(I18n.error(adminMsg("{0} {1}", "{0} {1}", hint, data.message || data.error || res.status)), {httpStatus:res.status});
  }
  pending.delete(signature);
  return data;
}
async function readDashboard(action, body, current, label) {
  const controller = new AbortController();
  const retry = byId("work").hidden ? adminMsg("请稍候。", "Please wait.") : adminMsg("可以点击「刷新」重新读取。", "Select Refresh to try again.");
  const notice = adminMsg("{0}读取较慢，{1}", "{0} is taking longer than usual. {1}", label, retry);
  const slow = setTimeout(() => { if (current()) message(notice); }, 2500);
  const timeout = setTimeout(() => controller.abort(), 15000);
  try { return await api(action, body, false, controller.signal); }
  catch (error) {
    if (!current()) return;
    if (controller.signal.aborted) throw I18n.error(adminMsg("{0}读取超时，请检查网络后重试。", "{0} timed out. Check your connection and try again.", label));
    throw error;
  } finally {
    clearTimeout(slow); clearTimeout(timeout);
    if (current() && byId("status").textContent === String(notice)) message("");
  }
}
function field(parent, label, name, value = "", type = "text") {
  const el = element("input"), wrap = element("label",label);
  el.name = name; el.type = type; el.value = value;
  wrap.append(el); parent.append(wrap); return el;
}
const resourceNames = {
  cpu: adminMsg("CPU 核", "CPU cores"), gpu: adminMsg("GPU 数", "GPUs"),
  memory_mb: adminMsg("内存 MiB", "Memory (MiB)"), storage_mb: adminMsg("存储 MiB", "Storage (MiB)"),
};
const jobStates = {
  queued: adminMsg("等待领取", "Queued"), running: adminMsg("执行中", "Running"),
  cancelled: adminMsg("已取消", "Cancelled"), failed: adminMsg("失败", "Failed"),
  completed: adminMsg("已完成", "Completed"),
};
const connectionOutcomes = {ok: adminMsg("正常", "OK"), error: adminMsg("连接异常", "Connection error")};
const activityTime = seconds => I18n.date(seconds, {dateStyle: "medium", timeStyle: "medium"});
function resources(container, values = {}) {
  container.replaceChildren();
  for (const [name,label] of Object.entries(resourceNames)) {
    const input = field(container,label,name,values[name] ?? "","number");
    input.min = "0"; input.max = "2147483647";
  }
}
function readResources(container) {
  return Object.fromEntries([...container.querySelectorAll("input")].filter(x => x.value !== "").map(x => [x.name,Number(x.value)]));
}
function addRule(rule = {}) {
  const row = element("fieldset");
  row.append(element("legend",adminMsg("验证规则", "Validation rule")));
  const labels = {
    id: adminMsg("规则标识", "Rule ID"), version: adminMsg("版本", "Version"),
    rule_sha256: adminMsg("规则 SHA-256", "Rule SHA-256"), environment: adminMsg("执行环境", "Execution environment"),
    formats: adminMsg("输入格式（逗号分隔）", "Input formats (comma-separated)"),
  };
  for (const [key,label] of Object.entries(labels)) {
    const input = field(row,label,"rule_"+key,key==="formats" ? (rule.formats||[]).join(",") : rule[key]);
    input.required = ["id","version","rule_sha256"].includes(key);
    if (key === "rule_sha256") input.pattern = "[a-f0-9]{64}";
  }
  const budget = element("div"); budget.className="toolbar"; resources(budget,rule.resources); row.append(budget);
  const remove = element("button",adminMsg("移除规则", "Remove rule")); remove.type="button"; remove.onclick=()=>row.remove(); row.append(remove);
  byId("rules").append(row);
}
const serviceForm = byId("service"), grantForm = byId("grant");
function editService() {
  const item = summary.services.find(s=>s.id===byId("edit").value);
  const values = item || {id:"",kind:"independent",version:"1",protocol:"research.validation-service/v2",capacity:1,active:true};
  for (const key of ["id","kind","version","protocol","capacity","active","config_ref","credential_ref"]) serviceForm.elements[key].value = values[key] ?? "";
  serviceForm.elements.turn_seconds.value = values.turn_seconds ?? 30;
  serviceForm.elements.id.readOnly = Boolean(item);
  serviceForm.elements.kind.readOnly = Boolean(item);
  byId("profile").value = values.kind==="github" ? values.config_ref||"" : "";
  resources(byId("service-resources"),values.resources); byId("rules").replaceChildren();
  (values.rules || []).forEach(addRule);
}
function editGrant() {
  const item = detail?.grants.find(g=>g.service===grantForm.elements.service.value);
  grantForm.elements.actor.value = item?.actor || "";
  grantForm.elements.capacity.value = item?.capacity || 1;
  grantForm.elements.active.value = item ? String(item.active) : "true";
}
function button(label, fn) {
  const btn=element("button",label); btn.type="button"; btn.onclick=run(fn); return btn;
}
async function updateMember(action, body) {
  const project=byId("project").value, active=projectRead;
  if (!detail || detail.project!==project) throw I18n.error(adminMsg("请等待所选项目的成员设置加载。", "Wait for the selected project’s membership settings to load."));
  await api(action,{project,...body},true);
  if (active!==projectRead) return;
  await projectStatus();
  if (active+1===projectRead) message(adminMsg("项目成员设置已保存。", "Project membership settings saved."));
}
function members(data) {
  byId("admission").elements.mode.value = data.policy.mode;
  const group = byId("members"); group.replaceChildren(element("h3",adminMsg("成员", "Members")));
  for (const person of data.members) {
    const row=element("div"); row.className="entry";
    row.append(element("strong",adminMsg("{0} · {1}", "{0} · {1}", person.actor, roles[person.role] || person.role)));
    if (person.enabled) {
      const role=element("select"); I18n.attr(role, "aria-label", adminMsg("{0} 的角色", "Role for {0}", person.actor)); role.replaceChildren(...Object.entries(roles).map(([key,label])=>option(key,label))); role.value=person.role;
      const body = {actor:person.actor,previous_role:person.role};
      row.append(role,button(adminMsg("保存角色", "Save role"),()=>updateMember("membership-role",{...body,role:role.value})),
        button(adminMsg("撤销成员授权", "Revoke membership"),()=>{if (confirm(String(adminMsg("撤销 {0} 在当前项目的授权？", "Revoke access to this project for {0}?", person.actor)))) return updateMember("membership-revoke",body);}));
    } else row.append(element("span",adminMsg(" · 已撤权", " · Access revoked")));
    group.append(row);
  }
  const apps=byId("applications"); apps.replaceChildren(element("h3",adminMsg("待审申请", "Pending applications")));
  for (const a of data.applications) {
    const row=element("div",a.actor+" · "+a.reason);
    for (const [decision,label] of [["approved",adminMsg("批准", "Approve")],["declined",adminMsg("拒绝", "Decline")]]) row.append(button(label,()=>updateMember("membership-review",{application:a.id,decision})));
    apps.append(row);
  }
}
const executorMonitor = createExecutorMonitor(byId("executor-monitor"),
  (action,body,write,signal)=>api(action,{...body,project:byId("project").value},write,signal),true,
  ()=>Boolean(token && byId("project").value));
async function projectStatus() {
  executorMonitor.reset();
  const project=byId("project").value, request=++projectRead;
  detail=null; byId("grants").replaceChildren(); byId("members").replaceChildren(); byId("applications").replaceChildren();
  const controls=[...grantForm.elements,...byId("admission").elements];
  for(const control of controls) control.disabled=true;
  grantForm.elements.actor.value="";
  grantForm.elements.capacity.value="";
  grantForm.elements.active.selectedIndex=-1;
  byId("admission").elements.mode.selectedIndex=-1;
  I18n.text(byId("queue"), project ? adminMsg("正在读取所选项目…", "Loading the selected project…") : "");
  if (!project) return;
  let info;
  message(adminMsg("正在读取项目 {0}…", "Loading project {0}…", project));
  try { info=await readDashboard("project-status",{project},()=>request===projectRead,adminMsg("项目 {0} 的状态", "Status for project {0}", project)); }
  catch(error){
    if(request!==projectRead) return;
    I18n.text(byId("queue"), adminMsg("项目状态读取失败，请刷新重试。", "Could not load the project status. Refresh to try again."));
    throw error;
  }
  if (request!==projectRead || !token) return;
  for(const control of controls) control.disabled=false;
  detail=info; members(info.membership); editGrant();
  message("");
  const jobs = Object.entries(info.jobs).map(([key,count])=>adminMsg("{0} {1}", "{0} {1}", jobStates[key] || key, count));
  I18n.text(byId("queue"), adminMsg("验证队列 · {0}", "Validation queue · {0}",
    jobs.length ? I18n.join(jobs, "，", ", ") : adminMsg("暂无作业", "No jobs")));
  const grants = byId("grants");
  for (const item of info.grants) {
    const row=element("article"); row.className="entry";
    row.append(element("strong",adminMsg("{0} · {1}", "{0} · {1}", item.service, item.active ? (item.service_active?adminMsg("已授权", "Authorized"):adminMsg("服务已停用", "Service disabled")) : adminMsg("已撤销", "Revoked"))),element("p",adminMsg("{0} · 项目容量 {1}", "{0} · Project capacity {1}", item.actor, item.capacity)));
    const pulse=item.connection?.last_seen || item.last_poll;
    row.append(element("p",pulse ? adminMsg("上次活动 {0} · {1}", "Last active {0} · {1}", activityTime(pulse), connectionOutcomes[item.connection?.outcome] || item.connection?.outcome || adminMsg("已轮询", "Polled")) : adminMsg("尚无运行记录", "No activity recorded yet")));
    if(item.connection) row.append(element("p",adminMsg("调用 {0} · 失败 {1} {2}", "Calls {0} · Failures {1} {2}", item.connection.calls, item.connection.failures, item.connection.code || "")));
    for (const err of item.recent_errors || []) {
      row.append(element("p",adminMsg("最近连接异常 {0} · {1} · {2} 次", "Last connection error {0} · {1} · Occurrences: {2}", activityTime(err.last_seen), err.code, err.occurrences)));
    }
    if (item.usage) {
      row.append(element("p",adminMsg("验证作业 · 执行中 {0} · 已完成 {1} · 执行故障 {2}", "Validation jobs · Running {0} · Completed {1} · Failed {2}", item.usage.active, item.usage.completed, item.usage.failed)));
      if ("eligible_queue" in item.usage) row.append(element("p",adminMsg("可匹配队列 {0}", "Eligible jobs in queue: {0}", item.usage.eligible_queue)));
      if (item.usage.latest_error) row.append(element("p",adminMsg("最近验证故障 {0}", "Latest validation error: {0}", item.usage.latest_error)));
      const reserved=Object.entries(item.usage.reserved || {}).map(([name,value])=>
        adminMsg("{0} {1}", "{0} {1}", resourceNames[name] || name, value));
      if (reserved.length) row.append(element("p",adminMsg("本项目预留 {0}", "Reserved by this project: {0}", I18n.join(reserved, "，", ", "))));
    }
    grants.append(row);
  }
}
async function loadHistory(append=false) {
  const request=++historyRead, older=byId("older");
  older.disabled=true;
  let data;
  try { data=await readDashboard("service-history",append?{before:next}:{},()=>request===historyRead,adminMsg("配置变更记录", "Configuration history")); }
  catch(error){if(request===historyRead) throw error; return;}
  finally {if(request===historyRead) older.disabled=false;}
  if(request!==historyRead) return;
  const area=byId("history");
  if (!append) area.replaceChildren();
  for (const e of data.events) area.append(element("p",adminMsg("{0} · {1}", "{0} · {1}", activityTime(e.created), [e.actor,e.action,e.service,e.project].filter(Boolean).join(" / "))));
  next=data.next_before; byId("older").hidden=!next;
}
async function refresh(project = byId("project").value, service = byId("edit").value) {
  const now=++session, initialProjectRead=projectRead;
  message(adminMsg("正在读取社区概况…", "Loading the community overview…"));
  const data=await readDashboard("overview",{},()=>session===now && projectRead===initialProjectRead,adminMsg("社区概况", "Community overview"));
  if (!data || !token || session!==now) return;
  if(projectRead!==initialProjectRead) project=byId("project").value;
  summary=data;
  byId("community").textContent = data.community;
  byId("project").replaceChildren(...data.projects.map(p=>option(p.id)));
  if (data.projects.some(p=>p.id===project)) byId("project").value=project;
  byId("edit").replaceChildren(option("",adminMsg("登记新服务", "Register new service")),...data.services.map(s=>option(s.id)));
  if (data.services.some(s=>s.id===service)) byId("edit").value=service;
  grantForm.elements.service.replaceChildren(...data.services.map(s=>option(s.id)));
  for (const key of ["config_ref","credential_ref"]) {
    const names = [...new Set(data.aliases.filter(a=>a.kind===key).map(a=>a.name).concat(data.github_profiles.map(p=>p.name)))];
    serviceForm.elements[key].replaceChildren(option("",adminMsg("未绑定", "Unbound")),...names.map(v=>option(v)));
  }
  byId("profile").replaceChildren(option("",adminMsg("选择部署端仓库", "Select a deployed repository")),...data.github_profiles.map(p=>option(p.name,p.repo+" · "+p.name)));
  const entries = data.services.map(s=>adminMsg("{0} ({1}, {2})", "{0} ({1}, {2})", s.id, s.kind, s.active?adminMsg("启用", "Enabled"):adminMsg("停用", "Disabled")));
  I18n.text(byId("catalog"), entries.length ? I18n.join(entries, " · ", " · ") : adminMsg("尚未登记服务", "No registered services"));
  editService(); await projectStatus(); await loadHistory();
  if (session!==now || !token) return;
  if (!byId("project").value) message("");
  byId("login").hidden=true; byId("work").hidden=false; byId("logout").hidden=false;
}
byId("connect").onsubmit=run(async()=>{
  token=byId("connect").elements.token.value.trim(); await refresh(); byId("connect").reset(); message(adminMsg("已连接。", "Connected."));
});
byId("logout").onclick=()=>location.reload();
byId("refresh").onclick=run(()=>refresh()); byId("edit").onchange=editService; byId("project").onchange=run(()=>{
  I18n.text(byId("credential"), ""); byId("credential").hidden=true;
  return projectStatus();
});
byId("older").onclick=run(()=>loadHistory(true)); byId("add-rule").onclick=()=>addRule();
grantForm.elements.service.onchange=editGrant;
byId("profile").onchange=()=>{
  const profile=byId("profile").value;
  if (profile) {
    serviceForm.elements.kind.value="github"; serviceForm.elements.protocol.value="github-app/v1";
    serviceForm.elements.config_ref.value=profile; serviceForm.elements.credential_ref.value=profile;
  }
};
serviceForm.onsubmit=run(async()=>{
  const body={};
  for(const key of ["id","kind","version","protocol","config_ref","credential_ref"]) body[key]=serviceForm.elements[key].value.trim();
  body.active=serviceForm.elements.active.value==="true"; body.capacity=Number(serviceForm.elements.capacity.value);
  if(body.protocol==="research.validation-service/v2") body.turn_seconds=Number(serviceForm.elements.turn_seconds.value);
  body.resources=readResources(byId("service-resources"));
  body.previous=summary.services.find(s=>s.id===byId("edit").value)?.revision || 0;
  body.rules=[...byId("rules").children].map(row=>({
    id:row.elements.rule_id.value,version:row.elements.rule_version.value,rule_sha256:row.elements.rule_rule_sha256.value,
    environment:row.elements.rule_environment.value,formats:row.elements.rule_formats.value.split(",").map(v=>v.trim()).filter(Boolean),
    resources:readResources(row.querySelector("div"))
  }));
  await api("service-save",body,true); await refresh(byId("project").value,body.id); message(adminMsg("服务已保存。", "Service saved."));
});
grantForm.onsubmit=run(async()=>{
  if (!detail || detail.project!==byId("project").value) throw I18n.error(adminMsg("请先选择项目并等待授权列表加载。", "Select a project and wait for its grants to load."));
  const service=grantForm.elements.service.value, active=projectRead;
  const grant=detail?.grants.find(item=>item.service===service);
  await api("service-grant",{service,project:byId("project").value,actor:grantForm.elements.actor.value.trim(),capacity:Number(grantForm.elements.capacity.value),active:grantForm.elements.active.value==="true",previous:grant?.revision||0},true);
  if(active!==projectRead) return;
  await projectStatus(); await loadHistory();
  if(active+1===projectRead) message(adminMsg("项目授权已保存。", "Project grant saved."));
});
byId("admission").onsubmit=run(()=>updateMember("membership-policy",{mode:byId("admission").elements.mode.value,previous:detail.membership.policy.version}));
// The server accepts a digest. Keep the initial secret for each unconfirmed creation
// so an intervening project creation cannot change the original replay.
const unconfirmedProjects=new Map();
byId("create").onsubmit=run(async()=>{
  const form=byId("create"), project=form.elements.project.value.trim(), admin=form.elements.admin.value.trim();
  const identity=JSON.stringify([project,admin]);
  const created=unconfirmedProjects.get(identity) || secret();
  const raw=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(created));
  const token_sha256=[...new Uint8Array(raw)].map(x=>x.toString(16).padStart(2,"0")).join("");
  try { await api("project-create",{project,admin,token_sha256},true); }
  catch(error){
    if(!error.httpStatus || error.httpStatus>=500) unconfirmedProjects.set(identity,created);
    throw error;
  }
  unconfirmedProjects.delete(identity);
  I18n.text(byId("credential"), adminMsg("项目 {0} · 请通过私密渠道交给 {1} 的项目令牌：{2}",
    "Project {0} · Give this project token privately to {1}: {2}", project, admin, created));
  byId("credential").hidden=false; form.reset(); await refresh(project); message(adminMsg("项目已建立。", "Project created."));
});

if(location.hash==="#reauth"){
  window.history.replaceState(null,"",location.pathname);
  message(adminMsg("社区运维凭据已失效，请使用当前凭据重新登录。", "Your community operator credential has expired. Sign in with a current credential."),true);
}
