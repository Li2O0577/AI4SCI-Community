"""Opt-in GitHub native merge queue and checks for exactly one approved base/head pair."""
import fcntl
import json
from pathlib import Path
from urllib.parse import quote

from . import github, github_research as research, store
from .github_compare import operator_context

CHECK = "AI4SCI research admission"
SCHEMA = """CREATE TABLE IF NOT EXISTS github_queue_candidates(
    project TEXT, repo INTEGER, installation INTEGER, generation TEXT, delivery TEXT, hash TEXT,
    branch TEXT, base TEXT, candidate TEXT, PRIMARY KEY(project,repo,installation,generation,delivery))"""
LEDGER = """CREATE TABLE IF NOT EXISTS auth.research_queue_effects(
    key TEXT PRIMARY KEY, project TEXT, generation TEXT, kind TEXT, subject TEXT, state TEXT, detail TEXT)"""


def prepare_groups(db):
    db.execute(SCHEMA)
    if db.execute("SELECT 1 FROM sqlite_schema WHERE name='research_merge_groups'").fetchone():
        # These rows predate named routes; only the historical allowlist can attribute them.
        if db.execute("SELECT 1 FROM auth.sqlite_schema WHERE name='github_registry'").fetchone():
            db.execute("""INSERT OR IGNORE INTO github_queue_candidates
                SELECT g.project,r.repo,r.installation,g.generation,g.delivery,g.hash,g.branch,g.base,g.candidate
                FROM research_merge_groups g JOIN auth.github_registry r ON r.project=g.project""")
        db.execute("ALTER TABLE research_merge_groups RENAME TO github_retired_queue_v1")


def receive(state, cfg, delivery, raw, event):
    group = event.get("merge_group") or {}
    branch = group.get("base_ref","")
    if not branch.startswith("refs/heads/") or any(not github.SHA.fullmatch(group.get(k) or "") for k in ("base_sha","head_sha")):
        raise store.Error("invalid_merge_group","Expected a target branch and exact queue commit pair.",422)
    with store.transaction(state) as (db, meta):
        github.active_project(db,cfg,meta)
        prepare_groups(db)
        if not db.execute("SELECT 1 FROM records WHERE project=? AND kind='revision' "
                          "AND json_extract(data,'$.contract.github.merge_mode')='service_queue' "
                          "AND json_extract(data,'$.contract.github.repository_id')=? AND json_extract(data,'$.contract.github.base_branch')=? LIMIT 1",
                          (cfg["project"],cfg["repo_id"],branch.removeprefix("refs/heads/"))).fetchone():
            return {"state":"ignored"}
        key = (cfg["project"],cfg["repo_id"],cfg["installation"],meta["generation"],delivery)
        old = db.execute("SELECT hash FROM github_queue_candidates WHERE project=? AND repo=? AND installation=? AND generation=? AND delivery=?",key).fetchone()
        if old and old[0] != store.digest(raw):
            raise store.Error("delivery_conflict","Merge group delivery changed.",409)
        db.execute("INSERT OR IGNORE INTO github_queue_candidates VALUES(?,?,?,?,?,?,?,?,?)",
                   (*key,store.digest(raw),branch.removeprefix("refs/heads/"),group["base_sha"],group["head_sha"]))
        return {"state":"pending","duplicate":bool(old)}


class QueueAPI(github.AppAPI):
    """One installation token scoped to the configured repository. No direct merge/ref writes."""
    def graphql(self, query, variables):
        grant = self.request("/app/installations/"+str(self.cfg["installation"])+"/access_tokens", self.jwt(),
                             {"repository_ids":[self.cfg["repo_id"]],"permissions":{
                                 "contents":"write","pull_requests":"write","metadata":"read"}})
        response = self.request("/graphql",grant["token"],{"query":query,"variables":variables})
        if response.get("errors") or not response.get("data"):
            raise store.Error("queue_remote_unknown","Queue operation needs reconciliation.",502)
        return response["data"]

    def queue_state(self, number):
        owner, name = self.cfg["repo"].split("/")
        data = self.graphql("""query($owner:String!,$name:String!,$number:Int!){
          repository(owner:$owner,name:$name){databaseId pullRequest(number:$number){
          id headRefOid baseRefOid isInMergeQueue merged
          mergeQueueEntry{id pullRequest{number} baseCommit{oid} headCommit{oid}}}}}""",{"owner":owner,"name":name,"number":number})
        if data["repository"]["databaseId"] != self.cfg["repo_id"]:
            raise store.Error("repository_changed","Queue repository identity differs.",409)
        return data["repository"]["pullRequest"]

    def update_admission(self, run_id):
        github.positive(run_id,"check_run_id")
        if not self.allow_checks_write:
            raise store.Error("external_write_disabled","Admission writes are disabled.",403)
        return self.request("/repos/"+self.cfg["repo"]+"/check-runs/"+str(run_id),self.installation_token(),
                            {"status":"completed","conclusion":"failure"},method="PATCH")

    def dequeue(self, pr, key):
        self.graphql("""mutation($input:DequeuePullRequestInput!){dequeuePullRequest(input:$input){
          clientMutationId}}""",{"input":{"pullRequestId":pr,"clientMutationId":key}})

    def enqueue(self, pr, head, key):
        data = self.graphql("""mutation($input:EnqueuePullRequestInput!){enqueuePullRequest(input:$input){
          clientMutationId mergeQueueEntry{id}}}""",{"input":{"pullRequestId":pr,"expectedHeadOid":head,
                                                            "clientMutationId":key}})
        result = data["enqueuePullRequest"]
        if result["clientMutationId"] != key or not result["mergeQueueEntry"]["id"]:
            raise store.Error("queue_remote_unknown","Queue response did not confirm this operation.",502)


def branch_guard(api, cfg, branch, required):
    rules = api.repo("/rules/branches/"+quote(branch,safe="")+"?per_page=100")
    if not isinstance(rules,list) or len(rules)>=100:
        return False
    queues = [r["parameters"] for r in rules if r.get("type")=="merge_queue"]
    checks = [c for r in rules if r.get("type")=="required_status_checks"
              for c in r["parameters"]["required_status_checks"]]
    protected = {(c.get("context"),c.get("integration_id")) for c in checks}
    needed = {(c["name"],c["app_id"]) for c in required} | {(CHECK,cfg["app_id"])}
    return (len(queues)==1 and queues[0].get("merge_method")=="MERGE" and queues[0].get("max_entries_to_merge")==1
            and needed <= protected)


def usable(ctx, claim):
    assessment = research.readiness(ctx,claim)
    if not assessment.get("binding") or assessment.get("merged"):
        return None
    binding = ctx.get("github_submission",assessment["binding"])["data"]
    policy = ctx.get("revision",binding["revision"])["data"]["contract"]["github"]
    if policy.get("merge_mode") != "service_queue" or set(assessment["reasons"])-{"repository_rules_pending"}:
        return None
    pr, _ = research.observation(ctx,binding["repository_id"],binding["pr"])
    if not pr.get("research",{}).get("protected") or pr.get("mergeable") is False:
        return None
    return {**assessment,"branch":policy["base_branch"],"blobs":binding["blobs"],"required_checks":policy["required_checks"]}


def request_retry(ctx,body):
    from .workflow import string
    key = string(body,"key",64)
    reason = string(body,"reason",500)
    ctx.db.execute(LEDGER)
    changed = ctx.db.execute("UPDATE auth.research_queue_effects SET state='retry_requested' "
                             "WHERE key=? AND project=? AND generation=? AND state='unknown'",
                             (key,ctx.project,ctx.generation))
    if changed.rowcount != 1:
        raise store.Error("queue_state_changed","Select a current operation whose result is unknown.",409)
    event = ctx.put("github_queue_retry", {"operation":key,"reason":reason})
    return {"retry_request":event["id"],"state":"retry_requested"}


def effect(state, cfg, generation, kind, subject, data, observed, send, authorized, remote_guard=lambda:True):
    """Persist intent first. Rearmed writes require another remote read and the same approval."""
    key = store.digest(store.canonical([cfg["repo_id"],generation,kind,subject,data]))
    def mark(db, value):
        db.execute("UPDATE auth.research_queue_effects SET state=? WHERE key=? "
                   "AND (state<>'retry_requested' OR ?='confirmed')",(value,key,value))
    with store.transaction(state) as (db, meta):
        github.active_project(db,cfg,meta)
        if meta["generation"] != generation:
            raise store.Error("stale_generation","Restore invalidated the queue operation.",409)
        db.execute(LEDGER)
        previous = db.execute("SELECT state FROM auth.research_queue_effects WHERE key=?",(key,)).fetchone()
        db.execute("INSERT OR IGNORE INTO auth.research_queue_effects VALUES(?,?,?,?,?,?,?)",
                   (key,cfg["project"],generation,kind,subject,"sending",store.canonical(data).decode()))
        may_send = (previous is None or previous["state"] in ("retry_requested","suppressed")
                    or kind=="invalidate" and previous["state"]=="unknown")
        if previous and may_send:
            db.execute("UPDATE auth.research_queue_effects SET state='sending' WHERE key=?",(key,))
    suppressed = False
    try:
        known = observed(key)
        if not known and may_send:
            live = remote_guard()
            # The remote read above can block while an expert withdraws or the database is restored.
            with store.transaction(state) as (db,meta):
                github.active_project(db,cfg,meta)
                suppressed = not live or meta["generation"] != generation or not authorized(operator_context(db,meta,cfg["project"],cfg.get("actor")))
            if not suppressed:
                send(key)
                known = observed(key)
    except (store.Error,OSError,TypeError,ValueError,KeyError):
        known = False
    with store.transaction(state) as (db,_):
        mark(db,"confirmed" if known else "suppressed" if suppressed else "unknown")
    return known


def candidate_evidence(api,sha,required):
    if not required:
        return []
    page = api.repo("/commits/"+sha+"/check-runs?filter=latest&per_page=100")
    runs = page.get("check_runs")
    if not isinstance(runs,list) or page.get("total_count") != len(runs) or len(runs)>100:
        return None
    evidence = []
    for check in required:
        matches = [r for r in runs if r.get("head_sha")==sha and r.get("name")==check["name"]
                   and r.get("app",{}).get("id")==check["app_id"]]
        if len(matches)!=1:
            return None
        run = matches[0]
        if run.get("status")!="completed" or run.get("conclusion")!="success" or type(run.get("id")) is not int or run["id"]<=0:
            return None
        evidence.append({**check,"head_sha":sha,"run":run["id"]})
    return evidence


def check_run(state,cfg,gen,api,sha,binding,decision,authorized,remote_guard,candidate_checks=None):
    payload = {"name":CHECK,"head_sha":sha,"status":"completed","conclusion":"success"}
    def observed(key):
        result = api.repo("/commits/"+sha+"/check-runs?check_name="+quote(CHECK)+"&filter=latest&per_page=100")
        hits = [c for c in result["check_runs"] if c.get("external_id")==key and c.get("app",{}).get("id")==cfg["app_id"]
                and all(c.get(k)==v for k,v in payload.items())]
        return result["total_count"]==len(result["check_runs"]) and len(hits)==1
    evidence = [binding,decision] if candidate_checks is None else [binding,decision,candidate_checks]
    return effect(state,cfg,gen,"check",sha,evidence,observed,
                  lambda key:api.repo("/check-runs",{**payload,"external_id":key}),authorized,remote_guard)


REMOTE_ERRORS = (store.Error, OSError, KeyError, ValueError, TypeError)


def owned_runs(api, cfg, sha, key):
    """Only revoke admission runs identified by our authenticated App and immutable operation key."""
    found = []
    url = "/commits/"+sha+"/check-runs?check_name="+quote(CHECK)+"&filter=all&per_page=100"
    for page in range(1, 11):
        response = api.repo(url+"&page="+str(page))
        runs = response["check_runs"]
        found.extend(r for r in runs if r.get("external_id")==key and r.get("name")==CHECK
                     and r.get("head_sha")==sha and r.get("app",{}).get("id")==cfg["app_id"])
        if response["total_count"] <= page*100:
            return found
    raise store.Error("github_checks_incomplete","Cannot inspect the complete admission check history.",502)


def confirmed_admission(ctx, binding, decision, head, merged):
    """Freeze the current head and candidate admission witnesses for this exact repository commit."""
    if head == merged or not isinstance(merged,str) or not github.SHA.fullmatch(merged):
        return None
    ctx.db.execute(LEDGER)
    witnesses = []
    for subject, length in ((head,2),(merged,3)):
        # A newer intent for another candidate supersedes the older authorization for this decision.
        run = ctx.db.execute("SELECT key,subject,state,detail FROM auth.research_queue_effects WHERE project=? "
                "AND generation=? AND kind='check' AND json_extract(detail,'$[0]')=? "
                "AND json_extract(detail,'$[1]')=? AND json_array_length(detail)=? ORDER BY rowid DESC LIMIT 1",
                (ctx.project,ctx.generation,binding,decision,length)).fetchone()
        if not run or run["subject"]!=subject or run["state"]!="confirmed":
            return None
        if ctx.db.execute("SELECT 1 FROM auth.research_queue_effects WHERE project=? AND generation=? "
                "AND kind='invalidate' AND json_extract(detail,'$[1]')=? AND state<>'suppressed' LIMIT 1",
                (ctx.project,ctx.generation,run["key"])).fetchone():
            return None
        witnesses.append(run)
    head_run, candidate = witnesses
    return {"version":1,"decision":decision,"head":head,"candidate":merged,"head_operation":head_run["key"],
            "candidate_operation":candidate["key"],"candidate_checks":json.loads(candidate["detail"])[2]}


def current_approval(ctx, row):
    data = row["data"]
    latest = research.latest(ctx,"github_submission","pr_id",data["pr_id"])
    if latest and latest["id"] == row["id"]:
        return usable(ctx,ctx.get("claim",data["claim"]))


def retire_checks(state, cfg, gen, api, row, history, authorized, counters):
    for old in history:
        try:
            sha, old_key = old["subject"], old["key"]
            for run in owned_runs(api,cfg,sha,old_key):
                run_id = github.positive(run.get("id"),"check_run_id")
                def failed(key):
                    return any(r.get("id")==run_id and r.get("conclusion")=="failure"
                               for r in owned_runs(api,cfg,sha,old_key))
                effect(state,cfg,gen,"invalidate",sha,[row["id"],old_key,run_id],failed,
                       lambda key:api.update_admission(run_id),authorized)
        except REMOTE_ERRORS as exc:
            record_error(counters,row["data"]["pr"],old["subject"],exc)


def record_error(counters, number, subject, exc):
    counters["error_count"] += 1
    if len(counters["errors"]) < 50:
        counters["errors"].append({"pr":number,"subject":subject,"reason":getattr(exc,"code","github_read_failed")})


def supervise_binding(state, cfg, gen, api, row, counters):
    d = row["data"]
    number = d["pr"]
    with store.transaction(state) as (db, meta):
        github.active_project(db,cfg,meta)
        if meta["generation"] != gen:
            return
        ctx = operator_context(db,meta,cfg["project"],cfg.get("actor"))
        history = [dict(r) for r in db.execute("SELECT key,subject,detail FROM auth.research_queue_effects "
                   "WHERE project=? AND generation=? AND kind='check' AND state<>'suppressed' AND json_extract(detail,'$[0]')=?",
                   (ctx.project,gen,row["id"]))]
        enqueues = [r[0] for r in db.execute("SELECT key FROM auth.research_queue_effects WHERE project=? "
                    "AND generation=? AND kind='enqueue' AND subject=? ORDER BY rowid DESC",
                    (ctx.project,gen,row["id"]))]
        policy = ctx.get("revision",d["revision"])["data"]["contract"]["github"]
        if policy.get("merge_mode") != "service_queue":
            return
        status = research.readiness(ctx,ctx.get("claim",d["claim"]))
        if status["merged"]:
            research.observe_merge_alert(ctx,status)
            if not status["repository_merge_needs_review"]:
                return
        a = current_approval(ctx,row)
    if not a and history:
        # Removing our REST admission does not require the native GraphQL queue to be online.
        retire_checks(state,cfg,gen,api,row,history,lambda ctx:not current_approval(ctx,row),counters)
        history = []
    if not (a or enqueues):
        return
    native = api.queue_state(number)
    if native["merged"] and a:
        # The next inbound sync will seal the actual merge; ordinary completion does not revoke approval.
        return
    pair = (native["baseRefOid"],native["headRefOid"])
    live = pair == (d["base"],d["head"]) and not native["merged"]
    guarded = bool(a and live and branch_guard(api,cfg,a["branch"],a["required_checks"]))

    def same_decision(ctx):
        return bool(a and current_approval(ctx,row)==a)

    def stale(ctx):
        current = current_approval(ctx,row)
        return not current or bool(not guarded and a and current["decision"]==a["decision"])

    # A historical binding may share a PR and head with a subsequent approval. Invalidate only its own runs.
    obsolete = history if not guarded else [h for h in history if json.loads(h["detail"])[1] != a["decision"]]
    retire_checks(state,cfg,gen,api,row,obsolete,stale if not guarded else same_decision,counters)
    if not guarded:
        if enqueues and native["isInMergeQueue"] and native["headRefOid"]==d["head"]:
            def may_dequeue(ctx):
                latest = research.pr_binding(ctx,d["repository_id"],d["installation"],d["pr_id"])
                return stale(ctx) and (latest["id"]==row["id"] or not current_approval(ctx,latest))
            def absent(key):
                remote = api.queue_state(number)
                return not remote["isInMergeQueue"] or remote["headRefOid"]!=d["head"]
            entry_id = (native.get("mergeQueueEntry") or {}).get("id")
            def same_entry():
                other = api.queue_state(number)
                return bool(entry_id and (other.get("mergeQueueEntry") or {}).get("id")==entry_id
                            and other["headRefOid"]==d["head"] and other["isInMergeQueue"])
            effect(state,cfg,gen,"dequeue",row["id"],[d["head"],enqueues[0],entry_id],absent,
                   lambda key:api.dequeue(native["id"],key),may_dequeue,same_entry)
        return

    counters["eligible"] += 1
    def live_pair():
        remote = api.queue_state(number)
        return (not remote["merged"] and remote["id"]==native["id"]
                and (remote["baseRefOid"],remote["headRefOid"])==(d["base"],d["head"])
                and branch_guard(api,cfg,a["branch"],a["required_checks"]))

    entry_at_start = active_entry(native,number,a)
    candidate = entry_at_start["headCommit"]["oid"] if entry_at_start else None
    stale_candidates = [h for h in history if h["subject"] not in (candidate,d["head"])
                        and json.loads(h["detail"])[1] == a["decision"]]
    retire_checks(state,cfg,gen,api,row,stale_candidates,same_decision,counters)
    if not check_run(state,cfg,gen,api,a["head"],a["binding"],a["decision"],same_decision,live_pair):
        return
    with store.transaction(state) as (db,meta):
        github.active_project(db,cfg,meta)
        ctx = operator_context(db,meta,cfg["project"],cfg.get("actor"))
        if meta["generation"]!=gen or not same_decision(ctx):
            return
        research.handoff(ctx,{**a,"ready":True},a)

    def queued(key):
        remote = api.queue_state(number)
        return (remote["headRefOid"],remote["baseRefOid"])==(d["head"],d["base"]) and (
            remote["isInMergeQueue"] or remote["merged"])

    if not effect(state,cfg,gen,"enqueue",a["binding"],[a["decision"],a["head"],a["base"]],
                  queued,lambda key:api.enqueue(native["id"],a["head"],key),same_decision,live_pair):
        return
    counters["queued"] += 1
    entry = active_entry(api.queue_state(number),number,a)
    if not entry:
        return
    sha = entry["headCommit"]["oid"]
    with store.transaction(state) as (db,meta):
        if meta["generation"] != gen or not db.execute("SELECT 1 FROM github_queue_candidates WHERE project=? AND repo=? AND installation=? "
                "AND generation=? AND branch=? AND base=? AND candidate=? LIMIT 1",
                (cfg["project"],cfg["repo_id"],cfg["installation"],gen,a["branch"],a["base"],sha)).fetchone():
            return
    try:
        info = api.repo("/git/commits/"+sha)
        if info["sha"]!=sha or [p["sha"] for p in info["parents"]]!=[a["base"],a["head"]]:
            return
        blobs, _ = research.tree_files(api,sha,a["blobs"],info=info)
        if blobs != a["blobs"]:
            return
        checks = candidate_evidence(api,sha,a["required_checks"])
        if checks is None:
            retire_checks(state,cfg,gen,api,row,[h for h in history if h["subject"]==sha],same_decision,counters)
            return

        def live_entry():
            return (active_entry(api.queue_state(number),number,a)==entry
                    and branch_guard(api,cfg,a["branch"],a["required_checks"])
                    and candidate_evidence(api,sha,a["required_checks"])==checks)

        if live_entry() and check_run(state,cfg,gen,api,sha,a["binding"],a["decision"],same_decision,live_entry,checks):
            counters["candidates_confirmed"] += 1
    except REMOTE_ERRORS as exc:
        record_error(counters,number,sha,exc)


def active_entry(remote, number, approval):
    entry = remote.get("mergeQueueEntry") or {}
    if (remote["isInMergeQueue"] and not remote["merged"]
            and (remote["baseRefOid"],remote["headRefOid"]) == (approval["base"],approval["head"])
            and entry.get("id") and (entry.get("pullRequest") or {}).get("number")==number
            and (entry.get("baseCommit") or {}).get("oid")==approval["base"]
            and github.SHA.fullmatch((entry.get("headCommit") or {}).get("oid") or "")):
        return entry


def supervise(state, api=None, *, cfg=None):
    cfg = cfg or github.config(state)
    api = api or QueueAPI(cfg,allow_checks_write=True)
    counters = {"eligible":0,"queued":0,"candidates_confirmed":0,"error_count":0,"errors":[]}
    with (Path(state)/f"research-queue-{cfg['repo_id']}.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise store.Error("worker_busy","Another supervisor is reconciling this repository.",409) from None
        with store.transaction(state) as (db,meta):
            github.active_project(db,cfg,meta)
            gen = meta["generation"]
            prepare_groups(db)
            db.execute("CREATE INDEX IF NOT EXISTS github_candidates_by_commit ON github_queue_candidates(project,repo,installation,generation,branch,base,candidate)")
            db.execute(LEDGER)
            bindings = [r for r in operator_context(db,meta,cfg["project"],cfg.get("actor")).rows("github_submission")
                        if r["data"]["repository_id"]==cfg["repo_id"] and r["data"]["installation"]==cfg["installation"]]
        for row in bindings:
            try:
                supervise_binding(state,cfg,gen,api,row,counters)
            except REMOTE_ERRORS as exc:
                record_error(counters,row["data"]["pr"],row["id"],exc)
    return counters
