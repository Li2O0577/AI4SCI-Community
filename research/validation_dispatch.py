"""Per-check admission, deadlines and reservations inside the verifier writer transaction."""
import json

from . import store, validation_admission as admission

DISPATCH = """CREATE TABLE IF NOT EXISTS service_dispatch(
 request_id TEXT PRIMARY KEY, try_no INTEGER NOT NULL, created INTEGER NOT NULL,
 deadline INTEGER NOT NULL, assigned_at INTEGER, updated INTEGER NOT NULL,
 service_id TEXT, service_revision INTEGER, grant_revision INTEGER, resource_json TEXT NOT NULL)"""
HISTORY = """CREATE TABLE IF NOT EXISTS service_attempt_history(
 request_id TEXT PRIMARY KEY, project TEXT NOT NULL, generation TEXT NOT NULL,
 job TEXT NOT NULL, name TEXT NOT NULL, details TEXT NOT NULL)"""
INDEX = "CREATE INDEX IF NOT EXISTS dispatch_capacity ON service_dispatch(service_id,deadline)"
NOTICE_INDEX = """CREATE INDEX IF NOT EXISTS validation_notice_digest
    ON records(project,json_extract(data,'$.sha256')) WHERE kind='checker_notice'"""
HISTORY_INDEX = "CREATE INDEX IF NOT EXISTS dispatch_history_job ON service_attempt_history(project,job,name)"
EVENT = """CREATE TABLE IF NOT EXISTS service_progress(
 request_id TEXT NOT NULL, sequence INTEGER NOT NULL, observed INTEGER NOT NULL, percent INTEGER NOT NULL,
 log TEXT NOT NULL, PRIMARY KEY(request_id,sequence))"""
SCHEMA = ";\n".join((DISPATCH, HISTORY, INDEX, HISTORY_INDEX, NOTICE_INDEX, EVENT, admission.CONTACT, admission.TURN)) + ";"


def ensure(db):
    for statement in (DISPATCH, HISTORY, INDEX, HISTORY_INDEX, NOTICE_INDEX, EVENT, admission.CONTACT, admission.TURN):
        db.execute(statement)


def register(ctx, request, attempt=1):
    service = request["service"]
    timeout = service.get("queue_timeout_seconds", service["timeout_seconds"])
    ctx.db.execute("INSERT INTO service_dispatch(request_id,try_no,created,deadline,updated,resource_json) "
                   "VALUES(?,?,?,?,?,'{}')", (request["id"], attempt, ctx.now, ctx.now + timeout, ctx.now))


def progress(ctx, row, percent, log):
    if (percent,log) != (row["progress"],row["log"]):
        ctx.db.execute("INSERT INTO service_progress SELECT ?,coalesce(max(sequence),0)+1,?,?,? "
                       "FROM service_progress WHERE request_id=?",(row["id"],ctx.now,percent,log,row["id"]))
        ctx.db.execute("DELETE FROM service_progress WHERE request_id=? AND sequence <= "
                       "(SELECT max(sequence)-16 FROM service_progress WHERE request_id=?)",(row["id"],row["id"]))
    ctx.db.execute("UPDATE service_checks SET progress=?,log=? WHERE id=?", (percent,log,row["id"]))
    ctx.db.execute("UPDATE service_dispatch SET updated=? WHERE request_id=?", (ctx.now,row["id"]))


def events(ctx, request_id):
    return [dict(r) for r in ctx.db.execute("SELECT sequence,observed,percent,log FROM service_progress "
                                            "WHERE request_id=? ORDER BY sequence",(request_id,))]


def authorized(ctx, actor=None):
    from .service_registry import authorized as list_grants
    return [s for s in list_grants(ctx.db, {"generation": ctx.generation}, ctx.project, actor=actor)
            if s["protocol"] == "research.validation-service/v2" and s["kind"] in ("independent","jenkins","github-actions")]


# Enrollment is a durable negative fence for the legacy fallback in this project.
# Its authority DB is unique to the instance. Older generations still count as
# enrollment, but only authorized() can provide a current positive grant.
ENROLLMENT = """SELECT 1 FROM auth.community_service_history h
    JOIN auth.community_services cs ON cs.id=h.service WHERE h.action='service-grant'
    AND json_extract(cs.spec,'$.kind') IN ('independent','jenkins','github-actions')"""


def legacy_grants(ctx, actor, provider):
    if not ctx.db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='community_service_history'").fetchone():
        return None
    managed = ctx.db.execute(ENROLLMENT + " AND h.project=? AND json_extract(h.data,'$.actor')=? LIMIT 1",
                             (ctx.project,actor)).fetchone()
    if managed is None:
        return None
    return [g for g in authorized(ctx,actor) if g["kind"] == provider]


def requirements(ctx, request):
    service = request["service"]
    if "formats" in service:
        return service
    formats = request.get("formats")
    if formats is None:
        contract = ctx.get("revision", request["subject"]["revision"])["data"]["contract"]
        formats = [o["format"] for o in contract["outputs"] if o["path"] in request["files"]]
    return {**service, "formats":formats}


def matching_rule(grant, check, requirements):
    for rule in grant["rules"]:
        if (rule["id"], rule["version"], rule["rule_sha256"]) != (
                check["id"], check["version"], requirements["rule_sha256"]):
            continue
        if requirements.get("environment") and requirements["environment"] != rule.get("environment"):
            continue
        if rule.get("formats") and not set(requirements["formats"]) <= set(rule["formats"]):
            continue
        amounts = dict(rule.get("resources", {}))
        for name, value in requirements.get("resources", {}).items():
            amounts[name] = max(amounts.get(name, 0), value)
        if all(value <= grant["resources"].get(name, 0) for name, value in amounts.items()):
            return amounts
    return None


# A service reservation or waiting turn cannot outlive the same frozen
# evidence and checker fences enforced on file access and result delivery.
SUBJECT_LIVE = """EXISTS (SELECT 1 FROM records mat WHERE mat.id=json_extract(s.request,'$.subject.manifest')
        AND mat.project=s.project AND mat.kind='manifest')
    AND NOT EXISTS (SELECT 1 FROM auth.tombstones tomb WHERE tomb.project=s.project
        AND tomb.manifest=json_extract(s.request,'$.subject.manifest'))
    AND NOT EXISTS (SELECT 1 FROM records n WHERE n.project=s.project AND n.kind='checker_notice'
        AND json_extract(n.data,'$.sha256') IN (json_extract(s.request,'$.subject.checker_sha256'),
            json_extract(s.request,'$.check.sha256'),json_extract(s.request,'$.check.service.rule_sha256')))"""


def reservations(ctx, service_id, project=None):
    from . import jobs
    # A different project's verifier may be the only poller still online.
    # Count only admitted work that can still finish, without sweeping another
    # project's job or reading any material bytes while holding the writer.
    sql = """SELECT s.project, d.resource_json FROM auth.community_service_grants cg
          CROSS JOIN service_checks s INDEXED BY service_open_checks ON s.project=cg.project AND s.actor=cg.actor
          CROSS JOIN service_dispatch d ON d.request_id=s.id AND d.service_id=cg.service
          JOIN verifier_jobs j ON j.id=s.job AND j.project=s.project
          JOIN auth.members verifier ON verifier.project=s.project AND verifier.actor=s.actor
              AND verifier.generation=j.generation AND verifier.role='verifier' AND verifier.agent=0
              AND verifier.token_hash IS NOT NULL AND verifier.expires>:now
          JOIN auth.community_services cs ON cs.id=d.service_id AND cs.revision=d.service_revision
          """ + jobs.REQUESTER_JOIN + """
          WHERE cg.generation=j.generation AND cg.revision=d.grant_revision AND cg.active
              AND cg.service=:service AND d.deadline>:now AND s.result IS NULL AND j.state='running'
              AND j.deadline>:now AND j.starts=s.epoch AND j.generation=:generation
              AND """ + SUBJECT_LIVE + " AND " + jobs.REQUESTER_LIVE
    args = {"now":ctx.now,"service":service_id,"generation":ctx.generation}
    if project is not None:
        sql += " AND s.project=:project"
        args["project"] = project
    return ctx.db.execute(sql, args).fetchall()


def current(ctx, binding):
    return any((g["id"], g["service_revision"], g["grant_revision"]) ==
               (binding["id"], binding["service_revision"], binding["grant_revision"])
               for g in authorized(ctx, binding["actor"]))


def bind(ctx, row, request, run, grant=None, resources=None):
    service = request["check"]["service"]
    actor = ctx.actor
    binding = None
    if grant:
        rule = next(r for r in grant["rules"] if (r["id"],r["version"]) ==
                    (request["check"]["id"],request["check"]["version"]))
        binding = {"id":grant["id"], "version":grant["version"], "protocol":grant["protocol"],
                   "actor":actor, "provider":grant["kind"], "rule":rule,
                   "service_revision":grant["service_revision"], "grant_revision":grant["grant_revision"],
                   "reserved":resources}
        request = {**request, "service":{**service,"provider":grant["kind"],"actor":actor}, "assignment":binding}
    encoded = store.canonical(request)
    digest = store.digest(encoded)
    ctx.db.execute("UPDATE service_checks SET actor=?,request=?,digest=?,run=? WHERE id=?",
                   (actor, encoded.decode(), digest, run, row["id"]))
    ctx.db.execute("""UPDATE service_dispatch SET assigned_at=?,updated=?,deadline=?,
                   service_id=?,service_revision=?,grant_revision=?,resource_json=? WHERE request_id=?""",
                   (ctx.now, ctx.now, ctx.now + service["timeout_seconds"],
                    grant["id"] if grant else None, grant["service_revision"] if grant else None,
                    grant["grant_revision"] if grant else None, store.canonical(resources or {}).decode(),row["id"]))
    return {"request":request,"request_sha256":digest}


def terminal(ctx, request_id, reason, outcome="infra_error"):
    report = {"outcome":outcome, "reason":reason, "scope":"validation scheduling",
              "limitations":"This disposition makes no scientific finding."}
    ctx.db.execute("UPDATE service_checks SET result=? WHERE id=? AND result IS NULL",
                   (store.canonical(report).decode(), request_id))
    ctx.db.execute("UPDATE service_dispatch SET updated=? WHERE request_id=?", (ctx.now,request_id))


def retry(ctx, row, request, reason):
    previous = dict(row)
    previous["ended_at"], previous["reason"] = ctx.now, reason
    previous["events"] = events(ctx,row["id"])
    ctx.db.execute("DELETE FROM service_progress WHERE request_id=?", (row["id"],))
    ctx.db.execute("INSERT INTO service_attempt_history VALUES(?,?,?,?,?,?)",
                   (row["id"],ctx.project,ctx.generation,row["job"],row["name"],store.canonical(previous).decode()))
    fresh = {**request, "id":store.uid(), "check_attempt":row["try_no"]+1, "service":request["check"]["service"]}
    fresh.pop("assignment", None)
    ctx.db.execute("DELETE FROM service_dispatch WHERE request_id=?", (row["id"],))
    encoded = store.canonical(fresh)
    ctx.db.execute("UPDATE service_checks SET id=?,actor=?,request=?,digest=?,run=NULL,result=NULL,progress=0,log='' "
                   "WHERE id=?", (fresh["id"],fresh["service"].get("actor",""), encoded.decode(),
                                   store.digest(encoded),row["id"]))
    register(ctx, fresh, row["try_no"]+1)
    return fresh["id"]


DETAIL = """SELECT s.*,d.try_no,d.created,d.deadline,d.assigned_at,d.updated,d.service_id,
            d.service_revision,d.grant_revision,d.resource_json,j.deadline AS job_deadline FROM service_checks s
            JOIN service_dispatch d ON d.request_id=s.id JOIN verifier_jobs j ON j.id=s.job """


def lose_authority(ctx, request_id):
    # Commit the fence while revoking membership. Reissuing the same named account cannot revive an old run.
    row = ctx.db.execute(DETAIL + " WHERE s.id=? AND s.project=?", (request_id,ctx.project)).fetchone()
    if row:
        request = json.loads(row["request"])
        if row["try_no"] < request["check"]["service"].get("max_attempts",1):
            retry(ctx,row,request,"service_authority_changed")
            return
    terminal(ctx,request_id,"service_authority_changed")


def sweep(ctx, job=None):
    # Only the scheduler mutates expired rows. Every data/progress/finish request fences time independently.
    rows = ctx.db.execute(DETAIL + """WHERE s.project=? AND j.state='running'
        AND j.generation=? AND s.epoch=j.starts AND j.reason='awaiting_services' AND s.result IS NULL
        AND (? IS NULL OR s.job=?) AND (d.deadline<=? OR d.service_id IS NOT NULL)""", (ctx.project,ctx.generation,job,job,ctx.now)).fetchall()
    active = None
    for row in rows:
        request = json.loads(row["request"])
        if row["deadline"] <= ctx.now:
            reason = "execution_timeout" if row["run"] else "queue_timeout"
        else:
            if active is None:
                active = {(g["id"],g["actor"],g["service_revision"],g["grant_revision"]) for g in authorized(ctx)}
            key = (row["service_id"],row["actor"],row["service_revision"],row["grant_revision"])
            if key in active:
                continue
            reason = "service_authorization_changed"
        limit = request["check"]["service"].get("max_attempts", 1)
        if row["try_no"] < limit and row["job_deadline"] > ctx.now:
            retry(ctx, row, request, reason)
        else:
            terminal(ctx, row["id"], reason)
    # Active fixed-file receipts from before a service enrollment have no grant revision to bind.
    if ctx.db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='community_service_history'").fetchone():
        migrating = ctx.db.execute("""SELECT s.id FROM service_checks s JOIN verifier_jobs j ON j.id=s.job
            WHERE s.project=? AND j.generation=? AND s.epoch=j.starts AND j.state='running'
            AND j.reason='awaiting_services' AND (? IS NULL OR s.job=?) AND s.run IS NOT NULL AND s.result IS NULL
            AND json_extract(s.request,'$.assignment') IS NULL AND EXISTS(
                """ + ENROLLMENT + """ AND h.project=s.project AND json_extract(h.data,'$.actor')=s.actor)""",
            (ctx.project,ctx.generation,job,job))
        for row in migrating.fetchall():
            terminal(ctx,row["id"],"service_enrollment_changed")
    optional = ctx.db.execute("""SELECT s.id FROM service_checks s JOIN verifier_jobs j ON j.id=s.job
        WHERE s.project=? AND j.generation=? AND s.epoch=j.starts AND j.state='running'
          AND (? IS NULL OR s.job=?) AND j.reason='awaiting_services' AND s.result IS NULL AND json_extract(s.request,'$.check.required')=0
          AND NOT EXISTS(SELECT 1 FROM service_checks r WHERE r.job=s.job AND r.epoch=s.epoch
            AND r.result IS NULL AND json_extract(r.request,'$.check.required')=1)""",(ctx.project,ctx.generation,job,job))
    for row in optional.fetchall():
        terminal(ctx,row["id"],"optional_not_ready_at_required_completion","skipped")


def eligible_queue(ctx, actor, provider, *, grant=None, fixed_rule=None):
    """Count checks this identity can claim before capacity and fair-turn arbitration."""
    from . import jobs
    if admission.credential(ctx, actor) is None:
        return 0
    sql = """ FROM service_checks s JOIN verifier_jobs j ON j.id=s.job AND j.project=s.project
        LEFT JOIN service_dispatch d ON d.request_id=s.id """ + jobs.REQUESTER_JOIN + """
        WHERE s.project=:project AND s.run IS NULL AND s.result IS NULL AND s.epoch=j.starts
          AND j.generation=:generation AND j.state='running' AND j.deadline>:now
          AND (d.request_id IS NULL OR d.deadline>:now) AND """ + jobs.REQUESTER_LIVE + " AND " + SUBJECT_LIVE
    args = {"project":ctx.project, "generation":ctx.generation, "now":ctx.now, "actor":actor, "provider":provider}
    fixed = "s.actor=:actor AND json_extract(s.request,'$.service.provider')=:provider"
    if fixed_rule is None:
        sql += " AND (s.actor='' OR (" + fixed + "))"
    else:
        sql += " AND " + fixed + " AND s.name=:rule AND json_extract(s.request,'$.check.version')=:version"
        args["rule"], args["version"] = fixed_rule
    if grant is None:
        return ctx.db.execute("SELECT count(*)" + sql, args).fetchone()[0]
    count = 0
    for row in ctx.db.execute("SELECT s.request" + sql, args):
        request = json.loads(row[0])
        if matching_rule(grant, request["check"], requirements(ctx, request)) is not None:
            count += 1
    return count


def usage(ctx, service_id):
    stats = ctx.db.execute("""SELECT max(d.updated) AS last_activity,count(s.result) AS completed,
        count(CASE WHEN json_extract(s.result,'$.outcome')='infra_error' THEN 1 END) AS failed
        FROM service_dispatch d JOIN service_checks s ON s.id=d.request_id JOIN verifier_jobs j ON j.id=s.job
        WHERE d.service_id=? AND s.project=? AND j.generation=?""",
        (service_id,ctx.project,ctx.generation)).fetchone()
    last = ctx.db.execute("""SELECT json_extract(s.result,'$.reason') FROM service_dispatch d
        JOIN service_checks s ON s.id=d.request_id JOIN verifier_jobs j ON j.id=s.job WHERE d.service_id=?
        AND s.project=? AND j.generation=? AND json_extract(s.result,'$.outcome')='infra_error'
        ORDER BY d.updated DESC,s.rowid DESC LIMIT 1""",(service_id,ctx.project,ctx.generation)).fetchone()
    grant = next((s for s in authorized(ctx) if s["id"] == service_id), None)
    eligible = eligible_queue(ctx, grant["actor"], grant["kind"], grant=grant) if grant else 0
    active = reservations(ctx, service_id, ctx.project)
    reserved = {}
    for row in active:
        for key, amount in json.loads(row["resource_json"]).items():
            reserved[key] = reserved.get(key, 0) + amount
    return {**dict(stats), "eligible_queue": eligible, "latest_error": last[0] if last else None,
            "active": len(active), "reserved": reserved}
