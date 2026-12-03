"""Operator-only verifier credential handoff and bounded health observations."""
import fcntl
import os
import re
import secrets
import stat
import time
from pathlib import Path

from . import store

PULSE_INTERVAL = 10
FRESH_SECONDS = 30
TOKEN = re.compile(rb"[A-Za-z0-9_-]{43}\n")
PULSES = """CREATE TABLE IF NOT EXISTS worker_pulses(
    project TEXT, actor TEXT, generation TEXT NOT NULL, credential_marker TEXT NOT NULL,
    last_poll INTEGER NOT NULL, PRIMARY KEY(project,actor))"""


def _read_marker(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.geteuid():
            raise store.Error("unsafe_token_file", "Use a private service-owned regular credential file.")
        raw = stream.read(64)
        if not TOKEN.fullmatch(raw):
            raise store.Error("invalid_token_format", "Unexpected credential file format.")
        return store.digest(raw.rstrip())


def _activate(pending, destination, dir_fd):
    os.replace(pending, destination)
    os.fsync(dir_fd)


def _stage(path, dir_fd):
    # This fixed private sibling is reserved by the operator. Only a committed
    # matching token may be activated, including after a process crash.
    path.unlink(missing_ok=True)
    token = secrets.token_urlsafe(32)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(token.encode() + b"\n")
        out.flush()
        os.fsync(out.fileno())
    os.fsync(dir_fd)
    return store.digest(token.encode())


def issue(state, project, actor, destination, ttl, authorize=False):
    """Explicit operator rotation. An interrupted committed handoff is resumed."""
    store.validate_name(project)
    store.validate_name(actor)
    if type(ttl) is not int or not 0 < ttl <= 90 * 86400:
        raise store.Error("invalid_grant", "Specify a credential lifetime from 1 second to 90 days.")
    destination = Path(destination)
    pending = destination.with_name(destination.name + ".pending")
    dir_fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = os.fstat(dir_fd)
        if mode.st_uid != os.geteuid() or mode.st_mode & 0o022:
            raise store.Error("unsafe_token_directory", "Use a service-owned credential directory without other writers.")
        fcntl.flock(dir_fd, fcntl.LOCK_EX)
        current = _read_marker(destination)
        with store.transaction(state) as (db, meta):
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
                raise store.Error("unknown_project", "Unknown project.")
            member = db.execute("SELECT * FROM auth.members WHERE project=? AND actor=?", (project, actor)).fetchone()
            if member and (member["role"] != "verifier" or member["agent"] or member["owner"] != actor):
                raise store.Error("principal_identity", "Credential rotation requires a dedicated verifier identity.")
            active = member and member["generation"] == meta["generation"] and member["token_hash"]
            if member and not active and not authorize:
                raise store.Error("authorization_required", "Review current authorization and pass --authorize after revocation or recovery.")
            if current:
                other = db.execute("SELECT project,actor FROM auth.members WHERE token_hash=?", (current,)).fetchone()
                if not member or (other and tuple(other) != (project, actor)):
                    raise store.Error("wrong_token_file", "Credential path is assigned to a different identity.")
            # A .pending file can be incomplete if a process died while writing
            # it. It is owned by this operation and can be safely replaced.
            try:
                candidate = _read_marker(pending)
            except store.Error as exc:
                if exc.code != "invalid_token_format":
                    raise
                candidate = None
            now = int(time.time())
            if active and candidate == member["token_hash"] and member["expires"] > now:
                expires = member["expires"]
                operation = "recovered"
            else:
                if member:
                    from . import authority_lifecycle
                    authority_lifecycle.reconcile(authority_lifecycle.operator(db, meta, project))
                credential_hash = _stage(pending, dir_fd)
                store.fresh_token(db, credential_hash)
                expires = now + ttl
                db.execute("INSERT OR REPLACE INTO auth.members VALUES(?,?, 'verifier',?,0,'[]',?,?,?)",
                           (project, actor, actor, credential_hash, expires, meta["generation"]))
                action = "worker_rotate" if active else "worker_grant"
                db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                           (project, action, actor, now))
                operation = "issued"
        _activate(pending, destination, dir_fd)
        return {"operation": operation, "project": project, "actor": actor, "expires_at": expires}
    finally:
        os.close(dir_fd)


def _marker(token_hash):
    # Observations contain neither a bearer nor the authentication lookup value.
    return store.digest(("verifier-observation:" + token_hash).encode())


def observe(ctx, token):
    marker = _marker(store.digest(token.encode()))
    ctx.db.execute(PULSES)
    ctx.db.execute("""INSERT INTO worker_pulses VALUES(?,?,?,?,?)
        ON CONFLICT(project,actor) DO UPDATE SET generation=excluded.generation,
        credential_marker=excluded.credential_marker,last_poll=excluded.last_poll
        WHERE generation<>excluded.generation OR credential_marker<>excluded.credential_marker
        OR last_poll <= excluded.last_poll-?""",
        (ctx.project, ctx.actor, ctx.generation, marker, ctx.now, PULSE_INTERVAL))


def _queue(db, project, generation, now):
    active = db.execute("""SELECT COUNT(*) FILTER (WHERE state='queued') AS queued,
        COUNT(*) FILTER (WHERE state='running') AS running,
        COUNT(*) FILTER (WHERE state='running' AND deadline<=?) AS expired_leases,
        MIN(created) AS oldest_pending_at FROM verifier_jobs
        WHERE project=? AND generation=? AND state IN ('queued','running')""",
        (now, project, generation)).fetchone()
    last_start = db.execute("SELECT MAX(started) FROM auth.verifier_starts WHERE project=? AND generation=?",
                            (project, generation)).fetchone()[0]
    last_done = db.execute("""SELECT MAX(r.created) FROM verifier_jobs j JOIN records r ON r.id=j.report
        WHERE j.project=? AND j.generation=? AND j.state='completed'""", (project, generation)).fetchone()[0]
    if active["oldest_pending_at"] is None:
        activity = "idle"
    elif max(last_start or 0, last_done or 0) >= max(active["oldest_pending_at"], now - FRESH_SECONDS):
        activity = "recent_progress"
    elif active["oldest_pending_at"] <= now - FRESH_SECONDS:
        activity = "stalled"
    else:
        activity = "awaiting_progress"
    return {**dict(active), "activity": activity, "last_started_at": last_start, "last_completed_at": last_done}


def status(state, project, actor, warn_before=3600):
    store.validate_name(actor)
    if warn_before < 0:
        raise store.Error("invalid_warning", "Warning interval must be nonnegative.")
    with store.transaction(state) as (db, meta):
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise store.Error("unknown_project", "Unknown project.")
        now = int(time.time())
        return {"project":project, "actor":actor, "observed_at":now, "database_ready":True,
                **worker_observation(db, project, actor, meta["generation"], now, warn_before),
                "queue":_queue(db, project, meta["generation"], now)}


def worker_observation(db, project, actor, generation, now, warn_before=3600):
    member = db.execute("SELECT role,agent,token_hash,expires,generation FROM auth.members WHERE project=? AND actor=?",
                        (project, actor)).fetchone()
    credential = "missing"
    if member:
        if member["role"] != "verifier" or member["agent"]:
            credential = "wrong_role"
        elif member["generation"] != generation:
            credential = "old_generation"
        elif not member["token_hash"]:
            credential = "revoked"
        elif member["expires"] <= now:
            credential = "expired"
        else:
            credential = "valid"
    last_poll = None
    # Older M2 instances create the optional telemetry table on the first
    # authenticated service poll. A status probe itself never writes.
    if member and member["token_hash"] and db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='worker_pulses'").fetchone():
        row = db.execute("""SELECT last_poll FROM worker_pulses
            WHERE project=? AND actor=? AND generation=? AND credential_marker=?""",
            (project, actor, generation, _marker(member["token_hash"]))).fetchone()
        last_poll = row[0] if row else None
    available = credential == "valid" and last_poll is not None and 0 <= now - last_poll <= FRESH_SECONDS
    return {"credential": {"status":credential, "expires_at":member["expires"] if member else None,
                           "renew_soon":bool(credential == "valid" and member["expires"] - now <= warn_before)},
            "worker":{"available":available, "last_poll_at":last_poll, "freshness_seconds":FRESH_SECONDS}}
