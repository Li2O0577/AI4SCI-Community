"""Fence execution when project authority ends. Call inside the authority writer transaction."""
from . import jobs, store, workflow

# Member identity and delegation are separate grants. A live agent also needs its
# responsible owner's current membership in this generation.
LIVE = """WITH live AS (
    SELECT m.* FROM auth.members m WHERE m.project=:project AND m.generation=:gen
    AND m.token_hash IS NOT NULL AND m.expires>:now AND (m.agent=0 OR EXISTS (
        SELECT 1 FROM auth.members o WHERE o.project=m.project AND o.actor=m.owner
        AND o.agent=0 AND o.role='member' AND o.generation=m.generation
        AND o.token_hash IS NOT NULL AND o.expires>:now))) """


def operator(db, meta, project):
    return store.Context(db, meta, {"actor": "(operator)", "owner": "(operator)",
                                    "role": "admin", "agent": False, "project": project})


LATE_FENCES = """CREATE TABLE IF NOT EXISTS workflow_late_fences(
    project TEXT NOT NULL, generation TEXT NOT NULL, actor TEXT NOT NULL, last_attempt INTEGER NOT NULL,
    PRIMARY KEY(project,generation,actor))"""


def ensure_late_fences(db):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='workflow_late_fences'").fetchone():
        return
    db.execute(LATE_FENCES)
    # Historical rc2 credentials have no per-attempt grant marker. A second grant
    # may have followed an expiry. An ambiguous same-second ticket requires reissue.
    db.execute("""WITH grants AS (
        SELECT project,subject,created,action,seq,
               min(seq) OVER (PARTITION BY project,subject) AS first_event
        FROM auth.security_events WHERE action IN ('grant','membership-granted','delegate','revoke',
            'membership-role','membership-revoke','membership-left','undelegate',
            'delegation-owner-inactive','account-recovered')),
        cutoffs AS (SELECT project,subject,max(created) AS cutoff FROM grants
            WHERE seq!=first_event OR action NOT IN ('grant','membership-granted','delegate')
            GROUP BY project,subject)
        INSERT INTO workflow_late_fences SELECT a.project,a.generation,a.actor,max(a.rowid)
        FROM workflow_attempts a JOIN auth.members m ON m.project=a.project AND m.actor=a.actor
        JOIN cutoffs c ON c.project=a.project AND c.subject IN (m.actor,m.owner)
        WHERE a.started_at<=c.cutoff AND a.status IN ('running','blocked','expired','cancelled')
        GROUP BY a.project,a.generation,a.actor""")


def fence_late_authority(ctx, subject):
    ensure_late_fences(ctx.db)
    # Compare immutable row ordering, including revocation and regrant within a
    # single clock tick. Preserve closed attempts and their original end reasons.
    ctx.db.execute(LIVE + """INSERT INTO workflow_late_fences
        SELECT a.project,a.generation,a.actor,max(a.rowid)
        FROM workflow_attempts a JOIN auth.members m ON m.project=a.project AND m.actor=a.actor
        WHERE a.project=:project AND a.generation=:gen AND (m.actor=:subject OR m.owner=:subject)
        AND a.status IN ('running','blocked','expired','cancelled')
        AND NOT EXISTS (SELECT 1 FROM live l WHERE l.actor=m.actor AND l.role='member' AND
            (l.agent=0 OR EXISTS (SELECT 1 FROM json_each(l.scopes) WHERE value='late')))
        GROUP BY a.project,a.generation,a.actor
        ON CONFLICT(project,generation,actor) DO UPDATE SET last_attempt=excluded.last_attempt
        WHERE excluded.last_attempt>last_attempt""", {"project":ctx.project,"gen":ctx.generation,
                                                      "now":ctx.now,"subject":subject})


def late_fenced(ctx, attempt):
    ensure_late_fences(ctx.db)
    return ctx.db.execute("""SELECT 1 FROM workflow_attempts a JOIN workflow_late_fences f
        ON a.project=f.project AND a.actor=f.actor AND a.generation=f.generation
        WHERE a.id=? AND a.rowid<=f.last_attempt""", (attempt,)).fetchone() is not None


def cancel_attempts(ctx):
    params = {"project": ctx.project, "gen": ctx.generation, "now": ctx.now}
    # A submit-only delegation may finish an existing assignment. Discovery and
    # historical reads alone confer no live execution authority.
    rows = ctx.db.execute(LIVE + """SELECT a.* FROM workflow_attempts a WHERE a.project=:project
        AND a.generation=:gen AND a.status IN ('running','blocked') AND NOT EXISTS
        (SELECT 1 FROM live m WHERE m.actor=a.actor AND m.role='member' AND (m.agent=0 OR
         EXISTS (SELECT 1 FROM json_each(m.scopes) WHERE value IN
         ('task-respond','claim','submit','heartbeat','block','release','input-file',
          'upload-begin','upload-part','upload-status','upload-discard'))))""", params).fetchall()
    for row in rows:
        workflow.finish(ctx, row, "revoked", "execution_authority_ended")


def reconcile(ctx, *, changing=None):
    if changing is not None:
        fence_late_authority(ctx, changing)
    params = {"project": ctx.project, "gen": ctx.generation, "now": ctx.now}
    # A replacement membership must not resurrect an old delegation after its
    # owner left, lost the member role or let the grant lapse.
    retired_agents = ctx.db.execute("""UPDATE auth.members AS m SET token_hash=NULL WHERE m.project=:project
        AND m.agent=1 AND m.generation=:gen AND m.token_hash IS NOT NULL AND NOT EXISTS
        (SELECT 1 FROM auth.members o WHERE o.project=m.project AND o.actor=m.owner AND o.role='member'
         AND o.agent=0 AND o.token_hash IS NOT NULL AND o.generation=:gen AND o.expires>:now)
        RETURNING actor""", params).fetchall()
    ctx.db.executemany("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                       [(ctx.project, "delegation-owner-inactive", r["actor"], ctx.now) for r in retired_agents])
    from .github_research import retire_inactive_member_links
    retire_inactive_member_links(ctx)
    cancel_attempts(ctx)
    rows = ctx.db.execute(LIVE + """SELECT j.* FROM verifier_jobs j WHERE j.project=:project AND j.generation=:gen
        AND j.state IN ('queued','running') AND NOT EXISTS (SELECT 1 FROM live m WHERE m.actor=j.requester
        AND m.owner=j.owner AND m.role=j.request_role AND (m.agent=0 OR
        EXISTS (SELECT 1 FROM json_each(m.scopes) WHERE value='submit')))""", params).fetchall()
    for row in rows:
        jobs._stop(ctx, row, "requester_authority_changed")

    # A running local calculation must obtain a fresh fence after reauthorization.
    # Independent services already working for a valid requester can finish their
    # checks, even if the specific scheduler that dispatched them has retired.
    rows = ctx.db.execute(LIVE + """SELECT j.id FROM verifier_jobs j WHERE j.project=:project
        AND j.generation=:gen AND j.state='running' AND j.worker IS NOT NULL AND NOT EXISTS
        (SELECT 1 FROM live m WHERE m.actor=j.worker AND m.agent=0 AND (m.role='verifier'
         OR (m.actor=j.requester AND m.role=j.request_role)))""", params).fetchall()
    for row in rows:
        ctx.db.execute("""UPDATE verifier_jobs SET worker=NULL,fence=NULL,
            deadline=CASE WHEN reason='awaiting_services' THEN deadline ELSE 0 END WHERE id=?""", (row["id"],))
        ctx.audit("check-worker-authorization-ended", row["id"], {})

    # Older schema-2 installations may not have enabled remote services yet.
    if not ctx.db.execute("SELECT 1 FROM sqlite_schema WHERE name='service_checks'").fetchone():
        return
    rows = ctx.db.execute(LIVE + """SELECT s.id FROM service_checks s JOIN verifier_jobs j ON j.id=s.job
        JOIN auth.members a ON a.project=s.project AND a.actor=s.actor
        WHERE s.project=:project AND j.generation=:gen AND j.state='running'
        AND s.epoch=j.starts AND s.result IS NULL
        AND NOT EXISTS (SELECT 1 FROM live m WHERE m.actor=s.actor AND m.agent=0 AND m.role='verifier')""",
                          params).fetchall()
    if rows:
        from . import validation_dispatch
        validation_dispatch.ensure(ctx.db)
    for row in rows:
        validation_dispatch.lose_authority(ctx,row["id"])
        ctx.audit("validation-service-authorization-ended", row["id"], {})
