"""Poll project queues as an authorized shared local verifier. Run only on a trusted deployment host."""
import argparse
import json
import os
from pathlib import Path
import stat
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from . import jobs, service_registry as registry, store


def projects(state, service):
    with store.transaction(state) as (db,meta):
        registry.ensure(db)
        spec = db.execute("SELECT spec FROM auth.community_services WHERE id=?",(service,)).fetchone()
        if not spec:
            raise store.Error("unknown_service","Register the local-worker service before starting its process.")
        config = json.loads(spec[0])
        if config["kind"]!="local-worker":
            raise store.Error("wrong_kind","Select a local-worker service.")
        if not config["active"]:
            return [],0
        rows = db.execute("""SELECT project,capacity FROM auth.community_service_grants WHERE service=?
            AND generation=? AND active ORDER BY project""",(service,meta["generation"]))
        return [(r["project"],r["capacity"]) for r in rows],config["capacity"]


def status(state, service):
    from .worker_service import worker_observation
    with store.transaction(state) as (db, meta):
        registry.ensure(db)
        grants = db.execute("""SELECT g.project, g.actor FROM auth.community_service_grants g
            JOIN auth.community_services s ON s.id=g.service
            WHERE g.generation=? AND g.service=? AND g.active AND json_extract(s.spec,'$.active')
            AND json_extract(s.spec,'$.kind')='local-worker' ORDER BY g.project""", (meta["generation"], service))
        observed = []
        now = int(time.time())
        occupied = registry.local_occupancy(db, meta["generation"], service, now)
        for grant in grants:
            project = grant["project"]
            worker = worker_observation(db, project, grant["actor"], meta["generation"], now)
            available = worker["worker"]["available"] or project in occupied
            observed.append({"project": project, "available": available, "credential": worker["credential"]["status"]})
    return {"service": service, "available": any(row["available"] for row in observed), "projects": observed}


def credential(directory, project):
    path = directory/(project+".token")
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as f:
        mode = os.fstat(f.fileno())
        if mode.st_uid!=os.geteuid() or mode.st_mode&0o077 or not stat.S_ISREG(mode.st_mode):
            raise store.Error("unsafe_token_file","Use a private worker-owned regular token file.")
        value=f.read(65)
        if not jobs.worker_service.TOKEN.fullmatch(value):
            raise store.Error("invalid_token_format","Use the credential from worker-token.")
        return value.rstrip().decode("ascii")


def poll(state, service, directory, project):
    try:
        result = jobs.work_once(state, project, credential(directory,project), service_id=service)
        outcome,code = "ok",""
    except (store.Error,OSError) as exc:
        code=exc.code if isinstance(exc,store.Error) else "credential_or_storage_unavailable"
        result={"error":code}
        outcome="error"
    with store.transaction(state) as (db,meta):
        # A late process must not recreate activity for a removed authorization.
        current=registry.authorized(db,meta,project,kind="local-worker")
        if any(g["id"]==service for g in current):
            registry.observe(db,meta,project,service,outcome,code)
    return {"project":project,**result}


def supervise(state, service, directory, *, once=False, interval=2, threads=8):
    """Independent polling with rotating first project and bounded in-flight work per grant."""
    in_flight={}
    attempted=set()
    cursor=0
    with ThreadPoolExecutor(threads) as workers:
        while True:
            grants, capacity=projects(state,service)
            ordered=grants[cursor:]+grants[:cursor]
            for project,limit in ordered:
                if len(in_flight)>=min(threads,capacity):
                    break
                active=sum(p==project for p in in_flight.values())
                if active>=limit or once and project in attempted:
                    continue
                in_flight[workers.submit(poll,state,service,directory,project)] = project
                attempted.add(project)
                cursor=(next(i for i,g in enumerate(grants) if g[0]==project)+1)%len(grants)
            if in_flight:
                completed,_=wait(in_flight,timeout=interval,return_when=FIRST_COMPLETED)
                for future in completed:
                    project=in_flight.pop(future)
                    try:
                        result=future.result()
                    except Exception as exc:
                        # Keep a failed project's controller transaction independent of all other projects.
                        result={"project":project,"error":type(exc).__name__}
                    yield result
            if once and not in_flight and all(p in attempted for p,_ in grants):
                return
            if not once:
                time.sleep(interval)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state",type=Path,required=True)
    parser.add_argument("--service",required=True)
    parser.add_argument("--credentials",type=Path,help="Private service directory containing PROJECT.token files")
    parser.add_argument("--threads",type=int,default=8,choices=range(1,65),metavar="1..64")
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once",action="store_true")
    mode.add_argument("--loop",action="store_true")
    mode.add_argument("--status",action="store_true",help="Show the actual project worker heartbeats")
    args=parser.parse_args()
    if args.status:
        observation=status(args.state,args.service)
        print(json.dumps(observation))
        sys.exit(0 if observation["available"] else 1)
    if args.credentials is None:
        parser.error("--credentials is required for polling")
    for result in supervise(args.state,args.service,args.credentials,once=args.once,threads=args.threads):
        print(json.dumps(result),flush=True)


if __name__=="__main__":
    main()
