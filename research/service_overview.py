"""Project administrator's bounded operational observations. Makes no network calls."""
from . import github_connections, validators, worker_service
from .store import Error

ACTIONS = {"service-overview": ("admin",)}
READS = set(ACTIONS)


def handle(ctx, action, body):
    if body:
        raise Error("invalid_overview", "Project scope is set by your credential.", 422)
    db, project = ctx.db, ctx.project
    workers = []
    for row in db.execute("SELECT actor FROM auth.members WHERE project=? AND role='verifier' ORDER BY actor LIMIT 101",
                          (project,)):
        if len(workers) == 100:
            break
        workers.append({"actor":row["actor"], **worker_service.worker_observation(
            db, project, row["actor"], ctx.generation, ctx.now)})
    repositories=[]
    for route in github_connections.admitted(ctx):
        scope=(project,route["repo_id"])
        route_scope=(*scope,route["installation"])
        repositories.append({"repo":route["repo_id"],"name":route.get("repo") or str(route["repo_id"]),
            "service":route.get("service"),"installation":route["installation"],
            "latest_read_at":db.execute("SELECT max(nullif(checked,0)) FROM github_objects WHERE project=? AND repo=?",
                                        scope).fetchone()[0],
            "deliveries":dict(db.execute("SELECT state,count(*) FROM github_inbox WHERE project=? AND repo=? AND installation=? GROUP BY state",route_scope)),
            "effects":dict(db.execute("SELECT state,count(*) FROM auth.github_effects WHERE project=? AND repo=? AND installation=? GROUP BY state",route_scope))})
    github={"registered":bool(repositories),"repositories":repositories}
    github["latest_read_at"]=max((r["latest_read_at"] for r in repositories if r["latest_read_at"]),default=None)
    if len(repositories)==1:
        github.update(repositories[0])
    if db.execute("SELECT 1 FROM auth.sqlite_master WHERE name='research_queue_effects'").fetchone():
        github["merge_queue"] = [dict(r) for r in db.execute(
            "SELECT key,kind,subject,state FROM auth.research_queue_effects WHERE project=? AND generation=? "
            "ORDER BY (state='unknown') DESC,rowid DESC LIMIT 50",(project,ctx.generation))]
    github["merge_alerts"] = [
        {"id":r["id"],"pr":r["pr"],"merge_sha":r["merge_sha"],"claim":r["claim"],"adoption":r["adoption"]}
        for r in db.execute("""SELECT id,json_extract(data,'$.pr') AS pr,json_extract(data,'$.merge_sha') AS merge_sha,
              json_extract(data,'$.claim') AS claim,json_extract(data,'$.adoption') AS adoption
            FROM records a WHERE project=? AND kind='github_merge_alert' AND NOT EXISTS (
                SELECT 1 FROM records b WHERE b.project=a.project AND b.kind='github_merge_acknowledgement'
                AND json_extract(b.data,'$.alert')=a.id) ORDER BY rowid DESC LIMIT 100""",(project,))]
    return {"project":project, "observed_at":ctx.now, "database_ready":True, "workers":workers, "worker_list_limit":100,
            "queue":worker_service._queue(db, project, ctx.generation, ctx.now), "github":github,
            "validators":validators.catalog(ctx),
            "recent_job_issues":[dict(r) for r in db.execute("""
                SELECT id,state,reason,created FROM verifier_jobs WHERE project=? AND generation=? AND reason IS NOT NULL
                ORDER BY created DESC,rowid DESC LIMIT 20""",(project, ctx.generation))]}
