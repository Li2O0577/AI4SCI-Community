"""Owner-authorized, revocable agent credentials without storing plaintext tokens."""
import json
import re
from . import authority_lifecycle, store

ACTIONS = {"delegate": ("member",), "undelegate": ("member",), "delegations": ("member",)}
READS = {"delegations"}
SCHEMA = ""

READ_SCOPES = ["tasks","task-search","task-context","bundle","knowledge-search","discussion-updates","my-attempts",
               "my-result","my-feedback","my-validation","github-my-pr"]
AGENT_TEMPLATES = {"read": READ_SCOPES,
                   "research": READ_SCOPES + ["claim","heartbeat","block","release","submit","input-file","material-file",
                                               "upload-begin","upload-part","upload-status","upload-discard"],
                   "discuss": ["knowledge-search","discussion-file","discussion-post","discussion-updates"]}


def grant_version(row):
    return store.digest(store.canonical([row["generation"], row["actor"], row["token_hash"], row["scopes"], row["expires"]]))


def handle(ctx, action, body):
    if ctx.agent:
        raise store.Error("human_required", "Only the responsible member may delegate.", 403)
    if action == "delegations":
        rows = ctx.db.execute("SELECT actor,scopes,expires,generation,token_hash,token_hash IS NOT NULL AS enabled "
                              "FROM auth.members WHERE project=? AND owner=? AND agent=1 ORDER BY actor",
                              (ctx.project,ctx.owner))
        agents=[]
        for row in rows:
            agent=dict(row)
            del agent["token_hash"]
            agent["active"]=bool(agent["enabled"] and agent["generation"]==ctx.generation and agent["expires"]>ctx.now)
            agent["version"]=grant_version(row)
            agents.append(agent)
        owner_expiry=ctx.db.execute("SELECT expires FROM auth.members WHERE project=? AND actor=?",
                                    (ctx.project,ctx.actor)).fetchone()[0]
        return {"agents":agents,"templates":AGENT_TEMPLATES,"max_ttl_seconds":86400,"owner_expires":owner_expiry}
    name = body.get("agent")
    store.validate_name(name)
    row = ctx.db.execute("SELECT * FROM auth.members WHERE project=? AND actor=?", (ctx.project,name)).fetchone()
    if row and (not row["agent"] or row["owner"] != ctx.owner):
        raise store.Error("unavailable_principal", "Cannot act on this principal.", 403)
    if "previous" in body and body["previous"] != (grant_version(row) if row else None):
        raise store.Error("delegation_changed","Reload the current delegation before rotating or revoking it.",409)
    if action == "undelegate":
        if not row:
            raise store.Error("not_found","Unknown agent.",404)
        ctx.db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=? AND actor=?", (ctx.project,name))
    else:
        signature, scopes, ttl = body.get("token_sha256"), body.get("scopes"), body.get("ttl_seconds")
        if not isinstance(signature,str) or not re.fullmatch(r"[a-f0-9]{64}", signature):
            raise store.Error("invalid_token_hash", "Generate a random 32-byte token locally and supply only its SHA-256 digest.")
        if not isinstance(scopes,list) or not scopes or any(not isinstance(s,str) or s not in store.AGENT_ACTIONS for s in scopes):
            raise store.Error("invalid_scope","Specify only member execution actions.")
        owner_expiry = ctx.db.execute("SELECT expires FROM auth.members WHERE actor=? AND project=?",
                                      (ctx.actor,ctx.project)).fetchone()[0]
        if type(ttl) is not int or not 0 < ttl <= min(86400, owner_expiry-ctx.now):
            raise store.Error("invalid_ttl","Delegation must expire within a day and within the owner's credential lifetime.")
        # Membership identities cannot migrate between projects by presenting a token.
        store.fresh_token(ctx.db, signature)
        if row:
            authority_lifecycle.reconcile(ctx, changing=name)
        ctx.db.execute("INSERT OR REPLACE INTO auth.members VALUES(?,?,?,?,?,?,?,?,?)",
                       (ctx.project,name,"member",ctx.owner,1,json.dumps(sorted(set(scopes))),signature,ctx.now+ttl,ctx.generation))
    if row:
        authority_lifecycle.reconcile(ctx, changing=name)
    ctx.db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                   (ctx.project,action,name,ctx.now))
    return {"agent":name,"responsible_owner":ctx.owner,"enabled":action=="delegate"}


def export(ctx):
    # Match the service's effective authorization at the instant of this export.
    # Select only safe metadata: credential digests never enter the result set.
    rows = ctx.db.execute(
        """WITH members AS (
               SELECT m.*, EXISTS (SELECT 1 FROM auth.members o WHERE o.project=m.project AND o.actor=m.owner
                 AND o.role='member' AND o.token_hash IS NOT NULL AND o.expires>? AND o.generation=?) AS owner_live
               FROM auth.members m WHERE m.project=?)
           SELECT m.actor, m.role, m.owner, m.agent, m.scopes, m.expires,
             CASE
               WHEN m.agent=1 AND m.token_hash IS NULL AND m.generation=? AND NOT owner_live AND
                 (SELECT action FROM auth.security_events e WHERE e.project=m.project AND e.subject=m.actor
                  ORDER BY seq DESC LIMIT 1)='delegation-owner-inactive' THEN 'owner_inactive'
               WHEN m.token_hash IS NULL THEN 'revoked'
               WHEN m.generation != ? THEN 'previous_generation'
               WHEN m.expires <= ? THEN 'expired'
               WHEN m.agent=1 AND NOT owner_live THEN 'owner_inactive'
               ELSE 'active' END AS credential_state
           FROM members m ORDER BY m.actor""",
        (ctx.now, ctx.generation, ctx.project, ctx.generation, ctx.generation, ctx.now),
    )
    principals = [dict(row, enabled=row["credential_state"] == "active") for row in rows]
    events = ctx.db.execute(
        "SELECT seq, action, subject, created FROM auth.security_events WHERE project=? ORDER BY seq",
        (ctx.project,),
    )
    return {"principals": principals, "security_events": [dict(row) for row in events],
            "as_of": ctx.now, "generation": ctx.generation,
            "identity_note": "Project access at export time. Historical scientific decisions carry their own authority snapshot."}
