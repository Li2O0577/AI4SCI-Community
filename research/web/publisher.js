"use strict";

const publicationKinds = {
  research_plan: I18n.msg("研究路线版本", "Research plan version"),
  problem_integration: I18n.msg("问题整合结论", "Research question synthesis"),
  discussion: I18n.msg("讨论与经验", "Discussion and lessons"),
  revision: I18n.msg("任务版本", "Task version"),
  claim: I18n.msg("成果", "Result"),
  manifest: I18n.msg("证据清单", "Evidence manifest"),
  report: I18n.msg("验证报告", "Validation report"),
  review: I18n.msg("审阅", "Review"),
  decision: I18n.msg("采纳决定", "Adoption decision"),
  attempt: I18n.msg("执行尝试", "Execution attempt"),
  attempt_event: I18n.msg("执行事件", "Execution event"),
  contribution: I18n.msg("贡献记录", "Contribution record"),
  source: I18n.msg("来源", "Source"),
  github_submission: I18n.msg("科研 PR 提交", "Research PR submission"),
  github_merge_receipt: I18n.msg("科研 PR 合入观察", "Research PR merge observation"),
  github_comparison: I18n.msg("GitHub 材料比较", "GitHub material comparison"),
  impact: I18n.msg("影响记录", "Impact record"),
  reassessment: I18n.msg("复核处置", "Reassessment"),
  objection_resolution: I18n.msg("异议处置", "Objection resolution"),
  task_state: I18n.msg("协调状态", "Coordination status")
};
const publicationFields = {
  name: I18n.msg("专题名称", "Topic name"),
  summary: I18n.msg("专题简介", "Topic summary"),
  goal: I18n.msg("研究目标", "Research goal"),
  roadmap: I18n.msg("研究路线（每行一步）", "Research roadmap (one step per line)"),
  maintainers: I18n.msg("维护者署名（每行一人）", "Maintainer names (one per line)"),
  version: I18n.msg("指南版本", "Guide version"),
  steps: I18n.msg("参与步骤（每行一步）", "Participation steps (one per line)"),
  scope: I18n.msg("公开范围说明", "What visitors can see"),
  theme: I18n.msg("专题配色", "Topic color scheme"),
  visibility: I18n.msg("专题可见性", "Topic visibility"),
  demo: I18n.msg("演示专题", "Demo topic")
};
// These catalogue labels are synthesized by the API for specific record kinds.
function candidateLabel(item) {
  if(item.kind==="manifest") return publicationKinds.manifest;
  const generated = {
    research_plan:["研究路线 · ", "Research plan · "],
    github_submission:["科研 PR #", "Research PR #"],
    github_merge_receipt:["科研 PR 合入 #", "Research PR merged #"]
  };
  const prefix=generated[item.kind];
  if(prefix && item.label?.startsWith(prefix[0]))
    return I18n.msg(prefix[0]+"{0}", prefix[1]+"{0}", item.label.slice(prefix[0].length));
  return item.label;
}
// The preview protocol returns these warnings as text; leave unknown messages intact.
function publicationWarning(warning) {
  const warnings = [
    [/^(\d+) 项已选择的成果或关联记录缺少已公开的任务或成果，访客无法查看。$/, "{0} selected results or related records are missing a public task or result. Visitors cannot view them."],
    [/^(\d+) 个已选择文件缺少已公开的成果入口，访客无法查看。$/, "{0} selected files lack a public result page. Visitors cannot view them."]
  ];
  for(const [pattern,en] of warnings) {
    const match=pattern.exec(warning);
    if(match) return I18n.msg(warning, en, match[1]);
  }
  if(warning==="所选页面的任务或成果尚未获准公开。")
    return I18n.msg(warning, "The task or result on this page has not been approved for publication.");
  return warning;
}
function publicationLabel(input, label, cls) {
  const wrap=node("label",undefined,cls);
  I18n.attr(input, "aria-label", label);
  if(input.type==="checkbox") I18n.append(wrap, input, label);
  else I18n.append(wrap, label, input);
  return wrap;
}
function publicationChoices(choices) {
  const select=node("select");
  for(const [key,label] of Object.entries(choices)) {
    const option=node("option",label);option.value=key;select.append(option);
  }
  return select;
}
function publicationCheckbox(){
  const input=node("input");input.type="checkbox";return input;
}
async function openPublisher() {
  const opened=view;
  const current=()=>opened===view;
  const root=node("div",undefined,"publication");
  put(root);
  let base;
  try{base=await api("topic-configuration");}
  catch(e){if(current())status(e.localizedMessage || e.message,true);return;}
  if(!current())return;
  const overview=node("div",undefined,"overview"), editing=node("fieldset");
  const profile=node("section",undefined,"editor"), grid=node("div",undefined,"profile");
  const controls={};
  for(const [key,label] of Object.entries(publicationFields)) {
    let control;
    if(key==="visibility") control=publicationChoices({private:I18n.msg("私有（撤下专题）", "Private (unpublish topic)"),public:I18n.msg("公开", "Public")});
    else if(key==="theme") control=publicationChoices({forest:I18n.msg("林绿", "Forest green"),ocean:I18n.msg("海蓝", "Ocean blue"),plum:I18n.msg("梅紫", "Plum purple")});
    else if(key==="demo") control=publicationCheckbox();
    else if(["name","version"].includes(key)) control=node("input");
    else control=node("textarea");
    controls[key]=control;
    if(control.type!=="checkbox")control.required=true;
    grid.append(publicationLabel(control,label,key==="demo"?"check":key==="steps"?"wide":""));
  }
  profile.append(node("h2",I18n.msg("专题与参与指南", "Topic and participation guide")),grid);
  const selected=new Set(), files=new Map(), catalog=new Map();
  let credits={}, change=0, previewRequest=0, searchRequest=0, nextCursor=null, confirmed=null;
  let pending=null, conflict=false, saving=false;

  const choices=node("section",undefined,"choices"), filter=node("form",undefined,"filter");
  const kind=publicationChoices({"":I18n.msg("全部类型", "All types"),...publicationKinds}), query=node("input");
  query.maxLength=256;
  const search=node("button",I18n.msg("查找", "Search"));search.type="submit";
  filter.append(publicationLabel(kind,I18n.msg("记录类型", "Record type")),publicationLabel(query,I18n.msg("查找研究记录", "Search research records")),search);
  const counter=node("p",undefined,"hint"), cards=node("div",undefined,"cards");
  const inventory=node("details"), cart=node("ul");
  inventory.append(node("summary",I18n.msg("已选记录和文件", "Selected records and files")),cart);
  const more=button(I18n.msg("更多记录", "More records"),()=>find(true),"secondary");more.hidden=true;
  choices.append(node("h2",I18n.msg("选择公开记录和文件", "Choose records and files to publish")),filter,counter,inventory,cards,more);
  const stage=node("section",undefined,"stage");
  const previewBtn=button(I18n.msg("预览发布", "Preview publication"),()=>preview());
  const conflictBox=node("div",undefined,"conflict");conflictBox.hidden=true;
  const previewBox=node("div"), message=node("p",undefined,"pub-status");
  message.setAttribute("role","status");
  const confirmBtn=button(I18n.msg("确认发布", "Confirm publication"),()=>publish());confirmBtn.hidden=true;
  stage.append(node("h2",I18n.msg("核对并发布", "Review and publish")),previewBtn,message,conflictBox,previewBox,confirmBtn);
  editing.append(profile,choices,stage);
  root.append(overview,editing);

  function note(value,bad=false){I18n.text(message, value);message.classList.toggle("bad",bad);}
  function refreshCount(){
    const count=Array.from(files.values()).reduce((n,s)=>n+s.size,0);
    I18n.text(counter, I18n.msg("草稿已选 {0} 条记录、{1} 个文件", "Draft selections: {0} records, {1} files", selected.size, count));
    if(inventory.open)renderInventory();
  }
  // Old grants may no longer appear in discovery, including a tombstoned file.
  function renderInventory(){
    cart.replaceChildren();
    for(const id of selected){
      const li=node("li",undefined,"break");
      I18n.append(li, describe(id), " ", button(I18n.msg("移除此记录", "Remove record"),()=>{
        selected.delete(id);files.delete(id);edited();find(false);
      },"link-like"));
      for(const name of files.get(id)||[]){
        const f=node("div",undefined,"file-choices");
        f.append(button(I18n.msg("移除文件 {0}", "Remove file {0}", name),()=>{
          const names=files.get(id);names.delete(name);if(!names.size)files.delete(id);
          edited();find(false);
        },"link-like"));li.append(f);
      }
      cart.append(li);
    }
  }
  inventory.ontoggle=()=>{if(inventory.open)renderInventory();};
  function showOverview(){
    overview.replaceChildren(node("strong",base.active?I18n.msg("当前专题已公开", "This topic is public"):base.configuration?I18n.msg("当前专题未公开", "This topic is private"):I18n.msg("尚未发布专题", "No topic has been published")));
    if(base.configuration)overview.append(node("small",I18n.msg("配置版本 {0}", "Configuration version {0}", base.configuration),"break"));
    if(base.active)overview.append(button(I18n.msg("准备撤下整个专题", "Prepare to unpublish this topic"),()=>{
      if(pending || saving || conflict)return;
      controls.visibility.value="private";selected.clear();files.clear();edited();find(false);
      note(I18n.msg("草稿已撤下全部记录与文件。请预览后确认撤下专题。", "All records and files have been removed from the draft. Preview it, then confirm to unpublish the topic."));previewBtn.focus();
    },"secondary"));
  }
  function loadProfile(settings) {
    const v=settings||{};
    for(const key of Object.keys(controls)){
      const val=key==="version" || key==="steps" ? v.participation?.[key] : v[key];
      if(key==="demo")controls.demo.checked=val===true;
      else controls[key].value=Array.isArray(val)?val.join("\n"):val??(key==="visibility"?"private":key==="theme"?"forest":"");
    }
    selected.clear();for(const id of v.records||[])selected.add(id);
    files.clear();for(const [id,names] of Object.entries(v.files||{}))files.set(id,new Set(names));
    if(base.requires_reauthorization || (v.visibility==="public" && !base.active)){
      selected.clear();files.clear();controls.visibility.value="private";
      note(I18n.msg("旧公开配置已失效。已保留专题说明，请重新选择可公开的记录和文件。", "The previous publication settings have expired. The topic description has been kept. Select the records and files to publish again."));
    }
    credits=v.credits||{};refreshCount();showOverview();
  }
  function draft(){
    const text={};
    for(const key of ["name","summary","goal","scope"])text[key]=controls[key].value.trim();
    return {...text, roadmap:lines(controls.roadmap.value),maintainers:lines(controls.maintainers.value),
      participation:{version:controls.version.value.trim(),steps:lines(controls.steps.value)},
      theme:controls.theme.value,visibility:controls.visibility.value,demo:controls.demo.checked,credits,
      records:Array.from(selected).sort(),files:Object.fromEntries(Array.from(files,([id,names])=>[id,Array.from(names).sort()])),
      previous:base.configuration};
  }
  function edited(){
    change++;previewRequest++;confirmed=null;confirmBtn.hidden=true;previewBox.replaceChildren();
    if(!conflict)note(I18n.msg("草稿有修改，请重新预览。", "Draft changed. Preview it again before publishing."));
    refreshCount();
  }
  function openRelated(key,id){
    kind.value=Object.hasOwn(publicationKinds,key)?key:"";query.value=id;find(false);
  }
  function card(item){
    const article=node("article",undefined,"publication-record");article.dataset.kind=item.kind;
    const label=publicationKinds[item.kind]||item.kind;
    article.append(node("small",I18n.msg("{0} · {1}", "{0} · {1}", label, item.id),"id"),node("h3",candidateLabel(item) || label));
    if(item.detail)article.append(node("p",item.detail));
    const line=node("div",undefined,"card-actions"), control=publicationCheckbox();
    control.checked=selected.has(item.id);
    line.append(publicationLabel(control,I18n.msg("公开这条记录", "Publish this record"),"check"));
    for(const [key,id] of Object.entries(item.links||{})){
      if(typeof id==="string" && id!==item.id && Object.hasOwn(publicationKinds,key))
        line.append(button(I18n.msg("查看关联{0}", "View related record: {0}", publicationKinds[key]),()=>openRelated(key,id),"link-like"));
    }
    article.append(line);
    const fileInputs=[];
    if(item.kind==="manifest"){
      const choices=node("div",undefined,"file-choices");
      for(const f of item.files||[]){
        const check=publicationCheckbox(), row=node("div");
        check.disabled=!control.checked;check.checked=files.get(item.id)?.has(f.name)||false;
        check.onchange=()=>{
          const chosen=files.get(item.id)||new Set();
          if(check.checked)chosen.add(f.name);else chosen.delete(f.name);
          if(chosen.size)files.set(item.id,chosen);else files.delete(item.id);
          edited();
        };
        row.append(publicationLabel(check,I18n.msg("公开文件 {0}", "Publish file {0}", f.name),"check"),node("small",I18n.msg("{0} 字节 · SHA-256 {1}", "{0} bytes · SHA-256 {1}", f.size, f.sha256),"id"));
        choices.append(row);fileInputs.push(check);
      }
      if(!fileInputs.length)choices.append(node("small",I18n.msg("没有可选文件。", "No files to select.")));
      article.append(choices);
    }
    control.onchange=()=>{
      if(control.checked)selected.add(item.id);
      else{selected.delete(item.id);files.delete(item.id);}
      for(const input of fileInputs){input.disabled=!control.checked;if(!control.checked)input.checked=false;}
      edited();
    };
    return article;
  }
  async function find(append){
    const request=++searchRequest;
    const body={limit:20};
    if(kind.value)body.kind=kind.value;
    if(query.value.trim())body.query=query.value.trim();
    if(append && nextCursor)body.cursor=nextCursor;
    more.hidden=true;
    if(!append){cards.replaceChildren();nextCursor=null;}
    try{
      const result=await api("topic-candidates",body);
      if(!current() || request!==searchRequest)return;
      for(const item of result.items){catalog.set(item.id,item);cards.append(card(item));}
      if(!cards.children.length)cards.append(node("p",I18n.msg("没有匹配的项目记录。", "No matching project records."),"hint"));
      nextCursor=result.next_cursor;more.hidden=!nextCursor;if(inventory.open)renderInventory();
    }catch(e){if(current() && request===searchRequest)status(e.localizedMessage || e.message,true);}
  }
  // A changed filter always starts a new cursor chain.
  filter.onsubmit=e=>{e.preventDefault();find(false);};
  kind.onchange=()=>find(false);
  query.oninput=()=>{searchRequest++;more.hidden=true;nextCursor=null;};
  grid.addEventListener("input",edited);
  grid.addEventListener("change",e=>{if(e.target.tagName==="SELECT")edited();});

  function describe(id){
    const item=catalog.get(id);
    return item ? I18n.join([publicationKinds[item.kind] || item.kind, candidateLabel(item), id.slice(0,8)], " · ", " · ") : id;
  }
  function showDiff(diff){
    const box=node("div",undefined,"diff-grid");
    for(const [key,label] of Object.entries({added:I18n.msg("新增公开", "Newly public"),kept:I18n.msg("继续公开", "Still public"),removed:I18n.msg("撤下公开", "No longer public")})){
      const records=diff.records[key], granted=diff.files[key], group=node("details");
      group.append(node("summary",I18n.msg("{0} · {1} 条记录 / {2} 个文件", "{0} · {1} records / {2} files", label, records.length, granted.length)));
      const ul=node("ul");
      records.forEach(id=>ul.append(node("li",describe(id))));
      granted.forEach(f=>ul.append(node("li",f.name+" · "+f.manifest.slice(0,8))));
      group.append(ul);box.append(group);
    }
    return box;
  }
  function recordPreview(projection, area, browse) {
    area.replaceChildren();
    if(!projection){area.append(node("p",I18n.msg("匿名访客无法读取此内容。", "Visitors cannot view this content.")));return;}
    const home=projection.topic, task=projection.task, result=projection.result;
    if(home){
      area.append(node("h3",home.name),node("p",home.summary),facts([
        [I18n.msg("研究目标", "Research goal"),home.goal],[I18n.msg("维护者", "Maintainers"),I18n.join(home.maintainers, "、", ", ")],[I18n.msg("公开范围", "Public scope"),home.scope],
        [I18n.msg("研究路线", "Research roadmap"),home.roadmap.join(" → ")],[I18n.msg("指南版本", "Guide version"),home.participation.version],
        [I18n.msg("参与步骤", "Participation steps"),home.participation.steps.join("\n")],
        [I18n.msg("已公开", "Published"),I18n.msg("{0} 个任务版本 · {1} 项成果", "{0} task versions · {1} results", projection.counts.tasks, projection.counts.results)]
      ]));
      for(const t of projection.tasks)area.append(button(I18n.msg("预览任务 · {0}", "Preview task · {0}", t.title),()=>browse("tasks",t.id),"link-like"));
    }else if(task){
      area.append(node("h3",task.title),node("p",task.statement),facts([
        [I18n.msg("固定任务版本", "Fixed task version"),task.id],[I18n.msg("交付物", "Deliverables"),I18n.join(task.outputs, "、", ", ")],[I18n.msg("验收条件", "Acceptance criteria"),task.acceptance],[I18n.msg("检查方法", "Check method"),task.method],
        [I18n.msg("领取条件", "Claim eligibility"),task.claimability.claimable?I18n.msg("可领取", "Available to claim"):I18n.join(availabilityReasons(task.claimability), "；", "; ")]
      ]));
      for(const r of task.results)area.append(button(I18n.msg("预览成果 · {0}", "Preview result · {0}", r.statement),()=>browse("results",r.id),"link-like"));
    }else if(result){
      area.append(node("h3",result.statement),node("p",result.scope));
      for(const f of result.files){
        const detail=node("details");detail.append(node("summary",I18n.msg("{0} · {1} 字节", "{0} · {1} bytes", f.name, f.size)),node("code",f.sha256));
        if(Object.hasOwn(f,"text"))detail.append(node("pre",f.text));area.append(detail);
      }
      for(const report of result.machine)area.append(facts([
        [I18n.msg("机器检查", "Automated check"),report.outcome+" · "+report.method],[I18n.msg("检查范围", "Check scope"),I18n.join(report.checks.map(c=>c.scope).filter(Boolean), "；", "; ")],
        [I18n.msg("检查限制", "Check limitations"),report.limitations]
      ]));
      for(const review of result.reviews)area.append(node("p",I18n.msg("审阅 · {0} · {1}", "Review · {0} · {1}", review.verdict, review.rationale)));
      for(const decision of result.decisions)area.append(node("p",I18n.msg("采纳决定 · {0} · {1}", "Adoption decision · {0} · {1}", decision.decision, decision.rationale)));
    }
    area.append(details(I18n.msg("访客可读取的完整数据", "Full data visible to visitors"),projection));
  }
  function buildPreview(result, payload){
    const metadata=node("details");metadata.append(node("summary",I18n.msg("专题信息改动", "Topic information changes")),compareConfigs(base,false));
    previewBox.replaceChildren(node("h3",I18n.msg("逐项公开授权变更", "Publication permissions by item")),showDiff(result.diff),metadata);
    if(result.warnings?.length){
      const ul=node("ul");for(const w of result.warnings)ul.append(node("li",publicationWarning(w)));previewBox.append(ul);
    }
    const shell=node("div",undefined,"preview-body"), panel=node("div",undefined,"snapshot");
    shell.append(node("h3",I18n.msg("匿名访客预览", "Public visitor preview")),panel);previewBox.append(shell);
    const home=result.projection,stamp=change;
    let page=0;
    async function browse(section,id){
      const seq=++page;panel.replaceChildren(node("p",I18n.msg("正在读取预览…", "Loading preview…")));
      try{
        const answer=await api("topic-preview",{settings:payload,section,id});
        if(!current() || stamp!==change || seq!==page || !shell.isConnected)return;
        recordPreview(answer.projection,panel,browse);
        panel.prepend(button(I18n.msg("返回专题主页预览", "Back to topic home preview"),()=>{++page;recordPreview(home,panel,browse);},"link-like"));
      }catch(e){if(current() && stamp===change && seq===page && shell.isConnected){
        if(e.code==="topic_head_changed")await showConflict();
        else {panel.replaceChildren(node("p",e.localizedMessage || e.message,"bad"));panel.prepend(button(I18n.msg("返回专题主页预览", "Back to topic home preview"),()=>recordPreview(home,panel,browse),"link-like"));}
      }}
    }
    recordPreview(home,panel,browse);
  }
  async function preview(){
    if(saving || conflict || pending)return;
    for(const input of Object.values(controls))if(!input.reportValidity())return;
    const request=++previewRequest,payload=draft();
    confirmed=null;confirmBtn.hidden=true;previewBox.replaceChildren();note(I18n.msg("正在核对发布范围…", "Checking publication settings…"));
    try{
      const result=await api("topic-preview",{settings:payload});
      if(!current() || request!==previewRequest)return;
      buildPreview(result,payload);
      confirmed={payload,key:crypto.randomUUID()};confirmBtn.hidden=false;
      I18n.text(confirmBtn, payload.visibility==="public"?I18n.msg("确认发布", "Confirm publication"):I18n.msg("确认撤下专题", "Confirm unpublishing"));
      note(I18n.msg("请核对公开范围和访客预览后确认。", "Review the publication scope and visitor preview, then confirm."));
    }catch(e){
      if(!current() || request!==previewRequest)return;
      if(e.code==="topic_head_changed")await showConflict();else note(e.localizedMessage || e.message,true);
    }
  }
  function compareConfigs(server,conflicting=true){
    const local=draft(), latest=server.settings||{};
    const list=node("div");
    const labels={...publicationFields,participation:I18n.msg("参与指南", "Participation guide"),records:I18n.msg("已选记录", "Selected records"),files:I18n.msg("已选文件", "Selected files"),credits:I18n.msg("署名别名", "Public display names")};
    function valueText(key,v){
      if(key==="records")return I18n.join((v||[]).map(describe), "\n", "\n");
      if(key==="files")return Object.entries(v||{}).flatMap(([id,names])=>names.map(name=>name+" · "+id)).join("\n");
      return typeof v==="string"?v:pretty(v??null);
    }
    for(const key of Object.keys(local)){
      if(key==="previous" || (!conflicting && (key==="records" || key==="files")))continue;
      const a=valueText(key,local[key]),b=valueText(key,latest[key]);
      if(String(a)===String(b))continue;
      const d=node("details"),columns=node("div",undefined,"compare");
      for(const [title,value] of [[I18n.msg("当前草稿", "Current draft"),a],[conflicting?I18n.msg("对方已保存", "Saved by another maintainer"):I18n.msg("当前配置", "Current configuration"),b]]){
        const item=node("div");item.append(node("strong",title),node("pre",value));columns.append(item);
      }
      d.append(node("summary",labels[key]||key),columns);list.append(d);
    }
    if(!list.children.length)list.append(node("p",conflicting?I18n.msg("所选公开内容一致，配置版本已更新。", "The selected public content is the same. The configuration version has changed."):I18n.msg("专题说明与当前配置一致。", "Topic information matches the current configuration.")));
    return list;
  }
  async function showConflict(){
    confirmed=null;pending=null;confirmBtn.hidden=true;previewBtn.disabled=true;previewBox.replaceChildren();
    conflict=true;profile.inert=true;choices.inert=true;conflictBox.hidden=false;conflictBox.replaceChildren(node("h3",I18n.msg("发布版本冲突", "Publication version conflict")));
    note(I18n.msg("这份草稿仍在当前页面。", "Your draft is still on this page."));
    try{
      const latest=await api("topic-configuration");if(!current())return;
      conflictBox.append(node("p",I18n.msg("其他维护者已保存新版本 {0}。比较后选择处理方式。", "Another maintainer saved version {0}. Compare it with your draft before choosing how to proceed.", latest.configuration),"break"),
        compareConfigs(latest));
      const resolve=(keep)=>{
        base=latest;if(!keep)loadProfile(latest.settings);else showOverview();
        conflict=false;profile.inert=false;choices.inert=false;conflictBox.hidden=true;previewBtn.disabled=false;
        edited();find(false);note(I18n.msg("已选用新的基准版本。请核对草稿并重新预览。", "The new base version is in use. Review your draft and preview it again."));
      };
      conflictBox.append(button(I18n.msg("载入最新配置，放弃这份草稿", "Load latest configuration and discard this draft"),()=>resolve(false),"secondary"),
        button(I18n.msg("保留草稿，按最新版本重新预览", "Keep draft and preview against latest version"),()=>resolve(true),"secondary"));
    }catch(e){if(current())conflictBox.append(node("p",e.localizedMessage || e.message,"bad"),button(I18n.msg("重新读取最新配置", "Reload latest configuration"),showConflict,"secondary"));}
  }
  async function publish(){
    const request=pending||confirmed;
    if(!request || conflict || saving)return;
    saving=true;editing.disabled=true;note(I18n.msg("正在保存配置…", "Saving configuration…"));
    try{
      const result=await api("topic-configure",request.payload,request.key);
      if(!current())return;
      base={configuration:result.configuration,settings:request.payload,active:request.payload.visibility==="public"};
      confirmed=null;pending=null;change++;previewRequest++;confirmBtn.hidden=true;previewBtn.disabled=false;
      showOverview();previewBox.replaceChildren();note(I18n.msg("专题配置已保存", "Topic configuration saved"));status(I18n.msg("专题配置已保存", "Topic configuration saved"));
    }catch(e){
      if(!current())return;
      if(e.code==="topic_head_changed"){pending=null;await showConflict();}
      else if(e.httpStatus>=400 && e.httpStatus<500){pending=null;confirmed=null;confirmBtn.hidden=true;note(e.localizedMessage || e.message,true);}
      else{
        pending=request;I18n.text(confirmBtn, I18n.msg("重试原发布请求", "Retry original publication request"));note(I18n.msg("发布结果待确认。重试会使用原配置和原请求键。", "The publication outcome is unknown. Retrying uses the original configuration and request key."),true);
      }
    }finally{
      saving=false;
      if(current()){
        editing.disabled=false;
        for(const section of [profile,choices])section.inert=Boolean(pending)||conflict;
        if(pending)previewBtn.disabled=true;
      }
    }
  }
  loadProfile(base.settings);find(false);
}
