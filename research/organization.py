"""Expert-authored research structure, separate from frozen scientific premises."""
from graphlib import CycleError, TopologicalSorter

from . import workflow
from .store import Error

EXECUTORS = """CREATE TABLE IF NOT EXISTS executor_presence(
    project TEXT NOT NULL, generation TEXT NOT NULL, actor TEXT NOT NULL, seen INTEGER NOT NULL,
    expires INTEGER NOT NULL, PRIMARY KEY(project,generation,actor))"""
SCHEMA = EXECUTORS + """;
CREATE INDEX IF NOT EXISTS plan_decision_proposal ON records(project,json_extract(data,'$.proposal')) WHERE kind='plan_decision';
CREATE INDEX IF NOT EXISTS claim_revision_page ON records(project,kind,json_extract(data,'$.revision')) WHERE kind='claim';
CREATE INDEX IF NOT EXISTS task_hall_order ON records(project,coalesce(json_extract(data,'$.contract.priority'),0) DESC,json_extract(data,'$.task')) WHERE kind='revision';
"""
ACTIONS = {"plan-propose":("lead","member"), "plan-decide":("lead",), "research-map":(),
           "resource-profile":("member",), "coordination":(), "task-apply":("member",),
           "task-offer":("lead",), "task-respond":("member",), "resource-limit":("lead","admin"),
           "resource-log":("member",)}
ACTIONS["participants"] = ()
ACTIONS["executor-heartbeat"] = ("member",)
ACTIONS["executors"] = ("lead","admin","member")
ACTIONS["task-search"] = ()
ACTIONS["task-offer"] = ACTIONS["task-revoke"] = ACTIONS["task-reassign"] = ("lead","member")
ACTIONS["plan-history"] = ()
ACTIONS["my-offers"] = ("member",)
ACTIONS["execution-handoff"] = ("member",)
READS = {"executors","participants","task-search","plan-history","research-map","coordination","my-offers","execution-handoff"}
MAX_PLAN_NODES = 512
NODE_TYPES = {"problem","route","package","milestone","task"}


def heads(ctx, kind):
    ids = ctx.db.execute("SELECT revision FROM workflow_heads WHERE project=? AND kind=? ORDER BY name",
                         (ctx.project,kind))
    return [ctx.get(kind,row[0]) for row in ids]


def current(ctx):
    key = workflow.head(ctx,"research_plan","community")
    if not hasattr(ctx, "_research_plan") or ctx._research_plan["id"] != key:
        ctx._research_plan = ctx.get("research_plan",key) if key else {"id":None,"data":{"nodes":{}}}
    return ctx._research_plan


def acyclic(graph):
    try:
        list(TopologicalSorter(graph).static_order())
    except CycleError:
        workflow.invalid("Research hierarchy and execution dependencies must be acyclic")


def check_nodes(ctx, nodes):
    if not isinstance(nodes,dict) or len(nodes) > MAX_PLAN_NODES:
        workflow.invalid(f"Expected a research map with at most {MAX_PLAN_NODES} named nodes")
    parents, edges, revisions = {}, {}, set()
    for key,n in nodes.items():
        workflow.key_name({"key":key},"key")
        if not isinstance(n,dict) or set(n)-{"type","title","parent","revision","depends_on","summary","question","handoffs"}:
            workflow.invalid("Unknown node field")
        kind = workflow.string(n,"type",32)
        workflow.string(n,"title",300)
        if kind not in NODE_TYPES:
            workflow.invalid("Unknown map node type")
        parent = n.get("parent")
        if parent is not None and (not isinstance(parent,str) or parent not in nodes):
            workflow.invalid("Choose an existing parent")
        parents[key] = [parent] if parent else []
        if n.get("question"):
            ctx.get("question", workflow.string(n,"question",128))
        deps = n.get("depends_on",[])
        workflow.text_list(deps,"depends_on")
        if kind == "task":
            rev = workflow.string(n,"revision",128)
            ctx.get("revision",rev)
            if rev in revisions or any(d not in nodes or not isinstance(nodes[d],dict)
                                       or nodes[d].get("type") != "task" for d in deps):
                workflow.invalid("Map each fixed task once and select task prerequisites")
            revisions.add(rev)
            from . import work_inputs
            work_inputs.validate(ctx, n, nodes)
        elif deps or n.get("revision") or "handoffs" in n:
            workflow.invalid("Execution links belong to tasks")
        edges[key] = deps
    acyclic(parents)
    acyclic(edges)


def proposed(ctx,body):
    old = current(ctx)
    if body.get("previous") != old["id"]:
        raise Error("plan_conflict","Refresh the research map before proposing a change",409)
    nodes = dict(old["data"]["nodes"])
    key = workflow.key_name(body,"key")
    if body.get("remove") is True and key in nodes:
        del nodes[key]
    else:
        nodes[key] = body.get("node")
    check_nodes(ctx,nodes)
    data = {"key":key,"nodes":nodes,"previous":old["id"],"rationale":workflow.string(body,"rationale")}
    return {"proposal":ctx.put("plan_proposal",data)["id"]}


def decide_plan(ctx, body):
    proposal = ctx.get("plan_proposal",workflow.string(body,"proposal",128))
    if ctx.db.execute("SELECT 1 FROM records WHERE project=? AND kind='plan_decision' "
                      "AND json_extract(data,'$.proposal')=? LIMIT 1", (ctx.project, proposal["id"])).fetchone():
        raise Error("already_decided","This proposal already has a decision",409)
    data = proposal["data"]
    outcome = workflow.string(body,"decision",20)
    if outcome not in ("approve","decline"):
        workflow.invalid("Choose approve or decline")
    plan = None
    if outcome == "approve":
        old = current(ctx)
        if old["id"] != data["previous"]:
            raise Error("plan_conflict","Another plan was approved. Submit against the current map.",409)
        key = data["key"]
        affected = {key}
        for graph in (old["data"]["nodes"],data["nodes"]):
            successors = {}
            for name, node in graph.items():
                for source in [node.get("parent"), *node.get("depends_on", [])]:
                    if source is not None:
                        successors.setdefault(source, []).append(name)
            frontier = list(affected)
            while frontier:
                for name in successors.get(frontier.pop(), ()):
                    if name not in affected:
                        affected.add(name)
                        frontier.append(name)
        plan = workflow.store_revision(ctx,"research_plan","community",old["id"],
                {"nodes":data["nodes"],"proposal":proposal["id"],"changed":key,"affected":sorted(affected)})
    decision = ctx.put("plan_decision",{"proposal":proposal["id"],"decision":outcome,"plan":plan,
                                        "rationale":workflow.string(body,"rationale")})
    return {"decision":decision["id"],"plan":plan}


def execution_inputs(ctx, revision):
    from .work_inputs import resolve
    return resolve(ctx, current(ctx), revision)


def amounts(raw):
    if not isinstance(raw,dict) or len(raw)>30 or any(not isinstance(k,str) or not 0<len(k)<=80 or
            type(v) not in (int,float) or not 0<=v<=10**12 for k,v in raw.items()):
        workflow.invalid("Specify a map of named resource units to nonnegative finite amounts")
    return raw


def profile(ctx, actor):
    key = workflow.head(ctx,"resource_profile",actor)
    return ctx.get("resource_profile",key)["data"] if key else {}


def matches(contract, prof):
    return (set(contract.get("eligibility",[])) <= set(prof.get("tags",[]))
            and all(prof.get("available",{}).get(k,0)>=v for k,v in contract.get("resources",{}).items()))


def blockers(ctx, revision):
    data = execution_inputs(ctx,revision["id"])
    reasons = [{"code":"execution_dependency","revision":r["revision"],
                "cause":r.get("blocked", "awaiting_submission"),
                "message":"The upstream execution prerequisite is unavailable: " + r.get("blocked", "awaiting_submission")}
               for r in data.get("prerequisites",[]) if not r["submission"] or r.get("blocked")]
    contract = revision["data"].get("contract", {})
    if contract.get("assignment_mode") == "invited" and (ctx.role != "member" or
            not pending_invitation(ctx, revision["id"], ctx.actor)):
        reasons.append({"code":"invitation_required","message":"Only the recipient of a current invitation may claim this revision."})
    if ctx.role == "member" and (contract.get("eligibility") or contract.get("resources")) and not matches(
            contract, available_profile(ctx, ctx.actor, ctx.owner)):
        reasons.append({"code":"resource_mismatch","message":"Registered skills or unreserved resources do not meet the contract."})
    return reasons


def active_participants(ctx):
    return [dict(r) for r in ctx.db.execute("SELECT actor,owner,agent FROM auth.members m WHERE project=? AND role='member' "
            "AND generation=? AND expires>? AND token_hash IS NOT NULL AND (agent=0 OR EXISTS(SELECT 1 FROM auth.members o "
            "WHERE o.project=m.project AND o.actor=m.owner AND o.role='member' AND o.token_hash IS NOT NULL "
            "AND o.generation=m.generation AND o.expires>?)) ORDER BY actor",(ctx.project,ctx.generation,ctx.now,ctx.now))]


def valid_actor(ctx, actor):
    row = ctx.db.execute("SELECT actor FROM auth.members m WHERE project=? AND actor=? AND role='member' "
                         "AND token_hash IS NOT NULL AND expires>? AND generation=? AND (agent=0 OR EXISTS "
                         "(SELECT 1 FROM auth.members o WHERE o.project=m.project AND o.actor=m.owner "
                         "AND o.role='member' AND o.token_hash IS NOT NULL AND o.expires>? AND o.generation=m.generation))",
                         (ctx.project,actor,ctx.now,ctx.generation,ctx.now)).fetchone()
    if not row:
        workflow.invalid("Choose an active member or delegated agent")


def pending(ctx, kind, ref, key):
    return not ctx.db.execute("SELECT 1 FROM records WHERE project=? AND kind=? AND json_extract(data,?)=? LIMIT 1",
                              (ctx.project,kind,"$."+key,ref)).fetchone()


def reserved_units(ctx, owner):
    # Each active lease commits the units of its immutable task version. Recovery,
    # completion, release and lease expiry therefore use the same accounting clock.
    rows = ctx.db.execute("""SELECT unit.key, sum(unit.value) FROM workflow_attempts a
        JOIN records t ON t.id=a.id AND t.project=a.project
        JOIN records r ON r.id=a.revision AND r.project=a.project
        JOIN json_each(r.data,'$.contract.resources') unit
        WHERE a.project=? AND t.owner=? AND a.generation=? AND a.expires_at>?
          AND a.status IN ('running','blocked') GROUP BY unit.key""",
        (ctx.project, owner, ctx.generation, ctx.now))
    return dict(rows)


def available_profile(ctx, actor, owner):
    declared = profile(ctx, actor)
    caps = declared.get("available", {})
    if not caps:
        return declared
    owner_profile = profile(ctx, owner) if owner != actor else declared
    owner_caps = owner_profile.get("available", caps)
    reserved = reserved_units(ctx, owner)
    free = {unit:max(0,min(value,owner_caps.get(unit,0))-reserved.get(unit,0)) for unit,value in caps.items()}
    return {**declared, "available":free}


DEFAULT_INVITE_TTL = 86400


def offer_status(ctx, offer):
    row = ctx.db.execute("""SELECT json_extract(data,'$.answer') FROM records
        WHERE project=? AND kind IN ('offer_response','offer_termination') AND json_extract(data,'$.offer')=?
        ORDER BY rowid DESC LIMIT 1""",
        (ctx.project, offer["id"])).fetchone()
    if row:
        return {"accept":"accepted", "decline":"declined", "revoke":"revoked", "reassign":"reassigned"}[row[0]]
    data = offer["data"]
    if "generation" in data:
        if data["generation"] != ctx.generation:
            return "previous_generation"
    elif ctx.db.execute("SELECT 1 FROM auth.security_events WHERE action='restore' AND created>=? LIMIT 1",
                        (offer["created"],)).fetchone():
        return "previous_generation"
    if data.get("expires_at", offer["created"] + DEFAULT_INVITE_TTL) <= ctx.now:
        return "expired"
    revision = ctx.get("revision",data["revision"])
    if workflow.head(ctx,"revision",revision["data"]["task"]) != revision["id"]:
        return "superseded"
    return "pending"


def pending_invitation(ctx, revision, actor):
    rows = ctx.db.execute("""SELECT id FROM records WHERE project=? AND kind='task_offer'
        AND json_extract(data,'$.revision')=? AND json_extract(data,'$.actor')=? ORDER BY rowid DESC""",
        (ctx.project, revision, actor))
    for row in rows:
        offer = ctx.get("task_offer",row[0])
        if offer_status(ctx,offer) == "pending":
            return offer
    return None


def require_pending(ctx, offer):
    status = offer_status(ctx, offer)
    if status != "pending":
        raise Error("offer_closed", f"This assignment is {status}. Obtain a new invitation.",409)


def record_acceptance(ctx, revision, attempt, offer):
    if offer is None and revision["data"].get("contract", {}).get("assignment_mode") == "invited":
        offer = pending_invitation(ctx, revision["id"], ctx.actor)
        if not offer:
            raise Error("invitation_required","A current invitation is required.",409)
    if offer:
        return ctx.put("offer_response",{"offer":offer["id"],"answer":"accept","attempt":attempt})["id"]
    return None


def assigned_lease(ctx, offer):
    return ctx.db.execute("""SELECT a.* FROM workflow_attempts a JOIN records r
        ON r.project=a.project AND json_extract(r.data,'$.attempt')=a.id
        WHERE r.project=? AND r.kind='offer_response' AND json_extract(r.data,'$.offer')=?
        AND a.status IN ('running','blocked') AND a.generation=? AND a.expires_at>?""",
        (ctx.project,offer["id"],ctx.generation,ctx.now)).fetchone()


def assignment_authority(ctx, rev):
    if ctx.role!="lead" and (ctx.agent or rev["data"].get("task_owner")!=ctx.actor):
        raise Error("forbidden","Assignment requires the research lead or designated task owner",403)


def issue_offer(ctx, body, rev, replaces=None):
    actor = workflow.string(body,"actor",80)
    valid_actor(ctx,actor)
    if pending_invitation(ctx,rev["id"],actor):
        raise Error("offer_pending","This actor already has an unanswered invitation for this revision",409)
    ttl = workflow.integer(body,"ttl_seconds",DEFAULT_INVITE_TTL,1,7*86400)
    application = body.get("application")
    if application:
        prior = ctx.get("task_application",application)
        if prior["actor"]!=actor or prior["data"]["revision"]!=rev["id"] or not pending(ctx,"task_offer",application,"application"):
            workflow.invalid("Application does not match this assignment or was already handled")
    data = {"revision":rev["id"],"actor":actor,"application":application,"reason":workflow.string(body,"reason"),
            "expires_at":ctx.now+ttl,"generation":ctx.generation}
    if replaces:
        data["replaces"] = replaces
    return ctx.put("task_offer",data)["id"]


def allocate(ctx, action, body):
    if action in {"task-respond","task-revoke","task-reassign"}:
        offer = ctx.get("task_offer",workflow.string(body,"offer",128))
        revision = ctx.get("revision",offer["data"]["revision"])
        if action == "task-respond":
            if offer["data"]["actor"] != ctx.actor:
                raise Error("forbidden","This assignment was offered to another actor",403)
            require_pending(ctx,offer)
            answer = workflow.string(body,"answer",16)
            if answer == "accept":
                claim_body = {"revision":revision["id"]}
                if "expected_input_digest" in body:
                    claim_body["expected_input_digest"] = body["expected_input_digest"]
                ticket = workflow.claim(ctx,claim_body,offer=offer)
                return {"response":ticket.pop("offer_response"),"ticket":ticket}
            if answer != "decline":
                workflow.invalid("Choose accept or decline")
            event = ctx.put("offer_response",{"offer":offer["id"],"answer":"decline","attempt":None})
            return {"response":event["id"],"ticket":None}
        assignment_authority(ctx,revision)
        state = offer_status(ctx,offer)
        lease = assigned_lease(ctx,offer) if state == "accepted" else None
        if state != "pending" and not lease:
            raise Error("offer_closed","This invitation has no pending response or current assigned lease.",409)
        reason = workflow.string(body,"reason")
        data = {"offer":offer["id"],"reason":reason,"attempt":lease["id"] if lease else None}
        replacement = None
        if action == "task-reassign":
            if body.get("actor") == offer["data"]["actor"]:
                workflow.invalid("Reassign to a different member")
            if workflow.head(ctx,"revision",revision["data"]["task"]) != revision["id"]:
                raise Error("superseded_revision","Reassign against the current revision.",409)
            replacement = issue_offer(ctx,body,revision,replaces=offer["id"])
            data["replacement"] = replacement
        data["answer"] = "reassign" if replacement else "revoke"
        if lease:
            workflow.finish(ctx,lease,"cancelled",reason)
        response = ctx.put("offer_termination" if lease else "offer_response",data)
        return {"response":response["id"],"offer":replacement}
    rev = ctx.get("revision",workflow.string(body,"revision",128))
    if workflow.head(ctx,"revision",rev["data"]["task"])!=rev["id"]:
        raise Error("superseded_revision","Select a current task",409)
    if action=="task-apply":
        data = {"revision":rev["id"],"reason":workflow.string(body,"reason")}
        return {"application":ctx.put("task_application",data)["id"]}
    assignment_authority(ctx,rev)
    return {"offer":issue_offer(ctx,body,rev)}


def invitations(ctx, offers, include_closed=False):
    result = []
    for offer in offers:
        state = offer_status(ctx,offer)
        if state == "pending" or include_closed:
            result.append({**offer,"status":state,"expires_at":offer["data"].get("expires_at", offer["created"] + DEFAULT_INVITE_TTL)})
    return result


def usage(ctx, revision=None):
    total = {}
    for r in ctx.rows("resource_usage"):
        if revision is None or r["data"]["revision"] == revision:
            for unit,v in r["data"]["amounts"].items():
                total[unit] = total.get(unit,0)+v
    return total


def resource(ctx, action, body):
    if action=="resource-profile":
        workflow.text_list(body.get("tags",[]),"tags")
        data = {"tags":body.get("tags",[]),"available":amounts(body.get("available",{})),
                "environment":workflow.string(body,"environment"),"actor":ctx.actor}
        if body.get("conditions"):
            data["conditions"] = workflow.string(body,"conditions",2048)
        reserved = reserved_units(ctx,ctx.owner)
        if ctx.actor == ctx.owner and any(data["available"].get(k,0) < v for k,v in reserved.items()):
            raise Error("capacity_reserved","Release existing leases before lowering their reserved capacity.",409)
        return {"profile":workflow.store_revision(ctx,"resource_profile",ctx.actor,body.get("previous"),data)}
    if action=="resource-limit":
        revision = body.get("revision")
        if revision:
            ctx.get("revision",revision)
        limits = amounts(body.get("limits"))
        spent = usage(ctx,revision)
        if any(spent.get(k,0)>v for k,v in limits.items()):
            workflow.invalid("Caps must cover recorded consumption")
        return {"quota":workflow.store_revision(ctx,"resource_quota",revision or "project",body.get("previous"),
                                                {"limits":limits,"revision":revision})}
    attempt = workflow.owned_attempt(ctx,body)
    revision = attempt["data"]["revision"]
    measured = amounts(body.get("amounts"))
    for scope in (None, revision):
        key = workflow.head(ctx,"resource_quota",scope or "project")
        if key:
            caps = ctx.get("resource_quota",key)["data"]["limits"]
            spent = usage(ctx,scope)
            if any(spent.get(k,0)+v>caps[k] for k,v in measured.items() if k in caps):
                raise Error("quota_exceeded","Declared usage exceeds the accounting quota",409)
    return {"usage":ctx.put("resource_usage",{"attempt":attempt["id"],"revision":revision,"amounts":measured,
                                              "source":"participant_reported"})["id"]}


def providers(ctx):
    ctx.db.execute(EXECUTORS)
    registry = {p["actor"]: p for p in active_participants(ctx)}
    rows = ctx.db.execute("SELECT actor,seen,expires FROM executor_presence WHERE project=? AND generation=? ORDER BY actor",
                          (ctx.project,ctx.generation))
    return [{**dict(r), "online": r["expires"] > ctx.now, "owner": registry[r["actor"]]["owner"]}
            for r in rows if r["actor"] in registry]


def handle(ctx, action, body):
    if action == "executors":
        return {"providers": providers(ctx)}
    if action == "executor-heartbeat":
        if not profile(ctx,ctx.actor):
            workflow.invalid("Register an execution resource profile first")
        ttl = workflow.integer(body,"ttl_seconds",120,30,3600)
        ctx.db.execute(EXECUTORS)
        ctx.db.execute("INSERT INTO executor_presence VALUES(?,?,?,?,?) ON CONFLICT(project,generation,actor) "
                       "DO UPDATE SET seen=excluded.seen, expires=excluded.expires",
                       (ctx.project,ctx.generation,ctx.actor,ctx.now,ctx.now+ttl))
        return {"actor":ctx.actor,"seen":ctx.now,"expires":ctx.now+ttl,"online":True}
    if action=="participants":
        return {"members":active_participants(ctx)}
    if action=="task-search":
        limit=workflow.integer(body,"limit",25,1,100)
        query=body.get("query","")
        if not isinstance(query,str) or len(query)>240:
            workflow.invalid("Invalid task search")
        cursor=ctx.get("revision",workflow.string(body,"cursor",128)) if body.get("cursor") else None
        floor = workflow.integer(body,"min_priority",0,0,100)
        last_priority = cursor["data"].get("contract",{}).get("priority",0) if cursor else None
        for field in ("kind","domain","tag"):
            if body.get(field) and not isinstance(body[field],str):
                workflow.invalid("Task filters must be strings")
        rows = ctx.db.execute("""
            SELECT r.*, coalesce(json_extract(r.data,'$.contract.priority'),0) AS priority
              FROM records r JOIN workflow_heads h ON h.project=r.project AND h.kind='revision'
                    AND h.name=json_extract(r.data,'$.task') AND h.revision=r.id
             WHERE r.project=:project AND r.kind='revision' AND priority >= :floor
               AND (:kind IS NULL OR json_extract(r.data,'$.kind') = :kind)
               AND (:domain IS NULL OR json_extract(r.data,'$.contract.domain') = :domain)
               AND (:tag IS NULL OR EXISTS (SELECT 1 FROM json_each(r.data,'$.contract.tags') WHERE value=:tag))
               AND (:last IS NULL OR priority < :last OR (priority = :last AND h.name > :name))
             ORDER BY priority DESC, json_extract(r.data,'$.task')
        """, {"project":ctx.project,"floor":floor,"last":last_priority,
              **{k:body.get(k) or None for k in ("kind","domain","tag")},
              "name":cursor["data"]["task"] if cursor else ""})
        available = workflow.evidence_budget.usage(ctx)["available"]
        tasks=[]
        for item in rows:
            row = ctx.unpack(item)
            data = row["data"]
            contract = data.get("contract",{})
            terms = [data["title"], data["statement"], data["kind"], *contract.get("tags", [])]
            if not ctx.agent and body.get("workbench") is True:
                terms.extend([str(contract.get("domain", "")), *contract.get("tools", []), *contract.get("eligibility", [])])
            if query.casefold() not in " ".join(terms).casefold():
                continue
            admission=workflow.claimability(ctx,row,available_budget=available)
            if body.get("claimable") is True and not admission["claimable"]:
                continue
            tasks.append({"revision":row["id"],"title":data["title"],"kind":data["kind"], "domain":contract.get("domain"),
                          "priority":item["priority"],"tags":contract.get("tags",[]),"claimability":admission})
            if not ctx.agent and body.get("workbench") is True:
                tasks[-1]["summary"] = {key:data[key] for key in ("statement","acceptance","demo") if key in data}
                tasks[-1]["requirements"] = {key:contract[key] for key in
                    ("eligibility","resources","tools","difficulty") if key in contract}
                tasks[-1]["coordination"] = workflow.task_state(ctx, row["id"])
            if len(tasks)>limit:
                break
        return {"tasks":tasks[:limit],"next_cursor":tasks[limit-1]["revision"] if len(tasks)>limit else None}
    if action=="plan-history":
        page,cursor=ctx.record_page(body,"research_plan")
        return {"items":[{"id":r["id"],"author":r["actor"],"created":r["created"],
                          **{k:r["data"][k] for k in ("parent","proposal","changed","affected")}} for r in page],
                "next_cursor":cursor}
    if action=="execution-handoff":
        attempt = workflow.owned_attempt(ctx,body)
        data = attempt["data"]
        revision = ctx.get("revision",data["revision"])
        return {"protocol":"research.executor/v1","attempt":attempt["id"],"revision":revision["id"],
                "input_snapshot":data["input_snapshot"],"input_digest":data["input_digest"],
                "contract":revision["data"].get("contract"),"submit_action":"submit",
                "execution":"participant_managed"}
    if action=="my-offers":
        mine = (r for r in ctx.rows("task_offer") if r["data"]["actor"] == ctx.actor)
        return {"offers":invitations(ctx,mine,body.get("include_closed") is True)}
    if action=="plan-propose":
        return proposed(ctx,body)
    if action=="plan-decide":
        return decide_plan(ctx,body)
    if action=="research-map":
        plan=current(ctx)
        proposals = ctx.db.execute("""
            SELECT p.* FROM records p WHERE p.project=? AND p.kind='plan_proposal'
             AND NOT EXISTS (SELECT 1 FROM records d WHERE d.project=p.project AND d.kind='plan_decision'
                              AND json_extract(d.data,'$.proposal')=p.id)
             ORDER BY p.rowid
        """, (ctx.project,))
        diagram = {}
        if body.get("diagram") is True:
            from .community import statuses
            from .route_graph import project_links
            diagram = {**project_links(ctx, plan["data"]["nodes"]), **statuses(ctx)}
        return {**diagram, "plan":plan["id"],"nodes":plan["data"]["nodes"],"affected":plan["data"].get("affected",[]),
                "node_limit":MAX_PLAN_NODES,"proposals":[ctx.unpack(row) for row in proposals]}
    if action.startswith("resource-"):
        return resource(ctx,action,body)
    if action!="coordination":
        return allocate(ctx,action,body)
    profiles=heads(ctx,"resource_profile")
    members=active_participants(ctx)
    revisions=heads(ctx,"revision")
    recommendations=[]
    supply = {m["actor"]:available_profile(ctx,m["actor"],m["owner"]) for m in members}
    for r in revisions:
        contract=r["data"].get("contract",{})
        if workflow.claimability(ctx,r)["claimable"]:
            recommendations.append({"revision":r["id"],"title":r["data"]["title"],"priority":contract.get("priority",0),
                "candidates":[m["actor"] for m in members if matches(contract,supply[m["actor"]])]})
    verifier_queue=[dict(r) for r in ctx.db.execute("SELECT id,claim,state,starts,created FROM verifier_jobs "
                    "WHERE project=? AND generation=? ORDER BY created DESC LIMIT 100",(ctx.project,ctx.generation))]
    managed = {r["id"] for r in revisions if r["data"].get("task_owner")==ctx.actor}
    def own(r):
        return (ctx.role in ("lead","admin") or r["actor"]==ctx.actor or r["data"].get("actor")==ctx.actor
                or r["data"]["revision"] in managed)
    capacity = {"provider":ctx.owner,"reserved":reserved_units(ctx,ctx.owner),
                "available":supply.get(ctx.actor,{}).get("available",{}),"source":"participant_reported"} if ctx.role == "member" else None
    offers = invitations(ctx, (r for r in ctx.rows("task_offer") if own(r)), include_closed=True)
    managed_active = [r for r in offers if r["status"] == "accepted" and
                      (ctx.role == "lead" or r["data"]["revision"] in managed) and assigned_lease(ctx,r)]
    return {"providers":providers(ctx) if ctx.role in ACTIONS["executors"] else [],"my_capacity":capacity,"assigned_leases":managed_active,"members":members,"profiles":profiles,"recommendations":sorted(recommendations,key=lambda x:-x["priority"]),
            "applications":[r for r in ctx.rows("task_application") if own(r) and pending(ctx,"task_offer",r["id"],"application")],
            "offers":[r for r in offers if r["status"] == "pending"],
            "verification_queue":verifier_queue,"limits":heads(ctx,"resource_quota"),"usage":usage(ctx),"accounting":"participant_reported",
            "attempts":[dict(r) for r in ctx.db.execute("SELECT id,actor,revision,slot,expires_at,CASE WHEN status IN "
                "('running','blocked') AND (expires_at<=? OR generation<>?) THEN 'expired' ELSE status END AS status "
                "FROM workflow_attempts WHERE project=? ORDER BY started_at DESC LIMIT 200",(ctx.now,ctx.generation,ctx.project))]}
