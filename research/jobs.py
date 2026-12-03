"""Durable verifier jobs. Only a trusted local worker can commit machine results."""
import argparse
import json
import time
from pathlib import Path

from . import async_validation, store, verification, worker_service, service_registry
from .store import Error, uid

ACTIONS = {"check-queue": ("member", "reviewer"), "check-inline-queue": ("member", "reviewer"), "check-status": (),
           "check-cancel": ("admin", "reviewer", "member"), "check-budget": (),
           "check-budget-set": ("admin",)}
READS = {"check-status", "check-budget"}
LEASE_SECONDS = 20
MAX_STARTS = 3
DEFAULT_LIMIT = 1000
SCHEMA = """
CREATE TABLE IF NOT EXISTS verifier_jobs(
 id TEXT PRIMARY KEY, project TEXT NOT NULL, claim TEXT NOT NULL REFERENCES records(id),
 requester TEXT NOT NULL, owner TEXT NOT NULL, request_role TEXT NOT NULL,
 generation TEXT NOT NULL, state TEXT NOT NULL, starts INTEGER NOT NULL DEFAULT 0,
 worker TEXT, fence TEXT, deadline INTEGER, report TEXT REFERENCES records(id), reason TEXT,
 created INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS verifier_queue ON verifier_jobs(project,generation,state,created);
"""


def prepare_authority(db, schema):
    assert schema in {"main", "auth"}
    db.execute(f"CREATE TABLE IF NOT EXISTS {schema}.verifier_limits(project TEXT PRIMARY KEY, maximum INTEGER NOT NULL)")
    db.execute(f"""CREATE TABLE IF NOT EXISTS {schema}.verifier_starts(
        project TEXT, job TEXT, epoch INTEGER, generation TEXT NOT NULL, started INTEGER NOT NULL,
        PRIMARY KEY(project, job, epoch))""")


def upgrade_m1(db):
    prepare_authority(db, "auth")
    # A successful inline M1 check already has an immutable report. Preserve the
    # original result if that response was lost just before upgrading.
    db.execute("INSERT INTO requests(project,actor,action,key,generation,body_hash,response) "
               "SELECT project,actor,'check-inline-queue',key,generation,body_hash,response FROM requests "
               "WHERE action='check'")


def erase_project(db, project):
    db.execute("DELETE FROM auth.verifier_starts WHERE project=?", (project,))
    db.execute("DELETE FROM auth.verifier_limits WHERE project=?", (project,))


def _job(ctx, job_id):
    if not isinstance(job_id, str):
        raise Error("invalid_job", "Supply a job ID.")
    row = ctx.db.execute("SELECT * FROM verifier_jobs WHERE project=? AND id=?", (ctx.project, job_id)).fetchone()
    if not row:
        raise Error("not_found", "Unknown verifier job.", 404)
    return row


def _budget(ctx):
    maximum = ctx.db.execute("SELECT maximum FROM auth.verifier_limits WHERE project=?", (ctx.project,)).fetchone()
    limit = maximum[0] if maximum else DEFAULT_LIMIT
    spent = ctx.db.execute("SELECT count(*) FROM auth.verifier_starts WHERE project=?", (ctx.project,)).fetchone()[0]
    reserved = ctx.db.execute("SELECT count(*) FROM verifier_jobs WHERE project=? AND state='queued'",
                              (ctx.project,)).fetchone()[0]
    return {"unit": "authorized_verifier_start", "limit": limit, "settled": spent,
            "reserved": reserved, "available": limit - spent - reserved}


def _public(ctx, row):
    result = {"job": row["id"], "state": row["state"], "starts": row["starts"],
              "claim": row["claim"], "reason": row["reason"]}
    services = async_validation.status(ctx, row)
    if services:
        result["services"] = services
    if row["report"]:
        report = ctx.get("report", row["report"])
        result.update(report=report["id"], outcome=report["data"]["aggregate_outcome"])
    return result


def handle(ctx, action, body):
    if action == "check-budget":
        return _budget(ctx)
    if action == "check-budget-set":
        limit = body.get("limit")
        used = _budget(ctx)
        if type(limit) is not int or not used["settled"] + used["reserved"] <= limit <= 10**8:
            raise Error("invalid_limit", "Limit must cover existing reservations and charged starts.")
        ctx.db.execute("INSERT INTO auth.verifier_limits VALUES(?,?) ON CONFLICT(project) DO UPDATE SET maximum=excluded.maximum",
                       (ctx.project, limit))
        return _budget(ctx)
    if action in {"check-queue", "check-inline-queue"}:
        claim = ctx.get("claim", verification._field(body, "claim"))
        if ctx.role == "member" and claim["owner"] != ctx.owner:
            raise Error("self_check_only", "A member can request their own checks only.", 403)
        if _budget(ctx)["available"] < 1:
            raise Error("budget_exhausted", "No verifier starts remain available.", 409)
        job = uid()
        ctx.db.execute(
            "INSERT INTO verifier_jobs(id,project,claim,requester,owner,request_role,generation,state,created) "
            "VALUES(?,?,?,?,?,?,?,'queued',?)",
            (job, ctx.project, claim["id"], ctx.actor, ctx.owner, ctx.role, ctx.generation, ctx.now))
        return {"job": job, "claim": claim["id"]}
    row = _job(ctx, body.get("job"))
    if action == "check-cancel":
        if ctx.role == "member" and row["requester"] != ctx.actor:
            raise Error("forbidden", "This job belongs to another requester.", 403)
        if row["state"] in {"queued", "running"}:
            ctx.db.execute("UPDATE verifier_jobs SET state='cancelled',reason='cancelled',fence=NULL WHERE id=?", (row["id"],))
            row = _job(ctx, row["id"])
    return _public(ctx, row)


def recover_generation(db, new_generation):
    db.execute("UPDATE verifier_jobs SET state='cancelled',reason='restore_generation_changed',fence=NULL "
               "WHERE generation<>? AND state IN ('queued','running')", (new_generation,))


def _worker(db, meta, project, token):
    member = db.execute("SELECT * FROM auth.members WHERE project=? AND token_hash=? AND generation=? "
                        "AND expires>? AND agent=0", (project, store.digest(token.encode()),
                                                     meta["generation"], int(time.time()))).fetchone()
    if not member:
        raise Error("unauthorized", "Verifier worker credential unavailable.", 401)
    ctx = store.Context(db, meta, member)
    ctx.need("verifier", "reviewer", "member")
    return ctx


# A running check and its shared resource reservation have the same requester.
# Delegated checks additionally require the original PR submission and a live owner.
REQUESTER_ON = """requester.project=j.project AND requester.actor=j.requester AND requester.owner=j.owner
    AND requester.role=j.request_role AND requester.generation=j.generation"""
REQUESTER_JOIN = " JOIN auth.members requester ON " + REQUESTER_ON + " "
REQUESTER_LIVE = """requester.token_hash IS NOT NULL AND requester.expires>:now AND
    (requester.agent=0 OR (
        EXISTS (SELECT 1 FROM auth.members parent WHERE parent.project=j.project AND parent.actor=j.owner
            AND parent.generation=j.generation AND parent.role='member' AND parent.agent=0
            AND parent.token_hash IS NOT NULL AND parent.expires>:now)
        AND EXISTS (SELECT 1 FROM json_each(requester.scopes) WHERE value='submit')
        AND EXISTS (SELECT 1 FROM records submission WHERE submission.project=j.project
            AND submission.kind='github_submission' AND submission.actor=j.requester AND submission.owner=j.owner
            AND json_extract(submission.data,'$.claim')=j.claim
            AND json_extract(submission.data,'$.auto_check.job')=j.id)))"""


def _requester(db, meta, job):
    member = db.execute("SELECT requester.* FROM verifier_jobs j" + REQUESTER_JOIN +
                        " WHERE j.id=:id AND j.project=:project AND j.generation=:generation AND " + REQUESTER_LIVE,
                        {"id":job["id"],"project":job["project"],"generation":meta["generation"],
                         "now":int(time.time())}).fetchone()
    return store.Context(db, meta, member) if member else None


def _stop(ctx, row, reason):
    ctx.db.execute("UPDATE verifier_jobs SET state='failed',reason=?,fence=NULL WHERE id=?",
                   (reason, row["id"]))
    if reason == "requester_authority_changed":
        async_validation.ensure(ctx.db)
        result = store.canonical({"outcome": "infra_error", "reason": reason, "scope": "requester authorization"})
        ctx.db.execute("UPDATE service_checks SET result=? WHERE job=? AND epoch=? AND result IS NULL",
                       (result.decode(), row["id"], row["starts"]))
    ctx.audit("check-job-stopped", row["id"], {"reason": reason})
    return _public(ctx, _job(ctx, row["id"]))


def take(state, project, token, job_id=None, *, service_id=None):
    with store.transaction(state) as (db, meta):
        ctx = _worker(db, meta, project, token)
        pool = service_registry.local_grant(ctx, service_id) if ctx.role == "verifier" else None
        if service_id:
            ctx.need("verifier")
        async_validation.ensure(db)
        if job_id:
            row = _job(ctx, job_id)
            if ctx.role != "verifier" and row["requester"] != ctx.actor:
                raise Error("forbidden", "Inline worker limited to own request.", 403)
            async_validation.dispatch.sweep(ctx,row["id"])
        else:
            ctx.need("verifier")
            worker_service.observe(ctx, token)
            from .authority_lifecycle import reconcile
            reconcile(ctx)
            async_validation.dispatch.sweep(ctx)
            row = db.execute(
                "SELECT * FROM verifier_jobs WHERE project=? AND generation=? "
                "AND (state='queued' OR (state='running' AND (deadline<=? OR (reason='awaiting_services' "
                "AND NOT EXISTS(SELECT 1 FROM service_checks s WHERE s.job=verifier_jobs.id "
                "AND s.epoch=verifier_jobs.starts AND s.result IS NULL))))) ORDER BY created,rowid LIMIT 1",
                (project, ctx.generation, ctx.now)).fetchone()
        if not row:
            return {"job": None}, None
        if row["generation"] != ctx.generation or row["state"] not in {"queued", "running"}:
            return _public(ctx, row), None
        receipts = []
        if row["reason"] in {"awaiting_services","gathering_services"}:
            receipts = db.execute("SELECT name,result FROM service_checks WHERE job=? AND epoch=?",
                                  (row["id"],row["starts"])).fetchall()
        ready = bool(receipts) and all(r["result"] is not None for r in receipts)
        if row["state"] == "running" and (not ready or row["reason"] == "gathering_services"):
            if row["deadline"] > ctx.now:
                return _public(ctx, row), None
            if not ready and (row["starts"] >= MAX_STARTS or _budget(ctx)["available"] < 1):
                return _stop(ctx, row, "expired_retry_limit_or_budget"), None
        if not service_registry.local_capacity(ctx, pool):
            return {"job":None, "reason":"service_capacity"}, None
        requester = _requester(db, meta, row)
        if requester is None:
            return _stop(ctx, row, "requester_authority_changed"), None
        try:
            prepared = verification.prepare_check(requester, {"claim": row["claim"]})
        except Error as e:
            return _stop(ctx, row, e.code), None
        fence = uid()
        lease_seconds = LEASE_SECONDS
        if prepared["kind"] == "research":
            lease_seconds = max(lease_seconds, 6 * len(prepared["report"]["plan"]["checks"]) + 5)
        if ready:
            service_registry.local_reserve(ctx,pool,row["id"],fence)
            prepared["service_results"] = {r["name"]:json.loads(r["result"]) for r in receipts}
            db.execute("UPDATE verifier_jobs SET worker=?,fence=?,deadline=?,reason='gathering_services' WHERE id=?",
                       (ctx.actor, fence, ctx.now + lease_seconds, row["id"]))
            return {"job":row["id"],"generation":ctx.generation,"fence":fence,"epoch":row["starts"]}, prepared
        external = async_validation.stage(ctx, row["id"], row["starts"] + 1, prepared)
        db.execute("INSERT INTO auth.verifier_starts VALUES(?,?,?,?,?)",
                   (project, row["id"], row["starts"] + 1, ctx.generation, ctx.now))
        db.execute("UPDATE verifier_jobs SET state='running',starts=starts+1,worker=?,fence=?,deadline=?,reason=? WHERE id=?",
                   (ctx.actor, fence, ctx.now + (external or lease_seconds),
                    'awaiting_services' if external else None, row["id"]))
        ctx.audit("check-job-start", row["id"], {"epoch": row["starts"] + 1, "worker": ctx.actor})
        if external:
            return _public(ctx, _job(ctx,row["id"])), None
        service_registry.local_reserve(ctx,pool,row["id"],fence)
        ticket = {"job": row["id"], "generation": ctx.generation, "fence": fence, "epoch": row["starts"] + 1}
        return ticket, prepared


def finish(state, project, token, ticket, result):
    """Not an HTTP action. The worker supplies the output of its own trusted invocation."""
    with store.transaction(state) as (db, meta):
        ctx = _worker(db, meta, project, token)
        row = _job(ctx, ticket["job"])
        if (row["worker"] != ctx.actor or row["state"] != "running" or row["fence"] != ticket["fence"]
                or ctx.generation != ticket["generation"] or row["deadline"] <= ctx.now
                or row["starts"] != ticket["epoch"]):
            raise Error("stale_job", "Worker lease changed or expired; discard this result.", 409)
        service_registry.local_finish(ctx,row["id"],ticket["fence"])
        requester = _requester(db, meta, row)
        if requester is None:
            return _stop(ctx, row, "requester_authority_changed")
        claim = ctx.get("claim", row["claim"])
        subject = claim["data"]
        revision = ctx.get("revision", subject["revision"])["data"]
        try:
            manifest = ctx.get("manifest", subject["manifest"])
        except Error as exc:
            if exc.code not in {"evidence_unavailable", "evidence_corrupt", "not_found"}:
                raise
            return _stop(ctx, row, exc.code)
        expected = {"claim": claim["id"], "revision": subject["revision"], "manifest": subject["manifest"],
                    "attempt": subject["attempt"], "subject_sha256": store.digest(store.canonical(subject)),
                    "input_digest": subject["input_digest"], "checker_sha256": revision["checker_digest"],
                    "plan_sha256": store.digest(store.canonical(revision["verification_plan"])),
                    "generation": row["generation"], "requester": row["requester"], "responsible_owner": row["owner"]}
        if not manifest["data"].get("withdrawn"):
            expected["manifest_sha256"] = manifest["data"]["digest"]
        if any(result.get(key) != value for key, value in expected.items()):
            raise Error("job_subject_mismatch", "Verifier output does not match this frozen job.", 409)
        if manifest["data"].get("withdrawn"):
            return _stop(ctx, row, "evidence_unavailable")
        invalid_checks = any(c.get("outcome") == "pass" and verification.check_suspended(ctx,c)
                             for c in result["checks"] if c.get("category") == "domain")
        if invalid_checks or (verification.is_suspended(ctx,result["checker_sha256"]) and result["aggregate_outcome"] == "pass"):
            return _stop(ctx, row, "checker_suspended")
        report = requester.put("report", {**result, "job": row["id"], "worker": ctx.actor, "epoch": ticket["epoch"]})
        from .integration import compare_math_reports
        compare_math_reports(requester, claim, report)
        db.execute("UPDATE verifier_jobs SET state='completed',report=?,reason=NULL,fence=NULL WHERE id=?", (report["id"], row["id"]))
        ctx.audit("check-job-finish", row["id"], {"report": report["id"], "outcome": result["aggregate_outcome"]})
        return _public(ctx, _job(ctx, row["id"]))


def work_once(state, project, token, job_id=None, *, service_id=None):
    ticket, prepared = take(state, project, token, job_id, service_id=service_id)
    if prepared is None:
        return ticket
    result = verification.evaluate(prepared)
    return finish(state, project, token, ticket, result)


def check_now(state, token, project, body, key):
    queued = store.dispatch(state, token, project, "check-inline-queue", body, key)
    if "report" in queued:
        return queued  # An already completed M1 check.
    return work_once(state, project, token, queued["job"])


def export(ctx):
    rows = ctx.db.execute("SELECT id,claim,requester,owner,request_role,generation,state,starts,worker,reason,"
                          "report,created FROM verifier_jobs WHERE project=? ORDER BY created,rowid", (ctx.project,))
    debits = ctx.db.execute("SELECT job,epoch,generation,started FROM auth.verifier_starts "
                           "WHERE project=? ORDER BY started,job,epoch", (ctx.project,))
    return {"jobs": [dict(row) for row in rows], "budget": _budget(ctx),
            "start_ledger": [dict(row) for row in debits]}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--state", required=True, type=Path)
    ap.add_argument("--project", required=True)
    ap.add_argument("--token-file", type=Path, required=True)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--loop", action="store_true")
    mode.add_argument("--once", action="store_true")
    args = ap.parse_args()
    previous_idle = None
    while True:
        try:
            result = work_once(args.state, args.project, args.token_file.read_text().strip())
        except Error as error:
            if not args.loop or error.code not in {"stale_job", "unauthorized"}:
                raise
            # Re-read the private credential on the next poll.
            result = {"job": None, "reason": error.code}
        if not args.loop or result.get("job") or result != previous_idle:
            print(json.dumps(result), flush=True)
        previous_idle = result if result.get("job") is None else None
        if not args.loop:
            return
        if result["job"] is None:
            time.sleep(2)


if __name__ == "__main__":
    main()
