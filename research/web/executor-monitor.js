"use strict";

// Both operator and project views supply their existing authenticated API client.
function createExecutorMonitor(section, call, canControl, current = () => true) {
  const msg = I18n.msg;
  const create = (tag, value) => {
    const element = document.createElement(tag);
    if (value !== undefined) I18n.text(element, value);
    return element;
  };
  const formatTime = epoch => epoch == null ? msg("暂无", "Not recorded") : I18n.date(epoch, {dateStyle:"medium", timeStyle:"medium"});
  const statuses = {
    online: msg("近期已轮询", "Recent poll"),
    offline: msg("轮询超时", "Poll overdue"),
    unobserved: msg("暂无轮询", "No poll recorded"),
    unauthorized: msg("凭据不可用", "Credential unavailable"),
    running: msg("执行中", "Running"),
    queued: msg("等待领取", "Waiting to be claimed"),
    fenced: msg("授权已失效", "Authorization expired"),
    expired: msg("已超时", "Timed out"),
    pass: msg("验证通过", "Validation passed"),
    fail: msg("验证未通过", "Validation failed"),
    failed: msg("作业失败", "Job failed"),
    superseded: msg("已被后续尝试替代", "Superseded by a later attempt"),
    cancelled: msg("已取消", "Cancelled"),
    skipped: msg("已跳过", "Skipped"),
    infra_error: msg("执行故障", "Execution error"),
    inconclusive: msg("结论不确定", "Inconclusive"),
  };

  const reasons = {
    awaiting_poll: msg("等待执行器领取", "Waiting for an executor"),
    no_recent_poll: msg("尚无近期有效轮询", "No recent authorized poll"),
    no_matching_service: msg("无匹配的已授权服务", "No matching authorized service"),
    project_capacity: msg("项目名额已满", "All project slots are reserved"),
    service_capacity: msg("服务名额已满", "All service slots are reserved"),
    resource_capacity: msg("等待释放资源", "Waiting for resources to be released"),
    project_turn: msg("前序项目优先", "An earlier project has priority"),
  };

  const units = {cpu:msg("CPU 核", "CPU cores"),gpu:"GPU",memory_mb:msg("MiB 内存", "MiB memory"),storage_mb:msg("MiB 存储", "MiB storage")};
  const resources = (data = {}) => {
    const entries = Object.entries(data).map(([k,v]) => msg("{0} {1}", "{0} {1}", v, units[k] || k));
    return entries.length ? I18n.join(entries, "、", ", ") : "0";
  };
  const button = (label, action) => {
    const el = create("button",label); el.type="button"; el.onclick=action; return el;
  };
  const toolbar = create("div"); toolbar.className="toolbar";
  const filter = create("select");
  const groups = [
    ["all", msg("全部检查", "All checks")], ["active", statuses.running],
    ["waiting", statuses.queued], ["history", msg("结束记录", "Finished checks")],
  ];
  for (const [key,label] of groups) {
    const option = create("option", label);
    option.value = key;
    filter.add(option);
  }
  I18n.attr(filter,"aria-label",msg("验证检查状态", "Validation check status"));
  const status = create("p"); status.setAttribute("role","status");
  const services = create("div"), checks = create("div");
  services.id="monitor-services"; checks.id="monitor-checks";
  const previous = button(msg("上一页", "Previous page"),()=>{if(pages.length>1){pages.pop();refresh();}});
  const next = button(msg("下一页", "Next page"),()=>{if(cursor){ pages.push(cursor); refresh(); }});
  const refreshButton = button(msg("刷新运行状态", "Refresh status"),()=>refresh());
  toolbar.append(filter,refreshButton,previous,next);
  section.append(toolbar,status,services,checks);
  let cursor, generation=0, pages=[null], busy=false, timer=null;
  let request;
  function invalidate() {
    request?.abort(); generation++; busy=false; pages=[null]; cursor=null;
    services.replaceChildren(); checks.replaceChildren(); I18n.text(status,""); previous.hidden=next.hidden=true;
  }
  function errorText(error, operation) {
    return error instanceof TypeError ? msg("无法连接验证服务，请检查网络。{0}",
      "Could not reach the validation service. Check your connection. {0}", operation) : error.uiMessage || error.message;
  }
  function reportError(error, operation) {I18n.text(status,errorText(error, operation));status.classList.add("bad");}
  function serviceCard(item) {
    const card=create("article"); card.className="entry";
    card.append(create("h3",msg("{0} · {1}", "{0} · {1}", item.id, statuses[item.state] || item.state)),create("p",msg("执行身份 {0} · 服务版本 {1} · 上次轮询 {2}", "Executor identity {0} · Service version {1} · Last poll {2}", item.actor, item.version, formatTime(item.seen))));
    card.append(create("p",msg("本项目预留 {0} / {1} 个名额 · {2}", "Project slots reserved: {0} / {1} · {2}", item.used_slots, item.project_capacity, resources(item.reserved))));
    if(item.total_used_slots!=null) {
      card.append(create("p",msg("共享服务 · 配置 {0}，预留 {1}，可用 {2} 个名额", "Shared service slots · Configured {0}, reserved {1}, available {2}", item.capacity, item.total_used_slots, item.capacity-item.total_used_slots)),
        create("p",msg("已配置资源 {0} · 当前预留 {1}", "Configured resources: {0} · Reserved: {1}", resources(item.configured), resources(item.total_reserved))));
      for (const p of item.projects) card.append(create("p",msg("{0} · 预留 {1} / {2} 个项目名额 · {3}", "{0} · Reserved {1} / {2} project slots · {3}", p.project, p.slots, p.capacity, resources(p.reserved))));
    }
    const rules = item.rules.map(r=>r.id+" "+r.version+(r.environment?" ("+r.environment+")":""));
    card.append(create("p",msg("规则 · {0}", "Rules · {0}", rules.length ? I18n.join(rules,"、",", ") : msg("尚未配置","Not configured"))));
    return card;
  }
  function checkCard(item,version) {
    const card=create("article"); card.className="entry";
    card.append(create("h3",msg("{0} · {1} {2}", "{0} · {1} {2}", item.title || msg("科研任务", "Research task"), item.name, item.version)),
      create("p",msg("{0} · 尝试 {1} / {2} · 优先级 {3}", "{0} · Attempt {1} / {2} · Priority {3}", statuses[item.state] || item.state, item.try_no || 1, item.max_attempts, item.priority)),
      create("p",msg("等待 {0} 秒{1} · 截止 {2}", "Wait: {0} s{1} · Deadline: {2}",
        item.wait_seconds ?? msg("未知","unknown"), item.elapsed_seconds == null ? "" : msg(" · 领取后 {0} 秒", " · Time since claim: {0} s", item.elapsed_seconds), formatTime(item.deadline))));
    if(item.service_id) card.append(create("p",msg("验证服务 {0} · {1}", "Validation service {0} · {1}", item.service_id, item.actor)));
    if(item.run) card.append(create("p",msg("验证服务上报进度 {0}% · 领取时间 {1}", "Service-reported progress: {0}% · Claimed at {1}", item.progress, formatTime(item.assigned_at))));
    if(item.blocked) card.append(create("p",reasons[item.blocked]||item.blocked));
    if(item.reason||item.log) card.append(create("p",[item.reason,item.log].filter(Boolean).join(" · ")));
    const body = {id:item.id, job:item.job};
    function action(label,name) {
      card.append(button(label,async()=>{
        if(!current() || version!==generation || !confirm(String(msg("{0} · {1}？", "{0} · {1}?", label, item.name)))) return;
        try {
          await call(name,body,true);
          if(version===generation && current()) await refresh();
        }
        catch(error){if(version===generation) reportError(error,msg("操作结果尚未确认，请刷新运行状态后核对。", "The outcome is unknown. Refresh the status to check it."));}
      }));
    }
    if(canControl && item.can_cancel) action(msg("取消此项检查", "Cancel this check"),"validation-cancel");
    if(canControl && item.can_retry) action(msg("重新发起此项检查", "Retry this check"),"validation-retry");
    const details=create("details");
    const summary=create("summary",msg("诊断与历史回执", "Diagnostics and receipt history")), pre=create("pre");
    details.append(summary,pre); card.append(details);
    details.ontoggle=async()=>{
      if(!details.open || pre.dataset.ready || version!==generation || !current()) return;
      I18n.text(pre, msg("正在读取回执…", "Loading receipts…"));
      try{
        const data=await call("validation-diagnostic",body);
        if(!current() || version!==generation) return;
        I18n.text(pre, JSON.stringify(data,null,2));pre.dataset.ready="true";
      }catch(error){I18n.text(pre,errorText(error,msg("请重新打开诊断与历史回执。", "Reopen diagnostics and receipt history.")));}
    };
    return card;
  }
  async function refresh() {
    if(!current()) return;
    const version=++generation;
    request?.abort();
    const active=new AbortController();
    request=active;
    const slow=setTimeout(()=>{
      if(version===generation && current()) I18n.text(status,msg("运行状态读取较慢，可以点击「刷新运行状态」重试。", "Loading status is taking longer than usual. Select Refresh status to try again."));
    },2500);
    const timeout=setTimeout(()=>active.abort(),15000);
    busy=true; cursor=null;
    previous.disabled=next.disabled=true;
    status.classList.remove("bad");I18n.text(status,msg("正在读取运行状态…", "Loading executor status…"));
    try {
      const data=await call("validation-monitor",{group:filter.value,...(pages.at(-1)?{before:pages.at(-1)}:{})},false,active.signal);
      if(!current() || version!==generation) return;
      services.replaceChildren(...data.services.map(serviceCard));
      if(!data.services.length) services.append(create("p",msg("本项目暂无已授权的验证服务。", "No validation services have been authorized for this project.")));
      checks.replaceChildren(...data.checks.map(c=>checkCard(c,version)));
      if(!data.checks.length) checks.append(create("p",msg("当前筛选条件下没有验证检查。", "No validation checks match this filter.")));
      cursor=data.next_before;previous.hidden=pages.length===1;next.hidden=!cursor;
      I18n.text(status, msg("数据库观测于 {0} · 轮询有效期 {1} 秒。资源数字来自配置及预留台账。",
        "Database observation at {0} · Poll freshness window: {1} s. Resource figures come from configured limits and reservation records.", formatTime(data.observed_at), data.freshness_seconds));
    } catch(error) {
      if(version===generation && current()) {
        checks.replaceChildren();services.replaceChildren();previous.hidden=pages.length===1;next.hidden=true;
        reportError(active.signal.aborted ? I18n.error(msg("读取运行状态超时，可以刷新重试。", "The status request timed out. Refresh to try again.")) : error,msg("可以点击「刷新运行状态」重试。", "Select Refresh status to try again."));
      }
    } finally {
      clearTimeout(slow);clearTimeout(timeout);
      if(version===generation) {busy=false;previous.disabled=next.disabled=false;}
    }
  }
  filter.onchange=()=>{invalidate();refresh();};
  function visible() {
    return section.isConnected && section.open && current();
  }
  section.addEventListener("toggle",()=>{
    clearInterval(timer);
    if(visible()) {
      refresh();
      timer=setInterval(()=>{
        if(!section.isConnected) {clearInterval(timer);return;}
        if(visible() && !document.hidden && !busy && pages.length===1 && !checks.querySelector("details[open]") && !checks.contains(document.activeElement)) refresh();
      },5000);
    }
  });
  if(section.open) refresh();
  previous.hidden=next.hidden=true;
  return {reset(){invalidate();if(visible()) refresh();}};
}
