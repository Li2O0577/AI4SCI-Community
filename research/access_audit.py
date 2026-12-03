"""Bounded daily denial counters. Never store presented tokens or request payloads."""
import time
from . import store

SCHEMA = """
CREATE TABLE IF NOT EXISTS access_denials(
 project TEXT NOT NULL,day_utc TEXT NOT NULL,subject TEXT NOT NULL,category TEXT NOT NULL,
 count INTEGER NOT NULL,last_seen INTEGER NOT NULL,PRIMARY KEY(project,day_utc,subject,category));
"""
ACTIONS = {"access-audit": ("admin",)}
READS = {"access-audit"}


def denied(state, token, project, code):
    with store.transaction(state) as (db, _):
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            return
        # Unknown credentials never become actor IDs or billing identities.
        known = db.execute("SELECT actor FROM auth.members WHERE project=? AND token_hash=?",
                           (project,store.digest(token.encode()))).fetchone() if token else None
        db.execute("INSERT INTO access_denials VALUES(?,date('now'),?,?,1,?) "
                   "ON CONFLICT(project,day_utc,subject,category) DO UPDATE SET "
                   "count=count+1,last_seen=excluded.last_seen",
                   (project,known[0] if known else "(unidentified)",code,int(time.time())))


def handle(ctx, action, body):
    records = ctx.db.execute("SELECT * FROM access_denials WHERE project=? ORDER BY day_utc DESC,last_seen DESC LIMIT 500",
                             (ctx.project,))
    return {"denials":[dict(r) for r in records]}
