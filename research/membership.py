"""Project admission. Invitations and applicant secrets are generated on the member device."""
import json
import re
import time
from . import github_connections as connections, store

HUMAN = {"admin","lead","member","reviewer","integrator","observer"}
MODES = {"private","invite","public"}
ACTIONS = {name:("admin",) for name in ("membership-admin","membership-policy","membership-invite",
          "membership-review","membership-role","membership-revoke","invite-revoke")}
ACTIONS.update({"credential-renew":tuple(HUMAN),"github-link-start":("member",),"github-link-confirm":("member",)})
ACTIONS["recovery-code-set"]=tuple(HUMAN)
ACTIONS["membership-leave"]=tuple(HUMAN-{"admin"})
ACTIONS["github-link-status"]=("member",)
READS = {"membership-admin","github-link-status"}
SCHEMA = ""
HEX = re.compile(r"[a-f0-9]{64}\Z")


def ensure(db):
    from .community_admin import ensure_operators
    ensure_operators(db)
    db.execute("""CREATE TABLE IF NOT EXISTS auth.admission_policy(project TEXT PRIMARY KEY,mode TEXT,version TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.admission_invites(id TEXT PRIMARY KEY,project TEXT,generation TEXT,
        hash TEXT UNIQUE,actor TEXT,role TEXT,issuer TEXT,expires INTEGER,state TEXT)""")
    if not db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='admission_invite_bindings'").fetchone():
        store.ensure_token_history(db)
        db.execute("""CREATE TABLE auth.admission_invite_bindings(
            invite TEXT PRIMARY KEY REFERENCES admission_invites(id) ON DELETE CASCADE, credential TEXT NOT NULL)""")
        # An older invitation has no evidence of which issuer grant created it.
        db.execute("UPDATE auth.admission_invites SET state='reissue_required' WHERE state='active'")
        db.execute("INSERT OR IGNORE INTO auth.issued_credentials SELECT hash FROM auth.admission_invites")
        db.execute("CREATE INDEX auth.invite_issuer ON admission_invites(project,generation,issuer,state)")
        db.execute("""CREATE TRIGGER auth.retire_admin_invitations AFTER UPDATE OF role ON members
            WHEN OLD.role='admin' AND NEW.role!='admin' BEGIN
            UPDATE admission_invites SET state='revoked'
            WHERE project=OLD.project AND generation=OLD.generation AND issuer=OLD.actor AND state='active';
            END""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.admission_requests(id TEXT PRIMARY KEY,project TEXT,generation TEXT,
        actor TEXT,token_hash TEXT,reason TEXT,created INTEGER,state TEXT, UNIQUE(project,generation,token_hash))""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.link_requests(id TEXT PRIMARY KEY,project TEXT,generation TEXT,
        member TEXT,challenge TEXT,expires INTEGER,comment INTEGER,state TEXT,credential TEXT)""")


    db.execute("""CREATE TABLE IF NOT EXISTS auth.github_link_routes(
        request TEXT PRIMARY KEY,project TEXT,repo INTEGER,installation INTEGER,authority TEXT)""")
    if not any(row[1] == "authority" for row in db.execute("PRAGMA auth.table_info(github_link_routes)")):
        db.execute("ALTER TABLE auth.github_link_routes ADD COLUMN authority TEXT")
    db.execute("""CREATE TRIGGER IF NOT EXISTS auth.retire_member_challenges
        AFTER UPDATE OF role ON members WHEN OLD.role='member' AND NEW.role!='member' BEGIN
        UPDATE link_requests SET state='expired' WHERE project=OLD.project AND generation=OLD.generation
        AND member=OLD.actor AND state IN ('pending','submitted'); END""")


def erase_project(db, project):
    ensure(db)
    from . import member_access
    member_access.ensure(db)
    for table in ("member_recovery","admission_policy","admission_invites","admission_requests","link_requests","github_link_routes"):
        db.execute("DELETE FROM auth."+table+" WHERE project=?",(project,))


def policy(db,project):
    row=db.execute("SELECT mode,version FROM auth.admission_policy WHERE project=?",(project,)).fetchone()
    return dict(row) if row else {"mode":"private","version":None}


def reject(code, message, status=409):
    raise store.Error(code,message,status)


def fingerprint(value):
    if not isinstance(value,str) or not HEX.fullmatch(value):
        reject("invalid_fingerprint","Generate a random 32-byte secret on your own device and send its SHA-256.",422)
    return value


def ttl(body,key,default,maximum):
    value=body.get(key,default)
    if type(value) is not int or not 60<=value<=maximum:
        reject("invalid_lifetime","Credential or invitation lifetime outside its limits.",422)
    return value


def audit(db,project,action,actor,now):
    db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
               (project,action,actor,now))


def new_person(db,project,gen,actor,role,token_hash,now):
    if db.execute("SELECT 1 FROM auth.members WHERE (project=? AND actor=?) OR token_hash=?",
                  (project,actor,token_hash)).fetchone():
        reject("unavailable_principal","Choose an unused member identity and credential.")
    store.fresh_token(db, token_hash)
    db.execute("INSERT INTO auth.members VALUES(?,?,?,?,0,'[]',?,?,?)",
               (project,actor,role,actor,token_hash,now+30*86400,gen))
    audit(db,project,"membership-granted",actor,now)


# Operator principals use a reserved prefix outside the project actor name alphabet.
ISSUERS = """WITH issuers(actor, credential) AS (
    SELECT actor,token_hash FROM auth.members WHERE project=:project AND generation=:generation
      AND agent=0 AND role='admin' AND token_hash IS NOT NULL AND expires>:now
    UNION ALL
    SELECT 'site/' || actor,fingerprint FROM auth.community_operators WHERE generation=:generation
      AND fingerprint IS NOT NULL AND expires>:now) """
LIVE_INVITES = """ FROM auth.admission_invites i
    JOIN auth.admission_invite_bindings b ON b.invite=i.id
    JOIN issuers s ON s.actor=i.issuer AND s.credential=b.credential
    WHERE i.project=:project AND i.generation=:generation AND i.state='active' AND i.expires>:now """


def apply(state, project, body):
    if not isinstance(body,dict) or set(body)-{"actor","token_sha256","invite","reason"}:
        reject("invalid_application","Supply actor, credential fingerprint and optional invitation or motivation.",422)
    actor=body.get("actor")
    store.validate_name(actor)
    token=fingerprint(body.get("token_sha256"))
    reason=body.get("reason","")
    invite=body.get("invite","")
    if not isinstance(reason,str) or len(reason)>600 or not isinstance(invite,str) or len(invite)>160:
        reject("invalid_application","Invalid invitation or application length.",422)
    now=int(time.time())
    with store.transaction(state) as (db,meta):
        ensure(db)
        gen=meta["generation"]
        if not db.execute("SELECT 1 FROM projects WHERE id=?",(project,)).fetchone():
            reject("admission_closed","Admission is unavailable.",403)
        mode=policy(db,project)["mode"]
        prior=db.execute("SELECT id,state,actor FROM auth.admission_requests WHERE project=? AND generation=? AND token_hash=?",
                         (project,gen,token)).fetchone()
        if prior:
            if prior["actor"]!=actor:
                reject("application_conflict","Credential belongs to another application.")
            return {"application":prior["id"],"state":prior["state"]}
        status="pending"
        if invite:
            found=db.execute(ISSUERS + "SELECT i.*" + LIVE_INVITES + "AND i.hash=:hash",
                             {"project":project, "generation":gen, "now":now, "hash":store.digest(invite.encode())}).fetchone()
            if not found or found["actor"] not in ("",actor) or (mode=="private" and found["actor"]!=actor):
                reject("invalid_invitation","The invitation is unavailable for this identity.",403)
            new_person(db,project,gen,actor,found["role"],token,now)
            db.execute("UPDATE auth.admission_invites SET state='used' WHERE id=?",(found["id"],))
            status="approved"
        else:
            if mode!="public":
                reject("admission_closed","An invitation is required.",403)
            if db.execute("SELECT count(*) FROM auth.admission_requests WHERE project=? AND created>?",
                          (project,now-3600)).fetchone()[0]>=100:
                reject("admission_busy","Submission limit reached. Try again later.",429)
            if db.execute("SELECT 1 FROM auth.members WHERE project=? AND actor=?",(project,actor)).fetchone():
                reject("unavailable_principal","Choose an unused member identifier.")
        identifier=store.uid()
        db.execute("INSERT INTO auth.admission_requests VALUES(?,?,?,?,?,?,?,?)",
                   (identifier,project,gen,actor,token,reason,now,status))
        audit(db,project,"membership-"+status,actor,now)
        return {"application":identifier,"state":status}


def handle(ctx,action,body):
    ensure(ctx.db)
    db=ctx.db
    scope=(ctx.project,ctx.generation)
    if ctx.agent:
        reject("human_required","Membership operations require a human credential.",403)
    if action in ("recovery-code-set","membership-leave"):
        from . import member_access
        return member_access.setup(ctx,body) if action=="recovery-code-set" else member_access.leave(ctx,body)
    if action=="membership-admin":
        members=[dict(r) for r in db.execute("SELECT actor,role,expires,token_hash IS NOT NULL AS enabled FROM auth.members "
            "WHERE project=? AND generation=? AND agent=0 AND role!='verifier' ORDER BY actor",scope)]
        return {"policy":policy(db,ctx.project),"members":members,
            "applications":[dict(r) for r in db.execute("SELECT id,actor,reason,created FROM auth.admission_requests "
                "WHERE project=? AND generation=? AND state='pending' ORDER BY created LIMIT 200",scope)],
            "invites":[dict(r) for r in db.execute(ISSUERS + "SELECT i.id,i.actor,i.role,i.expires" +
                LIVE_INVITES + "ORDER BY i.expires", {"project":ctx.project,"generation":ctx.generation,"now":ctx.now})]}
    if action=="membership-policy":
        mode=body.get("mode")
        if not isinstance(mode,str) or mode not in MODES or policy(db,ctx.project)["version"]!=body.get("previous"):
            reject("policy_conflict","Select an admission mode using the current policy revision.")
        version=store.uid()
        db.execute("INSERT OR REPLACE INTO auth.admission_policy VALUES(?,?,?)",(ctx.project,mode,version))
        return {"mode":mode,"version":version}
    if action=="membership-invite":
        actor=body.get("actor","")
        role=body.get("role","member")
        if actor:
            store.validate_name(actor)
        if not isinstance(role,str) or role not in HUMAN or not actor and (role!="member" or policy(db,ctx.project)["mode"]=="private"):
            reject("named_invitation","Use a named invitation for privileged roles and private projects.",422)
        identifier=store.uid()
        fingerprint_value=fingerprint(body.get("invite_sha256"))
        if db.execute("SELECT 1 FROM auth.admission_invites WHERE hash=?",(fingerprint_value,)).fetchone():
            reject("invite_conflict","Use a fresh invitation.")
        store.fresh_token(db, fingerprint_value)
        issuer = db.execute(ISSUERS + "SELECT credential FROM issuers WHERE actor=:actor",
                            {"project":ctx.project,"generation":ctx.generation,"now":ctx.now,"actor":ctx.actor}).fetchone()
        if not issuer:
            reject("issuer_inactive","A current issuing authority is required.",403)
        db.execute("INSERT INTO auth.issued_credentials VALUES(?)", (fingerprint_value,))
        db.execute("INSERT INTO auth.admission_invites VALUES(?,?,?,?,?,?,?,?,?)",
                   (identifier,*scope,fingerprint_value,actor,role,ctx.actor,
                    ctx.now+ttl(body,"ttl_seconds",86400,7*86400),"active"))
        db.execute("INSERT INTO auth.admission_invite_bindings VALUES(?,?)", (identifier,issuer[0]))
        return {"invitation":identifier}
    if action=="invite-revoke":
        if not isinstance(body.get("invitation"),str):
            reject("invalid_invitation","Supply the invitation identifier.",422)
        changed=db.execute("UPDATE auth.admission_invites SET state='revoked' WHERE project=? AND generation=? "
                           "AND id=? AND state='active'",(*scope,body.get("invitation"))).rowcount
        if not changed:
            reject("invite_conflict","Invitation is no longer active.")
        return {"state":"revoked"}
    if action=="membership-review":
        if not isinstance(body.get("application"),str):
            reject("invalid_application","Supply the application identifier.",422)
        row=db.execute("SELECT * FROM auth.admission_requests WHERE project=? AND generation=? AND id=? AND state='pending'",
                       (*scope,body.get("application"))).fetchone()
        outcome=body.get("decision")
        if not row or outcome not in ("approved","declined"):
            reject("application_conflict","Select an outstanding application.")
        if outcome=="approved":
            new_person(db,ctx.project,ctx.generation,row["actor"],"member",row["token_hash"],ctx.now)
        db.execute("UPDATE auth.admission_requests SET state=? WHERE id=?",(outcome,row["id"]))
        return {"application":row["id"],"state":outcome}
    if action=="github-link-status":
        record=db.execute("SELECT id,state,expires FROM auth.link_requests WHERE project=? AND generation=? "
                          "AND member=? ORDER BY rowid DESC LIMIT 1",(*scope,ctx.actor)).fetchone()
        from .github_research import latest
        mapping=latest(ctx,"github_identity","member",ctx.actor)
        info=dict(record) if record else None
        if info and info["state"] in ("submitted","pending"):
            if info["expires"]<=ctx.now or not live_challenge(ctx,info["id"]):
                info["state"]="expired"
        return {"latest":info,"repositories":connections.repository_choices(ctx),"user_id":mapping["data"]["user_id"] if mapping and
                mapping["data"]["generation"]==ctx.generation else None}
    if action.startswith("github-link-"):
        return link(ctx,action,body)
    if action=="credential-renew":
        token=fingerprint(body.get("token_sha256"))
        store.fresh_token(db, token)
        expires=ctx.now+ttl(body,"ttl_seconds",30*86400,90*86400)
        db.execute("UPDATE auth.members SET token_hash=?,expires=? WHERE project=? AND actor=?",
                   (token,expires,ctx.project,ctx.actor))
        return {"actor":ctx.actor,"expires":expires}
    actor=body.get("actor")
    store.validate_name(actor)
    row=db.execute("SELECT * FROM auth.members WHERE project=? AND generation=? AND actor=? AND agent=0 AND role!='verifier'",
                   (*scope,actor)).fetchone()
    if not row or row["role"]!=body.get("previous_role") or not row["token_hash"] or ctx.actor==actor:
        reject("membership_conflict","Select another current member and reload their role.")
    if action=="membership-role":
        role=body.get("role")
        if not isinstance(role,str) or role not in HUMAN:
            reject("invalid_role","Choose a community role.",422)
        if role == row["role"]:
            return {"actor": actor, "status": "unchanged"}
        db.execute("UPDATE auth.members SET role=? WHERE project=? AND actor=?",(role,ctx.project,actor))
    else:
        db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=? AND actor=?",(ctx.project,actor))
    db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=? AND agent=1 AND owner=?",(ctx.project,actor))
    from .authority_lifecycle import reconcile
    reconcile(ctx, changing=actor)
    audit(db,ctx.project,action,actor,ctx.now)
    return {"actor":actor,"status":"changed" if action=="membership-role" else "revoked"}


def route_authority(route):
    return store.canonical(connections.witness(route)).decode() if route.get("service") else None


def live_challenge(ctx, identifier):
    pinned=ctx.db.execute("SELECT repo,installation,authority FROM auth.github_link_routes WHERE request=? AND project=?",
                          (identifier,ctx.project)).fetchone()
    if pinned:
        return any(route_authority(r)==pinned["authority"] for r in
                   connections.admitted(ctx,pinned["repo"],pinned["installation"]))
    # Rows from the original single-repository protocol only authorize a legacy route.
    return any(not r.get("service") for r in connections.admitted(ctx))


def link(ctx,action,body):
    db=ctx.db
    routes=connections.admitted(ctx)
    if not routes:
        reject("github_unconfigured","The project requires a configured research repository.")
    if action=="github-link-start":
        selected=body.get("repository_id")
        if selected is not None:
            routes=[r for r in routes if r["repo_id"]==selected and type(selected) is int]
        if len(routes)!=1:
            reject("github_route_required","Select an authorized repository to post your identity challenge.")
        route=routes[0]
        identifier=store.uid()
        challenge="AI4SCI link "+ctx.project+" "+ctx.actor+" "+store.uid()
        credential=db.execute("SELECT token_hash FROM auth.members WHERE project=? AND actor=?",(ctx.project,ctx.actor)).fetchone()[0]
        db.execute("UPDATE auth.link_requests SET state='expired' WHERE project=? AND member=? AND state!='verified'",
                   (ctx.project,ctx.actor))
        db.execute("INSERT INTO auth.link_requests VALUES(?,?,?,?,?,?,NULL,'pending',?)",
                   (identifier,ctx.project,ctx.generation,ctx.actor,challenge,ctx.now+900,credential))
        db.execute("INSERT INTO auth.github_link_routes(request,project,repo,installation,authority) VALUES(?,?,?,?,?)",
                   (identifier,ctx.project,route["repo_id"],route["installation"],route_authority(route)))
        return {"request":identifier,"repository_id":route["repo_id"],"repository":route.get("repo") or str(route["repo_id"]),
                "comment_text":challenge,"expires":ctx.now+900}
    if not isinstance(body.get("request"),str):
        reject("link_expired","Supply the identity challenge identifier.",422)
    if not live_challenge(ctx,body["request"]):
        reject("github_unconfigured","The challenge repository is no longer authorized.")
    comment=body.get("comment")
    if type(comment) is not int or not 0<comment<=2**63-1:
        reject("invalid_comment","Supply the numeric GitHub issue-comment ID.",422)
    row=db.execute("UPDATE auth.link_requests SET comment=?,state='submitted' WHERE project=? AND generation=? AND "
                   "member=? AND id=? AND expires>? AND state='pending'",
                   (comment,ctx.project,ctx.generation,ctx.actor,body.get("request"),ctx.now)).rowcount
    if not row:
        reject("link_expired","Start a new identity challenge.")
    return {"state":"submitted"}


def sync_links(state,cfg,api):
    from .github import active_project
    from .github_compare import operator_context
    from .github_research import latest,map_member
    with store.transaction(state) as (db,meta):
        active_project(db,cfg,meta)
        ensure(db)
        # Before named routes every challenge belonged to the single durable allowlist entry.
        legacy=not cfg.get("service") and connections.exists(db,"github_registry") and db.execute(
            "SELECT 1 FROM auth.github_registry WHERE instance=? AND project=? AND repo=? AND installation=?",
            (meta["instance"],cfg["project"],cfg["repo_id"],cfg["installation"])).fetchone()
        pending=[dict(r) for r in db.execute("""
            SELECT q.* FROM auth.link_requests q LEFT JOIN auth.github_link_routes t ON t.request=q.id
            WHERE q.project=? AND q.generation=? AND q.expires>? AND q.state='submitted'
            AND ((t.repo=? AND t.installation=? AND t.authority IS ?) OR (t.request IS NULL AND ?))
            ORDER BY q.rowid LIMIT 25""",
            (cfg["project"],meta["generation"],int(time.time()),cfg["repo_id"],cfg["installation"],route_authority(cfg),bool(legacy)))]
    for row in pending:
        try:
            comment=api.repo("/issues/comments/"+str(row["comment"]))
        except store.Error:
            continue
        with store.transaction(state) as (db,meta):
            active_project(db,cfg,meta)
            ctx=operator_context(db,meta,cfg["project"],cfg.get("actor"))
            live=db.execute("SELECT 1 FROM auth.link_requests i JOIN auth.members m ON i.member=m.actor AND i.project=m.project "
                "AND i.generation=m.generation AND i.credential=m.token_hash WHERE i.id=? AND i.generation=? AND i.expires>? "
                "AND i.state='submitted' AND m.role='member' AND m.agent=0 AND m.expires>?",
                (row["id"],ctx.generation,ctx.now,ctx.now)).fetchone()
            if not live:
                continue
            status="declined"
            user=comment.get("user") or {}
            if (comment.get("id")==row["comment"] and comment.get("body","").strip()==row["challenge"]
                    and user.get("type")=="User" and type(user.get("id")) is int and user["id"]>0):
                prior=latest(ctx,"github_identity","member",row["member"])
                try:
                    if not prior or prior["data"]["generation"]!=ctx.generation or prior["data"]["user_id"]!=user["id"]:
                        map_member(ctx,{"member":row["member"],"user_id":user["id"],"previous":prior and prior["id"]})
                    status="verified"
                except store.Error:
                    pass
            db.execute("UPDATE auth.link_requests SET state=? WHERE id=?",(status,row["id"]))
            audit(db,ctx.project,"github-link-"+status,row["member"],ctx.now)
