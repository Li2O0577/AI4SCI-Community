"""Persistent project discussions, follow-up work and authorized problem integration."""
from . import integration, organization, workflow
from .store import Error, canonical, digest

SCHEMA = """
CREATE INDEX IF NOT EXISTS discussion_category ON records(project,json_extract(data,'$.category')) WHERE kind='discussion';
CREATE INDEX IF NOT EXISTS discussion_post_links ON records(project,json_extract(data,'$.post')) WHERE kind='discussion_link';
"""
ACTIONS = {"discussion-post":("lead","member","reviewer","integrator","admin"),
           "knowledge-search":(), "discussion-file":(), "discussion-updates":(),
           "discussion-derive":("lead","member"), "problem-integrate":("integrator",), "problem-status":()}
ACTIONS["results-search"] = ()
ACTIONS["discussion-materials"] = ("lead","reviewer","member","integrator","admin")
READS = {"results-search","discussion-materials","knowledge-search","discussion-file","discussion-updates","problem-status"}
CATEGORIES = {"idea","literature","question","summary","negative","counterexample","blocker","observation"}


def target(ctx, anchor):
    if not isinstance(anchor,dict):
        workflow.invalid("Choose a discussion subject")
    kind = workflow.string(anchor,"kind",32)
    if kind == "topic":
        return {"kind":"topic","id":ctx.project}
    key = workflow.string(anchor,"id",128)
    if kind == "node":
        plan = ctx.get("research_plan",workflow.string(anchor,"plan",128))
        if key not in plan["data"]["nodes"]:
            workflow.invalid("Unknown node in the specified research map")
        return {"kind":"node","id":key,"plan":plan["id"]}
    if kind not in {"question","revision","claim","plan_proposal"}:
        workflow.invalid("Unsupported discussion subject")
    ctx.get(kind,key)
    return {"kind":kind,"id":key}


def post(ctx, body):
    reply = body.get("reply_to")
    parent = ctx.get("discussion",workflow.string(body,"reply_to",128)) if reply else None
    anchor = parent["data"]["anchor"] if parent else target(ctx,body.get("anchor"))
    category = workflow.string(body,"category",32)
    if category not in CATEGORIES:
        workflow.invalid("Choose a research discussion category")
    quotes = body.get("quotes",[])
    workflow.text_list(quotes,"quotes")
    for identifier in quotes:
        ctx.get("discussion",identifier)
    attachments = body.get("attachments",[])
    if not isinstance(attachments,list) or len(attachments)>8:
        workflow.invalid("Select up to eight evidence files")
    files=[]
    for ref in attachments:
        if not isinstance(ref,dict):
            workflow.invalid("Supply manifest and file name")
        manifest=ctx.get("manifest",workflow.string(ref,"manifest",128))
        if ctx.agent and (manifest["owner"],manifest["actor"])!=(ctx.owner,ctx.actor):
            raise Error("forbidden","An agent may attach only its own sealed evidence",403)
        name=workflow.string(ref,"name",160)
        item=manifest["data"].get("files",{}).get(name)
        if not item:
            workflow.invalid("Attachment unavailable")
        files.append({"manifest":manifest["id"],"name":name,"sha256":item["sha256"],"size":item["size"]})
    row=ctx.put("discussion",{"anchor":anchor,"reply_to":reply,"root":(parent["data"]["root"] or reply) if parent else None,
                              "quotes":quotes,"category":category,"title":workflow.string(body,"title",240),
                              "text":workflow.string(body,"text"),"attachments":files})
    return {"post":row["id"]}


def search(ctx,body,updates=False):
    limit=workflow.integer(body,"limit",25,1,100)
    query=body.get("query","")
    if not isinstance(query,str) or len(query)>240:
        workflow.invalid("Invalid search phrase")
    conditions=["r.project=?","r.kind='discussion'"]
    args=[ctx.project]
    if query:
        conditions.append("instr(lower(json_extract(r.data,'$.title')||' '||json_extract(r.data,'$.text')),lower(?))>0")
        args.append(query)
    for key,path in (("category","category"),("subject","anchor.id"),("thread","root")):
        if key in body:
            test=f"json_extract(r.data,'$.{path}')=?"
            if key=="thread":
                test="(r.id=? OR "+test+")"
                args.append(body[key])
            if key=="subject":
                test="("+test+" OR EXISTS(SELECT 1 FROM records l WHERE l.project=r.project AND l.kind='discussion_link' "
                test+="AND json_extract(l.data,'$.post')=r.id AND json_extract(l.data,'$.target')=?))"
            conditions.append(test)
            args.append(workflow.string(body,key,128))
            if key=="subject":
                args.append(body[key])
    if updates:
        conditions.append("r.actor<>? AND EXISTS(SELECT 1 FROM records p WHERE p.project=r.project AND p.actor=? "
                          "AND p.kind='discussion' AND (coalesce(json_extract(p.data,'$.root'),p.id)="
                          "coalesce(json_extract(r.data,'$.root'),r.id) OR p.id IN "
                          "(SELECT value FROM json_each(r.data,'$.quotes'))))")
        args.extend([ctx.actor,ctx.actor])
    if "cursor" in body:
        cursor=ctx.get("discussion",workflow.string(body,"cursor",128))["id"]
        conditions.append("r.rowid < (SELECT rowid FROM records WHERE id=?)")
        args.append(cursor)
    sql="SELECT r.* FROM records r WHERE "+" AND ".join(conditions)+" ORDER BY r.rowid DESC LIMIT ?"
    rows=ctx.db.execute(sql,(*args,limit+1)).fetchall()
    items=[]
    for raw in rows[:limit]:
        row=ctx.unpack(raw)
        links = ctx.db.execute("SELECT * FROM records WHERE project=? AND kind='discussion_link' "
                               "AND json_extract(data,'$.post')=? ORDER BY rowid",(ctx.project,row["id"]))
        row["links"] = [ctx.unpack(link)["data"] for link in links]
        items.append(row)
    return {"items":items,"next_cursor":items[-1]["id"] if len(rows)>limit else None}


def derive(ctx,body):
    post_id=ctx.get("discussion",workflow.string(body,"post",128))["id"]
    kind=workflow.string(body,"kind",32)
    spec=body.get("spec")
    if not isinstance(spec,dict):
        workflow.invalid("Supply a task or decomposition proposal")
    if kind=="revision":
        ctx.need("lead")
        result=workflow.publish(ctx,spec)["revision"]
    elif kind=="plan_proposal":
        result=organization.proposed(ctx,spec)["proposal"]
    else:
        workflow.invalid("Choose revision or plan_proposal")
    link=ctx.put("discussion_link",{"post":post_id,"kind":kind,"target":result})
    return {"target":result,"link":link["id"]}


def subtree(nodes,key):
    if key not in nodes or nodes[key]["type"]!="problem":
        workflow.invalid("Choose a research problem")
    keys={key}
    for _ in range(len(nodes)):
        children={k for k,n in nodes.items() if n.get("parent") in keys}
        if children<=keys:
            break
        keys.update(children)
    return digest(canonical({k:nodes[k] for k in keys}))


def integrate(ctx,body):
    node=workflow.key_name(body,"node")
    current=organization.current(ctx)
    if current["id"]!=body.get("plan"):
        raise Error("plan_conflict","Review the current research map before integration",409)
    fingerprint=subtree(current["data"]["nodes"],node)
    ids=body.get("claims")
    workflow.text_list(ids,"claims")
    if not ids or len(set(ids))!=len(ids):
        workflow.invalid("Select distinct adopted sources for the integration")
    gaps=body.get("gaps")
    workflow.text_list(gaps,"gaps")
    state=workflow.string(body,"state",16)
    if state not in ("partial","resolved","reopened") or (state=="resolved" and gaps):
        workflow.invalid("Resolution requires no declared remaining gaps")
    data={"node":node,"plan":current["id"],"fingerprint":fingerprint,"state":state,"gaps":gaps,
          "summary":workflow.string(body,"summary"),"sources":integration.required_evidence(ctx,ids)}
    return {"integration":workflow.store_revision(ctx,"problem_integration",node,body.get("previous"),data)}


def statuses(ctx):
    plan=organization.current(ctx)
    items=[]
    for key,n in plan["data"]["nodes"].items():
        if n["type"]!="problem":
            continue
        rid=workflow.head(ctx,"problem_integration",key)
        if not rid:
            items.append({"node":key,"state":"open","integration":None})
            continue
        data=ctx.get("problem_integration",rid)["data"]
        ids=[s["claim"] for s in data["sources"]]
        stale=(subtree(plan["data"]["nodes"],key)!=data["fingerprint"]
               or integration.ancestry_blocker(ctx,ids) is not None
               or integration.required_evidence(ctx,ids)!=data["sources"])
        items.append({"node":key,"state":"needs_review" if stale else data["state"],"integration":rid,
                      "summary":data["summary"],"gaps":data["gaps"],"sources":data["sources"]})
    return {"problems":items}


def handle(ctx,action,body):
    if action=="results-search":
        query=body.get("query","")
        if not isinstance(query,str) or len(query)>240:
            workflow.invalid("Invalid result search")
        limit=workflow.integer(body,"limit",25,1,100)
        args=[ctx.project,query]
        sql="""SELECT * FROM records WHERE project=? AND kind='claim' AND
               instr(lower(json_extract(data,'$.statement')||' '||json_extract(data,'$.scope')),lower(?))>0"""
        if body.get("state") == "adopted":
            # Pending submissions can far outnumber adopted results. A decision
            # is necessary; current_state below still verifies its live evidence.
            sql+=""" AND id IN (SELECT json_extract(data,'$.claim') FROM records
                WHERE project=? AND kind='decision' AND json_extract(data,'$.decision')='adopted')"""
            args.append(ctx.project)
        if body.get("revision"):
            sql+=" AND json_extract(data,'$.revision')=?"
            args.append(ctx.get("revision",workflow.string(body,"revision",128))["id"])
        if body.get("cursor"):
            sql+=" AND rowid<(SELECT rowid FROM records WHERE id=?)"
            args.append(ctx.get("claim",workflow.string(body,"cursor",128))["id"])
        result=[]
        for raw in ctx.db.execute(sql+" ORDER BY rowid DESC",args):
            row=ctx.unpack(raw)
            state=integration.current_state(ctx,row)["adoption"]
            if body.get("state") and body["state"]!=state:
                continue
            result.append({"id":row["id"],"title":row["data"]["statement"],"revision":row["data"]["revision"],
                           "manifest":row["data"]["manifest"],"author":row["actor"],"scope":row["data"]["scope"],"state":state})
            if len(result)>limit:
                break
        return {"items":result[:limit],"next_cursor":result[limit-1]["id"] if len(result)>limit else None}
    if action=="discussion-materials":
        from .topics import file_metadata
        page,cursor = ctx.record_page(body,"claim")
        items = []
        for claim in page:
            manifest = claim["data"]["manifest"]
            items.extend({"title":claim["data"]["statement"][:200], "manifest":manifest, **file}
                         for file in file_metadata(ctx,manifest))
        return {"items":items,"next_cursor":cursor}
    if action=="discussion-post":
        return post(ctx,body)
    if action in ("knowledge-search","discussion-updates"):
        return search(ctx,body,action=="discussion-updates")
    if action=="discussion-derive":
        return derive(ctx,body)
    if action=="problem-integrate":
        return integrate(ctx,body)
    if action=="problem-status":
        return statuses(ctx)
    row=ctx.get("discussion",workflow.string(body,"post",128))
    index=workflow.integer(body,"index",0,0,7)
    files=row["data"]["attachments"]
    if index>=len(files):
        workflow.invalid("Unknown discussion attachment")
    ref=files[index]
    entry=ctx.get("manifest",ref["manifest"])["data"].get("files",{}).get(ref["name"])
    if not entry or entry.get("sha256")!=ref["sha256"]:
        raise Error("attachment_unavailable","Evidence has been withdrawn or changed",409)
    return {"name":ref["name"],"entry":entry}
