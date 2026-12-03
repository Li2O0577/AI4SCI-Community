"""Lease-bound, resumable artifact staging. Final sealing uses the normal contract transaction."""
import base64
import binascii
import re
from pathlib import PurePosixPath

from . import workflow
from .store import Error, digest, uid

CHUNK = 256 * 1024
ACTIONS = {name: ("member",) for name in ("upload-begin", "upload-part", "upload-status", "upload-discard")}
READS = {"upload-status"}
TABLES = (
    """CREATE TABLE IF NOT EXISTS artifact_uploads(
       id TEXT PRIMARY KEY, project TEXT NOT NULL, attempt TEXT NOT NULL, name TEXT NOT NULL,
       size INTEGER NOT NULL, sha256 TEXT NOT NULL, representation TEXT NOT NULL, received INTEGER NOT NULL,
       UNIQUE(attempt,name))""",
    """CREATE TABLE IF NOT EXISTS artifact_parts(
       upload TEXT NOT NULL REFERENCES artifact_uploads(id) ON DELETE CASCADE,
       offset INTEGER NOT NULL, content BLOB NOT NULL, PRIMARY KEY(upload,offset))""",
)
SCHEMA = ";\n".join(TABLES) + ";"


def ensure(db):
    for statement in TABLES:
        db.execute(statement)


def clean(db, attempt=None):
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='artifact_uploads'").fetchone():
        if attempt is None:
            db.execute("DELETE FROM artifact_uploads")
        else:
            db.execute("DELETE FROM artifact_uploads WHERE attempt=?", (attempt,))


def recover_generation(db, new_generation):
    clean(db)


def progress(row):
    return {key: row[key] for key in ("id", "size", "sha256", "received")} | {"chunk_size": CHUNK}


def handle(ctx, action, body):
    attempt = workflow.owned_attempt(ctx, body)
    if "slot" not in attempt["data"]:
        workflow.invalid("Resumable uploads require a leased attempt")
    workflow.current_lease(ctx, {**attempt["data"], "attempt": attempt["id"]})
    ensure(ctx.db)
    if action == "upload-begin":
        workflow.sweep(ctx)
        revision = ctx.get("revision", attempt["data"]["revision"])["data"]
        contract = revision.get("contract", {})
        name = workflow.string(body, "name", 160)
        path = PurePosixPath(name)
        if (not re.fullmatch(r"[A-Za-z0-9_./-]+", name) or path.is_absolute() or str(path) != name
                or ".." in path.parts or name == "."):
            workflow.invalid("Choose a normalized relative artifact path")
        maximum = min(revision["reserve_bytes"], contract.get("max_bytes", workflow.MAX_EVIDENCE_BYTES))
        output = next((o for o in contract.get("outputs", []) if o["path"] == name), {})
        size = workflow.integer(body, "size", -1, 0, min(maximum, output.get("max_bytes", maximum)))
        sha = workflow.string(body, "sha256", 64)
        representation = body.get("representation", "binary")
        if size < 0 or not re.fullmatch("[0-9a-f]{64}", sha) or representation not in ("text", "binary"):
            workflow.invalid("Supply exact byte size, SHA-256 and text or binary representation")
        row = ctx.db.execute("SELECT * FROM artifact_uploads WHERE attempt=? AND name=?", (attempt["id"], name)).fetchone()
        if row:
            if (size, sha, representation) != (row["size"], row["sha256"], row["representation"]):
                raise Error("upload_conflict", "Discard the previous staged file before replacing it", 409)
            return progress(row)
        count, total = ctx.db.execute("SELECT count(*),coalesce(sum(size),0) FROM artifact_uploads WHERE attempt=?",
                                      (attempt["id"],)).fetchone()
        if count >= contract.get("max_files", workflow.MAX_FILES) or total + size > maximum:
            workflow.invalid("Staged materials exceed the frozen contract reservation")
        identifier = uid()
        ctx.db.execute("INSERT INTO artifact_uploads VALUES(?,?,?,?,?,?,?,0)",
                       (identifier, ctx.project, attempt["id"], name, size, sha, representation))
    elif action == "upload-status" and "name" in body:
        found = ctx.db.execute("SELECT id FROM artifact_uploads WHERE attempt=? AND name=?",
                               (attempt["id"],workflow.string(body,"name",160))).fetchone()
        identifier = found["id"] if found else ""
    else:
        identifier = workflow.string(body, "upload", 128)
    row = ctx.db.execute("SELECT * FROM artifact_uploads WHERE project=? AND attempt=? AND id=?",
                         (ctx.project, attempt["id"], identifier)).fetchone()
    if not row:
        raise Error("not_found", "No matching staged file on this lease", 404)
    if action == "upload-discard":
        ctx.db.execute("DELETE FROM artifact_uploads WHERE id=?", (identifier,))
        return {"discarded": identifier}
    if action != "upload-part":
        return progress(row)
    offset = workflow.integer(body, "offset", -1, 0, row["size"])
    encoded = body.get("base64")
    if offset < 0 or offset % CHUNK or offset > row["received"] or not isinstance(encoded, str) or len(encoded) > 4*((CHUNK+2)//3):
        workflow.invalid("Use the next aligned byte offset and one bounded base64 chunk")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        workflow.invalid("Invalid base64 chunk")
    if not raw or len(raw) != min(CHUNK, row["size"]-offset) or digest(raw) != body.get("sha256"):
        workflow.invalid("Chunk size or SHA-256 differs")
    if offset < row["received"]:
        old = ctx.db.execute("SELECT content FROM artifact_parts WHERE upload=? AND offset=?", (identifier,offset)).fetchone()
        if not old or raw != old[0]:
            raise Error("upload_conflict", "A different chunk already occupies this offset", 409)
        return progress(row)
    end = offset + len(raw)
    ctx.db.execute("INSERT INTO artifact_parts VALUES(?,?,?)", (identifier,offset,raw))
    ctx.db.execute("UPDATE artifact_uploads SET received=? WHERE id=?", (end,identifier))
    return {**progress(row), "received": end}


def resolve(ctx, attempt, files):
    if not isinstance(files, dict):
        return files
    result = dict(files)
    for name, ref in files.items():
        if not isinstance(ref, dict) or "upload" not in ref:
            continue
        if set(ref) != {"upload","sha256","size"} or not isinstance(ref["upload"], str):
            workflow.invalid("Invalid staged artifact reference")
        ensure(ctx.db)
        row = ctx.db.execute("SELECT * FROM artifact_uploads WHERE id=? AND project=? AND attempt=? AND name=?",
                             (ref["upload"],ctx.project,attempt,name)).fetchone()
        if not row or row["received"] != row["size"] or row["sha256"] != ref["sha256"] or row["size"] != ref["size"]:
            raise Error("upload_incomplete", "This attempt lacks the complete referenced file", 409)
        raw = b"".join(r[0] for r in ctx.db.execute("SELECT content FROM artifact_parts WHERE upload=? ORDER BY offset", (row["id"],)))
        if len(raw) != row["size"] or digest(raw) != row["sha256"]:
            raise Error("digest_mismatch", "Staged file differs from its declared digest", 409)
        if row["representation"] == "text":
            try:
                result[name] = raw.decode("utf8")
            except UnicodeDecodeError:
                workflow.invalid("Staged text is not valid UTF-8")
        else:
            result[name] = {"encoding":"base64", "base64":base64.b64encode(raw).decode("ascii")}
    return result
