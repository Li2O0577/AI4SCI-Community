"use strict";

const rolesZh = {
  conceptualization:I18n.msg("提出研究问题", "Research question"), task_design:I18n.msg("设计任务", "Task design"), investigation:I18n.msg("提交研究成果", "Research contribution"),
  verification_request:I18n.msg("请求验证", "Validation request"), semantic_review:I18n.msg("学术审阅", "Scientific review"), integration:I18n.msg("研究决定", "Research decision"),
  synthesis:I18n.msg("综合论证", "Synthesis"), correction:I18n.msg("复核更正", "Reassessment"),
  proof:I18n.msg("证明论证", "Proof"), reproduction:I18n.msg("复现", "Reproduction"), counterexample:I18n.msg("反例", "Counterexample"),
};

function facts(entries) {
  const list = node("dl", undefined, "facts");
  for (const [label, value] of entries) {
    if (value === undefined || value === null) continue;
    list.append(node("dt", label), node("dd", value));
  }
  return list;
}

function recordDetail(label, kind, id) {
  const panel = node("details");
  panel.append(node("summary", label));
  let loaded = false;
  panel.ontoggle = async () => {
    if (!panel.open || loaded) return;
    loaded = true;
    try {
      const row = await api("record", {kind, id});
      const d = row.data;
      panel.append(facts([[I18n.msg("记录 ID", "Record ID"), row.id], [I18n.msg("操作者", "Actor"), row.actor], [I18n.msg("责任人", "Accountable member"), row.owner]]));
      if (kind === "report") {
        panel.append(facts([[I18n.msg("被检查命题", "Claim checked"), d.statement_checked], [I18n.msg("方法", "Method"), d.method],
          [I18n.msg("检查结果", "Check outcome"), d.aggregate_outcome], [I18n.msg("检查限制", "Limitations"), d.limitations], [I18n.msg("规则 SHA-256", "Rule SHA-256"), d.checker_sha256]]));
        for (const c of d.checks || []) {
          panel.append(facts([[I18n.msg("检查项目", "Check"), c.id], [I18n.msg("范围", "Scope"), c.scope], [I18n.msg("理由", "Reason"), c.reason]]));
          if (c.measurements) panel.append(details(I18n.msg("测量值", "Measurements"), c.measurements));
        }
        panel.append(recordDetail(I18n.msg("检查使用的材料", "Materials checked"), "manifest", d.manifest));
      } else if (kind === "claim") {
        panel.append(facts([[I18n.msg("主张", "Claim"), d.statement], [I18n.msg("适用范围", "Scope"), d.scope]]));
        panel.append(recordDetail(I18n.msg("提交的材料", "Submitted materials"), "manifest", d.manifest));
      } else if (kind === "review") {
        const independence = {independent:I18n.msg("自述独立", "Self-declared independent"), shared_control:I18n.msg("同一控制主体", "Under common control"), unknown:I18n.msg("尚不清楚", "Not yet known")};
        panel.append(facts([[I18n.msg("审阅意见", "Review verdict"), d.verdict], [I18n.msg("实际审阅范围", "Scope of review"), d.scope],
          [I18n.msg("独立性声明", "Independence declaration"), independence[d.independence_declaration]],
          [I18n.msg("与贡献者的关系", "Relationship to contributor"), d.relationship], [I18n.msg("判断依据", "Rationale"), d.rationale]]));
      } else if (kind === "decision") {
        panel.append(facts([[I18n.msg("决定", "Decision"), d.decision], [I18n.msg("适用范围", "Scope"), d.scope], [I18n.msg("理由", "Reason"), d.rationale]]));
      } else if (kind === "manifest") {
        for (const [name, entry] of Object.entries(d.files || {})) {
          panel.append(facts([[I18n.msg("文件", "File"), name], [I18n.msg("字节", "bytes"), entry.size], ["SHA-256", entry.sha256]]));
          const file = node("details");
          file.append(node("summary", I18n.msg("阅读 {0}", "Read {0}", name)));
          if(typeof entry.text==="string")file.append(node("pre", entry.text));
          file.append(button(I18n.msg("保存 {0}", "Save {0}", name),()=>saveArtifact(name,entry)));
          panel.append(file);
        }
      }
      panel.append(details(I18n.msg("完整原始记录", "Full original record"), row));
    } catch (error) {
      if (panel.isConnected) status(error.localizedMessage || error.message, true);
      loaded = false;
    }
  };
  return panel;
}

function showLedger(data) {
  if (!data.entries.length) put(node("p", I18n.msg("当前项目尚无贡献记录。", "This project has no contributions yet.")));
  for (const e of data.entries.slice().reverse()) {
    const card = node("article", undefined, "entry");
    const category = e.contribution_kind || e.role;
    card.append(node("h3", rolesZh[category] || category),
      facts([[I18n.msg("责任人", "Accountable member"), e.owner], [I18n.msg("操作者", "Actor"), e.actor], [I18n.msg("记录时间", "Recorded at"), I18n.date(e.created)], [I18n.msg("学术主张", "Scientific claim"), e.claim],
        [I18n.msg("成果说明", "Contribution statement"), e.ai_disclosure], [I18n.msg("决定", "Decision"), e.decision]]),
      recordDetail(I18n.msg("查看贡献来源", "View contribution source"), e.kind, e.subject));
    put(card);
  }
  for (const r of [...data.disputes, ...data.resolutions]) {
    put(details(r.kind === "attribution_dispute" ? I18n.msg("署名异议", "Attribution dispute") : I18n.msg("署名处理决定", "Attribution decision"), r));
  }
}

function reassessForm(impact, previous, mayReaffirm) {
  const outcomes = ["requires_revision","superseded"];
  if (mayReaffirm) outcomes.push("reaffirmed");
  return actionForm(I18n.msg("记录影响复核", "Record impact assessment"), [
    ["disposition",I18n.msg("复核处理", "Disposition"),"text","requires_revision",outcomes],
    ["previous_decision",I18n.msg("当前下游采纳 ID（reaffirmed 时必填）", "Current downstream adoption ID (required for reaffirmation)"),"text?"],
    ["review",I18n.msg("当前下游审阅 ID（reaffirmed 时必填）", "Current downstream review ID (required for reaffirmation)"),"text?"],
    ["replacement",I18n.msg("已采纳的替代主张 ID（superseded 时必填）", "Adopted replacement claim ID (required when superseding)"),"text?"],
    ["rationale",I18n.msg("处理理由", "Rationale"),"long"]],
    v => ({impact, previous, disposition:v.disposition, review:v.review, previous_decision:v.previous_decision,
           replacement:v.replacement || null, rationale:v.rationale}), "reassess");
}

function showImpacts(data) {
  const resolutions = new Map((data.resolutions || []).map(r => [r.data.objection,r]));
  for (const objection of (data.objections || []).slice().reverse()) {
    const resolved = resolutions.get(objection.id);
    const card = node("article", undefined, "entry");
    card.append(node("h3", I18n.msg("审阅异议 · {0}", "Review objection · {0}",
      resolved ? resolved.data.outcome : I18n.msg("待处置", "Awaiting decision"))),
      facts([[I18n.msg("主张", "Claim"),objection.data.claim],[I18n.msg("触发审阅", "Review that raised the objection"),objection.id],[I18n.msg("异议理由", "Reason for objection"),objection.data.rationale]]),
      recordDetail(I18n.msg("查看异议与范围", "View objection and scope"),"review",objection.id));
    if (resolved) card.append(recordDetail(I18n.msg("查看处置依据", "View decision rationale"),"objection_resolution",resolved.id));
    else if (session.role === "integrator") {
      const form = node("details");
      form.append(node("summary", I18n.msg("处置此条异议", "Resolve this objection")), actionForm(I18n.msg("记录异议处置", "Record objection decision"),[
        ["outcome",I18n.msg("处置", "Outcome"),"text","requires_revision",["requires_revision","dismissed"]],
        ["previous_decision",I18n.msg("当前决定 ID（首次留空）", "Current decision ID (leave blank for the first decision)"),"text?"],
        ["review",I18n.msg("最新审阅 ID", "Latest review ID"),"text"],["report",I18n.msg("当前报告 ID", "Current report ID"),"text"],
        ["rationale",I18n.msg("处置理由与复核范围", "Rationale and scope of reassessment"),"long"]], v=>({...v,objection:objection.id,
          previous_decision:v.previous_decision || null}), "resolve-objection"));
      card.append(form);
    }
    put(card);
  }
  if (!data.impacts.length && !(data.objections || []).length) put(node("p", I18n.msg("当前项目尚无依赖影响记录。", "This project has no recorded dependency impacts.")));
  for (const row of data.impacts.slice().reverse()) {
    const d = row.data;
    const latest = data.reassessments.filter(r => r.data.impact === row.id).at(-1);
    const card = node("article", undefined, "entry");
    const resolution = resolutions.get(d.trigger);
    const handling = latest ? latest.data.disposition : d.target_kind === "attempt" ? I18n.msg("历史输入提示", "Historical input advisory")
      : (d.target === d.source && resolution ? resolution.data.outcome : I18n.msg("待复核", "Needs reassessment"));
    card.append(node("h3", I18n.join([d.target_kind === "attempt" ? I18n.msg("执行尝试", "Execution attempt") : I18n.msg("学术主张", "Scientific claim"), handling])),
      facts([[I18n.msg("触发理由", "Reason for reassessment"), d.reason], [I18n.msg("影响路径", "Affected dependency path"), d.path.join(" → ")], [I18n.msg("影响记录", "Impact record"), row.id]]),
      recordDetail(I18n.msg("查看受影响记录", "View affected record"), d.target_kind, d.target));
    if (latest) card.append(facts([[I18n.msg("复核人", "Assessor"), latest.owner], [I18n.msg("处理理由", "Rationale"), latest.data.rationale],
                                    [I18n.msg("替代主张", "Replacement claim"), latest.data.replacement]]));
    if (session.role === "integrator" && d.target_kind === "claim") {
      const form = node("details");
      form.append(node("summary",I18n.msg("处理此项影响", "Assess this impact")), reassessForm(row.id, latest ? latest.id : null,
        resolution && resolution.data.outcome === "dismissed" && d.target !== d.source));
      card.append(form);
    }
    put(card);
  }
}

function showGithub(data) {
  if (!data.objects.length && !data.effects.length && !data.deliveries.length && !(data.comparisons || []).length)
    put(node("p",I18n.msg("当前项目尚无 GitHub 同步记录。管理员可通过仓库同步命令读取已授权的 Issue 和 PR。", "This project has no GitHub sync records yet. Administrators can sync issues and pull requests from an authorized repository.")));
  for (const object of data.objects) {
    const card = node("article", undefined, "entry");
    const s = object.snapshot;
    card.append(node("h3", (object.kind === "pr" ? "PR #" : "Issue #") + object.number),
      facts([[I18n.msg("仓库", "Repository"), s.repo], [I18n.msg("状态", "Status"), s.state], [I18n.msg("最近读取", "Last read"),object.checked ? I18n.date(object.checked) : I18n.msg("需要重新同步", "Needs resync")],
        ["head SHA", s.head_sha], ["base SHA", s.base_sha], [I18n.msg("合并提交", "Merge commit"), s.merge_commit_sha]]));
    put(card);
  }
  if(session.role==="admin"){
    put(actionForm(I18n.msg("核准或撤销成员 GitHub 身份", "Verify or revoke a member’s GitHub identity"),[
      ["member",I18n.msg("项目责任成员", "Project member"),"text"],["user_id",I18n.msg("GitHub 用户数字 ID（撤销时留空）", "Numeric GitHub user ID (leave blank to revoke)"),"text?"]],
      v=>({member:v.member,user_id:v.user_id?Number(v.user_id):null,
        previous:(data.identity_mappings||[]).filter(r=>r.data.member===v.member).at(-1)?.id||null}),
      "github-member-map",()=>openPage("github")));
  }
  for(const binding of (data.research_submissions||[]).slice().reverse()){
    const d=binding.data,card=node("article",undefined,"entry");
    card.append(node("h3",I18n.msg("科研提交 · PR #{0}", "Research submission · PR #{0}", d.pr)),facts([[I18n.msg("责任成员", "Accountable member"),binding.owner],[I18n.msg("固定任务", "Pinned task"),d.revision],
      [I18n.msg("领取回执", "Claim receipt"),d.attempt],[I18n.msg("成果版本", "Result version"),d.claim],[I18n.msg("提交 head", "Submitted head"),d.head],[I18n.msg("提交 base", "Submitted base"),d.base]]));
    card.append(recordDetail(I18n.msg("查看本次成果", "View this result"),"claim",d.claim));
    const receipt=(data.merge_receipts||[]).find(r=>r.data.binding===binding.id);
    if(receipt)card.append(facts([[I18n.msg("科研仓库合并", "Research repository merge"),receipt.data.merge_sha],[I18n.msg("材料核对", "Material check"),receipt.data.result],
      [I18n.msg("整合者交接", "Integrator handoff"),receipt.data.handoff||I18n.msg("没有交接记录", "No handoff recorded")]]));
    if(["lead","integrator"].includes(session.role)){
      const result=node("div");
      card.append(button(I18n.msg("检查合并条件", "Check merge requirements"),async()=>{
        try{
          const r=await api("github-merge-readiness",{claim:d.claim});
          result.replaceChildren(facts([[I18n.msg("科研采纳", "Research adoption"),r.adoption],[I18n.msg("仓库检查", "Repository checks"),r.ready?I18n.msg("可交接受保护合并", "Ready to hand off for protected merge"):r.reasons.join(" · ")]]),
            details(I18n.msg("检查与观察时间", "Checks and observation times"),r));
          if(r.ready && session.role==="integrator"){
            result.append(actionForm(I18n.msg("确认合并交接", "Confirm merge handoff"),[],()=>({claim:d.claim,head:d.head,base:d.base,decision:r.decision}),"github-merge-handoff"));
          }
        }catch(e){status(e.localizedMessage || e.message,true);}
      }),result);
    }
    put(card);
  }
  const fresh = {current:I18n.msg("与最近观测一致", "Matches latest observation"), stale:I18n.msg("仓库版本已变化", "Repository version changed"), unknown:I18n.msg("等待重新对账", "Awaiting reconciliation")};
  for (const b of data.bindings || []) {
    const card = node("article",undefined,"entry");
    card.append(node("h3", I18n.msg("来源绑定", "Source binding")), facts([[I18n.msg("新鲜度", "Freshness"), fresh[b.freshness]], [I18n.msg("检查提交", "Checked commit"), b.head],
      [I18n.msg("合并状态", "Merge status"), b.merged === true ? I18n.msg("已合并", "Merged") : b.merged === false ? I18n.msg("未合并", "Not merged") : I18n.msg("待确认", "Awaiting confirmation")]]),
      recordDetail(I18n.msg("查看固定来源", "View pinned source"), "source", b.source));
    put(card);
  }
  const outcomes = {equivalent:I18n.msg("清单内文件字节一致", "Manifest files are byte-for-byte identical"), different:I18n.msg("清单内文件存在差异", "Manifest files differ"),
    stale:I18n.msg("固定输入已变化", "Pinned inputs changed"), unavailable:I18n.msg("无法比较", "Comparison unavailable")};
  for (const row of (data.comparisons || []).slice().reverse()) {
    const d = row.data;
    const card = node("article", undefined, "entry");
    card.append(node("h3", d.target === "candidate" ? I18n.msg("合并候选材料对比", "Merge candidate comparison") : I18n.msg("实际合入材料对比", "Merged material comparison")),
      facts([[I18n.msg("结果", "Result"), outcomes[d.outcome] || d.outcome], [I18n.msg("原因", "Reason"), d.reason],
        [I18n.msg("目标提交 SHA", "Target commit SHA"), d.commit || I18n.msg("本次未确定目标提交", "No target commit determined")], [I18n.msg("批准的 head SHA", "Approved head SHA"), d.approved_head],
        [I18n.msg("批准的 base SHA", "Approved base SHA"), d.approved_base], [I18n.msg("观察时间（UTC）", "Observed at (UTC)"), new Date(row.created * 1000).toISOString()],
        [I18n.msg("检查范围", "Scope of check"), I18n.msg("清单内 {0} / {1} 个文件已取得字节摘要；比较 SHA-256 和字节数。",
          "SHA-256 and byte counts were compared for {0} of {1} manifest files.", Object.keys(d.files).length, d.required_file_count)],
        [I18n.msg("限制", "Limitations"), I18n.msg("未执行仓库构建或科学复核。", "The repository build and scientific review were outside the scope of this check.")], [I18n.msg("固定报告", "Pinned report"), d.report]]),
      recordDetail(I18n.msg("查看对比凭据", "View comparison evidence"), "github_comparison", row.id));
    put(card);
  }
  for (const e of data.effects) put(facts([[I18n.msg("检查投影", "Check publication"), e.state], [I18n.msg("报告 ID", "Report ID"), e.report],
    [I18n.msg("远端检查 ID", "Remote check ID"), e.remote_id], [I18n.msg("同步说明", "Sync notes"), e.reason]]));
  for (const d of data.deliveries) put(facts([[I18n.msg("接收记录", "Delivery record"), d.delivery], [I18n.msg("处理状态", "Processing status"), d.state], [I18n.msg("原因", "Reason"), d.reason]]));
}

function renderPilotData(action, data) {
  const render = {"ledger":showLedger, "impacts":showImpacts, "github-status":showGithub}[action];
  if (!render) return false;
  render(data);
  return true;
}

async function showBudgets() {
  const here = view;
  try {
    const [storage, verifier] = await Promise.all([api("budget"), api("check-budget")]);
    if (here !== view) return;
    for (const [name, unit, b, cap] of [
      [I18n.msg("证据文件存储", "Evidence file storage"), I18n.msg("字节", "bytes"), storage, storage.cap], [I18n.msg("验证器启动额度", "Verifier launch allowance"), I18n.msg("次", "launches"), verifier, verifier.limit]]) {
      const card = node("section", undefined, "entry");
      card.append(node("h2", name), facts([[I18n.msg("额度上限", "Limit"), I18n.join([cap,unit], " ")],
        [I18n.msg("已预留", "Reserved"), I18n.join([b.reserved,unit], " ")], [I18n.msg("已结算", "Settled"), I18n.join([b.settled,unit], " ")],
        [I18n.msg("可用", "Available"), I18n.join([b.available,unit], " ")]]));
      put(card);
    }
    put(node("p",I18n.msg("成员在外部模型或计算服务的自付费用由成员管理。", "Members manage their own costs for external models and computing services."), "note"));
    if (session.role === "admin") {
      const [service, external] = await Promise.all([api("service-overview"),api("validation-services")]);
      if (here !== view) return;
      const monitor = node("section",undefined,"entry");
      monitor.append(node("h2",I18n.msg("项目运行状态", "Project operations")), facts([
        [I18n.msg("数据库", "Database"),service.database_ready?I18n.msg("就绪", "Ready"):I18n.msg("不可用", "Unavailable")],[I18n.msg("验证队列", "Validation queue"),service.queue.activity],
        [I18n.msg("等待作业", "Waiting jobs"),service.queue.queued],[I18n.msg("运行作业", "Running jobs"),service.queue.running],
        [I18n.msg("最近完成时间", "Last completion"),service.queue.last_completed_at?I18n.date(service.queue.last_completed_at):I18n.msg("尚无", "None yet")],
        [I18n.msg("科研仓库", "Research repository"),service.github.registered?I18n.join(service.github.repositories.map(r=>r.name), "、", ", "):I18n.msg("尚未登记", "Not registered")],
        [I18n.msg("GitHub 最近成功读取", "Last successful GitHub read"),service.github.latest_read_at?I18n.date(service.github.latest_read_at):I18n.msg("尚无观测", "No observations yet")]]));
      for(const w of service.workers) monitor.append(facts([
        [I18n.msg("验证服务", "Validation service"),w.actor],[I18n.msg("凭据", "Credential"),w.credential.status],[I18n.msg("近期轮询", "Recent polls"),w.worker.available?I18n.msg("已收到", "Received"):I18n.msg("尚无有效心跳", "No current heartbeat")]]));
      monitor.append(details(I18n.msg("外部验证服务、轮询与待办", "External validation services, polls and pending work"),external),details(I18n.msg("适配器及固定版本", "Adapters and pinned versions"),service.validators),details(I18n.msg("GitHub 收件与外发状态", "Incoming and outgoing GitHub events"),service.github),
                     details(I18n.msg("最近异常或取消的验证作业", "Recent validation errors and cancellations"),service.recent_job_issues));
      const pool=node("details");pool.append(node("summary",I18n.msg("执行器监控", "Executor monitor")));
      monitor.append(pool);
      createExecutorMonitor(pool,(action,body,write,signal)=>api(action,body,undefined,signal),true,()=>here===view);
      const alerts=service.github.merge_alerts||[];
      if(alerts.length)monitor.append(actionForm(I18n.msg("已合并科研成果待复核", "Review merged research results"),[
        ["alert",I18n.msg("需跟进的科研合并", "Research merge to follow up"),"text",alerts[0].id,alerts.map(r=>[r.id,"PR #"+r.pr+" · "+r.merge_sha.slice(0,12)])],
        ["reason",I18n.msg("专家复核或后续修正安排", "Expert review or planned correction"),"long"]],v=>v,"github-queue-acknowledge",()=>openPage("operations")));
      const unknown=(service.github.merge_queue||[]).filter(row=>row.state==="unknown");
      if(unknown.length)monitor.append(actionForm(I18n.msg("重新对账后重试科研队列操作", "Retry queue operation after reconciliation"),[
        ["key",I18n.msg("待核对操作", "Operation to reconcile"),"text",unknown[0].key,unknown.map(r=>[r.key,r.kind+" · "+r.subject])],
        ["reason",I18n.msg("仓库端核对结果及重试理由", "Repository checks and reason for retry"),"long"]],v=>v,"github-queue-retry",()=>openPage("operations")));
      put(monitor);
      put(actionForm(I18n.msg("设置存储额度", "Set storage limit"), [["cap",I18n.msg("新额度（字节）", "New limit (bytes)"),"number"]],
        v => ({cap:Number(v.cap)}), "budget-set", () => openPage("operations")));
      put(actionForm(I18n.msg("设置验证器额度", "Set verifier allowance"), [["limit",I18n.msg("新启动次数额度", "New launch limit"),"number"]],
        v => ({limit:Number(v.limit)}), "check-budget-set", () => openPage("operations")));
    }
  } catch(error) { if (here === view) status(error.localizedMessage || error.message, true); }
}
