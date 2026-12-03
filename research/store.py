"""Transaction boundary and authenticated, project-scoped immutable research records."""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import hashlib
import importlib
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path

VERSION = 2
MODULES = ("workflow", "verification", "delegation", "github", "integration", "jobs", "access_audit", "topics", "contracts", "organization", "community", "async_validation", "service_overview", "membership", "transfers", "service_registry")
MODULES += ("configuration",)
ROLES = {"admin", "lead", "member", "reviewer", "integrator", "observer", "verifier"}
AGENT_ACTIONS = {"github-my-pr", "tasks", "my-attempts", "my-result", "my-feedback", "my-validation", "bundle", "task-context",
                 "claim", "heartbeat", "submit", "release", "late", "block", "manual", "resource-profile",
                 "task-apply", "task-respond", "my-offers", "execution-handoff", "resource-log", "plan-propose",
                 "upload-begin", "upload-part", "upload-status", "upload-discard", "executor-heartbeat", "material-file", "input-file", "task-search", "discussion-post", "knowledge-search", "discussion-file", "discussion-updates"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")


class Error(Exception):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def uid():
    return uuid.uuid4().hex


def validate_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise Error("invalid_name", "Expected a short ASCII project or principal identifier.")


class Connection(sqlite3.Connection):
    """Track object creations until the writer transaction commits."""


def connect(path):
    db = sqlite3.connect(Path(path).absolute().as_uri() + "?mode=rw", uri=True,
                         timeout=15, isolation_level=None, factory=Connection)
    db.new_blobs = []
    db.discarded_changes = 0
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=FULL")
    return db


SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE projects(id TEXT PRIMARY KEY, created INTEGER NOT NULL);
CREATE TABLE records(id TEXT PRIMARY KEY,project TEXT NOT NULL REFERENCES projects,kind TEXT NOT NULL,
 actor TEXT NOT NULL,owner TEXT NOT NULL,created INTEGER NOT NULL,data TEXT NOT NULL CHECK(json_valid(data)));
CREATE INDEX project_kind ON records(project,kind);
CREATE TABLE audit(seq INTEGER PRIMARY KEY, project TEXT NOT NULL, action TEXT NOT NULL, subject TEXT NOT NULL,
 actor TEXT NOT NULL, owner TEXT NOT NULL, created INTEGER NOT NULL, detail TEXT NOT NULL);
CREATE TABLE requests(project TEXT NOT NULL,actor TEXT NOT NULL,action TEXT NOT NULL,key TEXT NOT NULL,
 generation TEXT NOT NULL, body_hash TEXT NOT NULL,response TEXT NOT NULL,
 PRIMARY KEY(project,actor,action,key,generation));
CREATE TABLE outbox(id TEXT PRIMARY KEY,project TEXT NOT NULL,event TEXT NOT NULL,
 subject TEXT NOT NULL,created INTEGER NOT NULL);
"""
AUTH_SCHEMA = """
CREATE TABLE instance(id TEXT PRIMARY KEY,generation TEXT NOT NULL);
CREATE TABLE members(project TEXT NOT NULL,actor TEXT NOT NULL,role TEXT NOT NULL,owner TEXT NOT NULL,
 agent INTEGER NOT NULL,scopes TEXT NOT NULL,token_hash TEXT UNIQUE,expires INTEGER NOT NULL,
 generation TEXT NOT NULL, PRIMARY KEY(project,actor));
CREATE TABLE security_events(seq INTEGER PRIMARY KEY,project TEXT NOT NULL,action TEXT NOT NULL,
 subject TEXT NOT NULL,created INTEGER NOT NULL);
CREATE TABLE tombstones(project TEXT NOT NULL,manifest TEXT NOT NULL,reason TEXT NOT NULL,
 PRIMARY KEY(project,manifest));
"""


def modules():
    return [importlib.import_module("research." + name) for name in MODULES]


def initialize(state, community, authority=None, witness=None):
    state = Path(state).absolute()
    authority = Path(authority or state / "authority.db").absolute()
    if not community.strip() or len(community) > 120:
        raise Error("invalid_community", "Supply a community name (1–120 characters).")
    from .ops import fsync_dir
    missing = []
    directory = state
    while not directory.exists():
        missing.append(directory)
        directory = directory.parent
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    for directory in reversed(missing):
        fsync_dir(directory.parent)
    control, pointer = state / "control.db", state / "authority.path"
    witness = Path(witness or str(authority) + ".witness").absolute()
    outputs = (control, authority, witness, pointer)
    destinations = {p.resolve() for p in outputs}
    companions = {Path(str(db.resolve()) + suffix) for db in (control, authority, witness)
                  for suffix in ("-journal", "-wal", "-shm")}
    if len(destinations) != len(outputs) or destinations.intersection(companions):
        raise Error("invalid_destination", "Use separate data, authority, witness and binding paths outside SQLite sidecar names.")
    if any(os.path.lexists(p) for p in (*outputs,*companions)):
        raise Error("already_initialized", "Use new paths without existing databases, journals or binding files.")
    with contextlib.ExitStack() as scratch:
        staging = {parent: Path(scratch.enter_context(tempfile.TemporaryDirectory(dir=parent)))
                   for parent in dict.fromkeys(p.parent for p in outputs)}
        prepared = [staging[p.parent] / name for p, name in
                    zip(outputs, ("control.db", "authority.db", "witness.db", "authority.path"))]
        _initialize_databases(community, *prepared[:3], witness)
        prepared[-1].write_text(str(authority))
        def published(source, target):
            try:
                entry = target.lstat()
            except FileNotFoundError:
                return False
            return os.path.samestat(source.stat(), entry)

        try:
            # Hard-link from the same filesystem. The binding is published last;
            # the service cannot open a half-initialized deployment.
            for source, target in zip(prepared, outputs):
                source.chmod(0o600)
                with source.open("rb") as f:
                    os.fsync(f.fileno())
                os.link(source, target)
                fsync_dir(target.parent)
        except BaseException:
            # Once a concurrent reader could have used the binding, retain the
            # entire installation for an operator to verify after an I/O error.
            # An interrupt may arrive after link(2) succeeds but before Python
            # gets its return value. Inspect the actual entries, including the
            # most recently attempted one, without following competing links.
            if not published(prepared[-1], pointer):
                for source, target in reversed(list(zip(prepared, outputs))):
                    if published(source, target):
                        target.unlink()
                        fsync_dir(target.parent)
            raise


def _initialize_databases(community, control, authority, witness, final_witness):
    instance, gen = uid(), uid()
    for path, schema in [(authority, AUTH_SCHEMA), (control, SCHEMA)]:
        with open(path, "xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
        with contextlib.closing(connect(path)) as db:
            db.executescript(schema)
            if path == authority:
                from . import continuity
                continuity.install(db, witness)
                db.execute("UPDATE continuity SET path=?", (str(final_witness),))
                from .jobs import prepare_authority as prepare_verifier_authority
                prepare_verifier_authority(db, "main")
                from . import attestation, evidence_budget
                evidence_budget.prepare_authority(db, "main")
                attestation.initialize(db)
                from .ops import AUTH_OPS
                db.executescript(AUTH_OPS)
                db.execute("INSERT INTO backup_signer VALUES(1,randomblob(32))")
                db.execute("INSERT INTO instance VALUES(?,?)", (instance, gen))
            else:
                for mod in modules():
                    db.executescript(getattr(mod, "SCHEMA", ""))
                from .authority_lifecycle import LATE_FENCES
                db.execute(LATE_FENCES)
                db.executemany("INSERT INTO meta VALUES(?,?)", [
                    ("instance", instance), ("generation", gen), ("community", community)])
                db.execute(f"PRAGMA user_version={VERSION}")


# HTTP handlers of a single server share this lightweight writer admission gate.
# Standalone workers and other processes continue to coordinate through SQLite.
http_writer_gate = ContextVar("http_writer_gate", default=None)


@contextlib.contextmanager
def transaction(state):
    gate = http_writer_gate.get()
    with contextlib.ExitStack() as cleanup:
        if gate is not None:
            if not gate.acquire(timeout=15):
                raise Error("storage_unavailable", "Storage is temporarily unavailable", 503)
            cleanup.callback(gate.release)
        yield cleanup.enter_context(_transaction(state))


def _begin_writer(db):
    # SQLite's busy handler can sleep up to 100 ms between attempts. During
    # a burst of short writers an HTTP handler holds its admission gate for
    # that sleep. Try at most 32 short waits before using normal backoff.
    timeout_ms = db.execute("PRAGMA busy_timeout").fetchone()[0]
    deadline = time.monotonic() + timeout_ms / 1000
    db.execute(f"PRAGMA busy_timeout={min(2, timeout_ms)}")
    try:
        for _ in range(32):
            try:
                db.execute("BEGIN IMMEDIATE")
                return
            except sqlite3.OperationalError as exc:
                if (exc.sqlite_errorcode != sqlite3.SQLITE_BUSY or db.in_transaction
                        or time.monotonic() >= deadline):
                    raise
        # A long operation such as maintenance should sleep in SQLite, with
        # the remaining original deadline. No transaction body has run yet.
        remaining = max(0, int((deadline - time.monotonic()) * 1000))
        db.execute(f"PRAGMA busy_timeout={remaining}")
        db.execute("BEGIN IMMEDIATE")
    finally:
        db.execute(f"PRAGMA busy_timeout={timeout_ms}")


@contextlib.contextmanager
def _transaction(state, *, read_only=False):
    state = Path(state)
    db = connect(state / "control.db")
    try:
        authority = Path((state / "authority.path").read_text())
        db.execute("ATTACH DATABASE ? AS auth", (authority.as_uri() + "?mode=rw",))
        from . import continuity
        continuity.attach(db)
        if read_only:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            # Start the snapshot on all three rollback-journal databases in one
            # statement, in SQLite attachment order, before checking any authority.
            db.execute("SELECT (SELECT 1 FROM main.meta LIMIT 1),"
                       "(SELECT 1 FROM auth.instance LIMIT 1),(SELECT 1 FROM witness.witness LIMIT 1)").fetchone()
        else:
            _begin_writer(db)
        continuity.verify(db)
        initial_changes = db.total_changes
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise Error("schema_mismatch", "Maintenance required for this schema version.", 503)
        meta = dict(db.execute("SELECT key,value FROM meta"))
        active = db.execute("SELECT generation FROM auth.instance WHERE id=?", (meta["instance"],)).fetchone()
        if not active or active[0] != meta["generation"]:
            raise Error("inactive_generation", "Isolated database or unavailable authority.", 503)
        if not read_only:
            ensure_token_history(db)
        yield db, meta
        if db.total_changes - db.discarded_changes != initial_changes:
            continuity.advance(db)
        db.commit()
    finally:
        # An uncommitted transaction still owns the SQLite writer lock. A lost
        # process can leave unreferenced blobs, which collect-blobs reclaims.
        try:
            if db.in_transaction:
                for path in db.new_blobs:
                    path.unlink(missing_ok=True)
        finally:
            db.close()


@contextlib.contextmanager
def read_snapshot(state, prepare_schema):
    """Prefer a query-only snapshot; first use on a legacy schema follows the normal writer path."""
    with _transaction(state, read_only=True) as snapshot:
        try:
            prepare_schema(snapshot[0])
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_READONLY:
                raise
        else:
            yield snapshot
            return
    # Only the schema probe can cause a fallback. The handler runs once, with
    # current credentials; its normal authorized first-use path installs the schema.
    with transaction(state) as current:
        yield current


def ensure_token_history(db):
    """Keep issued fingerprints in the independent authority, including through control restores."""
    if db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='issued_credentials'").fetchone():
        return
    db.execute("CREATE TABLE auth.issued_credentials(fingerprint TEXT PRIMARY KEY)")
    db.execute("INSERT INTO auth.issued_credentials SELECT token_hash FROM auth.members WHERE token_hash IS NOT NULL")
    if db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='admission_requests'").fetchone():
        db.execute("""INSERT OR IGNORE INTO auth.issued_credentials SELECT token_hash FROM auth.admission_requests
            WHERE state='approved' AND token_hash IS NOT NULL""")
    for event in ("INSERT", "UPDATE OF token_hash"):
        name = "issued_" + event.split()[0].lower()
        db.execute(f"""CREATE TRIGGER auth.{name} AFTER {event} ON members WHEN NEW.token_hash IS NOT NULL
            BEGIN INSERT OR IGNORE INTO issued_credentials VALUES(NEW.token_hash); END""")


def fresh_token(db, fingerprint):
    # During a lazy rc2 upgrade, invitations can predate the common issued-credential ledger.
    if db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='admission_invites'").fetchone() and db.execute(
            "SELECT 1 FROM auth.admission_invites WHERE hash=?", (fingerprint,)).fetchone():
        raise Error("credential_in_use", "Use a newly generated credential.", 409)
    if db.execute("SELECT 1 FROM auth.issued_credentials WHERE fingerprint=?", (fingerprint,)).fetchone():
        raise Error("credential_in_use", "Use a newly generated credential.", 409)


def ready(state):
    try:
        with transaction(state):
            return True
    except (OSError, sqlite3.Error, Error, KeyError):
        return False


def add_project(db, project):
    validate_name(project)
    if db.execute("SELECT 1 FROM auth.erased_projects WHERE project=?", (project,)).fetchone():
        raise Error("erased_project", "An erased project ID cannot be reused.", 409)
    if not db.execute("INSERT OR IGNORE INTO projects VALUES(?,?)", (project, int(time.time()))).rowcount:
        raise Error("project_exists", "Project identifier already exists.", 409)


def project_add(state, project):
    with transaction(state) as (db, _):
        add_project(db, project)


@contextlib.contextmanager
def credential_issuance(state, token_path, token):
    """Publish a durable private file before committing its matching authority."""
    from .ops import fsync_dir
    path = Path(token_path)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".credential-stage-") as stage:
        staged = Path(stage) / "token"
        owned = None
        try:
            with transaction(state) as connection:
                yield connection
                with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                    stream.write(token + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                    owned = os.fstat(stream.fileno())
                # Keep the staged link alive until reconciliation finishes. This
                # gives us the inode even if the final link succeeds and then raises.
                os.link(staged, path)
                fsync_dir(path.parent)
        except BaseException as original:
            if owned is not None:
                try:
                    with transaction(state) as (db, _):
                        issued = db.execute("SELECT 1 FROM auth.issued_credentials WHERE fingerprint=?",
                                            (digest(token.encode()),)).fetchone()
                        if not issued:
                            with contextlib.suppress(FileNotFoundError):
                                if os.path.samestat(owned, path.lstat()):
                                    path.unlink()
                                    fsync_dir(path.parent)
                except (Error, OSError, sqlite3.Error):
                    # The commit may have taken effect. Preserve the published copy.
                    original.add_note("Credential file status requires reconciliation against the active authority.")
            raise


def grant(state, project, actor, role, token_path, ttl, owner=None, scopes=()):
    validate_name(actor)
    if role not in ROLES or not 0 < ttl <= 90 * 86400:
        raise Error("invalid_grant", "Invalid role or token lifetime (max 90 days).")
    agent = owner is not None
    if agent and (role != "member" or not scopes or not set(scopes) <= AGENT_ACTIONS or owner == actor):
        raise Error("invalid_delegation", "Agents require a member owner and explicit permitted scopes.")
    token = secrets.token_urlsafe(32)
    with credential_issuance(state, token_path, token) as (db, meta):
        now = int(time.time())
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise Error("unknown_project", "Unknown project.")
        if agent:
            member = db.execute("SELECT * FROM auth.members WHERE project=? AND actor=?", (project, owner)).fetchone()
            if not member or member["agent"] or member["role"] != "member" or not member["token_hash"] or member["expires"] <= now or member["generation"] != meta["generation"]:
                raise Error("invalid_owner", "Delegation needs a currently authorized project member.")
            ttl = min(ttl, member["expires"] - now, 86400)
        old = db.execute("SELECT * FROM auth.members WHERE project=? AND actor=?", (project, actor)).fetchone()
        if old and (old["owner"] != (owner or actor) or old["agent"] != int(agent)):
            raise Error("principal_identity", "Use a new principal for a different responsible owner or identity type.")
        from . import authority_lifecycle
        ctx = authority_lifecycle.operator(db, meta, project)
        if old:
            authority_lifecycle.reconcile(ctx, changing=actor)
        fresh_token(db, digest(token.encode()))
        db.execute("INSERT OR REPLACE INTO auth.members VALUES(?,?,?,?,?,?,?,?,?)",
                   (project, actor, role, owner or actor, int(agent), json.dumps(list(scopes)),
                    digest(token.encode()), now + ttl, meta["generation"]))
        db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                   (project, "grant", actor, now))
        if old:
            authority_lifecycle.reconcile(ctx, changing=actor)


def revoke(state, project, actor):
    from . import authority_lifecycle
    with transaction(state) as (db, meta):
        cur = db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=? AND (actor=? OR owner=?)",
                         (project, actor, actor))
        if cur.rowcount == 0:
            raise Error("unknown_principal", "Unknown principal.")
        authority_lifecycle.reconcile(authority_lifecycle.operator(db, meta, project), changing=actor)
        db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                   (project, "revoke", actor, int(time.time())))


class Context:
    def __init__(self, db, meta, member):
        self.db = db
        self.project = member["project"]
        self.owner = member["owner"]
        self.actor = member["actor"]
        self.role = member["role"]
        self.agent = bool(member["agent"])
        self.generation = meta["generation"]
        self.community = meta["community"]
        self.instance = meta["instance"]
        self.now = int(time.time())
        self.repeat_empty_validation_poll = False

    def need(self, *roles):
        if roles and self.role not in roles:
            raise Error("forbidden", "Operation requires an authorized project role.", 403)

    def put(self, kind, data):
        key = uid()
        from . import attestation
        if kind in attestation.KINDS:
            data = attestation.seal(self, key, kind, data)
        self.db.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?)",
                        (key, self.project, kind, self.actor, self.owner, self.now, canonical(data).decode()))
        return self.get(kind, key)

    def unpack(self, row):
        record = dict(row)
        record["data"] = json.loads(record["data"])
        if record["kind"] == "manifest" and self.db.execute(
                "SELECT 1 FROM auth.tombstones WHERE project=? AND manifest=?", (self.project, record["id"])).fetchone():
            record["data"] = {"withdrawn": True, "files": {}}
        elif record["kind"] == "manifest" and record["data"].get("storage") == "filesystem":
            from . import blobstore
            record["data"] = blobstore.unpack(blobstore.root(self.db), self.project, record["data"])
        elif record["kind"] == "manifest" and record["data"].get("storage")=="compressed":
            from .artifacts import unpack_manifest
            try:
                record["data"] = unpack_manifest(record["data"])
            except (ValueError, KeyError, TypeError) as exc:
                raise Error("evidence_corrupt","Stored evidence cannot be decoded",409) from exc
        return record

    def get(self, kind, key):
        row = self.db.execute("SELECT * FROM records WHERE project=? AND kind=? AND id=?",
                              (self.project, kind, key)).fetchone()
        if not row:
            raise Error("not_found", "Record unavailable in this project.", 404)
        return self.unpack(row)

    def rows(self, kind):
        return [self.unpack(row) for row in self.db.execute(
            "SELECT * FROM records WHERE project=? AND kind=? ORDER BY rowid", (self.project, kind))]

    def record_page(self, body, kind=None, *, revision=None):
        """Keyset pagination by insertion order. Cursors are scoped immutable IDs."""
        if set(body) - {"limit", "cursor", "order"}:
            raise Error("invalid_page", "Use limit, cursor and order for a list request.", 422)
        legacy = not body
        limit = body.get("limit", 1024 if legacy else 25)
        order = body.get("order", "asc")
        if (type(limit) is not int or not 1 <= limit <= (1024 if legacy else 100)
                or order not in ("asc", "desc")):
            raise Error("invalid_page", "Use a limit of 1..100 and an order of asc or desc.", 422)
        where = "project=?"
        args = [self.project]
        if kind is not None:
            where += " AND kind=?"
            args.append(kind)
        if revision is not None:
            where += " AND json_extract(data,'$.revision')=?"
            args.append(revision)
        if "cursor" in body:
            cursor = body["cursor"]
            if not isinstance(cursor, str) or not re.fullmatch(r"[0-9a-f]{32}", cursor):
                raise Error("invalid_page", "Invalid cursor for this list.", 422)
            prior = self.db.execute("SELECT rowid FROM records WHERE "+where+" AND id=?", (*args, cursor)).fetchone()
            if not prior:
                raise Error("invalid_page", "Invalid cursor for this list.", 422)
            where += " AND rowid" + (">?" if order == "asc" else "<?")
            args.append(prior[0])
        rows = self.db.execute("SELECT * FROM records WHERE "+where+" ORDER BY rowid "+order+" LIMIT ?",
                               (*args, limit + 1))
        records = []
        size = 0
        byte_limit = 4 * 1024 * 1024 if legacy else 512 * 1024
        for row in rows:
            data_bytes = len(row["data"].encode())
            if row["kind"] == "manifest":
                package = json.loads(row["data"])
                if package.get("storage") == "filesystem":
                    data_bytes += sum(2 * f["size"] for f in package["files"].values())
            if len(records) >= limit or (records and size + data_bytes > byte_limit):
                if legacy:
                    raise Error("pagination_required", "List exceeds legacy response limit; request limit and cursor.", 413)
                return records, records[-1]["id"]
            records.append(self.unpack(row))
            size += data_bytes
        return records, None

    def audit(self, action, subject, detail):
        self.db.execute("INSERT INTO audit(project,action,subject,actor,owner,created,detail) VALUES(?,?,?,?,?,?,?)",
                        (self.project, action, subject, self.actor, self.owner, self.now, canonical(detail).decode()))
        self.db.execute("INSERT INTO outbox VALUES(?,?,?,?,?)", (uid(), self.project, action, subject, self.now))


def history(ctx, full, body):
    if full:
        records = [ctx.unpack(row) for row in ctx.db.execute(
            "SELECT * FROM records WHERE project=? ORDER BY rowid", (ctx.project,))]
    else:
        # Earlier v1 clients could pass this validated export option to either read.
        options = {k: v for k, v in body.items() if k != "include_checker_sources"}
        records, cursor = ctx.record_page(options)
    result = {"schema": "research.export/v1", "community": ctx.community, "instance": ctx.instance, "project": ctx.project, "records": records}
    if full:
        from .integration import current_state
        result["claim_validity"] = {r["id"]: current_state(ctx, r) for r in records if r["kind"] == "claim"}
        result["audit"] = [dict(row) for row in ctx.db.execute("SELECT * FROM audit WHERE project=? ORDER BY seq", (ctx.project,))]
        result["modules"] = {mod.__name__.split(".")[-1]: mod.export(ctx) for mod in modules() if hasattr(mod, "export")}
        return result, ctx.generation
    result["next_cursor"] = cursor
    return result


def dispatch(state, token, project, action, body, key=None):
    # Synchronous check delegates to a fresh, authenticated queue transaction.
    if action == "check":
        from .jobs import check_now
        return check_now(state, token, project, body, key)
    try:
        result = _dispatch(state, token, project, action, body, key)
        if action == "export":
            # Hash and encode only after the authorized single snapshot (including its audit event)
            # has committed. No database lookups are allowed while sealing this detached response.
            from .exchange import attach
            snapshot, generation = result
            return attach(snapshot, generation, body.get("include_checker_sources", True))
        return result
    except Error as exc:
        if exc.status in (401, 403):
            from .access_audit import denied
            denied(state, token, project, exc.code)
        raise


def authenticate(db, meta, token, project, action):
    member = db.execute("SELECT * FROM auth.members WHERE project=? AND token_hash=? AND expires>? AND generation=?",
                        (project, digest(token.encode()), int(time.time()), meta["generation"])).fetchone() if token else None
    if not member:
        raise Error("unauthorized", "A current project credential is required.", 401)
    ctx = Context(db, meta, member)
    from .async_validation import SERVICE_ACTIONS
    if ctx.role == "verifier" and action not in {"identity", *SERVICE_ACTIONS}:
        raise Error("worker_only", "This credential is scoped to the trusted local worker.", 403)
    if ctx.agent:
        active = db.execute("SELECT 1 FROM auth.members WHERE project=? AND actor=? AND role='member' AND token_hash IS NOT NULL AND expires>? AND generation=?",
                            (project, ctx.owner, ctx.now, ctx.generation)).fetchone()
        if not active or action not in json.loads(member["scopes"]):
            raise Error("scope_denied", "Action outside current delegation.", 403)
    return ctx


def authorize_large_submission(state, token, project, action):
    # Avoid reading an oversized upload before checking the same credential and
    # delegation as dispatch. Recheck under the actual writer transaction.
    if action not in ("submit", "manual", "late"):
        raise Error("payload_too_large", "Request exceeds the transport limit.", 413)
    with transaction(state) as (db, meta):
        authenticate(db, meta, token, project, action).need("member")


def _dispatch(state, token, project, action, body, key):
    if not isinstance(body, dict):
        raise Error("invalid_body", "Expected a JSON object.")
    from . import validation_monitor
    txn = read_snapshot(state, validation_monitor.prepare_schema) if action in validation_monitor.ACTIONS else transaction(state)
    with txn as (db, meta):
        ctx = authenticate(db, meta, token, project, action)
        if action == "record":
            if not all(isinstance(body.get(k), str) and 0 < len(body[k]) <= 128 for k in ("kind","id")):
                raise Error("invalid_record","Specify a record kind and ID.")
            return ctx.get(body["kind"], body["id"])
        if action in {"history", "export", "identity"}:
            if action == "identity":
                return {"community":ctx.community,"project":project,"actor":ctx.actor,"role":ctx.role,"owner":ctx.owner}
            if action == "export":
                ctx.audit("export", project, {})
            include_sources = body.get("include_checker_sources", True)
            if type(include_sources) is not bool:
                raise Error("invalid_export_option", "include_checker_sources must be boolean.")
            if action == "export" and set(body) - {"include_checker_sources"}:
                raise Error("invalid_export_option", "Full exports accept only include_checker_sources.")
            return history(ctx, action == "export", body)
        mod = next((m for m in modules() if action in m.ACTIONS), None)
        if not mod:
            raise Error("unknown_action", "Unknown operation.", 404)
        ctx.need(*mod.ACTIONS[action])
        if action == "ledger":
            from . import contributions
            return contributions.ledger(ctx)
        if action in mod.READS:
            return mod.handle(ctx, action, body)
        if not key or not isinstance(key, str) or not 1 <= len(key) <= 160:
            raise Error("idempotency_required", "Supply Idempotency-Key for writes.")
        ident = (project, ctx.actor, action, key, ctx.generation)
        encoded_body = canonical(body)
        body_hash = digest(encoded_body)
        old = db.execute("SELECT body_hash,response FROM requests WHERE project=? AND actor=? AND action=? AND key=? AND generation=?", ident).fetchone()
        if old:
            if old[0] != body_hash:
                raise Error("idempotency_conflict", "Same key with a different body.", 409)
            response = json.loads(old[1])
            if action == "validation-take":
                mod.check_replayed_admission(ctx,response)
            return response
        metadata_bytes = len(encoded_body)
        if action in {"submit", "late", "manual"}:
            metadata_bytes = len(canonical({k: v for k, v in body.items() if k != "files"}))
        if action == "upload-part":
            metadata_bytes = len(canonical({k: v for k, v in body.items() if k != "base64"}))
        metadata_limit = mod.MAX_BYTES + 8192 if action == "config-import" else 32768
        if metadata_bytes > metadata_limit:
            raise Error("metadata_too_large", f"Request metadata exceeds {metadata_limit} canonical UTF-8 JSON bytes", 413)
        result = mod.handle(ctx, action, body)
        db.execute("INSERT INTO requests VALUES(?,?,?,?,?,?,?)", (*ident, body_hash, canonical(result).decode()))
        if action == "validation-take" and ctx.repeat_empty_validation_poll:
            # The receipt fences this key forever, including after work arrives.
            # The authorized contact is already refreshed in this transaction.
            return result
        # Auditing stores references, never an excerpt of a response or submitted material.
        primary = next((value for value in result.values() if isinstance(value, str)
                        and re.fullmatch(r"[a-f0-9]{32}", value)), project)
        ctx.audit("request." + action, primary, {"request_sha256": digest(key.encode()), "body_sha256": body_hash})
        return result
