"""Short-lived, FIFO project turns for a shared pull-based validation service."""
import json
from collections import Counter

from . import store, worker_service

FRESH_SECONDS = 30
CONTACT = """CREATE TABLE IF NOT EXISTS validation_contacts(
    project TEXT, service TEXT, generation TEXT NOT NULL, service_revision INTEGER NOT NULL,
    grant_revision INTEGER NOT NULL, marker TEXT NOT NULL, seen INTEGER NOT NULL,
    PRIMARY KEY(project,service))"""
TURN = """CREATE TABLE IF NOT EXISTS validation_wait_turns(
    position INTEGER PRIMARY KEY, project TEXT NOT NULL, service TEXT NOT NULL, request_id TEXT NOT NULL,
    resources TEXT NOT NULL, refreshed INTEGER NOT NULL, UNIQUE(service, project))"""


def credential(ctx, actor):
    row = ctx.db.execute("""SELECT token_hash FROM auth.members WHERE project=? AND actor=?
        AND generation=? AND role='verifier' AND agent=0 AND expires>? AND token_hash IS NOT NULL""",
        (ctx.project,actor,ctx.generation,ctx.now)).fetchone()
    return worker_service._marker(row[0]) if row else None


def contact(ctx, grant):
    marker = credential(ctx,grant["actor"])
    row = ctx.db.execute("""SELECT seen FROM validation_contacts WHERE project=? AND service=?
        AND generation=? AND service_revision=? AND grant_revision=? AND marker=?""",
        (ctx.project,grant["id"],ctx.generation,grant["service_revision"],grant["grant_revision"],marker)).fetchone()
    return row[0] if row else None


def fixed_identity(actor,provider):
    # Slash cannot appear in a registered service ID. Fixed descriptors have no revision pair.
    return {"actor":actor,"id":"/fixed/"+provider+"/"+actor,"service_revision":0,"grant_revision":0}


def poll(ctx, grant):
    marker = credential(ctx,grant["actor"])
    scope = (ctx.project, grant["id"])
    previous = contact(ctx,grant)
    if previous is None:
        ctx.db.execute("DELETE FROM validation_wait_turns WHERE project=? AND service=?",scope)
    ctx.db.execute("""INSERT INTO validation_contacts VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(project,service) DO UPDATE SET generation=excluded.generation,service_revision=excluded.service_revision,
        grant_revision=excluded.grant_revision,marker=excluded.marker,seen=excluded.seen""",
        (*scope,ctx.generation,grant["service_revision"],grant["grant_revision"],marker,ctx.now))
    return previous is not None and ctx.now - previous <= FRESH_SECONDS


def reserved_resources(rows):
    used = Counter()
    for row in rows:
        used.update(json.loads(row["resource_json"]))
    return dict(used)


def capacity_reason(rows, project, grant, amounts):
    if sum(row["project"] == project for row in rows) >= grant["project_capacity"]:
        return "project_capacity"
    if len(rows) >= grant["capacity"]:
        return "service_capacity"
    used = reserved_resources(rows)
    if any(used.get(key,0) + value > grant["resources"].get(key,0) for key,value in amounts.items()):
        return "resource_capacity"
    return None


def note_waiter(ctx, grant, request_id, amounts):
    # Keep just the highest-ranked matching request from this project's current poll.
    # Other projects can use this service immediately when the request ends or changes grant.
    ctx.db.execute("DELETE FROM validation_wait_turns WHERE project=? AND service=? AND refreshed<?",
                   (ctx.project,grant["id"],ctx.now-grant.get("turn_seconds",FRESH_SECONDS)))
    ctx.db.execute("""INSERT INTO validation_wait_turns(project,service,request_id,resources,refreshed)
        VALUES(?,?,?,?,?) ON CONFLICT(service,project) DO UPDATE SET request_id=excluded.request_id,
        resources=excluded.resources,refreshed=excluded.refreshed""",
        (ctx.project,grant["id"],request_id,store.canonical(amounts).decode(),ctx.now))


def would_delay(rows, grant, needed, later):
    used = reserved_resources(rows)
    return any(later.get(k,0) and used.get(k,0)+later[k]+v > grant["resources"].get(k,0)
               for k,v in needed.items() if v)


def earlier_turn(ctx, grant, rows, amounts):
    from . import jobs, validation_dispatch
    waiters = ctx.db.execute("""SELECT w.project,w.resources,g.capacity,m.token_hash,c.marker
        FROM validation_wait_turns w JOIN validation_contacts c USING(project,service)
        JOIN auth.community_service_grants g ON g.project=w.project AND g.service=w.service
            AND g.generation=c.generation AND g.revision=c.grant_revision AND g.active
        JOIN auth.members m ON m.project=g.project AND m.actor=g.actor AND m.generation=g.generation
            AND m.role='verifier' AND m.agent=0 AND m.token_hash IS NOT NULL AND m.expires>:now
        JOIN service_checks s ON s.id=w.request_id AND s.project=w.project
        JOIN service_dispatch d ON d.request_id=s.id
        JOIN verifier_jobs j ON j.id=s.job AND j.project=s.project AND j.starts=s.epoch AND j.generation=c.generation
        """ + jobs.REQUESTER_JOIN + """
        WHERE w.service=:service AND w.project<>:project AND c.service_revision=:version AND c.generation=:gen
        AND w.refreshed>=:start AND s.run IS NULL AND s.result IS NULL AND j.state='running'
        AND j.deadline>:now AND d.deadline>:now
        AND w.position < coalesce((SELECT position FROM validation_wait_turns WHERE service=:service AND project=:project),
            9223372036854775807) AND """ + jobs.REQUESTER_LIVE + " AND " + validation_dispatch.SUBJECT_LIVE +
        " ORDER BY w.position",
        {"now":ctx.now,"service":grant["id"],"project":ctx.project,"version":grant["service_revision"],
         "gen":ctx.generation,"start":ctx.now-grant.get("turn_seconds",FRESH_SECONDS)})
    used = reserved_resources(rows)
    slots = len(rows)
    occupants = Counter(r["project"] for r in rows)
    for waiter in waiters:
        if worker_service._marker(waiter["token_hash"]) != waiter["marker"]:
            continue
        if occupants[waiter["project"]] >= waiter["capacity"]:
            continue
        needed = json.loads(waiter["resources"])
        # Leave one slot and sufficient units for the older eligible pull. Allow
        # backfill when the later job can run without consuming that headroom.
        if slots+1 >= grant["capacity"]:
            return True
        if any(amounts.get(k,0) and used.get(k,0)+amounts[k]+v > grant["resources"].get(k,0)
               for k,v in needed.items() if v):
            return True
        # Account for earlier turns when several projects are pending and several slots are free.
        slots += 1
        for k,v in needed.items():
            used[k] = used.get(k,0) + v
    return False


def consume(ctx, grant):
    ctx.db.execute("DELETE FROM validation_wait_turns WHERE project=? AND service=?",(ctx.project,grant["id"]))
