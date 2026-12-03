"""An independent continuity witness rejects a stale authority or journal on restore.

The operator must retain the current witness separately from recoverable research
snapshots. Restoring the authority and its witness to the same obsolete point is
outside this single-node trust model. Use rollback journals on local filesystems.
"""
import os
import sqlite3
import stat
import tempfile
from contextlib import closing
from pathlib import Path

from .store import Error, connect, uid


def _publish_prepared(path, binding):
    """Publish only a complete, durable SQLite file, without replacing an occupant."""
    with tempfile.TemporaryDirectory(prefix=".witness-prepare-", dir=path.parent) as stage:
        candidate = Path(stage) / "candidate.db"
        candidate.touch(mode=0o600, exist_ok=False)
        stamp = uid()
        with closing(connect(candidate)) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE witness(stamp TEXT NOT NULL)")
            db.execute("INSERT INTO witness VALUES(?)", (stamp,))
            db.execute("CREATE TABLE pending_install(binding TEXT NOT NULL, stamp TEXT NOT NULL)")
            db.execute("INSERT INTO pending_install VALUES(?,?)", (binding, stamp))
            db.commit()
        try:
            os.link(candidate, path)
        except FileExistsError:
            pass  # Identity and preparation state are checked in the transaction.
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def install(authority_db, witness_path, schema="main", *, migration=None):
    """Consume a deployment-bound preparation in the same transaction as the upgrade."""
    assert schema in {"main", "auth"}
    path = Path(witness_path).absolute()
    path = path.parent.resolve() / path.name
    binding = migration if migration is not None else uid()
    if not os.path.lexists(path):
        _publish_prepared(path, binding)
    conflict = Error("witness_conflict", "Witness path has no matching pending installation. "
                     "Preserve the file and reconcile its ownership before migration.", 409)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise conflict
    own_transaction = not authority_db.in_transaction
    try:
        authority_db.execute("ATTACH DATABASE ? AS installing", (path.as_uri() + "?mode=rw",))
    except sqlite3.DatabaseError as exc:
        if exc.sqlite_errorcode not in (sqlite3.SQLITE_NOTADB, sqlite3.SQLITE_CORRUPT):
            raise
        raise conflict from exc
    if own_transaction:
        authority_db.execute("BEGIN IMMEDIATE")
    try:
        required = authority_db.execute("SELECT count(*) FROM installing.sqlite_schema WHERE type='table' "
                                        "AND name IN ('pending_install','witness')").fetchone()[0]
        if required != 2:
            raise conflict
        pending = authority_db.execute("SELECT binding,stamp FROM installing.pending_install").fetchall()
        stamps = authority_db.execute("SELECT stamp FROM installing.witness").fetchall()
        if (len(pending) != 1 or len(stamps) != 1 or pending[0]["binding"] != binding
                or pending[0]["stamp"] != stamps[0]["stamp"]):
            raise conflict
        authority_db.execute(f"CREATE TABLE {schema}.continuity(path TEXT NOT NULL,stamp TEXT NOT NULL)")
        authority_db.execute(f"INSERT INTO {schema}.continuity VALUES(?,?)", (str(path), stamps[0]["stamp"]))
        authority_db.execute("DROP TABLE installing.pending_install")
        if own_transaction:
            authority_db.commit()
    finally:
        if own_transaction:
            authority_db.rollback()
            authority_db.execute("DETACH DATABASE installing")


def attach(db):
    try:
        path = Path(db.execute("SELECT path FROM auth.continuity").fetchone()[0])
        db.execute("ATTACH DATABASE ? AS witness",(path.as_uri()+"?mode=rw",))
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        raise Error("missing_witness","The independent live authority witness is unavailable.",503) from exc


def verify(db):
    if db.execute("SELECT stamp FROM auth.continuity").fetchone()[0] != db.execute("SELECT stamp FROM witness.witness").fetchone()[0]:
        raise Error("authority_rollback","The authority archive and independent continuity witness disagree.",503)


def advance(db):
    stamp = uid()
    db.execute("UPDATE auth.continuity SET stamp=?",(stamp,))
    db.execute("UPDATE witness.witness SET stamp=?",(stamp,))
