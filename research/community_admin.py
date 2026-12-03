"""Deployment bootstrap and the community operator API. Project credentials stay project-scoped."""
import json
import secrets
import time

from . import membership, service_registry as registry, store, validation_monitor


def ensure_operators(db):
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_operators(
        actor TEXT PRIMARY KEY, fingerprint TEXT UNIQUE, expires INTEGER NOT NULL, generation TEXT NOT NULL)""")


def ensure(db):
    registry.ensure(db)
    ensure_operators(db)
    db.execute("""CREATE TABLE IF NOT EXISTS auth.community_requests(
        generation TEXT, actor TEXT, action TEXT, request_key TEXT, hash TEXT, response TEXT, project TEXT,
        PRIMARY KEY(generation,actor,action,request_key))""")


def issue_operator(state, actor, path, ttl=86400):
    store.validate_name(actor)
    if type(ttl) is not int or not 60<=ttl<=30*86400:
        raise store.Error("invalid_lifetime","Use a lifetime between one minute and 30 days.")
    token = secrets.token_urlsafe(40)
    with store.credential_issuance(state, path, token) as (db,meta):
        ensure(db)
        fingerprint = store.digest(token.encode())
        store.fresh_token(db,fingerprint)
        db.execute("INSERT INTO auth.issued_credentials VALUES(?)",(fingerprint,))
        db.execute("INSERT OR REPLACE INTO auth.community_operators VALUES(?,?,?,?)",
                   (actor,fingerprint,int(time.time())+ttl,meta["generation"]))
        registry.audit(db,meta,"(deployment)","operator-issue",actor,"",0,{"ttl":ttl})


def revoke_operator(state, actor):
    store.validate_name(actor)
    with store.transaction(state) as (db,meta):
        ensure(db)
        if not db.execute("UPDATE auth.community_operators SET fingerprint=NULL WHERE actor=?",(actor,)).rowcount:
            raise store.Error("unknown_operator","No such community operator.",404)
        registry.audit(db,meta,"(deployment)","operator-revoke",actor,"",0,{})


def project_context(db,meta,project,actor):
    store.validate_name(project)
    if not db.execute("SELECT 1 FROM projects WHERE id=?",(project,)).fetchone():
        raise store.Error("unknown_project","Select an existing project.",404)
    return store.Context(db,meta,dict(project=project, actor="site/"+actor, owner="site/"+actor,role="admin",agent=0))


def project_create(db,meta,operator,body):
    registry.fields(body,("project","admin","token_sha256"))
    project,actor = registry.name(body.get("project")),registry.name(body.get("admin"))
    digest = membership.fingerprint(body.get("token_sha256"))
    store.add_project(db,project)
    membership.new_person(db,project,meta["generation"],actor,"admin",digest,int(time.time()))
    registry.audit(db,meta,operator,"project-create","",project,1,{"first_admin":actor})
    return {"project":project,"admin":actor}


def project_jobs(db,meta,project):
    return {row["state"]:row["n"] for row in db.execute(
        "SELECT state,count(*) n FROM verifier_jobs WHERE project=? AND generation=? GROUP BY state",
        (project,meta["generation"]))}


def overview(db,meta):
    projects = [dict(r) for r in db.execute("SELECT id,created FROM projects ORDER BY id")]
    for project in projects:
        project["jobs"] = project_jobs(db,meta,project["id"])
    return {"instance":meta["instance"],"community":meta["community"],"generation":meta["generation"],
            "projects":projects,"services":registry.services(db),"github_profiles":registry.github_profiles(db,meta),
            "aliases":registry.aliases(db), "can_manage":True}


def history(db,body):
    registry.fields(body,("before","service","project"))
    before = registry.number(body.get("before",2**63-1),2**63-1)
    sql = "SELECT * FROM auth.community_service_history WHERE seq<?"
    args=[before]
    for field in ("service","project"):
        if field in body:
            sql += " AND "+field+"=?"
            args.append(registry.name(body[field]))
    rows=[dict(r) for r in db.execute(sql+" ORDER BY seq DESC LIMIT 51",args)]
    return {"events":[{**r,"data":json.loads(r["data"])} for r in rows[:50]],
            "next_before":rows[49]["seq"] if len(rows)>50 else None}


MEMBER_WRITES = {"membership-review","membership-role","membership-policy","membership-revoke",
                 "membership-invite","invite-revoke"}


def monitor_schema(db):
    ensure(db)
    validation_monitor.prepare_schema(db)


def dispatch(state, token, action, body, key=None):
    if not isinstance(body,dict) or len(store.canonical(body))>32768:
        raise store.Error("invalid_request","Supply a JSON object up to 32 KiB.",422)
    txn = store.read_snapshot(state, monitor_schema) if action in validation_monitor.ACTIONS else store.transaction(state)
    with txn as (db,meta):
        ensure(db)
        row=db.execute("SELECT actor FROM auth.community_operators WHERE fingerprint=? AND expires>? AND generation=?",
                       (store.digest(token.encode()),int(time.time()),meta["generation"])).fetchone()
        if not row:
            raise store.Error("operator_required","Use a current community operator credential.",403)
        actor=row["actor"]
        if action=="overview":
            registry.fields(body,())
            return overview(db,meta)
        if action=="service-history":
            return history(db,body)
        if action in validation_monitor.ACTIONS:
            ctx = project_context(db,meta,body.get("project"),actor)
            query = {k:v for k,v in body.items() if k != "project"}
            if action == "validation-monitor":
                return validation_monitor.page(ctx,query,community=True)
            return validation_monitor.detail(ctx,query)
        if action=="project-status":
            registry.fields(body,("project",))
            ctx=project_context(db,meta,body.get("project"),actor)
            return {"project":ctx.project,"jobs":project_jobs(db,meta,ctx.project),"grants":registry.project_status(ctx),
                    "membership":membership.handle(ctx,"membership-admin",{})}
        if action not in {"project-create","service-save","service-grant","validation-retry","validation-cancel"}|MEMBER_WRITES:
            raise store.Error("unknown_action","Unknown community operation.",404)
        if not key or not isinstance(key,str) or len(key)>160:
            raise store.Error("idempotency_required","Supply an Idempotency-Key for writes.")
        ids=(meta["generation"],actor,action,key)
        fingerprint=store.digest(store.canonical(body))
        prior=db.execute("SELECT hash,response FROM auth.community_requests WHERE generation=? AND actor=? "
                         "AND action=? AND request_key=?",ids).fetchone()
        if prior:
            if fingerprint!=prior["hash"]:
                raise store.Error("idempotency_conflict","The original request differs.",409)
            return json.loads(prior["response"])
        if action=="project-create":
            result=project_create(db,meta,actor,body)
        elif action=="service-save":
            result=registry.save(db,meta,actor,body)
        elif action=="service-grant":
            result=registry.grant(db,meta,actor,body)
        elif action in ("validation-retry","validation-cancel"):
            from . import async_validation
            registry.fields(body,("project","job","id"))
            ctx = project_context(db,meta,body.get("project"),actor)
            async_validation.control(ctx,action,body)
            result = {"project":ctx.project,"job":body["job"],"id":body["id"]}
        else:
            ctx=project_context(db,meta,body.get("project"),actor)
            result=membership.handle(ctx,action,{k:v for k,v in body.items() if k!="project"})
            ctx.audit("community."+action,body.get("actor",ctx.project),{})
        db.execute("INSERT INTO auth.community_requests VALUES(?,?,?,?,?,?,?)",
                   (*ids,fingerprint,store.canonical(result).decode(),body.get("project","")))
        return result
