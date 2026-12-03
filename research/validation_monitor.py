"""Bounded operational views of pull-based validation. No material bytes or credentials."""
import json

from . import jobs, service_registry, validation_admission as admission, validation_dispatch as dispatch, worker_service
from .store import Error

# Give completed receipts precedence over a later cancellation of their parent job.
STATE = """CASE
    WHEN json_extract(s.result,'$.reason')='check_cancelled' THEN 'cancelled'
    WHEN s.result IS NOT NULL THEN json_extract(s.result,'$.outcome')
    WHEN j.state IN ('cancelled','failed') THEN j.state
    WHEN j.starts<>s.epoch OR j.state<>'running' THEN 'superseded'
    WHEN j.deadline<=:now OR d.deadline<=:now THEN 'expired'
    WHEN requester.actor IS NULL OR NOT (""" + jobs.REQUESTER_LIVE + """)
         OR NOT (""" + dispatch.SUBJECT_LIVE + """) THEN 'fenced'
    WHEN s.run IS NOT NULL AND (m.actor IS NULL OR
         (d.service_id IS NOT NULL AND (cs.id IS NULL OR cg.service IS NULL)) OR
         (d.service_id IS NULL AND EXISTS (""" + dispatch.ENROLLMENT + """
             AND h.project=s.project AND json_extract(h.data,'$.actor')=s.actor))) THEN 'fenced'
    WHEN s.run IS NOT NULL THEN 'running'
    ELSE 'queued' END"""
STATE_JOINS = " LEFT JOIN auth.members requester ON " + jobs.REQUESTER_ON + """
        LEFT JOIN auth.community_services cs ON cs.id=d.service_id AND cs.revision=d.service_revision
                AND json_extract(cs.spec,'$.active')
        LEFT JOIN auth.community_service_grants cg ON cg.project=s.project AND cg.service=d.service_id
                AND cg.revision=d.grant_revision AND cg.generation=j.generation AND cg.active AND cg.actor=s.actor
        LEFT JOIN auth.members m ON m.project=s.project AND m.actor=s.actor AND m.generation=j.generation
                AND m.role='verifier' AND m.agent=0 AND m.expires>:now AND m.token_hash IS NOT NULL
"""
GROUPS = {"all":(), "active":("running",), "waiting":("queued",),
          "history":("pass","fail","skipped","inconclusive","infra_error","failed","cancelled","expired","superseded","fenced")}


ACTIONS = {"validation-monitor", "validation-diagnostic"}


def prepare_schema(db):
    from . import async_validation
    async_validation.ensure(db)
    service_registry.ensure(db)


def service_rows(ctx, community, grants, active, contacts):
    items = []
    for grant in grants:
        all_rows = active[grant["id"]]
        rows = [r for r in all_rows if r["project"] == ctx.project]
        seen = contacts[grant["id"]]
        account = worker_service.worker_observation(ctx.db,ctx.project,grant["actor"],ctx.generation,ctx.now)
        state = ("unauthorized" if account["credential"]["status"] != "valid" else
                 "unobserved" if seen is None else "online" if ctx.now-seen <= admission.FRESH_SECONDS else "offline")
        entry = {"id":grant["id"],"version":grant["version"],"actor":grant["actor"],"rules":grant["rules"],
                 "state":state,"seen":seen,"capacity":grant["capacity"],"project_capacity":grant["project_capacity"],
                 "configured":grant["resources"],"reserved":admission.reserved_resources(rows),"used_slots":len(rows)}
        if community:
            entry["total_used_slots"] = len(all_rows)
            entry["total_reserved"] = admission.reserved_resources(all_rows)
            allocations = ctx.db.execute("""SELECT project, capacity FROM auth.community_service_grants
                WHERE service=? AND generation=? AND active ORDER BY project""",(grant["id"],ctx.generation))
            entry["projects"] = []
            for allocation in allocations:
                project = allocation["project"]
                own_rows = [r for r in all_rows if r["project"] == project]
                entry["projects"].append({"project":project,"capacity":allocation["capacity"],"slots":len(own_rows),
                                          "reserved":admission.reserved_resources(own_rows)})
        items.append(entry)
    return items


def blocking(ctx, request, grants, active, contacts):
    service = dispatch.requirements(ctx, request)
    if service.get("routing") != "authorized":
        managed = dispatch.legacy_grants(ctx,service["actor"],service["provider"])
        if managed is None:
            return "awaiting_poll"
        ids = {g["id"] for g in managed}
        grants = [g for g in grants if g["id"] in ids]
    reasons = []
    for grant in grants:
        amounts = dispatch.matching_rule(grant,request["check"],service)
        if amounts is None:
            continue
        if contacts[grant["id"]] is None or ctx.now-contacts[grant["id"]] > admission.FRESH_SECONDS:
            reasons.append("no_recent_poll")
            continue
        rows = active[grant["id"]]
        reason = admission.capacity_reason(rows,ctx.project,grant,amounts)
        if not reason and admission.earlier_turn(ctx,grant,rows,amounts):
            reason = "project_turn"
        if not reason:
            return "awaiting_poll"
        reasons.append(reason)
    return next((r for r in reasons if r != "no_recent_poll"), reasons[0] if reasons else "no_matching_service")


def page(ctx, body, community=False):
    from . import async_validation
    async_validation.ensure(ctx.db)
    service_registry.ensure(ctx.db)
    service_registry.fields(body, ("before","group","limit"))
    group = body.get("group","all")
    if not isinstance(group,str) or group not in GROUPS:
        raise Error("invalid_monitor","Select all, active, waiting or history.",422)
    limit = service_registry.number(body.get("limit",20),50)
    before = service_registry.number(body.get("before",2**63-1),2**63-1)
    if limit == 0:
        raise Error("invalid_monitor","Use a page size of at least one.",422)
    condition = ""
    args = {"now":ctx.now,"before":before,"project":ctx.project,"generation":ctx.generation,"limit":limit+1}
    if GROUPS[group]:
        names = []
        for i,state in enumerate(GROUPS[group]):
            name = "state"+str(i)
            args[name] = state
            names.append(":"+name)
        if group in ("active","waiting"):
            condition = " AND s.result IS NULL"
        condition += " AND ("+STATE+") IN ("+",".join(names)+")"
    rows = ctx.db.execute("""SELECT s.rowid AS cursor,s.id,s.job,s.name,s.epoch,s.actor,s.run,s.progress,s.log,
        d.created,d.deadline,d.assigned_at,d.updated,d.service_id,d.try_no,s.request,j.state AS job_state,j.requester,
        j.starts,j.deadline AS job_deadline,j.reason AS job_reason,json_extract(s.result,'$.reason') AS reason,
        json_extract(s.result,'$.outcome') AS outcome,json_extract(rev.data,'$.title') AS title,
        coalesce(json_extract(rev.data,'$.contract.priority'),0) AS priority, """+STATE+""" AS state
        FROM service_checks s JOIN verifier_jobs j ON j.id=s.job AND j.project=s.project LEFT JOIN service_dispatch d ON d.request_id=s.id
        LEFT JOIN records rev ON rev.id=json_extract(s.request,'$.subject.revision') AND rev.project=s.project
        """ + STATE_JOINS + """
        WHERE s.project=:project AND j.generation=:generation AND s.rowid<:before"""+condition+
        " ORDER BY s.rowid DESC LIMIT :limit",args).fetchall()
    grants = dispatch.authorized(ctx)
    active = {g["id"]:dispatch.reservations(ctx,g["id"]) for g in grants}
    contacts = {g["id"]:admission.contact(ctx,g) for g in grants}
    checks = []
    for row in rows[:limit]:
        item = dict(row)
        request = json.loads(item.pop("request"))
        service = request["check"]["service"]
        item["version"] = request["check"]["version"]
        wait_end = row["assigned_at"]
        if wait_end is None:
            if row["outcome"]:
                wait_end = row["updated"]
            elif row["state"] in ("queued","expired"):
                wait_end = min(ctx.now,row["deadline"]) if row["deadline"] else ctx.now
        item["wait_seconds"] = max(0,wait_end-row["created"]) if wait_end is not None and row["created"] else None
        item["elapsed_seconds"] = None
        if row["assigned_at"] is not None:
            if row["outcome"]:
                item["elapsed_seconds"] = max(0,row["updated"] - row["assigned_at"])
            elif row["state"] == "running":
                item["elapsed_seconds"] = max(0,ctx.now - row["assigned_at"])
        if row["state"] == "queued":
            item["blocked"] = blocking(ctx,request,grants,active,contacts)
        can_manage = async_validation.can_control(ctx, item.pop("requester"))
        valid = (can_manage and item["job_state"] == "running" and item["job_reason"] == "awaiting_services"
                 and item["epoch"] == item["starts"] and item["job_deadline"] > ctx.now and item["try_no"] is not None)
        item["can_cancel"] = valid and not item["outcome"]
        item["can_retry"] = bool(valid and item["outcome"] == "infra_error"
                                 and item["try_no"] < service.get("max_attempts",1))
        item["max_attempts"] = service.get("max_attempts",1)
        checks.append(item)
    return {"project":ctx.project,"observed_at":ctx.now,"freshness_seconds":admission.FRESH_SECONDS,
            "services":service_rows(ctx,community,grants,active,contacts),"checks":checks,
            "next_before":checks[-1]["cursor"] if len(rows)>limit else None}


def detail(ctx, body):
    from . import async_validation
    service_registry.fields(body,("job","id"))
    if not all(isinstance(body.get(k),str) for k in ("job","id")):
        raise Error("invalid_monitor","Supply the job and check identifiers.",422)
    async_validation.ensure(ctx.db)
    row = ctx.db.execute("""SELECT s.job,s.epoch,s.name,s.digest,s.run,s.result,s.request
        FROM service_checks s JOIN verifier_jobs j ON j.id=s.job
        WHERE s.id=? AND s.project=? AND s.job=? AND j.generation=?""",
        (body["id"],ctx.project,body["job"],ctx.generation)).fetchone()
    if not row:
        raise Error("unknown_validation","No matching validation check in this project.",404)
    request = json.loads(row["request"])
    history = [dict(r) for r in ctx.db.execute("""SELECT request_id,json_extract(details,'$.try_no') AS attempt,
        json_extract(details,'$.reason') AS reason,json_extract(details,'$.ended_at') AS ended_at,
        json_extract(details,'$.digest') AS request_sha256,json_extract(details,'$.run') AS run,
        json_extract(details,'$.result') AS result FROM service_attempt_history
        WHERE project=? AND generation=? AND job=? AND name=? AND json_extract(details,'$.epoch')=? ORDER BY rowid""",
        (ctx.project,ctx.generation,row["job"],row["name"],row["epoch"]))]
    for attempt in history:
        if attempt["result"]:
            attempt["result"] = json.loads(attempt["result"])
    return {"request_sha256":row["digest"], "rule_sha256":request["check"]["service"]["rule_sha256"],
            "assignment":request.get("assignment"),"run":row["run"],"history":history,
            "events":dispatch.events(ctx,body["id"]),"result":json.loads(row["result"]) if row["result"] else None}
