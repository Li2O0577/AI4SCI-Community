"""Atomic project budget in sealed artifact bytes; all callers hold BEGIN IMMEDIATE."""
from .store import Error, uid

DEFAULT_METADATA_LIMIT = 64 * 1024 * 1024
DEFAULT_LIMIT = 8 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence_reservations(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, attempt TEXT NOT NULL,
    generation TEXT NOT NULL, reserved INTEGER NOT NULL CHECK(reserved>=0),
    settled INTEGER NOT NULL DEFAULT 0 CHECK(settled>=0 AND settled<=reserved),
    state TEXT NOT NULL CHECK(state IN ('held','settled','released')), reason TEXT NOT NULL,
    manifest TEXT UNIQUE, created INTEGER NOT NULL, changed INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS evidence_project ON evidence_reservations(project,state);
"""


def prepare_authority(db, schema):
    assert schema in {"main", "auth"}
    db.execute(f"CREATE TABLE IF NOT EXISTS {schema}.evidence_limits(project TEXT PRIMARY KEY, cap INTEGER NOT NULL CHECK(cap>=0))")


def usage(ctx):
    row = ctx.db.execute("SELECT cap FROM auth.evidence_limits WHERE project=?", (ctx.project,)).fetchone()
    cap = row[0] if row else DEFAULT_LIMIT
    held = ctx.db.execute(
        """SELECT COALESCE(SUM(r.reserved),0) FROM evidence_reservations r
           JOIN workflow_attempts a ON a.id=r.attempt AND a.project=r.project
           WHERE r.project=? AND r.state='held' AND a.status IN ('running','blocked')
           AND a.expires_at>? AND a.generation=?""", (ctx.project, ctx.now, ctx.generation)
    ).fetchone()[0]
    spent = ctx.db.execute(
        "SELECT COALESCE(SUM(settled),0) FROM evidence_reservations WHERE project=? AND state='settled'",
        (ctx.project,),
    ).fetchone()[0]
    # Initial M1 installations have manifests but no reservation rows.
    imported = ctx.db.execute(
        """SELECT COALESCE(SUM(json_extract(file.value,'$.size')),0) FROM records r,
           json_each(r.data,'$.files') file WHERE r.project=? AND r.kind='manifest' AND NOT EXISTS(
           SELECT 1 FROM evidence_reservations s WHERE s.manifest=r.id)""",
        (ctx.project,),
    ).fetchone()[0]
    return {"unit": "sealed_artifact_bytes", "cap": cap, "reserved": held, "settled": spent + imported,
            "prior_schema_bytes": imported, "available": cap - held - spent - imported,
            "external_model_fees": "Member self-paid, unmetered by this platform"}


def set_limit(ctx, cap):
    if type(cap) is not int or not 0 <= cap <= 2**50:
        raise Error("invalid_budget", "cap must be an integer byte count between 0 and 2^50")
    current = usage(ctx)
    if cap < current["settled"] + current["reserved"]:
        raise Error("budget_in_use", "New cap cannot strand live reservations or settled bytes", 409)
    ctx.db.execute(
        "INSERT INTO auth.evidence_limits VALUES(?,?) ON CONFLICT(project) DO UPDATE SET cap=excluded.cap",
        (ctx.project, cap),
    )
    ctx.put("budget_policy", {"unit": "sealed_artifact_bytes", "previous_cap": current["cap"], "cap": cap})
    return usage(ctx)


def reserve(ctx, attempt, amount):
    if amount > usage(ctx)["available"]:
        raise Error("budget_exhausted", "Project evidence-byte budget cannot fund this reservation", 409)
    key = uid()
    ctx.db.execute(
        """INSERT INTO evidence_reservations
           (id,project,attempt,generation,reserved,state,reason,created,changed)
           VALUES(?,?,?,?,?,'held','acquired',?,?)""",
        (key, ctx.project, attempt, ctx.generation, amount, ctx.now, ctx.now),
    )
    return key


def settle(ctx, key, manifest, actual):
    row = ctx.db.execute(
        """UPDATE evidence_reservations SET state='settled',settled=?,manifest=?,reason='sealed evidence',
           changed=? WHERE project=? AND id=? AND state='held' AND reserved>=?""",
        (actual, manifest, ctx.now, ctx.project, key, actual),
    )
    if row.rowcount != 1:
        raise Error("reservation_exceeded", "Sealed artifacts exceed the attempt's reserved bytes", 409)


def release(ctx, attempt, reason):
    ctx.db.execute(
        """UPDATE evidence_reservations SET state='released',reason=?,changed=?
           WHERE project=? AND attempt=? AND state='held'""",
        (reason, ctx.now, ctx.project, attempt),
    )


def recover_generation(db, new_generation, now):
    db.execute(
        """UPDATE evidence_reservations SET state='released',reason='restore generation changed',changed=?
           WHERE generation<>? AND state='held'""",
        (now, new_generation),
    )
    db.execute(
        """UPDATE workflow_attempts SET status='expired',reason='restore generation changed',finished_at=?
           WHERE generation<>? AND status IN ('running','blocked')""",
        (now, new_generation),
    )

def metadata_usage(ctx):
    # No schema migration is needed for pre-hardening M2 stores. Count their
    # stored UTF-8 bytes exactly, including previously unrestricted self-checks.
    cap = DEFAULT_METADATA_LIMIT
    if ctx.db.execute("SELECT 1 FROM auth.sqlite_master WHERE type='table' AND name='submission_limits'").fetchone():
        row = ctx.db.execute("SELECT cap FROM auth.submission_limits WHERE project=?", (ctx.project,)).fetchone()
        if row:
            cap = row["cap"]
    used = ctx.db.execute(
        "SELECT coalesce(sum(length(CAST(data AS BLOB))),0) FROM records "
        "WHERE project=? AND kind IN ('claim','contribution')", (ctx.project,)
    ).fetchone()[0]
    return {"unit": "submission_record_json_bytes", "cap": cap, "settled": used, "available": cap - used}


def set_metadata_limit(ctx, cap):
    if type(cap) is not int or not 0 <= cap <= 2**50:
        raise Error("invalid_budget", "cap must be an integer byte count between 0 and 2^50")
    current = metadata_usage(ctx)
    if cap < current["settled"]:
        raise Error("budget_in_use", "New cap is below stored submission metadata.", 409)
    ctx.db.execute("CREATE TABLE IF NOT EXISTS auth.submission_limits("
                   "project TEXT PRIMARY KEY, cap INTEGER NOT NULL CHECK(cap>=0))")
    ctx.db.execute("INSERT INTO auth.submission_limits VALUES(?,?) "
                   "ON CONFLICT(project) DO UPDATE SET cap=excluded.cap", (ctx.project, cap))
    ctx.put("budget_policy", {"unit": current["unit"], "previous_cap": current["cap"], "cap": cap})
    return metadata_usage(ctx)
