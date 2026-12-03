"""Community-owned service catalog and generation-fenced grants. No secret values are resolved here."""
import json
import re
import time

from . import store


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_aliases(
        kind TEXT NOT NULL, name TEXT NOT NULL, PRIMARY KEY(kind,name))""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_services(
        id TEXT PRIMARY KEY, revision INTEGER NOT NULL, spec TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_service_grants(
        generation TEXT NOT NULL, project TEXT NOT NULL, service TEXT NOT NULL,
        revision INTEGER NOT NULL, actor TEXT NOT NULL, capacity INTEGER NOT NULL, active INTEGER NOT NULL,
        PRIMARY KEY(generation,project,service))""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS auth.service_project_actor
        ON community_service_grants(generation,project,actor) WHERE active=1""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_local_identities(
        project TEXT, actor TEXT, PRIMARY KEY(project,actor))""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_local_runs(
        job TEXT, fence TEXT, generation TEXT, project TEXT, service TEXT, actor TEXT,
        service_revision INTEGER, grant_revision INTEGER, started INTEGER,
        PRIMARY KEY(job,fence))""")
    db.execute("""CREATE INDEX IF NOT EXISTS auth.local_runs_by_pool
        ON community_local_runs(generation,service,project)""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_service_activity(
        generation TEXT, project TEXT, service TEXT, calls INTEGER, failures INTEGER,
        last_seen INTEGER, outcome TEXT, code TEXT, PRIMARY KEY(generation,project,service))""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_service_errors(
        generation TEXT, project TEXT, service TEXT, code TEXT, occurrences INTEGER, last_seen INTEGER, last_call INTEGER,
        PRIMARY KEY(generation,project,service,code))""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_service_history(
        seq INTEGER PRIMARY KEY, generation TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
        service TEXT NOT NULL, project TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL, created INTEGER NOT NULL)""")

    db.execute("""CREATE INDEX IF NOT EXISTS auth.service_project_actor_history
        ON community_service_history(project,action,json_extract(data,'$.actor'),service)""")


def observe(db,meta,project,service_id,outcome,code=""):
    """Record a trusted provider observation without URLs, logs or credentials."""
    ensure(db)
    if outcome not in ("ok","error") or (code and not store.NAME.fullmatch(code)):
        invalid("Invalid provider status.")
    now = int(time.time())
    scope = (meta["generation"], project, service_id)
    db.execute("""INSERT INTO auth.community_service_activity VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(generation,project,service) DO UPDATE SET calls=calls+1,
        failures=failures+excluded.failures,last_seen=excluded.last_seen,outcome=excluded.outcome,code=excluded.code""",
        (*scope, 1, int(outcome == "error"), now, outcome, code))
    if outcome == "error":
        db.execute("""INSERT INTO auth.community_service_errors
            SELECT generation,project,service,?,1,last_seen,calls FROM auth.community_service_activity
            WHERE generation=? AND project=? AND service=?
            ON CONFLICT(generation,project,service,code) DO UPDATE SET occurrences=occurrences+1,
            last_seen=excluded.last_seen,last_call=excluded.last_call""", (code or "provider_error", *scope))
        db.execute("""DELETE FROM auth.community_service_errors WHERE rowid IN (
            SELECT rowid FROM auth.community_service_errors WHERE generation=? AND project=? AND service=?
            ORDER BY last_call DESC LIMIT -1 OFFSET 8)""", scope)


def invalid(message, code="invalid_service", status=422):
    raise store.Error(code, message, status)


def fields(body, allowed):
    if not isinstance(body, dict) or set(body) - set(allowed):
        invalid("Unknown fields in the service request. Supply deployment aliases only.")


def name(value):
    store.validate_name(value)
    return value


def number(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        invalid(f"Expected a whole number between 0 and {maximum}.")
    return value


def capacity(value):
    if not number(value, 4096):
        invalid("Reserve at least one execution slot.")
    return value


def resources(values):
    fields(values, ("cpu","gpu","memory_mb","storage_mb"))
    return {k:number(v,2**31-1) for k,v in values.items()}


def flag(value):
    if type(value) is not bool:
        invalid("Expected true or false.")
    return value


def rule_spec(raw):
    fields(raw, ("id","version","rule_sha256","formats","environment","resources"))
    digest = raw.get("rule_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}",digest):
        invalid("Each registered rule requires a pinned SHA-256.")
    formats = raw.get("formats", [])
    if not isinstance(formats,list) or len(formats)>32:
        invalid("Specify at most 32 input formats.")
    formats = sorted({name(f) for f in formats})
    env = raw.get("environment","")
    return {"id":name(raw.get("id")), "version":name(raw.get("version")), "rule_sha256":digest,
            "formats":formats, "environment":"" if env=="" else name(env),
            "resources":resources(raw.get("resources",{}))}


def service_spec(body):
    fields(body, ("id","kind","version","protocol","capacity","resources","rules","config_ref",
                  "credential_ref","active","previous","turn_seconds"))
    protocol = body.get("protocol")
    if not isinstance(protocol,str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,65}/[A-Za-z0-9._-]{1,25}",protocol):
        invalid("Use a versioned protocol such as research.validation-service/v2.")
    rules = body.get("rules",[])
    if not isinstance(rules,list) or len(rules)>64:
        invalid("Supply at most 64 pinned rules.")
    rules = [rule_spec(r) for r in rules]
    if len({(r["id"],r["version"]) for r in rules}) != len(rules):
        invalid("A rule ID and version may occur only once in a service.")
    aliases = {k:"" if body.get(k,"")=="" else name(body[k]) for k in ("config_ref","credential_ref")}
    policy = {}
    if "turn_seconds" in body:
        window = number(body["turn_seconds"],300)
        if window < 5 or protocol != "research.validation-service/v2":
            invalid("Use a validation-service/v2 project wait window between 5 and 300 seconds.")
        policy["turn_seconds"] = window
    return {"id":name(body.get("id")), "kind":name(body.get("kind")), "version":name(body.get("version")), **policy,
            "protocol":protocol,"resources":resources(body.get("resources",{})), "rules":rules,
            "capacity":capacity(body.get("capacity",1)), "active":flag(body.get("active",True)), **aliases}


def audit(db, meta, actor, action, service, project, revision, data):
    db.execute("INSERT INTO auth.community_service_history(generation,actor,action,service,project,revision,data,created) "
               "VALUES(?,?,?,?,?,?,?,?)",(meta["generation"],actor,action,service,project,revision,
                                         store.canonical(data).decode(),int(time.time())))


def register_alias(state, kind, alias):
    if kind not in {"config_ref","credential_ref"}:
        invalid("Select config_ref or credential_ref.")
    name(alias)
    with store.transaction(state) as (db,meta):
        ensure(db)
        if db.execute("INSERT OR IGNORE INTO auth.community_aliases VALUES(?,?)",(kind,alias)).rowcount:
            audit(db,meta,"(deployment)","alias-register","","",0,{"kind":kind,"alias":alias})


def aliases(db):
    return [dict(row) for row in db.execute("SELECT kind,name FROM auth.community_aliases ORDER BY kind,name")]


def services(db):
    ensure(db)
    return [{**json.loads(r["spec"]), "revision":r["revision"]} for r in db.execute(
        "SELECT spec,revision FROM auth.community_services ORDER BY id")]


def authorized(db, meta, project, *, actor=None, kind=None):
    ensure(db)
    sql = """SELECT s.spec, s.revision AS service_revision, g.revision AS grant_revision,
               g.project, g.actor, g.capacity AS project_capacity
        FROM auth.community_service_grants g JOIN auth.community_services s ON g.service=s.id
        JOIN projects p ON p.id=g.project
        WHERE g.generation=? AND g.project=? AND g.active AND json_extract(s.spec,'$.active')"""
    args = [meta["generation"],project]
    if actor is not None:
        sql += " AND g.actor=?"
        args.append(actor)
    if kind is not None:
        sql += " AND json_extract(s.spec,'$.kind')=?"
        args.append(kind)
    result = []
    for row in db.execute(sql+" ORDER BY s.id",args):
        data = dict(row)
        spec = json.loads(data.pop("spec"))
        result.append({**spec, **data})
    return result


def github_profiles(db,meta):
    try:
        from . import github_connections
    except ImportError:
        return []
    return github_connections.profiles(db,meta)


def github_binding(db,meta,spec,project=None):
    if spec["kind"]!="github":
        return
    try:
        from . import github_connections
    except ImportError:
        invalid("Install the GitHub connection provider before authorizing a repository.", "profile_unavailable",409)
    github_connections.validate_service(db,meta,spec["config_ref"],spec["credential_ref"],spec["protocol"])
    if project is not None:
        github_connections.validate_grant(db,meta,project,spec["id"],spec["config_ref"])


def check_revision(previous, current):
    if type(previous) is not int or previous != current:
        invalid("Configuration changed. Reload the service catalog and retry.","service_revision_conflict",409)


def expire_local_work(db, generation, service, project=None):
    sql = """UPDATE verifier_jobs SET fence=NULL, deadline=0 WHERE generation=? AND state='running'
        AND (id,fence) IN (SELECT job,fence FROM auth.community_local_runs WHERE generation=? AND service=?"""
    args = [generation,generation,service]
    if project is not None:
        sql += " AND project=?"
        args.append(project)
    db.execute(sql+")",args)


def save(db,meta,actor,body):
    ensure(db)
    spec = service_spec(body)
    previous = db.execute("SELECT revision,spec FROM auth.community_services WHERE id=?",(spec["id"],)).fetchone()
    revision = previous["revision"] if previous else 0
    check_revision(body.get("previous"),revision)
    if previous and json.loads(previous["spec"])["kind"] != spec["kind"]:
        invalid("Choose a new service ID when changing the service kind.")
    if spec["kind"] != "github":
        for key in ("config_ref","credential_ref"):
            if spec[key] and not db.execute("SELECT 1 FROM auth.community_aliases WHERE kind=? AND name=?",
                                             (key,spec[key])).fetchone():
                invalid("Select an alias registered on the deployment host.","unknown_deployment_alias",409)
    else:
        github_binding(db,meta,spec)
    if spec["active"]:
        for row in db.execute("SELECT project,capacity FROM auth.community_service_grants "
                              "WHERE generation=? AND service=? AND active=1",(meta["generation"],spec["id"])):
            if row["capacity"] > spec["capacity"]:
                invalid("Reduce active project grants before lowering total capacity.","capacity_in_use",409)
            github_binding(db,meta,spec,row["project"])
    if revision and spec["kind"] == "local-worker":
        expire_local_work(db,meta["generation"],spec["id"])
    revision += 1
    db.execute("INSERT INTO auth.community_services VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET "
               "revision=excluded.revision,spec=excluded.spec",(spec["id"],revision,store.canonical(spec).decode()))
    audit(db,meta,actor,"service-save",spec["id"],"",revision,spec)
    return {**spec, "revision":revision}


def grant(db,meta,operator,body):
    ensure(db)
    fields(body,("service","project","actor","capacity","active","previous"))
    project, service = name(body.get("project")), name(body.get("service"))
    if not db.execute("SELECT 1 FROM projects WHERE id=?",(project,)).fetchone():
        invalid("Unknown project.","unknown_project",404)
    item = db.execute("SELECT spec FROM auth.community_services WHERE id=?",(service,)).fetchone()
    if not item:
        invalid("Unknown service.","unknown_service",404)
    spec = json.loads(item[0])
    old = db.execute("SELECT * FROM auth.community_service_grants WHERE generation=? AND project=? AND service=?",
                     (meta["generation"],project,service)).fetchone()
    revision = old["revision"] if old else 0
    check_revision(body.get("previous"),revision)
    actor, slots = name(body.get("actor")), capacity(body.get("capacity",1))
    active = flag(body.get("active",True))
    if active:
        github_binding(db,meta,spec,project)
        if not spec["active"] or slots > spec["capacity"]:
            invalid("Enable the service and select a capacity within its total.","service_unavailable",409)
        if db.execute("SELECT 1 FROM auth.community_service_grants WHERE generation=? AND project=? AND actor=? "
                      "AND service<>? AND active=1",(meta["generation"],project,actor,service)).fetchone():
            invalid("This project execution identity is already assigned to a service.","actor_in_use",409)
    if revision and spec["kind"] == "local-worker":
        expire_local_work(db,meta["generation"],service,project)
    if spec["kind"] == "local-worker" and active:
        db.execute("INSERT OR IGNORE INTO auth.community_local_identities VALUES(?,?)",(project,actor))
    revision += 1
    db.execute("INSERT INTO auth.community_service_grants VALUES(?,?,?,?,?,?,?) "
               "ON CONFLICT(generation,project,service) DO UPDATE SET revision=excluded.revision,"
               "actor=excluded.actor,capacity=excluded.capacity,active=excluded.active",
               (meta["generation"],project,service,revision,actor,slots,int(active)))
    result = {"project":project,"service":service,"revision":revision,"actor":actor,"capacity":slots,"active":active}
    audit(db,meta,operator,"service-grant",service,project,revision,result)
    return result


def local_grant(ctx, service_id=None):
    """Legacy workers keep their original scope. Managed identities stay managed after revocation."""
    if not service_id and not ctx.db.execute(
            "SELECT 1 FROM auth.sqlite_schema WHERE name='community_local_identities'").fetchone():
        return None
    if not service_id and not ctx.db.execute(
            "SELECT 1 FROM auth.community_local_identities WHERE project=? AND actor=?",
            (ctx.project,ctx.actor)).fetchone():
        return None
    items = authorized(ctx.db,{"generation":ctx.generation},ctx.project,actor=ctx.actor,kind="local-worker")
    if not items or (service_id and items[0]["id"] != service_id):
        invalid("The local worker has no current grant for this project.","service_unauthorized",403)
    return items[0]


def local_occupancy(db, generation, service, now, project=None):
    """Active reservations which the original worker and requester can still settle."""
    from . import jobs
    sql = """SELECT r.project,count(*) FROM auth.community_local_runs r JOIN verifier_jobs j
          ON j.id=r.job AND j.project=r.project AND j.generation=r.generation AND j.fence=r.fence AND j.worker=r.actor
        JOIN auth.members verifier ON verifier.project=r.project AND verifier.actor=r.actor
          AND verifier.generation=r.generation AND verifier.role='verifier' AND verifier.agent=0
          AND verifier.token_hash IS NOT NULL AND verifier.expires>:now
        JOIN records claim ON claim.project=j.project AND claim.id=j.claim AND claim.kind='claim'
        JOIN records mat ON mat.project=j.project AND mat.id=json_extract(claim.data,'$.manifest') AND mat.kind='manifest'
        """ + jobs.REQUESTER_JOIN + """
        WHERE r.generation=:generation AND r.service=:service AND j.state='running' AND j.deadline>:now
          AND NOT EXISTS(SELECT 1 FROM auth.tombstones t WHERE t.project=j.project AND t.manifest=mat.id)
          AND """ + jobs.REQUESTER_LIVE
    args = {"generation":generation, "service":service, "now":now}
    if project is not None:
        sql += " AND r.project=:project"
        args["project"] = project
    return dict(db.execute(sql + " GROUP BY r.project", args))


def local_capacity(ctx, grant):
    if not grant:
        return True
    occupied = local_occupancy(ctx.db, ctx.generation, grant["id"], ctx.now)
    return sum(occupied.values()) < grant["capacity"] and occupied.get(ctx.project, 0) < grant["project_capacity"]


def local_reserve(ctx, grant, job, fence):
    if grant:
        ctx.db.execute("INSERT INTO auth.community_local_runs VALUES(?,?,?,?,?,?,?,?,?)",
                       (job,fence,ctx.generation,ctx.project,grant["id"],ctx.actor,
                        grant["service_revision"],grant["grant_revision"],ctx.now))


def local_finish(ctx, job, fence):
    if ctx.role != "verifier":
        return
    grant = local_grant(ctx)
    if not grant:
        return
    prior = ctx.db.execute("""SELECT service,service_revision,grant_revision FROM auth.community_local_runs
        WHERE job=? AND fence=?""",(job,fence)).fetchone()
    if not prior or tuple(prior) != (grant["id"],grant["service_revision"],grant["grant_revision"]):
        invalid("Worker authorization changed during this execution.","stale_job",409)


def project_status(ctx):
    ensure(ctx.db)
    from . import async_validation, validation_admission
    async_validation.ensure(ctx.db)
    usage_ready = ctx.db.execute("SELECT 1 FROM sqlite_schema WHERE name='service_dispatch'").fetchone()
    result = []
    for row in ctx.db.execute("SELECT g.*,s.revision AS service_revision,json_extract(s.spec,'$.active') service_active,json_extract(s.spec,'$.kind') kind FROM "
                              "auth.community_service_grants g JOIN auth.community_services s ON s.id=g.service "
                              "WHERE g.generation=? AND g.project=? ORDER BY g.service",(ctx.generation,ctx.project)):
        item = dict(row)
        item.pop("generation")
        item["active"] = bool(item["active"])
        item["service_active"] = bool(item["service_active"])
        item["last_poll"] = None
        if item["service_active"] and item["active"] and item["kind"] in ("independent","jenkins","github-actions"):
            item["last_poll"] = validation_admission.contact(ctx,{"id":row["service"],"actor":row["actor"],
                "service_revision":row["service_revision"],"grant_revision":row["revision"]})
        activity = ctx.db.execute("SELECT calls,failures,last_seen,outcome,code FROM auth.community_service_activity "
                                  "WHERE generation=? AND project=? AND service=?",(ctx.generation,ctx.project,row["service"])).fetchone()
        item["connection"] = dict(activity) if activity else None
        item["recent_errors"] = [dict(r) for r in ctx.db.execute("""SELECT code,occurrences,last_seen
            FROM auth.community_service_errors WHERE generation=? AND project=? AND service=? ORDER BY last_call DESC""",
            (ctx.generation, ctx.project, row["service"]))]
        if row["kind"] == "local-worker":
            from .worker_service import worker_observation
            local = worker_observation(ctx.db,ctx.project,row["actor"],ctx.generation,ctx.now)
            item["worker"] = local
            item["last_poll"] = local["worker"]["last_poll_at"]
            usage = ctx.db.execute("""SELECT
                count(DISTINCT j.id) FILTER (WHERE j.state='completed' AND j.worker=r.actor) completed,
                count(DISTINCT j.id) FILTER (WHERE j.state='failed' AND j.worker=r.actor) failed
                FROM auth.community_local_runs r JOIN verifier_jobs j ON j.id=r.job
                WHERE r.generation=? AND r.project=? AND r.service=?
                AND r.rowid=(SELECT max(l.rowid) FROM auth.community_local_runs l WHERE l.job=r.job)""",
                (ctx.generation,ctx.project,row["service"])).fetchone()
            occupied = local_occupancy(ctx.db, ctx.generation, row["service"], ctx.now, ctx.project)
            item["usage"] = {**dict(usage), "active":occupied.get(ctx.project, 0)}
        elif usage_ready and row["kind"] in ("independent", "jenkins", "github-actions"):
            item["usage"] = async_validation.usage(ctx,row["service"])
        result.append(item)
    return result

ACTIONS = {"project-services": ("admin","lead","reviewer")}
READS = set(ACTIONS)


def handle(ctx,action,body):
    fields(body,())
    items = authorized(ctx.db,{"generation":ctx.generation},ctx.project)
    safe = [{k:v for k,v in item.items() if k not in ("config_ref","credential_ref")} for item in items]
    return {"services":safe,"activity":project_status(ctx)}


def erase_project(db,project):
    ensure(db)
    for table in ("community_local_identities","community_local_runs","community_service_activity","community_service_errors"):
        db.execute("DELETE FROM auth."+table+" WHERE project=?",(project,))
    db.execute("DELETE FROM auth.community_service_grants WHERE project=?",(project,))
    db.execute("DELETE FROM auth.community_service_history WHERE project=?",(project,))
    if db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='community_requests'").fetchone():
        db.execute("DELETE FROM auth.community_requests WHERE project=?",(project,))
