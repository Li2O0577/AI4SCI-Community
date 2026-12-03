"""Private application receipts and single-use, offline account recovery."""

from . import store


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS auth.member_recovery(
        project TEXT, generation TEXT, actor TEXT, role TEXT, credential TEXT, recovery TEXT UNIQUE, expires INTEGER NOT NULL,
        PRIMARY KEY(project, actor))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS auth.invalidate_member_recovery
        AFTER UPDATE OF role,token_hash,generation ON members
        WHEN OLD.role IS NOT NEW.role OR OLD.token_hash IS NOT NEW.token_hash OR OLD.generation IS NOT NEW.generation
        BEGIN DELETE FROM member_recovery WHERE project=OLD.project AND actor=OLD.actor; END""")


def setup(ctx, body):
    from .membership import audit, fingerprint
    ensure(ctx.db)
    recovery = fingerprint(body.get("recovery_sha256"))
    member = ctx.db.execute("SELECT token_hash FROM auth.members WHERE project=? AND actor=?",
                            (ctx.project, ctx.actor)).fetchone()
    store.fresh_token(ctx.db, recovery)
    # A previously issued login token or consumed recovery code must never become a new authority.
    ctx.db.execute("INSERT INTO auth.issued_credentials VALUES(?)", (recovery,))
    expires = ctx.now + 90 * 86400
    ctx.db.execute("INSERT OR REPLACE INTO auth.member_recovery VALUES(?,?,?,?,?,?,?)",
                   (ctx.project, ctx.generation, ctx.actor, ctx.role, member["token_hash"], recovery, expires))
    audit(ctx.db, ctx.project, "recovery-code-set", ctx.actor, ctx.now)
    return {"actor": ctx.actor, "state": "configured", "expires": expires}


def public(state, project, action, body, secret):
    from . import membership
    if not isinstance(body, dict):
        raise store.Error("invalid_request", "Supply a JSON object.", 422)
    signature = store.digest(secret.encode())
    with store.transaction(state) as (db, meta):
        membership.ensure(db)
        if action == "status":
            application = body.get("application")
            row = db.execute("SELECT id,state FROM auth.admission_requests WHERE project=? AND generation=? "
                             "AND id=? AND token_hash=?", (project, meta["generation"],
                             application if isinstance(application, str) else "", signature)).fetchone()
            if not row:
                raise store.Error("invalid_receipt", "Application receipt or secret is unavailable.", 403)
            return {"application": row["id"], "state": row["state"]}
        ensure(db)
        actor = body.get("actor")
        if not isinstance(actor, str):
            raise store.Error("invalid_recovery", "Recovery code is unavailable.", 403)
        member = db.execute("""SELECT m.* FROM auth.members m JOIN auth.member_recovery r
            ON m.generation=r.generation AND m.project=r.project AND m.actor=r.actor AND m.role=r.role
            AND m.token_hash=r.credential WHERE m.project=? AND m.generation=? AND m.actor=?
            AND m.agent=0 AND r.recovery=? AND r.expires>unixepoch()""", (project, meta["generation"], actor, signature)).fetchone()
        if not member:
            raise store.Error("invalid_recovery", "Recovery code is unavailable.", 403)
        token = membership.fingerprint(body.get("token_sha256"))
        store.fresh_token(db, token)
        from .authority_lifecycle import reconcile
        ctx = store.Context(db, meta, member)
        reconcile(ctx, changing=actor)
        expires = ctx.now + 30 * 86400
        db.execute("UPDATE auth.members SET token_hash=?,expires=? WHERE project=? AND actor=?",
                   (token, expires, project, actor))
        db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=? AND owner=? AND agent=1",
                   (project, actor))
        reconcile(ctx, changing=actor)
        membership.audit(db, project, "account-recovered", actor, ctx.now)
        return {"actor": actor, "expires": expires}


def leave(ctx, body):
    from .authority_lifecycle import reconcile
    from .membership import audit
    if body.get("confirm_actor") != ctx.actor:
        raise store.Error("identity_confirmation", "Supply your own member identifier to leave.", 422)
    ctx.db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=? AND (actor=? OR owner=?)",
                   (ctx.project, ctx.actor, ctx.actor))
    reconcile(ctx, changing=ctx.actor)
    audit(ctx.db, ctx.project, "membership-left", ctx.actor, ctx.now)
    return {"actor": ctx.actor, "state": "left"}
