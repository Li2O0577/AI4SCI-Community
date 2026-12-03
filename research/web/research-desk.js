"use strict";

const nodeKinds={problem:I18n.msg("问题", "Problem"),route:I18n.msg("候选路线", "Candidate approach"),package:I18n.msg("工作包", "Work package"),milestone:I18n.msg("里程碑", "Milestone"),task:I18n.msg("任务", "Task")};
const discussionKinds={idea:I18n.msg("研究想法", "Research idea"),literature:I18n.msg("文献", "Literature"),question:I18n.msg("疑问", "Question"),summary:I18n.msg("阶段总结", "Progress summary"),negative:I18n.msg("失败经验", "Lessons from unsuccessful attempts"),
  counterexample:I18n.msg("反例", "Counterexample"),blocker:I18n.msg("阻碍", "Obstacle"),observation:I18n.msg("观察", "Observation")};
const pairs=obj=>Object.entries(obj);
const choices=(rows,label)=>rows.map(r=>[r.id,label(r)]);
const emptyChoice=label=>[["",label]];
const refreshDesk=run=>()=>{++view;byId("content").replaceChildren();status("");run();};

async function planDesk(){
  const here=view;
  try{
    const [map,tasks,history,researchDiagram]=await Promise.all([api("research-map",{diagram:true}),api("tasks"),
      api("plan-history",{limit:25,order:"desc"}),import("/research-map.js").then(module=>module.loadResearchDiagram())]);
    if(here!==view)return;
    const nodes=Object.entries(map.nodes), pick=nodes.map(([k,n])=>[k,n.title]);
    const taskOptions=choices(tasks.tasks,r=>r.data.title);
    const revisions=new Map(tasks.tasks.map(r=>[r.id,r.data]));
    for(const [,n] of nodes){
      if(n.revision && !revisions.has(n.revision))
        taskOptions.push([n.revision,I18n.msg("{0}（路线固定的历史版本）", "{0} (historical version pinned to this route)", n.title)]);
    }
    const post=fields.proposalPost;fields.proposalPost=null;
    const outcomes=Object.fromEntries(map.problems.map(p=>[p.node,p]));
    const box=node("section");box.append(node("h2",I18n.msg("问题与研究路线", "Research questions and roadmap")));put(box);
    const stages = new Map(tasks.tasks.map(t => [t.id, t.coordination?.state === "ready"
      ? (t.claimability?.claimable ? "ready" : "blocked") : t.coordination?.state]));
    const diagramNodes = nodes.map(([key,n]) => ({...n, key}));
    for (const n of diagramNodes) if (n.revision && !stages.has(n.revision)) stages.set(n.revision, "historical");
    box.append(researchDiagram({nodes:diagramNodes, premises:map.scientific_links,materials:map.material_links, problems:map.problems, stages,
      actions:{
        task:revision=>button(I18n.msg("查看任务与讨论", "View task and discussion"),()=>openRecordDiscussion("revision",revision,
          revisions.get(revision)?.title||nodes.find(([,n])=>n.revision===revision)?.[1].title||I18n.msg("选定的任务版本", "Selected task version"))),
        result:claim=>recordDetail(I18n.msg("查看固定成果", "View pinned result"),"claim",claim),
        edit:["lead","member"].includes(session.role) ? key=>{
          edit(key,map.nodes[key]); editor.scrollIntoView({block:"start"}); editor.querySelector("[name=title]").focus();
        } : null,
      }}));
    if(history.items.length)box.append(details(I18n.msg("路线修订与变更影响", "Roadmap revisions and affected work"),history.items.map(h=>({
      revision:h.id,changed:map.nodes[h.changed]?.title||h.changed,affected:h.affected.map(k=>map.nodes[k]?.title||k),author:h.author}))));
    const editor=node("section");put(editor);
    function edit(key="",existing={}){
      const handoffControls=new Map();
      const handoffArea=node("div");
      function controlsFor(k){
        if(!handoffControls.has(k)){
          const source=map.nodes[k], revision=revisions.get(source.revision), saved=existing.handoffs?.[k]||{};
          const names=revision?.contract?.outputs?.map(o=>o.path)||revision?.required_outputs||saved.files||[];
          const conditions=[["submitted",I18n.msg("材料已提交", "Materials submitted")],["verified",I18n.msg("独立机器检查通过", "Independent automated check passed")],["adopted",I18n.msg("专家已采纳", "Adopted by experts")]];
          if(revision?.contract?.github || saved.condition==="merged")conditions.push(["merged",I18n.msg("专家已采纳且指定材料已合入", "Adopted by experts and specified materials merged")]);
          const condition=formField(["condition_"+k,I18n.msg("{0} · 交接条件", "{0} · Handoff condition", source.title),"text",saved.condition||"submitted",conditions]);
          const files=formField(["files_"+k,I18n.msg("{0} · 允许下游下载的交付物", "{0} · Outputs available to downstream tasks", source.title),"multi?",saved.files||[],names]);
          handoffControls.set(k,{condition,files});
        }
        return handoffControls.get(k);
      }
      editor.replaceChildren(actionForm(key?I18n.msg("提出修改", "Propose changes"):I18n.msg("提出拆分方案", "Propose a research plan"),[
        ["key",I18n.msg("稳定标识", "Stable identifier"),"text",key||"node-"+crypto.randomUUID().slice(0,8)],["title",I18n.msg("节点名称", "Node name"),"text",existing.title||""],
        ["type",I18n.msg("节点类别", "Node type"),"text",existing.type||"problem",pairs(nodeKinds)],["parent",I18n.msg("所属问题或路线", "Parent question or route"),"text?",existing.parent||"",[...emptyChoice(I18n.msg("顶层", "Top level")),...pick.filter(([k])=>k!==key)]],
        ["revision",I18n.msg("对应任务版本", "Linked task version"),"text?",existing.revision||"",[...emptyChoice(I18n.msg("选择任务时填写", "Select for task nodes")),...taskOptions]],
        ["depends",I18n.msg("等待哪些任务完成", "Task dependencies"),"multi?",existing.depends_on||[],nodes.filter(([k,n])=>k!==key&&n.type==="task").map(([k,n])=>[k,n.title])],
        ["summary",I18n.msg("研究范围或里程碑说明", "Scope or milestone description"),"long?",existing.summary||""],["rationale",I18n.msg("提案理由", "Reason for the proposal"),"text"]],
        v=>{
          const handoffs=Object.fromEntries(v.depends.map(k=>{
            const {condition,files}=controlsFor(k);
            return [k,{...existing.handoffs?.[k],condition:condition.lastElementChild.value,
              files:[...files.lastElementChild.selectedOptions].map(o=>o.value)}];
          }));
          const spec={previous:map.plan,key:v.key,rationale:v.rationale,node:{type:v.type,title:v.title,parent:v.parent||null,
          summary:v.summary,...(existing.question?{question:existing.question}:{}),...(v.type==="task"?{revision:v.revision,depends_on:v.depends,handoffs}:{})}};
          return post?{post,kind:"plan_proposal",spec}:spec;},post?"discussion-derive":"plan-propose",refreshDesk(planDesk)));
      if(key)editor.querySelector("[name=key]").readOnly = true;
      const depends=editor.querySelector('[name="depends"]');
      depends.closest("label").after(handoffArea);
      const showFields=()=>{
        handoffArea.replaceChildren();
        for(const option of depends.selectedOptions){
          const {condition,files}=controlsFor(option.value);
          handoffArea.append(condition,files);
        }
        // A cached control may have been detached when the language changed.
        I18n.refresh(handoffArea);
      };
      depends.addEventListener("change",showFields);showFields();
    }
    if(["lead","member"].includes(session.role))edit();
    for(const proposal of map.proposals){
      const p=proposal.data, card=node("article",undefined,"entry");
      card.append(node("h3",p.nodes[p.key]?.title||p.key),node("p",p.rationale),details(I18n.msg("提议后的结构", "Proposed structure"),p.nodes));put(card);
      if(session.role==="lead")card.append(actionForm(I18n.msg("处理拆分提案", "Review plan proposal"),[["decision",I18n.msg("审批决定", "Decision"),"text","approve",[["approve",I18n.msg("批准", "Approve")],["decline",I18n.msg("退回", "Return for revision")]]],["rationale",I18n.msg("审批说明", "Decision rationale"),"text"]],
        v=>({...v,proposal:proposal.id}),"plan-decide",refreshDesk(planDesk)));
    }
    if(session.role==="integrator" && map.problems.length){
      const sourcePage=cursor=>api("results-search",{state:"adopted",limit:25,cursor});
      const first=await sourcePage(null);if(here!==view)return;
      const form=actionForm(I18n.msg("整合研究成果", "Integrate research results"),[["node",I18n.msg("研究问题", "Research question"),"text",map.problems[0].node,map.problems.map(p=>[p.node,map.nodes[p.node].title])],
        ["claims",I18n.msg("采纳的来源", "Adopted sources"),"multi",[],choices(first.items,i=>i.title)],
        ["summary",I18n.msg("综合结论与依据", "Conclusion and supporting evidence"),"long"],["gaps",I18n.msg("剩余缺口（每行一项）", "Remaining gaps (one per line)"),"long?"],
        ["state",I18n.msg("问题结论", "Research status"),"text","partial",[["partial",I18n.msg("局部进展", "Partial progress")],["resolved",I18n.msg("确认解决", "Resolved")],["reopened",I18n.msg("重新开放", "Reopened")]]]],
        v=>({...v,gaps:lines(v.gaps),previous:outcomes[v.node].integration,plan:map.plan}),"problem-integrate",refreshDesk(planDesk));
      put(form);
      const source=form.querySelector('[name="claims"]');
      if(!first.items.length)source.parentElement.after(node("p",I18n.msg("当前没有可供整合的已采纳成果。", "There are no adopted results available to integrate.")));
      if(first.next_cursor){
        let cursor=first.next_cursor;
        const more=button(I18n.msg("加载更多已采纳成果", "Load more adopted results"),async()=>{
          more.disabled=true;
          try{
            const page=await sourcePage(cursor);if(here!==view)return;
            for(const item of page.items)source.add(new Option(item.title,item.id));
            cursor=page.next_cursor;if(!cursor)more.remove();
          }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}
          finally{more.disabled=false;}
        },"secondary");
        source.parentElement.after(more);
      }
    }
  }catch(e){if(here===view){
    status(e.localizedMessage || e.message,true);
    put(button(I18n.msg("重新读取研究路线", "Reload research roadmap"),refreshDesk(planDesk),"secondary"));
  }}
}

async function coordinationDesk(){
  const here=view;
  try{
    const [board,list]=await Promise.all([api("coordination"),api("tasks")]);if(here!==view)return;
    const options=choices(list.tasks,r=>r.data.title), titles=Object.fromEntries(options);
    put(node("h2",I18n.msg("任务分派与资源", "Task assignments and resources")));
    if(board.providers.length)put(details(I18n.msg("执行器最近联系与到期时间", "Latest executor contact and expiry"),board.providers));
    const profile=board.profiles.find(p=>p.data.actor===session.actor);
    if(session.role==="member"){
      if(profile)put(actionForm(I18n.msg("登记执行器在线心跳", "Send executor heartbeat"),[["ttl_seconds",I18n.msg("有效秒数", "Validity period (seconds)"),"text","120"]],
        v=>({ttl_seconds:Number(v.ttl_seconds)}),"executor-heartbeat",refreshDesk(coordinationDesk)));
      if(board.my_capacity)put(details(I18n.msg("本责任成员的资源承诺", "Resources committed by this member"),board.my_capacity));
      put(actionForm(I18n.msg("登记执行资源", "Register execution resources"),[["tags",I18n.msg("能力标签（每行一项）", "Capability tags (one per line)"),"long?",(profile?.data.tags||[]).join("\n")],
        ["available",I18n.msg("可用资源及数量 JSON", "Available resources and quantities (JSON)"),"long",pretty(profile?.data.available||{})],
        ["environment",I18n.msg("执行环境", "Execution environment"),"text",profile?.data.environment||""],
        ["conditions",I18n.msg("使用条件", "Conditions of use"),"long?",profile?.data.conditions||""]],
        v=>({tags:lines(v.tags),available:JSON.parse(v.available),environment:v.environment,conditions:v.conditions,previous:profile?.id||null}),
        "resource-profile",refreshDesk(coordinationDesk)));
      if(options.length)put(actionForm(I18n.msg("申请任务", "Apply for a task"),[["revision",I18n.msg("申请的任务", "Task requested"),"text",options[0][0],options],["reason",I18n.msg("申请理由", "Reason for applying"),"text"]],
        v=>v,"task-apply",refreshDesk(coordinationDesk)));
    }
    const managed=session.role==="lead"?options:choices(list.tasks.filter(r=>r.data.task_owner===session.actor),r=>r.data.title);
    if(managed.length && board.members.length){
      const people=board.members.map(m=>[m.actor,m.actor+(m.agent?" · Agent":"")]);
      put(actionForm(I18n.msg("指派任务", "Assign a task"),[["revision",I18n.msg("指派的任务", "Task to assign"),"text",managed[0][0],managed],["actor",I18n.msg("执行者", "Assignee"),"text",people[0][0],people],
        ["ttl_seconds",I18n.msg("邀请有效秒数", "Invitation validity (seconds)"),"number",86400],["reason",I18n.msg("指派说明", "Assignment notes"),"text"]],
        v=>({...v,ttl_seconds:Number(v.ttl_seconds)}),"task-offer",refreshDesk(coordinationDesk)));
      for(const offer of [...board.offers,...board.assigned_leases].filter(o=>managed.some(([id])=>id===o.data.revision))){
        const label=(titles[offer.data.revision]||offer.data.revision)+" · "+offer.data.actor;
        const accepted=offer.status==="accepted";
        put(node("p",accepted
          ? I18n.msg("{0} · 执行中；撤销或改派将结束当前租约", "{0} · In progress. Revoking or reassigning ends the current lease.", label)
          : I18n.msg("{0} · 邀请截至 {1}", "{0} · Invitation expires {1}", label, I18n.date(offer.expires_at))));
        put(actionForm(accepted ? I18n.msg("终止已接受的指派 · {0}", "End accepted assignment · {0}", label)
          : I18n.msg("撤销邀请 · {0}", "Revoke invitation · {0}", label),[["reason",I18n.msg("撤销原因", "Reason for revoking"),"text"]],v=>({...v,offer:offer.id}),
          "task-revoke",refreshDesk(coordinationDesk)));
        const alternates=people.filter(([id])=>id!==offer.data.actor);
        if(alternates.length)put(actionForm(I18n.msg("重新分派 · {0}", "Reassign · {0}", label),[["actor",I18n.msg("新执行者", "New assignee"),"text",alternates[0][0],alternates],
          ["ttl_seconds",I18n.msg("新邀请有效秒数", "New invitation validity (seconds)"),"number",86400],["reason",I18n.msg("改派原因", "Reason for reassignment"),"text"]],
          v=>({...v,offer:offer.id,ttl_seconds:Number(v.ttl_seconds)}),"task-reassign",refreshDesk(coordinationDesk)));
      }
      for(const a of board.applications.filter(a=>managed.some(([id])=>id===a.data.revision)))put(actionForm(I18n.msg("批准申请 · {0} · {1}", "Approve application · {0} · {1}", a.actor, titles[a.data.revision]),
        [["reason",I18n.msg("分派说明", "Assignment notes"),"text",a.data.reason]],v=>({...v,revision:a.data.revision,application:a.id,actor:a.actor}),
        "task-offer",refreshDesk(coordinationDesk)));
    }
    for(const offer of board.offers){
      if(session.role!=="member"||offer.data.actor!==session.actor)continue;
      put(node("p",I18n.msg("邀请截至 {0}", "Invitation expires {0}", I18n.date(offer.expires_at))));
      put(actionForm(I18n.msg("回应指派 · {0}", "Respond to assignment · {0}", titles[offer.data.revision] || offer.data.revision),[
        ["answer",I18n.msg("是否接受", "Accept this assignment?"),"text","accept",[["accept",I18n.msg("接受", "Accept")],["decline",I18n.msg("拒绝", "Decline")]]]],
        v=>({...v,offer:offer.id}),"task-respond",r=>{
          if(r.ticket){fields.ticket=r.ticket;fields.revisionLink=null;fields.revision=r.ticket.revision;openPage("deliver");refreshDesk(uploadContract)();}
          else refreshDesk(coordinationDesk)();
        }));
    }
    for(const r of board.recommendations)put(node("p",I18n.msg("{0} · 优先级 {1} · 匹配执行者 {2}",
      "{0} · Priority {1} · Matching assignees: {2}", r.title, r.priority,
      r.candidates.length ? I18n.join(r.candidates, "、", ", ") : I18n.msg("暂无", "None"))));
    put(details(I18n.msg("运行中的执行与历史状态", "Current and past attempts"),board.attempts.map(a=>({...a,task:titles[a.revision]}))),
        details(I18n.msg("验证作业队列", "Validation job queue"),board.verification_queue),details(I18n.msg("上报用量与额度", "Reported usage and limits"),{usage:board.usage,limits:board.limits}));
    if(session.role==="lead"||session.role==="admin"){
      put(actionForm(I18n.msg("保存资源额度", "Save resource limits"),[["revision",I18n.msg("额度范围", "Scope of limit"),"text?","",[...emptyChoice(I18n.msg("整个专题", "Entire project")),...options]],["limits",I18n.msg("额度单位与数量 JSON", "Resource units and limits (JSON)"),"long","{}"]],
        v=>({revision:v.revision||null,limits:JSON.parse(v.limits),previous:board.limits.find(l=>l.data.revision===(v.revision||null))?.id||null}),"resource-limit",refreshDesk(coordinationDesk)));
    }
    const mine=board.attempts.filter(a=>a.actor===session.actor).map(a=>[a.id,I18n.join([titles[a.revision] || I18n.msg("任务", "Task"), memberStates[a.status] || a.status, a.id.slice(0,6)])]);
    if(session.role==="member"&&mine.length)put(actionForm(I18n.msg("上报实际用量", "Report actual usage"),[["attempt",I18n.msg("执行记录", "Attempt"),"text",mine[0][0],mine],["amounts",I18n.msg("实际使用量 JSON", "Actual usage (JSON)"),"long","{}"]],
      v=>({...v,amounts:JSON.parse(v.amounts)}),"resource-log",refreshDesk(coordinationDesk)));
  }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}
}

function openRecordDiscussion(kind,id,title){
  fields.forumRecord={kind,id,title};
  fields.forumSubject=id;
  openPage("community");
}

async function forumDesk(filter={}){
  const here=view;
  try{
    const subject=filter.subject??fields.forumSubject??"";
    const params={...filter};if(subject)params.subject=subject;else delete params.subject;
    if(!params.category)delete params.category;
    const writable=["lead","member","reviewer","integrator","admin"].includes(session.role);
    const [posts,map,tasks,queue,updates,materials]=await Promise.all([
      api("knowledge-search",params),api("research-map"),api("tasks"),api("queue",{limit:100}),api("discussion-updates",{limit:10}),
      writable?api("discussion-materials",{limit:100,order:"desc"}):Promise.resolve({items:[]})]);
    if(here!==view)return;
    const anchors=[["topic",session.project],...Object.entries(map.nodes).map(([k,n])=>["node:"+k,n.title]),
      ...tasks.tasks.map(r=>["revision:"+r.id,r.data.title]),...queue.items.map(c=>["claim:"+c.claim,c.statement_excerpt]),
      ...map.proposals.map(p=>["plan_proposal:"+p.id,I18n.msg("拆分提案 · {0}", "Plan proposal · {0}", p.data.rationale)])];
    const target=fields.forumRecord;
    const targetKey=target?.id===subject ? target.kind+":"+target.id : "";
    if(targetKey && !anchors.some(([key])=>key===targetKey))anchors.push([targetKey,target.title]);
    function decode(value){
      const [kind,id]=value.split(":");
      return kind==="topic"?{kind}:{kind,id,...(kind==="node"?{plan:map.plan}:{})};
    }
    const search=node("form"), query=node("input"), category=node("select"),scope=node("select"), go=node("button",I18n.msg("检索", "Search"));
    I18n.attr(query,"aria-label",I18n.msg("检索关键词", "Search terms"));I18n.attr(query,"placeholder",I18n.msg("关键词", "Keywords"));query.value=params.query||"";
    for(const [key,label] of [...emptyChoice(I18n.msg("所有类型", "All types")),...pairs(discussionKinds)]){
      const opt=node("option",label);opt.value=key;category.append(opt);
    }
    I18n.attr(category,"aria-label",I18n.msg("筛选讨论类型", "Filter by discussion type"));category.value=params.category||"";
    for(const [key,label] of [...emptyChoice(I18n.msg("所有对象", "All subjects")),...anchors]){
      const opt=node("option",label);opt.value=key?decode(key).id||session.project:"";scope.append(opt);
    }
    I18n.attr(scope,"aria-label",I18n.msg("筛选讨论对象", "Filter by discussion subject"));scope.value=subject;
    search.append(query,category,scope,go);put(search);
    search.onsubmit=ev=>{ev.preventDefault();fields.forumSubject=scope.value;
      refreshDesk(()=>forumDesk({query:query.value,category:category.value,subject:scope.value}))();};
    const editor=node("section");put(editor);
    function compose(parent=null){
      const defaultAnchor=targetKey||anchors.find(([s])=>decode(s).id===subject)?.[0]||"topic";
      const inputs=[["anchor",I18n.msg("关联研究对象", "Related research subject"),"text",defaultAnchor,anchors],["category",I18n.msg("讨论类型", "Discussion type"),"text","idea",pairs(discussionKinds)],
        ["title",I18n.msg("讨论标题", "Discussion title"),"text",parent ? String(I18n.msg("回复 · {0}", "Reply · {0}", parent.data.title)) : ""],["text",I18n.msg("讨论内容", "Discussion text"),"long"],
        ["files",I18n.msg("附上成果材料", "Attach result files"),"multi?",[],materials.items.map((m,i)=>[String(i),m.title+" · "+m.name])],
        ["quote",I18n.msg("引用讨论", "Quote a discussion"),"text?","",[...emptyChoice(I18n.msg("不引用", "No quotation")),...choices(posts.items,r=>r.data.title)]]];
      editor.replaceChildren(actionForm(parent?I18n.msg("提交回复", "Post reply"):I18n.msg("发表讨论", "Start discussion"),inputs,v=>({
        anchor:decode(v.anchor),category:v.category,title:v.title,text:v.text,attachments:v.files.map(i=>({manifest:materials.items[i].manifest,name:materials.items[i].name})),quotes:v.quote?[v.quote]:[],
        ...(parent?{reply_to:parent.id}:{})}),"discussion-post",refreshDesk(()=>forumDesk(filter))));
    }
    if(writable)compose();
    if(updates.items.length)put(details(I18n.msg("我的讨论更新", "My discussion updates"),updates.items.map(r=>({title:r.data.title,author:r.actor}))));
    for(const item of posts.items){
      const d=item.data,card=node("article",undefined,"entry");
      card.append(node("h3",d.title),node("p",I18n.join([discussionKinds[d.category] || d.category, item.actor])),node("p",d.text));put(card);
      if(d.reply_to||d.quotes.length)card.append(node("p",d.reply_to?I18n.msg("此条为讨论回复", "This is a reply"):I18n.msg("包含引用", "Includes a quotation")),details(I18n.msg("回复与引用", "Replies and quotations"),{reply_to:d.reply_to,quotes:d.quotes}));
      for(const [i,file] of d.attachments.entries())card.append(button(I18n.msg("保存附件 {0}", "Save attachment {0}", file.name),async()=>{
        try{const a=await api("discussion-file",{post:item.id,index:i});saveArtifact(a.name,a.entry);}catch(e){status(e.localizedMessage || e.message,true);}
      }));
      if(writable)card.append(button(I18n.msg("回复", "Reply"),()=>{compose(item);editor.scrollIntoView();}));
      if(session.role==="lead")card.append(button(I18n.msg("由讨论建立任务", "Create task from discussion"),()=>{fields.derivePost=item.id;openPage("tasks");refreshDesk(contractDesk)();}));
      if(["lead","member"].includes(session.role))card.append(button(I18n.msg("由讨论提出拆分", "Propose a research plan from discussion"),()=>{fields.proposalPost=item.id;openPage("organization");}));
      for(const l of item.links)card.append(node("p",I18n.msg("衍生工作 · {0}", "Related work · {0}",
        tasks.tasks.find(r=>r.id===l.target)?.data.title || I18n.msg("拆分提案", "Plan proposal"))));
    }
    if(!posts.items.length)put(node("p",I18n.msg("没有匹配的讨论。", "No discussions match your search.")));
    if(posts.next_cursor)put(button(I18n.msg("下一页讨论", "Next page of discussions"),refreshDesk(()=>forumDesk({...filter,cursor:posts.next_cursor}))));
  }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}
}

function saveArtifact(name,entry){
  const bytes=typeof entry.text==="string"?new TextEncoder().encode(entry.text):Uint8Array.from(atob(entry.base64),c=>c.charCodeAt(0));
  const url=URL.createObjectURL(new Blob([bytes],{type:"application/octet-stream"}));
  const a=node("a");a.href=url;a.download=name.split("/").pop();a.click();setTimeout(()=>URL.revokeObjectURL(url),5000);
}

function openMemberUpload(ticket,kind,revisionLink=null){
  fields.ticket=ticket;fields.revision=ticket.revision;fields.revisionLink=revisionLink;
  openPage("deliver");
  refreshDesk(kind==="synthesis"?synthesisSubmit:uploadContract)();
}

const memberStates={running:I18n.msg("执行中", "Running"),blocked:I18n.msg("已阻塞", "Blocked"),expired:I18n.msg("租约已过期", "Lease expired"),completed:I18n.msg("已完成", "Completed"),cancelled:I18n.msg("已归还", "Returned"),
  revoked:I18n.msg("授权已撤销", "Authorization revoked"),unknown:I18n.msg("历史状态未记录", "No historical status recorded"),pass:I18n.msg("通过", "Passed"),fail:I18n.msg("未通过", "Did not pass"),inconclusive:I18n.msg("结论不确定", "Inconclusive"),
  skipped:I18n.msg("已跳过", "Skipped"),infra_error:I18n.msg("验证环境故障", "Validation environment error"),format_only:I18n.msg("仅检查格式", "Format only"),unchecked:I18n.msg("尚无验证报告", "No validation report yet"),
  support:I18n.msg("支持", "Support"),revise:I18n.msg("需要补件", "Changes requested"),oppose:I18n.msg("反对", "Oppose"),adopted:I18n.msg("已采纳", "Adopted"),proposed:I18n.msg("已提交", "Submitted"),deferred:I18n.msg("暂缓采纳", "Adoption deferred"),
  rejected:I18n.msg("未采纳", "Not adopted"),needs_review:I18n.msg("待复核", "Needs review"),withdrawn:I18n.msg("已撤回", "Withdrawn"),queued:I18n.msg("等待验证", "Awaiting validation"),failed:I18n.msg("失败", "Failed")};

async function memberDesk(cursor=null){
  const here=view, box=node("div");put(box);box.append(node("p",I18n.msg("正在读取个人执行记录…", "Loading your work history…")));
  try{
    const mine=await api("my-attempts",{limit:12,...(cursor?{cursor}:{})});if(here!==view)return;
    box.replaceChildren();
    for(const a of mine.attempts){
      const card=node("article",undefined,"entry");card.append(node("h3",a.title),
        node("p",memberStates[a.status]||a.status));box.append(card);
      if(a.reason)card.append(node("p",I18n.msg("原因 · {0}", "Reason · {0}", a.reason)));
      if(a.needs_review)card.append(node("p",I18n.msg("执行依据待复核。请检查上游材料和当前任务版本。", "The basis for this work needs review. Check the upstream materials and the current task version.")));
      if(a.ticket){
        card.append(node("p",I18n.msg("租约截止 {0}", "Lease expires {0}", I18n.date(a.expires_at))));
        const actions=node("div",undefined,"toolbar"),key=crypto.randomUUID();
        actions.append(button(I18n.msg("继续提交成果", "Continue submission"),()=>openMemberUpload(a.ticket,a.kind)),
          button(I18n.msg("续租", "Renew lease"),async ev=>{
            const b=ev.currentTarget;b.disabled=true;
            try{
              await api("heartbeat",{...a.ticket,preserve_status:true},key);
              if(here===view){refreshDesk(()=>memberDesk(cursor))();status(I18n.msg("租约已续期", "Lease renewed"));}
            }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}finally{b.disabled=false;}
          },"secondary"));
        const release=node("details");release.append(node("summary",I18n.msg("归还任务", "Return task")),actionForm(I18n.msg("确认归还", "Confirm return"),[
          ["reason",I18n.msg("归还原因", "Reason for returning"),"text"]],v=>({...a.ticket,reason:v.reason}),"release",()=>{
          if(fields.ticket?.attempt===a.attempt){fields.ticket=null;fields.revisionLink=null;}
          refreshDesk(()=>memberDesk(cursor))();
        }));
        card.append(actions,taskMaterials(a.revision,a.attempt),release);
      }
      for(const [index,id] of a.claims.entries()){
        const panel=node("div");
        const show=button(a.claims.length===1?I18n.msg("查看本人反馈", "View my feedback"):I18n.msg("查看本人反馈 · {0}", "View my feedback · {0}", index + 1),async()=>{
          show.disabled=true;
          try{
            const [f,validation,pr]=await Promise.all([api("my-feedback",{claim:id}),api("my-validation",{claim:id,limit:1}),
              a.research_pr?api("github-my-pr",{claim:id}):Promise.resolve(null)]);
            if(here!==view)return;
            const report=f.verification, review=f.review, adoption=f.adoption, job=validation.jobs[0];
            const stage=adoption.needs_review?I18n.msg("待复核", "Needs review"):adoption.status==="adopted"?I18n.msg("已采纳", "Adopted"):
              review?.verdict==="revise"?I18n.msg("待补件", "Awaiting revisions"):adoption.decision?(memberStates[adoption.status]||adoption.status):
              review?I18n.msg("待整合决定", "Awaiting integration decision"):report.report?I18n.msg("待审阅", "Awaiting review"):job?.state==="failed"?I18n.msg("验证失败", "Validation failed"):I18n.msg("待验证", "Awaiting validation");
            panel.replaceChildren(facts([[I18n.msg("成果进展", "Result progress"),stage],[I18n.msg("验证", "Validation"),memberStates[report.outcome]||report.outcome],
              [I18n.msg("审阅意见", "Reviewer feedback"),review&&(memberStates[review.verdict]||review.verdict)],[I18n.msg("审阅理由", "Review rationale"),review?.rationale],
              [I18n.msg("补件要求", "Requested changes"),review?.requested_changes],[I18n.msg("采纳决定", "Adoption decision"),adoption.rationale]]));
            if(pr?.binding)panel.append(node("p",I18n.msg("科研 PR #{0} · {1}", "Research PR #{0} · {1}", pr.pr, pr.repository_merge_needs_review?I18n.msg("合并结果待复核", "Merge needs review"):
              pr.merged?I18n.msg("已合并", "Merged"):pr.ready?I18n.msg("待合并", "Awaiting merge"):I18n.msg("等待合并条件", "Awaiting merge requirements"))));
            if(adoption.reasons.includes("execution_inputs_changed"))
              panel.append(node("p",I18n.msg("所需材料或交接条件已变化，请按当前路线领取任务并提交修订。", "The required materials or handoff conditions changed. Claim the task on the current roadmap and submit a revision.")));
            for(const c of job?.services||[])panel.append(node("p",I18n.join([c.name, memberStates[c.state] || c.state,
              ...(c.progress != null ? [c.progress + "%"] : []), ...(c.reason ? [c.reason] : [])])));
            for(const c of report.checks)panel.append(node("p",I18n.join([c.id, memberStates[c.outcome] || c.outcome, c.reason])));
            if(f.revision_of)panel.append(node("p",I18n.msg("本次提交修订了先前的成果。", "This submission revises an earlier result.")));
            if(review?.review&&f.resubmit.current_revision){
              const claimKey=crypto.randomUUID(), revision=f.resubmit.current_revision;
              const revise=button(I18n.msg("领取并提交修订", "Claim and submit a revision"),async()=>{
                revise.disabled=true;
                try{
                  const fresh=await api("my-attempts",{revision,active:true,after_review:review.review,limit:1});
                  if(here!==view)return;
                  const ticket=fresh.attempts[0]?.ticket||await api("claim",{revision},claimKey);
                  if(here===view)openMemberUpload(ticket,a.kind,{revision_of:id,responds_to:[review.review]});
                }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}finally{revise.disabled=false;}
              });
              panel.append(revise);
            }
            panel.append(details(I18n.msg("反馈与采纳状态", "Feedback and adoption status"),f));
          }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}finally{show.disabled=false;}
        },"secondary");card.append(show,panel);
      }
      card.append(details(I18n.msg("执行回执", "Attempt receipt"),a));
    }
    if(!mine.attempts.length)box.append(node("p",I18n.msg("目前没有个人执行记录。", "You have no work history yet.")));
    if(cursor)box.append(button(I18n.msg("返回最近记录", "Back to recent attempts"),refreshDesk(memberDesk),"secondary"));
    if(mine.next_cursor)box.append(button(I18n.msg("更早的执行记录", "Earlier attempts"),refreshDesk(()=>memberDesk(mine.next_cursor)),"secondary"));
  }catch(e){if(here===view)box.replaceChildren(node("p",e.localizedMessage || e.message,"bad"),
    button(I18n.msg("重新读取个人记录", "Reload my work history"),refreshDesk(()=>memberDesk(cursor)),"secondary"));}
}

async function resultDesk(params={}){
  const here=view;
  try{
    const result=await api("results-search",params);if(here!==view)return;
    const form=node("form"),query=node("input"),state=node("select"),go=node("button",I18n.msg("查找成果", "Find results"));
    query.type="search";query.value=params.query||"";I18n.attr(query,"aria-label",I18n.msg("成果关键词", "Result keywords"));
    for(const [k,v] of [["",I18n.msg("所有状态", "All statuses")],["adopted",I18n.msg("已采纳", "Adopted")],["proposed",I18n.msg("已提交", "Submitted")],["needs_review",I18n.msg("待复核", "Needs review")],["rejected",I18n.msg("已拒绝", "Rejected")]]){
      const opt=node("option",v);opt.value=k;state.append(opt);
    }
    state.value=params.state||"";I18n.attr(state,"aria-label",I18n.msg("成果状态", "Result status"));form.append(query,state,go);put(form);
    form.onsubmit=ev=>{ev.preventDefault();refreshDesk(()=>resultDesk({query:query.value,state:state.value}))();};
    for(const i of result.items){
      const card=node("article",undefined,"entry");card.append(node("h3",i.title),node("p",I18n.join([i.author, i.scope, memberStates[i.state] || i.state])),
        recordDetail(I18n.msg("成果与材料", "Result and materials"),"claim",i.id),button(I18n.msg("查看相关讨论", "View related discussion"),()=>openRecordDiscussion("claim",i.id,i.title)));put(card);
    }
    if(!result.items.length)put(node("p",I18n.msg("没有匹配的成果。", "No results match your search.")));
    if(result.next_cursor)put(button(I18n.msg("下一页成果", "Next page of results"),refreshDesk(()=>resultDesk({...params,cursor:result.next_cursor}))));
  }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}
}
