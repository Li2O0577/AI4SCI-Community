"""Offline upgrade, authenticated snapshots, erasure replay and generation cutover."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

from . import blobstore, continuity, store

AUTH_OPS = """
CREATE TABLE IF NOT EXISTS backup_signer(id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS erased_projects(project TEXT PRIMARY KEY, erased_at INTEGER NOT NULL);
"""

def prepare_authority(db):
    db.execute("CREATE TABLE IF NOT EXISTS auth.backup_signer(id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS auth.erased_projects(project TEXT PRIMARY KEY, erased_at INTEGER NOT NULL)")
    db.execute("INSERT OR IGNORE INTO auth.backup_signer VALUES(1,randomblob(32))")


def file_sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sign(body, key):
    return hmac.digest(key, store.canonical(body), "sha256").hex()


def fsync_dir(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def inspect(db):
    from .verification import _integrity
    if db.execute("PRAGMA main.integrity_check").fetchall()[0][0] != "ok" or db.execute("PRAGMA main.foreign_key_check").fetchone():
        raise store.Error("integrity", "Database integrity or foreign-key check failed.")
    counts = dict(db.execute("SELECT kind,count(*) FROM records GROUP BY kind ORDER BY kind"))
    size = 0
    for row in db.execute("SELECT project,id,data FROM records WHERE kind='manifest'"):
        manifest = json.loads(row["data"])
        if manifest.get("storage") == "filesystem":
            manifest = blobstore.unpack(blobstore.root(db), row["project"], manifest)
        if not _integrity(manifest):
            raise store.Error("evidence_corrupt", "Manifest failed verification: " + row["id"])
        size += sum(entry["size"] for entry in manifest["files"].values())
    return {"record_counts": counts, "artifact_bytes": size}


def backup(state, target):
    """Hold a RESERVED writer lock while another reader makes the SQLite Online Backup."""
    state, target = Path(state).resolve(), Path(target).absolute()
    if target.exists():
        raise store.Error("exists", "Choose a new backup directory.")
    temp = Path(tempfile.mkdtemp(prefix=".research-backup-", dir=target.parent))
    try:
        with store.transaction(state) as (locked, meta):
            prepare_authority(locked)
            key = locked.execute("SELECT secret FROM auth.backup_signer WHERE id=1").fetchone()[0]
            dbpath = temp / "control.db"
            with contextlib.closing(store.connect(state / "control.db")) as source, contextlib.closing(sqlite3.connect(dbpath)) as dst:
                source.backup(dst)
            with contextlib.closing(store.connect(dbpath)) as snapshot:
                blobstore.copy_referenced(snapshot, blobstore.root(locked), blobstore.root(snapshot))
                inventory = inspect(snapshot)
            code_dir = temp / "code"
            shutil.copytree(Path(__file__).parent, code_dir, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            files = {p.relative_to(temp).as_posix():file_sha(p) for p in sorted(temp.rglob("*")) if p.is_file()}
            receipt = {"format": 1, "instance": meta["instance"], "generation": meta["generation"],
                       "schema": store.VERSION, "created": int(time.time()), "files": files, **inventory}
            (temp / "snapshot.json").write_bytes(store.canonical({"snapshot": receipt, "hmac": sign(receipt, key)}))
        for p in temp.rglob("*"):
            if p.is_file():
                with p.open("rb") as f:
                    os.fsync(f.fileno())
        for parent, _, _ in os.walk(temp, topdown=False):
            fsync_dir(parent)
        if target.exists():
            raise store.Error("exists", "Backup destination became occupied.")
        temp.rename(target)
        fsync_dir(target.parent)
        return receipt
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def table_names(db):
    return [r[0] for r in db.execute("SELECT name FROM main.sqlite_schema WHERE type='table'")]


def erase_rows(db, project):
    # Removing the complete project also removes reports, selected excerpts, derived
    # projections and idempotency replies which may contain copies of evidence.
    for mod in store.modules():
        if hasattr(mod, "erase_project"):
            mod.erase_project(db, project)
    tables = table_names(db)
    db.execute("PRAGMA defer_foreign_keys=ON")
    for table in tables:
        ident = '"' + table.replace('"','""') + '"'
        if "project" in {r[1] for r in db.execute("PRAGMA main.table_info(" + ident + ")")}:
            db.execute("DELETE FROM main." + ident + " WHERE project=?", (project,))
    db.execute("DELETE FROM projects WHERE id=?", (project,))


def erase(state, project, confirm):
    if confirm != project:
        raise store.Error("confirmation", "Exact project ID required for erasure.")
    with store.transaction(state) as (db, _):
        prepare_authority(db)
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise store.Error("not_found","Unknown project.",404)
        db.execute("PRAGMA secure_delete=ON")
        now = int(time.time())
        db.execute("INSERT INTO auth.erased_projects VALUES(?,?)", (project, now))
        db.execute("UPDATE auth.members SET token_hash=NULL WHERE project=?", (project,))
        db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                   (project, "erase", project, now))
        db.execute("DELETE FROM auth.evidence_limits WHERE project=?", (project,))
        if db.execute("SELECT 1 FROM auth.sqlite_master WHERE type='table' AND name='submission_limits'").fetchone():
            db.execute("DELETE FROM auth.submission_limits WHERE project=?", (project,))
        erase_rows(db, project)
    collect_blobs(state)


def collect_blobs(state):
    with store.transaction(state) as (db, _):
        return blobstore.collect(db)


def restore(snapshot, target, authority, *, rehearse=False):
    """Switch authority generation only after the recovered private directory is ready."""
    snapshot, target, authority = [Path(p).resolve() for p in (snapshot, target, authority)]
    if target.exists() or not authority.is_file():
        raise store.Error("unsafe_destination", "Require a fresh destination and the current independent authority.")
    target.mkdir(mode=0o700)
    preserve_target = False
    try:
        envelope = json.loads((snapshot / "snapshot.json").read_bytes())
        manifest = envelope["snapshot"]
        with contextlib.closing(store.connect(authority)) as auth:
            identity = auth.execute("SELECT i.id, i.generation, b.secret FROM instance i "
                                    "JOIN backup_signer b ON b.id=1").fetchone()
            if not identity:
                raise store.Error("instance_mismatch", "The current authority is not initialized.")
            key = identity["secret"]
            if not hmac.compare_digest(sign(manifest, key), envelope["hmac"]):
                raise store.Error("backup_authentication", "Snapshot signature invalid or authority mismatch.")
        if manifest["schema"] != store.VERSION or manifest["format"] != 1:
            raise store.Error("schema_mismatch", "Restore with the matching release before upgrading.")
        for name, expected in manifest["files"].items():
            if name == "control.db":
                continue  # Verify the bytes at their destination.
            path = snapshot / name
            if not path.is_file() or file_sha(path) != expected:
                raise store.Error("backup_corrupt", "Snapshot checksum mismatch: " + name)
        # Runtime source is installed by the operator; a backup never supplies executable code.
        database = target / "control.db"
        shutil.copyfile(snapshot / "control.db", database)
        database.chmod(0o600)
        with database.open("rb") as source:
            if hashlib.file_digest(source,"sha256").hexdigest() != manifest["files"].get("control.db"):
                raise store.Error("backup_corrupt", "Restored control database differs from the signed snapshot.")
            os.fsync(source.fileno())
        new_generation = store.uid()
        with contextlib.closing(store.connect(database)) as db:
            original = dict(db.execute("SELECT key,value FROM meta"))
            if (original.get("instance") != identity["id"] or original.get("instance") != manifest["instance"]
                    or original.get("generation") != manifest["generation"]):
                raise store.Error("instance_mismatch", "Snapshot and live authority belong to different deployments.")
            # Fence the private copy before a process can discover its authority.
            # Autocommit this local write while the existing installation is still live.
            db.execute("UPDATE meta SET value=? WHERE key='generation'", (new_generation,))
            pointer = target / "authority.path"
            with pointer.open("x") as binding:
                os.fchmod(binding.fileno(), 0o600)
                binding.write(str(authority))
                binding.flush()
                os.fsync(binding.fileno())
            fsync_dir(target)
            fsync_dir(target.parent)
            db.execute("ATTACH DATABASE ? AS auth", (authority.as_uri() + "?mode=rw",))
            continuity.attach(db)
            db.execute("BEGIN IMMEDIATE")
            continuity.verify(db)
            current = db.execute("SELECT generation FROM auth.instance WHERE id=?", (identity["id"],)).fetchone()
            if not current or current[0] != identity["generation"]:
                raise store.Error("restore_conflict", "Another restore changed the active deployment during preparation.", 409)
            blobstore.copy_referenced(db, snapshot / "blobs", blobstore.root(db))
            inventory = inspect(db)
            if any(inventory[k] != manifest[k] for k in inventory):
                raise store.Error("inventory", "Snapshot inventory differs from receipt.")
            for row in db.execute("SELECT project FROM auth.erased_projects").fetchall():
                erase_rows(db, row["project"])
            for mod in store.modules():
                if hasattr(mod, "recover_generation"):
                    mod.recover_generation(db, new_generation)
            db.execute("UPDATE auth.instance SET generation=?", (new_generation,))
            db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                       ("*", "restore", new_generation, int(time.time())))
            blobstore.collect(db)
            restored = inspect(db)
            continuity.advance(db)
            if rehearse:
                db.rollback()
            else:
                # A storage error or interruption after SQLite commits can make the
                # acknowledgement uncertain. This directory may already be the sole live copy.
                preserve_target = True
                db.commit()
        return {"activated":not rehearse, "generation":new_generation, "snapshot_generation":manifest["generation"], **restored,
                "credentials":"fresh issuance required","external_delivery":"explicit reconciliation required"}
    finally:
        if not preserve_target:
            shutil.rmtree(target)


def check_backup(snapshot, current_authority):
    with tempfile.TemporaryDirectory(prefix="research-restore-probe-") as tmp:
        return restore(snapshot, Path(tmp)/"isolated", current_authority, rehearse=True)


def upgrade(state):
    """Upgrade M1 or apply additive schema-2 maintenance to the active instance."""
    from . import async_validation, authority_lifecycle, membership, service_registry
    state = Path(state)
    with contextlib.closing(store.connect(state / "control.db")) as db:
        db.execute("ATTACH DATABASE ? AS auth", (Path((state/"authority.path").read_text()).as_uri()+"?mode=rw",))
        # sqlite3.executescript issues implicit commits outside an explicit script.
        # Execute complete DDL statements individually inside a single transaction.
        db.execute("BEGIN IMMEDIATE")
        old = db.execute("PRAGMA user_version").fetchone()[0]
        meta = dict(db.execute("SELECT key,value FROM meta"))
        active = db.execute("SELECT generation FROM auth.instance WHERE id=?", (meta["instance"],)).fetchone()
        if not active or active[0] != meta["generation"]:
            raise store.Error("inactive_generation","Upgrade only the active deployment.")
        if old == store.VERSION:
            from . import community, organization, transfers, workflow
            continuity.attach(db)
            continuity.verify(db)

            def versions():
                return tuple(db.execute(f"PRAGMA {name}.schema_version").fetchone()[0] for name in ("main", "auth"))

            before = versions()
            db.execute(workflow.ACTIVE_ATTEMPTS_INDEX)
            for module in (organization, community, transfers):
                for statement in module.SCHEMA.split(";"):
                    if statement.strip():
                        db.execute(statement)
            async_validation.ensure(db)
            service_registry.ensure(db)
            membership.ensure(db)
            authority_lifecycle.ensure_late_fences(db)
            changed = before != versions()
            if changed:
                continuity.advance(db)
            db.commit()
            return {"schema":old, "changed":changed}
        if old != 1 or store.VERSION != 2:
            raise store.Error("unsupported_schema", "No supported upgrade path.")
        for mod in store.modules():
            sql = ""
            for char in getattr(mod, "SCHEMA", ""):
                sql += char
                if char == ";" and sqlite3.complete_statement(sql):
                    db.execute(sql)
                    sql = ""
            if sql.strip():
                raise store.Error("migration_error", "Incomplete module migration.")
        prepare_authority(db)
        from . import attestation, evidence_budget
        evidence_budget.prepare_authority(db, "auth")
        attestation.initialize(db, attached=True)
        auth_path = Path((state/"authority.path").read_text())
        witness_path = Path(str(auth_path) + ".witness")
        binding = store.canonical(["upgrade-v1-to-v2", meta["instance"], meta["generation"],
                                   str(auth_path.resolve()), str(witness_path.absolute())]).decode()
        continuity.install(db, witness_path, schema="auth", migration=binding)
        for mod in store.modules():
            if hasattr(mod, "upgrade_m1"):
                mod.upgrade_m1(db)
        async_validation.ensure(db)
        service_registry.ensure(db)
        membership.ensure(db)
        authority_lifecycle.ensure_late_fences(db)
        inspect(db)
        db.execute(f"PRAGMA user_version={store.VERSION}")
        db.commit()
        return {"schema":store.VERSION,"previous":old,"changed":True}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd, args in {"backup":["state","new_backup_directory"], "restore":["snapshot","new_state","current_authority"],
                      "collect-blobs":["state"], "check-backup":["snapshot","current_authority"], "upgrade":["state"], "erase-project":["state","project","repeat_exact_project_id"]}.items():
        group = sub.add_parser(cmd)
        for arg in args:
            group.add_argument(arg)
    args = vars(parser.parse_args())
    command = args.pop("command")
    result = {"collect-blobs":collect_blobs, "backup":backup, "restore":restore, "upgrade":upgrade, "check-backup":check_backup, "erase-project":erase}[command](*args.values())
    print(json.dumps(result or {"ok":True}, indent=2))


if __name__ == "__main__":
    main()
