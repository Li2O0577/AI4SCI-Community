"use strict";

const humanRoles=[["member",I18n.msg("成员", "Member")],
  ["lead",I18n.msg("专家负责人", "Research lead")],
  ["reviewer",I18n.msg("审阅者", "Reviewer")],
  ["integrator",I18n.msg("整合者", "Integrator")],
  ["observer",I18n.msg("观察员", "Observer")],
  ["admin",I18n.msg("管理员", "Administrator")]];
function privateSecret(){
  return [...crypto.getRandomValues(new Uint8Array(32))].map(b=>b.toString(16).padStart(2,"0")).join("");
}
async function fingerprint(text){
  const hash=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(text));
  return [...new Uint8Array(hash)].map(b=>b.toString(16).padStart(2,"0")).join("");
}
function showSecret(box,label,value){
  const text=node("textarea");text.readOnly=true;text.value=value;I18n.attr(text,"aria-label",label);
  const wrap=node("label",label);wrap.append(text);box.append(wrap);
}
const joinForm=byId("join-form"), joinResult=byId("join-result");
joinForm.elements.project.value=entryProject;
if(entry.has("join")||entry.has("invite")){
  byId("join-panel").open=true;
  joinForm.elements.invite.value=entry.get("invite")||"";
  if(entry.has("invite"))history.replaceState(null,"",location.pathname+"#project="+encodeURIComponent(entryProject)+"&join=1");
}
let pendingJoin, pendingRecovery;
const statusForm=byId("application-status"), recoveryForm=byId("account-recover");
for(const form of [statusForm,recoveryForm])form.elements.project.value=entryProject;
function clearJoin(){
  pendingJoin=null;pendingRecovery=null;
  for(const form of [joinForm,statusForm,recoveryForm])form.reset();
  for(const box of [joinResult,byId("application-result"),byId("recovery-result")])box.replaceChildren();
}
async function privateAdmission(project,action,secret,body){
  const response=await workbenchFetch("/v1/join/"+encodeURIComponent(project)+"/"+action,{
    method:"POST",cache:"no-store",credentials:"omit",redirect:"error",headers:{"Content-Type":"application/json",
    "Authorization":"Bearer "+secret},body:JSON.stringify(body)});
  const data=await response.json();if(!response.ok)throw responseError(response,data);return data;
}
statusForm.onsubmit=async e=>{
  e.preventDefault();
  try{
    const fields=statusForm.elements;
    const data=await privateAdmission(fields.project.value.trim(),"status",fields.secret.value.trim(),
      {application:fields.application.value.trim()});
    I18n.text(byId("application-result"),{pending:I18n.msg("等待管理员审批", "Awaiting administrator approval"),approved:I18n.msg("已批准", "Approved"),declined:I18n.msg("申请已退回", "Application declined")}[data.state]);
  }catch(err){status(err.uiMessage || err.message,true);}
};
async function recoveryCommitted(project,actor,token){
  const response=await workbenchFetch("/v1/p/"+encodeURIComponent(project)+"/identity",{
    method:"POST",cache:"no-store",credentials:"omit",redirect:"error",
    headers:{"Content-Type":"application/json","Authorization":"Bearer "+token},body:"{}"});
  if(response.status===401)return false;
  if(!response.ok)throw I18n.error(I18n.msg("无法核对恢复结果，请稍后重试。", "Could not confirm recovery. Try again later."));
  const identity=await response.json();
  if(identity.project!==project||identity.actor!==actor)throw I18n.error(I18n.msg("恢复后的身份与申请不符。", "The recovered identity does not match the application."));
  return true;
}
recoveryForm.onsubmit=async e=>{
  e.preventDefault();
  const button=recoveryForm.querySelector("button");button.disabled=true;
  const fields=recoveryForm.elements, project=fields.project.value.trim();
  const actor=fields.actor.value.trim(), secret=fields.secret.value.trim();
  const box=byId("recovery-result");
  try{
    const intent=await fingerprint(JSON.stringify([project,actor,secret]));
    const retry=pendingRecovery?.intent===intent;
    if(!retry)pendingRecovery={intent,token:privateSecret()};
    const token=pendingRecovery.token;
    box.replaceChildren();showSecret(box,I18n.msg("新登录令牌（请先保存）", "New sign-in token (save it first)"),token);
    const login=byId("connect").elements;
    login.project.value=project;login.token.value=token;
    if(!retry||!(await recoveryCommitted(project,actor,token))){
      await privateAdmission(project,"recover",secret,{actor,token_sha256:await fingerprint(token)});
    }
    pendingRecovery=null;fields.secret.value="";status("");
    box.append(node("p",I18n.msg("恢复成功。登录后重新设置恢复码并按需委托 Agent。", "Account recovered. After signing in, generate a new recovery code and authorize any agents you need.")));
  }catch(err){
    status(err.uiMessage || err.message,true);
    box.append(node("p",I18n.msg("请保存本页生成的令牌。「打开工作台」可以核对是否已生效，使用相同恢复信息重试会沿用该令牌。", "Save the token generated on this page. Use Open workbench to check whether it is active. Retrying with the same recovery details reuses this token.")));
  }finally{button.disabled=false;}
};
joinForm.onsubmit=async ev=>{
  ev.preventDefault();
  const p=joinForm.elements.project.value.trim(), actor=joinForm.elements.actor.value.trim();
  if(!pendingJoin||pendingJoin.project!==p||pendingJoin.actor!==actor)pendingJoin={project:p,actor,token:privateSecret()};
  try{
    const response=await workbenchFetch("/v1/join/"+encodeURIComponent(p),{method:"POST",cache:"no-store",credentials:"omit",
      headers:{"Content-Type":"application/json"},body:JSON.stringify({actor,reason:joinForm.elements.reason.value,
      invite:joinForm.elements.invite.value.trim(),token_sha256:await fingerprint(pendingJoin.token)})});
    const data=await response.json();if(!response.ok)throw responseError(response,data);
    joinResult.replaceChildren(node("p",data.state==="approved"?I18n.msg("已获授权，可以登录。", "Access granted. You can now sign in."):data.state==="declined"?I18n.msg("申请已退回。", "Application declined."):I18n.msg("等待管理员审批。请保存本机生成的个人令牌。", "Awaiting administrator approval. Save the personal token generated on this device.")));
    joinResult.append(node("p",I18n.msg("申请回执编号 {0}", "Application receipt {0}",data.application)));
    statusForm.elements.project.value=p;statusForm.elements.application.value=data.application;
    showSecret(joinResult,I18n.msg("个人登录令牌", "Personal sign-in token"),pendingJoin.token);byId("connect").elements.project.value=p;
    byId("connect").elements.token.value=pendingJoin.token;
  }catch(e){status(e.uiMessage || e.message,true);}
};

async function peopleDesk(){
  const here=view, message=node("section");put(message);
  function secureForm(title,inputs,submit){
    const box=node("section"),form=node("form"),elements={};box.append(node("h2",title),form);put(box);
    for(const [name,label,options] of inputs){
      const input=node(options?"select":"input");
      I18n.attr(input,"aria-label",label);
      if(options)for(const [value,title] of options){const opt=node("option",title);opt.value=value;input.append(opt);}
      const wrap=node("label",label);wrap.append(input);form.append(wrap);elements[name]=input;
    }
    const go=node("button",title);go.type="submit";form.append(go);
    form.onsubmit=async e=>{e.preventDefault();go.disabled=true;
      try{await submit(Object.fromEntries(Object.entries(elements).map(([key,el])=>[key,el.value.trim()])),box);}
      catch(err){status(err.uiMessage || err.message,true);}finally{go.disabled=false;}};
  }
  secureForm(I18n.msg("换发我的登录令牌", "Rotate my sign-in token"),[],async(v,box)=>{
    const secret=privateSecret();showSecret(box,I18n.msg("新登录令牌（请先保存）", "New sign-in token (save it first)"),secret);
    await api("credential-renew",{token_sha256:await fingerprint(secret)});session.token=secret;status(I18n.msg("新令牌已生效", "Your new token is active."));
  });
  secureForm(I18n.msg("生成一次性离线恢复码", "Generate a single-use offline recovery code"),[],async(v,box)=>{
    const secret=privateSecret();showSecret(box,I18n.msg("离线恢复码（与登录令牌分开保管）", "Offline recovery code (store separately from your sign-in token)"),secret);
    const record=await api("recovery-code-set",{recovery_sha256:await fingerprint(secret)});
    status(I18n.msg("恢复码有效至 {0}。换发登录令牌或变更角色后请重新生成。", "Recovery code valid until {0}. Generate a new code after rotating your token or changing roles.",I18n.date(record.expires,{dateStyle:"medium",timeStyle:"medium"})));
  });
  if(session.role!=="admin")secureForm(I18n.msg("退出项目", "Leave project"),[["confirm_actor",I18n.msg("输入当前成员标识确认退出", "Enter your member identifier to confirm")]],async v=>{
    await api("membership-leave",v);leave();status(I18n.msg("已退出项目", "You have left the project."));
  });
  try{
    if(session.role==="member"){
      const [list,linkStatus]=await Promise.all([api("delegations"),api("github-link-status")]);if(here!==view)return;
      put(details(I18n.msg("我的 GitHub 核对状态", "My GitHub verification status"),linkStatus));
      const repos=linkStatus.repositories||[];
      put(actionForm(I18n.msg("取得 GitHub 身份核对文本", "Get GitHub identity verification text"),repos.length ? [["repository_id",I18n.msg("核对身份的科研仓库", "Research repository for identity verification"),"text",
        String(repos[0].id),repos.map(r=>[String(r.id),r.name||String(r.id)])]] : [],v=>v.repository_id ? {repository_id:Number(v.repository_id)} : {},"github-link-start",r=>{
        fields.linkRequest=r.request;message.replaceChildren(node("p",I18n.msg("用自己的 GitHub 账号在 {0} 的 Issue 评论中发布以下完整文本。", "Using your own GitHub account, post the full text below in an issue comment in {0}.",r.repository)),node("pre",r.comment_text));
      }));
      put(actionForm(I18n.msg("核对我的 GitHub 评论", "Verify my GitHub comment"),[["comment",I18n.msg("评论链接或数字 ID", "Comment link or numeric ID"),"text"]],
        v=>({request:fields.linkRequest||linkStatus.latest?.id,comment:Number(v.comment.match(/\d+$/)?.[0])}),"github-link-confirm"));
      const scopeList=(await workbenchFetch("/v1/protocol/research-community-v1").then(r=>r.json())).agent_scopes;
      if(here!==view)return;
      const section=node("section");put(section);section.append(node("h2",I18n.msg("Agent 委托权限", "Agent permissions")));
      const choices=node("select"), wrap=node("label",I18n.msg("Agent 授权模板", "Agent permission template"));
      for(const [id,text] of [["",I18n.msg("自定义", "Custom")],
        ["read",I18n.msg("只读与反馈", "Read-only access and feedback")],
        ["research",I18n.msg("领取、执行与提交", "Claim, carry out and submit tasks")],
        ["discuss",I18n.msg("研究讨论", "Research discussion")]]){
        const opt=node("option",text);opt.value=id;choices.append(opt);
      }
      I18n.attr(choices,"aria-label",I18n.msg("Agent 授权模板", "Agent permission template"));
      wrap.append(choices);section.append(wrap);
      const flags=scopeList.map(scope=>{const label=node("label",scope),check=node("input");check.type="checkbox";label.append(check);section.append(label);return [scope,check];});
      choices.onchange=()=>{for(const [scope,check] of flags)check.checked=(list.templates[choices.value]||[]).includes(scope);};
      for(const [,check] of flags)check.onchange=()=>{choices.value="";};
      const remaining=Math.floor(list.owner_expires-Date.now()/1000);
      const lifetimes=[["900",I18n.msg("15 分钟", "15 minutes")],["3600",I18n.msg("1 小时", "1 hour")],["28800",I18n.msg("8 小时", "8 hours")],["86400",I18n.msg("24 小时", "24 hours")]]
        .filter(([seconds])=>Number(seconds)<=remaining);
      if(!lifetimes.length&&remaining>1)lifetimes.push([String(Math.max(1,remaining-30)),I18n.msg("至个人令牌临近到期", "Until shortly before your personal token expires")]);
      secureForm(I18n.msg("创建或换发 Agent 凭据", "Create or rotate an agent credential"),[["agent",I18n.msg("Agent 标识", "Agent identifier")],
        ["ttl",I18n.msg("委托有效期", "Delegation lifetime"),lifetimes]],async(v,box)=>{
        const secret=privateSecret();showSecret(box,I18n.msg("Agent 私有令牌", "Private agent token"),secret);
        await api("delegate",{agent:v.agent,token_sha256:await fingerprint(secret),ttl_seconds:Number(v.ttl),
          previous:list.agents.find(a=>a.actor===v.agent)?.version||null,
          scopes:flags.filter(([,c])=>c.checked).map(([s])=>s)});status(I18n.msg("Agent 委托已生效。保存令牌后刷新成员页查看当前授权。", "The agent has been authorized. Save its token and refresh the members page to see its permissions."));
      });
      for(const agent of list.agents){put(details(I18n.msg("{0} · 授权范围", "{0} · Granted permissions",agent.actor),agent));
        if(agent.active)secureForm(I18n.msg("原范围续期 · {0}", "Renew with existing permissions · {0}",agent.actor),[["ttl",I18n.msg("续期有效期", "Renewal lifetime"),lifetimes]],async(v,box)=>{
          const token=privateSecret();showSecret(box,I18n.msg("续期后的 Agent 私有令牌", "Renewed private agent token"),token);
          await api("delegate",{agent:agent.actor,scopes:JSON.parse(agent.scopes),previous:agent.version,
            ttl_seconds:Number(v.ttl),token_sha256:await fingerprint(token)});
          status(I18n.msg("请替换客户端令牌文件，下次心跳将使用新令牌。", "Replace the client token file. The next heartbeat will use the new token."));
        });
        if(agent.enabled)put(button(I18n.msg("撤销 Agent {0}", "Revoke agent {0}",agent.actor),async()=>{try{await api("undelegate",{agent:agent.actor,previous:agent.version});openPage("people");}catch(e){status(e.uiMessage || e.message,true);}}));}
      return;
    }
    if(session.role!=="admin")return;
    const data=await api("membership-admin");if(here!==view)return;
    put(actionForm(I18n.msg("设置社区加入方式", "Set admission policy"),[["mode",I18n.msg("加入方式", "Admission policy"),"text",data.policy.mode,[["private",I18n.msg("私有 · 仅具名邀请", "Private · Named invitations only")],
      ["invite",I18n.msg("邀请制", "Invitation only")],
      ["public",I18n.msg("公开申请并审核", "Open applications with review")]]]],
      v=>({...v,previous:data.policy.version}),"membership-policy",()=>openPage("people")));
    secureForm(I18n.msg("生成邀请链接", "Generate invitation link"),[["actor",I18n.msg("受邀成员标识", "Invited member identifier")],["role",I18n.msg("受邀角色", "Invited role"),humanRoles]],async(v,box)=>{
      const secret=privateSecret();await api("membership-invite",{...v,invite_sha256:await fingerprint(secret)});
      showSecret(box,I18n.msg("一次性邀请链接", "Single-use invitation link"),location.origin+"/#"+new URLSearchParams({project:session.project,invite:secret}));
    });
    for(const i of data.invites)put(actionForm(I18n.msg("撤销邀请 · {0} · {1}", "Revoke invitation · {0} · {1}",i.actor||I18n.msg("成员", "Member"),i.id.slice(0,6)),[],()=>({invitation:i.id}),"invite-revoke",()=>openPage("people")));
    for(const r of data.applications){
      put(node("p",r.actor+" · "+r.reason));
      put(actionForm(I18n.msg("审核申请 · {0}", "Review application · {0}",r.actor),[["decision",I18n.msg("申请决定", "Application decision"),"text","approved",[["approved",I18n.msg("批准", "Approve")],
        ["declined",I18n.msg("退回", "Decline")]]]],
        v=>({...v,application:r.id}),"membership-review",()=>openPage("people")));
    }
    for(const m of data.members){
      put(node("p",I18n.msg("{0} · {1}{2}", "{0} · {1}{2}",m.actor,m.role,m.enabled?"":I18n.msg(" · 已撤权", " · Access revoked"))));
      if(m.actor===session.actor||!m.enabled)continue;
      put(actionForm(I18n.msg("修改角色 · {0}", "Change role · {0}",m.actor),[["role",I18n.msg("新角色", "New role"),"text",m.role,humanRoles]],
        v=>({...v,actor:m.actor,previous_role:m.role}),"membership-role",()=>openPage("people")));
      put(actionForm(I18n.msg("撤销项目权限 · {0}", "Revoke project access · {0}",m.actor),[],()=>({actor:m.actor,previous_role:m.role}),"membership-revoke",()=>openPage("people")));
    }
  }catch(e){if(here===view)status(e.uiMessage || e.message,true);}
}
