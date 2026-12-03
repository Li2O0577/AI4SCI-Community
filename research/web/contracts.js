"use strict";
const starter = {schema:"research.contract/v1",outputs:[{path:"report.md",format:"markdown"}],checks:[]};

async function contractDesk(){
  const here=view;
  try{
    const [data,taskData,queue,registry,people,github]=await Promise.all([api("templates"),api("tasks"),api("queue",{limit:100}),api("validators"),api("participants"),api("github-repositories")]);
    const sourceOptions=queue.items.filter(i=>i.disposition==="adopted").map(i=>[i.claim,i.statement_excerpt]);
    const versions=taskData.tasks.map(r=>[r.id,r.data.title+" · "+r.data.task]);
    if(here!==view)return;
    const fromPost=fields.derivePost;fields.derivePost=null;
    const choices=[["",I18n.msg("使用下方合同", "Use the contract below")],...data.templates.map(t=>[t.id,t.data.title])];
    put(actionForm(I18n.msg("发布通用研究任务", "Publish a research task"),[
      ["task",I18n.msg("任务标识", "Task ID"),"text"],["title",I18n.msg("任务名称", "Task name"),"text"],["statement",I18n.msg("研究目标", "Research objective"),"long"],
      ["acceptance",I18n.msg("验收标准", "Acceptance criteria"),"long"],["slots",I18n.msg("并行名额", "Concurrent slots"),"number",1],
      ["owner",I18n.msg("任务负责人", "Task owner"),"text?","",[["",I18n.msg("由专题负责人管理", "Managed by the project lead")],...people.members.filter(p=>!p.agent).map(p=>[p.actor,p.actor])]],
      ["parent",I18n.msg("修订已有任务", "Revise an existing task"),"text?","",[["",I18n.msg("首次发布", "First publication")],...versions]],
      ["claims",I18n.msg("固定科学前提", "Pinned scientific prerequisites"),"multi?",[],sourceOptions],
      ["template",I18n.msg("固定模板", "Pinned template"),"text?","",choices],["contract",I18n.msg("任务合同 JSON", "Task contract JSON"),"long",pretty(starter)]],
      v=>{
        const spec={task:v.task,title:v.title,statement:v.statement,acceptance:v.acceptance,slots:Number(v.slots),
          ...(v.owner?{task_owner:v.owner}:{}),parent:v.parent||null,required_claims:v.claims,...(v.template?{template:v.template}:{contract:JSON.parse(v.contract)})};
        return fromPost?{post:fromPost,kind:"revision",spec}:spec;
      },fromPost?"discussion-derive":"publish",r=>{fields.revision=r.revision||r.target;}));
    put(actionForm(I18n.msg("保存或导入模板", "Save or import a template"),[["document",I18n.msg("模板文件内容", "Template file contents"),"long",
      pretty({schema:"research.template/v1",key:"field-study",title:String(I18n.msg("研究报告", "Research report")),contract:starter})],
      ["parent",I18n.msg("更新现有模板", "Update an existing template"),"text?","",[["",I18n.msg("创建", "Create")],...choices.slice(1)]]],
      v=>({...JSON.parse(v.document),parent:v.parent||null}),"template-save",()=>openPage("tasks")));
    const contractText=byId("content").querySelector('[name="contract"]');
    const templateText=byId("content").querySelector('[name="document"]');
    const builder=node("details");builder.append(node("summary",I18n.msg("配置交付物与验证规则", "Configure outputs and validation rules")));
    const controls=node("div"),outputs=node("div");builder.append(controls,outputs);
    function control(parent,label,options=null){
      const field=node(options?"select":"input"),wrap=node("label",label);
      if(options)for(const [key,text] of options){const opt=node("option",text);opt.value=key;field.append(opt);}
      I18n.attr(field,"aria-label",label);wrap.append(field);parent.append(wrap);return field;
    }
    const domain=control(controls,I18n.msg("研究领域", "Research field")), resources=control(controls,I18n.msg("执行环境与工具说明", "Environment and tools")),
      tags=control(controls,I18n.msg("能力要求（逗号分隔）", "Required skills (comma-separated)")),priority=control(controls,I18n.msg("优先级", "Priority"));
    const assignment=control(controls,I18n.msg("领取方式", "How members can claim"),[["open",I18n.msg("自由领取", "Open to eligible members")],["invited",I18n.msg("限受邀成员", "Invitation only")]]);
    const storage=control(controls,I18n.msg("材料存储", "Material storage"),[["",I18n.msg("沿用合同", "Use contract settings")],["filesystem",I18n.msg("独立文件存储", "Separate file storage")],["inline",I18n.msg("数据库内联", "Inline in database")],["compressed",I18n.msg("数据库压缩", "Compressed in database")]]);
    const difficulty=control(controls,I18n.msg("任务难度", "Task difficulty"),[["",I18n.msg("未指定", "Unspecified")],["introductory",I18n.msg("入门", "Introductory")],["intermediate",I18n.msg("进阶", "Intermediate")],["advanced",I18n.msg("高难", "Advanced")]]);
    const maxBytes=control(controls,I18n.msg("每次交付字节限额", "Byte limit per submission")),maxFiles=control(controls,I18n.msg("每次交付文件数限额", "File limit per submission"));
    for(const input of [maxBytes,maxFiles]){input.type="number";input.min=1;}
    priority.type="number";priority.min=0;priority.max=100;priority.value=0;
    const formatOptions=Object.entries({markdown:"Markdown",latex:"LaTeX",pdf:"PDF",text:I18n.msg("文本", "Text"),json:"JSON",csv:"CSV",
      code:I18n.msg("代码", "Code"),notebook:"Notebook",image:I18n.msg("图片", "Image"),binary:I18n.msg("二进制", "Binary"),reference:I18n.msg("外部固定版本引用", "Pinned external reference")});
    const prPanel=node("details");prPanel.append(node("summary",I18n.msg("通过科研仓库 PR 提交", "Submit via a research repository PR")));builder.append(prPanel);
    const repo=control(prPanel,I18n.msg("仓库 owner/name", "Repository owner/name")),rid=control(prPanel,I18n.msg("GitHub 仓库数字 ID", "Numeric GitHub repository ID")),
      base=control(prPanel,I18n.msg("目标分支", "Target branch")),prefix=control(prPanel,I18n.msg("成员分支前缀", "Member branch prefix")),
      forks=control(prPanel,I18n.msg("允许公开 Fork", "Allow public forks")),ci=control(prPanel,I18n.msg("必需检查（每项 App数字ID:检查名，逗号分隔）", "Required checks (numeric App ID:check name, comma-separated)"));
    const named=github.repositories.filter(r=>r.name);
    if(named.length){
      const selected=control(prPanel,I18n.msg("选择本专题已授权的科研仓库", "Select an authorized research repository"),[["",I18n.msg("按需选择", "Select if needed")],...named.map(r=>[String(r.id),r.name])]);
      selected.onchange=()=>{
        const choice=named.find(r=>String(r.id)===selected.value);
        repo.value=choice?.name||"";rid.value=choice?.id||"";
      };
    }
    const autoCheck=control(prPanel,I18n.msg("封存 PR 成果时自动提交合同验证（作者自检）", "Request contract validation when sealing a PR submission (author self-check)"));
    autoCheck.type="checkbox";
    const mergeMode=control(prPanel,I18n.msg("成果合并方式", "Merge method"),[["maintainer",I18n.msg("专家批准后由维护者合并", "Maintainer merges after expert approval")],["service_queue",I18n.msg("授权服务提交受保护合并队列", "Authorized service submits to the protected merge queue")]]);
    base.value="main";prefix.value="research/";forks.type="checkbox";rid.type="number";
    const rows=[];
    function add(){
      const row=node("fieldset");outputs.append(row);
      const path=control(row,I18n.msg("交付文件名", "Output filename")),format=control(row,I18n.msg("文件格式", "File format"),formatOptions);
      const rule=control(row,I18n.msg("领域验证器", "Domain validator"),[["",I18n.msg("专家人工审阅", "Expert review")],...registry.validators.map((v,i)=>[String(i),v.id+" "+v.version+(v.routing?" · "+v.sha256.slice(0,12):"")])]);
      const optional=control(row,I18n.msg("可选交付", "Optional output"));optional.type="checkbox";
      const files=control(row,I18n.msg("外部服务可读取的其他交付文件（逗号分隔）", "Other output files the service may read (comma-separated)"));
      const timeout=control(row,I18n.msg("验证执行时限（秒）", "Validation time limit (seconds)")),queue=control(row,I18n.msg("排队时限（秒）", "Queue time limit (seconds)")),tries=control(row,I18n.msg("最大尝试次数", "Maximum attempts"));
      for(const f of [timeout,queue,tries]){f.type="number";f.parentElement.hidden=true;}
      timeout.value=queue.value="300";tries.value="2";
      files.hidden=true;files.parentElement.hidden=true;rule.onchange=()=>{
        const enabled=registry.validators[Number(rule.value)]?.protocol==="research.validation-service/v2" && rule.value!=="";
        for(const f of [timeout,queue,tries])f.parentElement.hidden=!(rule.value!=="" && registry.validators[Number(rule.value)]?.routing);
        files.hidden=!enabled;files.parentElement.hidden=!enabled;
      };
      const item={row,path,format,rule,optional,files,timeout,queue,tries};rows.push(item);
      row.append(button(I18n.msg("移除此项", "Remove this output"),()=>{rows.splice(rows.indexOf(item),1);row.remove();}));
    }
    add();rows[0].path.value="report.md";
    builder.append(button(I18n.msg("添加交付物", "Add an output"),add),button(I18n.msg("应用合同配置", "Apply contract settings"),()=>{
      try{
        const outputs=rows.map(r=>({path:r.path.value.trim(),format:r.format.value,required:!r.optional.checked}));
        if(!outputs.length||outputs.some(o=>!o.path)||new Set(outputs.map(o=>o.path)).size!==outputs.length)throw I18n.error(I18n.msg("请填写各不相同的交付文件名", "Enter a different filename for each output."));
        const checks=rows.flatMap((r,i)=>{if(r.rule.value==="")return [];const v=registry.validators[Number(r.rule.value)];
          const paths=r.files.value.split(",").map(x=>x.trim()).filter(Boolean);
          return [{id:v.id,version:v.version,artifact:outputs[i].path,required:!r.optional.checked,
            ...(v.routing?{scheduling:{rule_sha256:v.sha256,timeout_seconds:Number(r.timeout.value),
              queue_timeout_seconds:Number(r.queue.value),max_attempts:Number(r.tries.value)}}:{}),
            ...(v.protocol==="research.validation-service/v2" && paths.length ? {artifacts:[...new Set([outputs[i].path,...paths])]} : {})}];});
        const contract={...JSON.parse(contractText.value),outputs,checks,domain:domain.value,environment:resources.value,
          ...(storage.value?{storage:storage.value}:{}),
          ...(maxBytes.value?{max_bytes:Number(maxBytes.value)}:{}),...(maxFiles.value?{max_files:Number(maxFiles.value)}:{}),
          priority:Number(priority.value),assignment_mode:assignment.value,eligibility:tags.value.split(",").map(s=>s.trim()).filter(Boolean)};
        if(difficulty.value)contract.difficulty=difficulty.value;
        else delete contract.difficulty;
        if(repo.value.trim()){
          const required_checks=ci.value.trim()?ci.value.split(",").map(x=>{
            const match=x.trim().match(/^(\d+):(.+)$/);if(!match)throw I18n.error(I18n.msg("请填写 App 数字 ID 和检查名", "Enter a numeric App ID and check name."));
            return {app_id:Number(match[1]),name:match[2].trim()};
          }):[];
          contract.github={repository:repo.value.trim(),repository_id:Number(rid.value),base_branch:base.value.trim(),
            head_prefix:prefix.value.trim(),allow_forks:forks.checked,required_checks,merge:"protected_merge_commit",
            ...(mergeMode.value==="service_queue"?{merge_mode:"service_queue"}:{}),
            ...(autoCheck.checked?{auto_self_check:true}:{})};
        }
        contractText.value=pretty(contract);templateText.value=pretty({...JSON.parse(templateText.value),contract});
        status(I18n.msg("配置已写入任务和模板，可核对后发布", "Settings applied to the task and template. Review them before publishing."));
      }catch(e){status(e.localizedMessage || e.message,true);}
    }));
    byId("content").prepend(builder);
    const importFile=control(builder,I18n.msg("从文件导入模板", "Import a template from a file"));importFile.type="file";importFile.accept=".json,application/json";
    importFile.onchange=async()=>{try{const doc=JSON.parse(await importFile.files[0].text());
      templateText.value=pretty(doc);contractText.value=pretty(doc.contract);status(I18n.msg("已读入模板，可保存为固定版本", "Template loaded. You can save it as a pinned version."));}catch(e){status(e.localizedMessage || e.message,true);}};
    for(const row of data.templates){
      put(button(I18n.msg("导出 {0}", "Export {0}", row.data.title),async()=>{try{
        download(row.data.key+".json",await api("template-export",{template:row.id}));
      }catch(e){status(e.localizedMessage || e.message,true);}}));
    }
  }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}
}

function encodedChunk(bytes){
  const parts=[];
  for(let i=0;i<bytes.length;i+=16384)parts.push(String.fromCharCode(...bytes.subarray(i,i+16384)));
  return btoa(parts.join(""));
}
async function byteDigest(bytes){
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256",bytes));
  return Array.from(digest,n=>n.toString(16).padStart(2,"0")).join("");
}
async function stageArtifact(attempt,name,bytes){
  const sha256=await byteDigest(bytes), header={attempt,name,representation:"binary",size:bytes.length,sha256};
  let session;
  try{session=await api("upload-begin",header);}
  catch(error){
    if(error.code!=="upload_conflict")throw error;
    const old=await api("upload-status",{attempt,name});
    await api("upload-discard",{attempt,upload:old.id});
    session=await api("upload-begin",header);
  }
  let offset=session.received;
  while(offset<bytes.length){
    const chunk=bytes.subarray(offset,offset+session.chunk_size);
    const result=await api("upload-part",{attempt,upload:session.id,offset,
      base64:encodedChunk(chunk),sha256:await byteDigest(chunk)});
    if(result.received<offset+chunk.length || result.received>bytes.length)throw I18n.error(I18n.msg("分段回执与文件长度不符", "The upload receipt does not match the file length."));
    offset=result.received;status(I18n.msg("{0} 已传 {1} / {2} 字节", "{0}: uploaded {1} / {2} bytes", name, offset, bytes.length));
  }
  return {upload:session.id,size:bytes.length,sha256};
}

async function uploadContract(){
  const ticket=fields.ticket, here=view;
  if(!ticket){put(node("p",I18n.msg("先在任务大厅领取任务。", "Claim a task in the task hall first.")));return;}
  try{
    const bundle=await api("bundle",{revision:ticket.revision});
    if(here!==view)return;
    const spec=bundle.data.contract;
    if(!spec){submitForm();return;}
    const group=node("section"), form=node("form");
    group.append(node("h2",bundle.data.title),node("p",bundle.data.acceptance),form);put(group);
    const inputs=spec.outputs.map(o=>{
      const wrap=node("label",o.path+" · "+o.format), f=node("input");
      f.type="file";f.required=o.required!==false;wrap.append(f);form.append(wrap);return [o,f];
    });
    const metadata={};
    for(const [key,label] of [["statement",I18n.msg("成果摘要", "Result summary")],["scope",I18n.msg("适用范围", "Scope")],["ai_disclosure",I18n.msg("参与人与工具分工", "Contributions by people and tools")]]){
      const wrap=node("label",label), input=node("textarea");input.required=true;wrap.append(input);form.append(wrap);metadata[key]=input;
    }
    const prFields={};
    if(spec.github){
      form.append(node("p",I18n.msg("{0} · {1} · 请在 PR 正文独立一行填写以下领取标记",
        "{0} · {1} · Add the following claim marker on its own line in the PR description.",
        spec.github.repository, spec.github.base_branch)),
        node("pre","AI4SCI-Attempt: "+ticket.attempt));
      for(const [key,title] of [["number",I18n.msg("科研 PR 编号", "Research PR number")],["head","PR head SHA"],["base","PR base SHA"]]){
        const label=node("label",title), field=node("input");field.required=true;I18n.attr(field,"aria-label",title);
        label.append(field);form.append(label);prFields[key]=field;
      }
    }
    const submit=node("button",I18n.msg("封存并提交成果", "Seal and submit results"));form.append(submit);
    let lastBody="", lastKey="";
    const staged=new WeakMap();
    form.onsubmit=async ev=>{
      ev.preventDefault();submit.disabled=true;
      try{
        const files={};
        const selected=inputs.filter(([,input])=>input.files.length);
        if(selected.length>spec.max_files || selected.reduce((total,[,input])=>total+input.files[0].size,0)>spec.max_bytes)
          throw I18n.error(I18n.msg("选择的材料超过本次合同容量", "The selected files exceed the limits for this task."));
        for(const [o,input] of selected){
          const bytes=new Uint8Array(await input.files[0].arrayBuffer());
          if(bytes.length>spec.max_bytes)throw I18n.error(I18n.msg("文件超过合同限额", "The file exceeds the contract limit."));
          if(bytes.length>262144){
            const selectedFile=input.files[0];
            if(!staged.has(selectedFile))staged.set(selectedFile,await stageArtifact(ticket.attempt,o.path,bytes));
            files[o.path]=staged.get(selectedFile);
          }else files[o.path]={encoding:"base64",base64:encodedChunk(bytes)};
        }
        const body={...ticket,...(fields.revisionLink||{}),files,...Object.fromEntries(Object.entries(metadata).map(([k,v])=>[k,v.value]))};
        if(spec.github)body.github_pr={number:Number(prFields.number.value),head:prFields.head.value.trim(),base:prFields.base.value.trim()};
        const encoded=JSON.stringify(body);if(encoded!==lastBody){lastKey=crypto.randomUUID();lastBody=encoded;}
        const result=await api("submit",body,lastKey);
        if(here===view){fields.claim=result.claim;fields.ticket=null;fields.revisionLink=null;form.replaceChildren(details(I18n.msg("已封存成果", "Sealed submission"),result));status(I18n.msg("成果已提交", "Results submitted"));}
      }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}finally{submit.disabled=false;}
    };
  }catch(e){if(here===view)status(e.localizedMessage || e.message,true);}
}
