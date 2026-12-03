"""Private, project-scoped local evidence storage. No user-supplied pathname is opened."""
from functools import lru_cache
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from .artifacts import entry_bytes, unpack_manifest
from .store import Error, canonical, digest, validate_name

MAX_BYTES = 16 * 1024 * 1024
MAX_FILES = 128
CHUNK = 512 * 1024


def root(db):
    file = next(r[2] for r in db.execute("PRAGMA database_list") if r[1] == "main")
    return Path(file).resolve().parent / "blobs"


def path_for(directory, project, sha):
    validate_name(project)
    if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{64}", sha):
        raise Error("evidence_corrupt", "Invalid stored object digest.", 409)
    return directory / project / sha


def sync(directory):
    fd = os.open(directory, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read(directory, project, entry):
    path = path_for(directory, project, entry["sha256"])
    size = entry.get("size")
    if type(size) is not int or not 0 <= size <= MAX_BYTES:
        raise Error("evidence_corrupt", "Invalid stored object size.", 409)
    try:
        with path.open("rb") as fp:
            data = fp.read(size + 1)
    except OSError as exc:
        raise Error("evidence_unavailable", "Sealed material is unavailable.", 503) from exc
    if len(data) != size or hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise Error("evidence_corrupt", "Material differs from the sealed digest.", 409)
    return data


def fingerprint(stat):
    # The local backend owns this directory. A repair, replacement or mutation
    # changes at least one of these values on its supported Linux filesystem.
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


@lru_cache(maxsize=512)
def verify_object(path, sha, stamp):
    with path.open("rb") as source:
        if fingerprint(os.fstat(source.fileno())) != stamp:
            raise Error("evidence_corrupt", "Material changed during verification.", 409)
        verified = hashlib.file_digest(source, "sha256").hexdigest()
        if verified != sha or fingerprint(os.fstat(source.fileno())) != stamp:
            raise Error("evidence_corrupt", "Material differs from the sealed digest.", 409)


def read_range(directory, project, entry, offset, length):
    """Check the content object and return only the requested bytes. Cache no file content."""
    path = path_for(directory, project, entry["sha256"])
    try:
        with path.open("rb") as source:
            stat = os.fstat(source.fileno())
            if stat.st_size != entry["size"] or not 0 <= stat.st_size <= MAX_BYTES:
                raise Error("evidence_corrupt", "Material size differs from the sealed object.", 409)
            stamp = fingerprint(stat)
            verify_object(path, entry["sha256"], stamp)
            source.seek(offset)
            raw = source.read(length)
            if fingerprint(os.fstat(source.fileno())) != stamp:
                raise Error("evidence_corrupt", "Material changed during reading.", 409)
            return raw
    except OSError as exc:
        raise Error("evidence_unavailable", "Sealed material is unavailable.", 503) from exc


def write(directory, project, entry, created):
    path = path_for(directory, project, entry["sha256"])
    if path.exists():
        read(directory, project, entry)
        return
    if not directory.exists():
        directory.mkdir(mode=0o700)
        sync(directory.parent)
    if not path.parent.exists():
        path.parent.mkdir(mode=0o700)
        sync(directory)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".staging-", delete=False) as temp:
        tmp = Path(temp.name)
        try:
            temp.write(entry_bytes(entry))
            temp.flush()
            os.fsync(temp.fileno())
            os.link(tmp, path)
            created.append(path)
            sync(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def seal(ctx, package):
    directory = root(ctx.db)
    files = {}
    for name, entry in package["files"].items():
        write(directory, ctx.project, entry, ctx.db.new_blobs)
        files[name] = {"sha256": entry["sha256"], "size": entry["size"],
                       "representation": "text" if "text" in entry else "binary"}
    return {**package, "files": files, "storage": "filesystem"}


def unpack(directory, project, package, names=None):
    files = {}
    for name, entry in package["files"].items():
        if names is not None and name not in names:
            continue
        raw = read(directory, project, entry)
        encoded = ({"text": raw.decode("utf-8")} if entry["representation"] == "text" else
                   {"encoding": "base64", "base64": base64.b64encode(raw).decode("ascii")})
        files[name] = {"sha256": entry["sha256"], "size": entry["size"], **encoded}
    return {**package, "files": files}


def referenced(db):
    for row in db.execute("""SELECT DISTINCT r.project,json_extract(f.value,'$.sha256')
        FROM records r, json_each(r.data,'$.files') f
        WHERE r.kind='manifest' AND json_extract(r.data,'$.storage')='filesystem'"""):
        yield row[0], row[1]


def copy_referenced(db, source, target):
    for project, sha in referenced(db):
        path = path_for(target, project, sha)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(path_for(source, project, sha), path)
        path.chmod(0o600)
        with path.open("rb") as stream:
            os.fsync(stream.fileno())
    if target.exists():
        for directory in target.iterdir():
            sync(directory)
        sync(target)
        sync(target.parent)


def collect(db):
    # Called only under the active SQLite writer lock. Deduplication is project-local.
    directory = root(db)
    keep = {path_for(directory, project, sha) for project, sha in referenced(db)}
    removed = 0
    if directory.is_dir():
        for path in directory.glob("*/*"):
            if path not in keep and path.is_file():
                path.unlink()
                removed += 1
                sync(path.parent)
    return {"unreferenced_files_removed": removed}


def approved_files(ctx, manifest, names):
    row = ctx.db.execute("""SELECT data FROM records WHERE project=? AND kind='manifest' AND id=?
        AND NOT EXISTS(SELECT 1 FROM auth.tombstones WHERE project=? AND manifest=?)""",
        (ctx.project, manifest, ctx.project, manifest)).fetchone()
    if row is None:
        return {}
    package = json.loads(row[0])
    try:
        descriptors = {name: {"size":entry["size"], "sha256":entry["sha256"]}
                       for name, entry in package["files"].items()}
        if digest(canonical(descriptors)) != package["digest"]:
            raise ValueError("Manifest descriptor changed")
        if package.get("storage") == "filesystem":
            return unpack(root(ctx.db), ctx.project, package, set(names))["files"]
        selected = {name:package["files"][name] for name in names if name in descriptors}
        public = unpack_manifest({**package, "files":selected})["files"]
        for entry in public.values():
            raw = entry_bytes(entry)
            if len(raw) != entry["size"] or digest(raw) != entry["sha256"]:
                raise ValueError("Stored object changed")
        return public
    except (KeyError, TypeError, ValueError) as exc:
        raise Error("evidence_corrupt", "Public material differs from its sealed digest.", 409) from exc


def material_file(ctx, body):
    from . import contracts
    if set(body) - {"manifest", "name", "offset", "limit", "attempt"} or not contracts.artifact_path(body.get("name")):
        raise Error("invalid_material", "Supply a manifest, logical name and optional byte range.", 422)
    offset, limit = body.get("offset", 0), body.get("limit", CHUNK)
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= CHUNK:
        raise Error("invalid_range", "Invalid offset or chunk length (maximum 512 KiB).", 422)
    key = body.get("manifest")
    if not isinstance(key, str):
        raise Error("invalid_material", "Supply a manifest ID.", 422)
    row = ctx.db.execute("""SELECT actor,owner,data FROM records WHERE id=? AND kind='manifest' AND project=?
        AND NOT EXISTS(SELECT 1 FROM auth.tombstones WHERE project=? AND manifest=?)""",
        (key, ctx.project, ctx.project, key)).fetchone()
    allowed = bool(row and (not ctx.agent or (row["actor"],row["owner"]) == (ctx.actor,ctx.owner)))
    if row and not allowed and "attempt" in body:
        from .workflow import owned_attempt, current_lease
        attempt = owned_attempt(ctx, body)["data"]
        current_lease(ctx, {**attempt, "attempt": body["attempt"]})
        saved = ctx.get("snapshot", attempt["input_snapshot"])["data"]
        snapshot = saved["inputs"]
        if (saved["digest"] != digest(canonical(snapshot)) or saved["digest"] != attempt["input_digest"]
                or snapshot["revision"] != attempt["revision"]):
            raise Error("snapshot_mismatch", "Pinned material input snapshot differs.", 409)
        # Legacy explicit input_manifests grants the selected complete manifest.
        # Plan dependencies with a file subset have their own scoped read path.
        allowed = any(ref["manifest"] == key and ref["digest"] == json.loads(row["data"])["digest"]
                      for ref in snapshot.get("input_manifests", []))
        if allowed:
            from .work_inputs import changed_basis
            if changed_basis(ctx,snapshot):
                raise Error("input_unavailable","The basis for this attempt has changed",409)
    if not allowed:
        raise Error("not_found", "Material unavailable for this identity.", 404)
    package = json.loads(row["data"])
    entry = package["files"].get(body["name"])
    if entry is None:
        raise Error("not_found", "Material unavailable for this identity.", 404)
    size = entry["size"]
    if offset > size:
        raise Error("invalid_range", "Offset exceeds the file length.", 422)
    if package.get("storage") == "filesystem":
        chunk = read_range(root(ctx.db), ctx.project, entry, offset, limit)
    else:
        raw = entry_bytes(entry)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != entry["sha256"]:
            raise Error("evidence_corrupt", "Material differs from its sealed digest.", 409)
        chunk = raw[offset:offset + limit]
    end = offset + len(chunk)
    return {"manifest":key, "name":body["name"], "sha256":entry["sha256"], "size":size,
            "offset":offset, "next_offset":end if end < size else None,
            "base64":base64.b64encode(chunk).decode("ascii")}


def withdraw(ctx, body):
    from . import integration, workflow
    manifest = workflow.string(body, "manifest", 128)
    reason = workflow.string(body, "reason", 2048)
    if not ctx.db.execute("SELECT 1 FROM records WHERE project=? AND kind='manifest' AND id=?",
                          (ctx.project, manifest)).fetchone():
        raise Error("not_found", "Unknown material manifest.", 404)
    changed = ctx.db.execute("INSERT OR IGNORE INTO auth.tombstones VALUES(?,?,?)",
                             (ctx.project, manifest, reason)).rowcount
    if not changed:
        raise Error("already_withdrawn", "This manifest was already withdrawn.", 409)
    event = ctx.put("material_withdrawal", {"manifest":manifest, "reason":reason})
    for claim in integration.matching(ctx, "claim", "manifest", manifest):
        integration.propagate(ctx, claim, event["id"], reason, include_source=True)
    return {"withdrawal":event["id"], "manifest":manifest}
