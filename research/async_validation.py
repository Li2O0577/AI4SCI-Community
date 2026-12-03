"""Pull-based service requests, bound to one verifier principal and one job epoch."""
import base64
import json
import re

from . import store, validation_dispatch as dispatch, validation_admission as admission
from .validation_dispatch import usage
from .artifacts import entry_bytes
from .store import Error

PROTOCOL = "research.validation-service/v2"
SERVICE_ACTIONS = ("validation-take", "validation-file", "validation-progress", "validation-finish")
ACTIONS = {name: ("verifier",) for name in SERVICE_ACTIONS}
ACTIONS["validation-cancel"] = ACTIONS["validation-retry"] = ("admin","reviewer","member")
ACTIONS["validation-monitor"] = ACTIONS["validation-diagnostic"] = ("admin","reviewer","lead")
ACTIONS["my-validation"] = ("member",)
ACTIONS["validation-services"] = ("admin","lead","reviewer")
READS = {"validation-file","my-validation","validation-services","validation-monitor","validation-diagnostic"}
TABLE = """CREATE TABLE IF NOT EXISTS service_checks(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, job TEXT NOT NULL, epoch INTEGER NOT NULL,
    name TEXT NOT NULL, actor TEXT NOT NULL, request TEXT NOT NULL, digest TEXT NOT NULL,
    run TEXT, result TEXT, progress INTEGER NOT NULL DEFAULT 0, log TEXT NOT NULL DEFAULT '',
    UNIQUE(job,epoch,name))"""
INDEX = "CREATE INDEX IF NOT EXISTS service_inbox ON service_checks(project,actor,run)"
# Both project pages and the unfinished working set are ordered by implicit rowid.
PROJECT_CHECKS = "CREATE INDEX IF NOT EXISTS service_project_checks ON service_checks(project)"
OPEN_CHECKS = "CREATE INDEX IF NOT EXISTS service_open_checks ON service_checks(project) WHERE result IS NULL"
PULSES = """CREATE TABLE IF NOT EXISTS service_pulses(
    project TEXT NOT NULL, actor TEXT NOT NULL, provider TEXT NOT NULL, generation TEXT NOT NULL,
    last_poll INTEGER NOT NULL, PRIMARY KEY(project,actor,provider))"""
SCHEMA = ";\n".join((TABLE,INDEX,PROJECT_CHECKS,OPEN_CHECKS,PULSES)) + ";" + dispatch.SCHEMA
SHA = re.compile("[0-9a-f]{64}")
PROVIDERS = ("github-actions", "jenkins", "independent")


def ensure(db):
    # Additive lazy upgrade from existing schema-2 control databases.
    db.execute(TABLE)
    db.execute(INDEX)
    db.execute(PROJECT_CHECKS)
    db.execute(OPEN_CHECKS)
    db.execute(PULSES)
    dispatch.ensure(db)


def invalid(message):
    raise Error("invalid_validation", message, 422)


def descriptor(config):
    if not isinstance(config, dict) or set(config) != {"protocol","provider","actor","rule_sha256","timeout_seconds"}:
        invalid("Invalid operator-installed validation service descriptor")
    if config["protocol"] != PROTOCOL or config["provider"] not in PROVIDERS:
        invalid("Unknown validation service protocol or provider")
    store.validate_name(config["actor"])
    if not isinstance(config["rule_sha256"], str) or not SHA.fullmatch(config["rule_sha256"]):
        invalid("Pin the external validation rule by SHA-256")
    if type(config["timeout_seconds"]) is not int or not 5 <= config["timeout_seconds"] <= 86400:
        invalid("External validation deadlines must be 5 seconds to 24 hours")
    return config


def stage(ctx, job, epoch, prepared):
    from .validators import installed, source_bytes
    report = prepared["report"]
    checks = [s for s in report["plan"].get("checks", []) if s.get("execution") == "async_service"
              and s["id"] not in prepared.get("suspended_checks",[])]
    if not checks or prepared["result"]:
        return 0
    revision = ctx.get("revision", report["revision"])["data"]
    source = ctx.get("source", revision["source"])["data"] if revision.get("source") else {}
    source = {k:source[k] for k in ("repo","repository","number","head_sha","base_sha") if k in source}
    # A PR contribution can be bound after task publication; select the sealed
    # observation for this claim, never a mutable branch or the latest project PR.
    links = ctx.db.execute("SELECT id,data FROM records WHERE project=? AND kind='github_submission' "
                           "AND json_extract(data,'$.claim')=? ORDER BY rowid LIMIT 2",
                           (ctx.project, report["claim"])).fetchall()
    if len(links)>1:
        raise Error("ambiguous_pr_binding","Multiple PR observations claim the same sealed submission.",409)
    if links:
        link = json.loads(links[0]["data"])
        if any(link.get(k) != report[k] for k in ("attempt","revision","manifest")):
            raise Error("pr_subject_mismatch","PR binding differs from this sealed job.",409)
        source = {"binding":links[0]["id"],"head_sha":link["head"],"base_sha":link["base"],
                  "repository_id":link["repository_id"],"head_repository":link["head_repository"],
                  "pr":link["pr"],"pr_id":link["pr_id"]}
    contract = revision["contract"]
    for spec in checks:
        service = spec["service"]
        paths = spec.get("artifacts", [spec["artifact"]])
        files = prepared["files"]
        request = {
            "protocol":PROTOCOL, "id":store.uid(), "instance":ctx.instance, "project":ctx.project, "generation":ctx.generation,
            "job":job, "epoch":epoch, "check_attempt":1, "service":service, "check":spec,
            "subject":{k:report[k] for k in ("revision","claim","attempt","manifest","manifest_sha256",
                                               "input_digest","subject_sha256","plan_sha256","checker_sha256")},
            "files":{p:{k:files[p][k] for k in ("size","sha256")} for p in paths if p in files},
            "source":source, "formats":sorted({o["format"] for o in contract["outputs"] if o["path"] in paths}),
            "environment":contract.get("environment"), "resources":contract.get("resources",{})}
        result = None
        path = installed().get((spec["id"], spec["version"]))
        installed_source = source_bytes(path) if service.get("routing") != "authorized" else None
        if service.get("routing") != "authorized" and (installed_source is None or store.digest(installed_source) != spec["sha256"]):
            result = {"outcome":"infra_error","scope":"validation service registry","reason":"Pinned service unavailable"}
        elif len(request["files"]) != len(paths):
            result = {"outcome":"fail","scope":"contract inputs","reason":"Declared input absent"}
        encoded = store.canonical(request)
        ctx.db.execute("INSERT INTO service_checks(id,project,job,epoch,name,actor,request,digest,result) "
                       "VALUES(?,?,?,?,?,?,?,?,?)", (request["id"],ctx.project,job,epoch,spec["id"],service.get("actor",""),
                       encoded.decode(),store.digest(encoded),json.dumps(result) if result else None))
        dispatch.register(ctx, request)
    # The outer worker lease covers all independent queue and execution attempts plus collection.
    return max((s["service"].get("queue_timeout_seconds",s["service"]["timeout_seconds"]) +
                s["service"]["timeout_seconds"]) * s["service"].get("max_attempts",1) for s in checks) + 20


def can_control(ctx, requester):
    return (not ctx.agent and ctx.role in ACTIONS["validation-cancel"]
            and (ctx.role != "member" or requester == ctx.actor))


def status(ctx, job_record):
    job, epoch = job_record["id"], job_record["starts"]
    available = (can_control(ctx, job_record["requester"]) and job_record["generation"] == ctx.generation
                 and job_record["state"] == "running" and job_record["reason"] == "awaiting_services"
                 and job_record["deadline"] > ctx.now)
    ensure(ctx.db)
    if not ctx.db.execute("SELECT 1 FROM service_checks WHERE project=? AND job=? AND epoch=? LIMIT 1",
                          (ctx.project,job,epoch)).fetchone():
        return []
    from . import service_registry, validation_monitor
    service_registry.ensure(ctx.db)
    rows = ctx.db.execute("""SELECT s.id,s.name,s.actor,s.run,s.progress,s.log,s.digest,
        json_extract(s.result,'$.outcome') AS outcome,json_extract(s.result,'$.reason') AS reason,
        json_extract(s.request,'$.check.required') AS required,d.try_no AS attempt,d.deadline,json_extract(s.request,'$.check.service.max_attempts') AS max_attempts,
        d.assigned_at,d.updated AS last_activity,d.service_id,d.resource_json, """ + validation_monitor.STATE + """ AS state
        FROM service_checks s LEFT JOIN service_dispatch d ON d.request_id=s.id
        JOIN verifier_jobs j ON j.id=s.job AND j.project=s.project """ + validation_monitor.STATE_JOINS +
        " WHERE s.project=:project AND s.job=:job AND s.epoch=:epoch ORDER BY s.name",
        {"now":ctx.now,"project":ctx.project,"job":job,"epoch":epoch})
    history = {}
    previous = ctx.db.execute("""SELECT name,request_id,json_extract(details,'$.try_no') AS attempt,
        json_extract(details,'$.ended_at') AS ended_at,json_extract(details,'$.reason') AS reason,
        json_extract(details,'$.actor') AS actor,json_extract(details,'$.run') AS run
        FROM service_attempt_history WHERE project=? AND job=? AND json_extract(details,'$.epoch')=?
        ORDER BY rowid""",(ctx.project,job,epoch))
    for prior in previous:
        history.setdefault(prior["name"],[]).append(dict(prior))
    checks = []
    for row in rows:
        item = dict(row)
        item["assigned_resources"] = json.loads(item.pop("resource_json") or "{}")
        item["reserved"] = item["assigned_resources"] if item["state"] == "running" else {}
        maximum = item.pop("max_attempts") or 1
        item["cancel_available"] = available and not item["outcome"]
        item["retry_available"] = available and item["outcome"] == "infra_error" and (item["attempt"] or 1) < maximum
        item["history"] = history.get(row["name"],[])
        item["events"] = dispatch.events(ctx,row["id"])
        checks.append(item)
    return checks


def _scope(ctx, row):
    from . import jobs
    job = jobs._job(ctx,row["job"])
    request = json.loads(row["request"])
    if (request.get("instance",ctx.instance) != ctx.instance or request["project"] != ctx.project
            or request["generation"] != ctx.generation or job["generation"] != ctx.generation
            or job["state"] != "running" or row["epoch"] != job["starts"]
            or job["deadline"] <= ctx.now or row["result"] is not None):
        raise Error("stale_validation","This service execution has ended, expired or been cancelled.",409)
    clock = ctx.db.execute("SELECT deadline FROM service_dispatch WHERE request_id=?", (row["id"],)).fetchone()
    if (clock and clock[0] <= ctx.now) or (request.get("assignment") and not dispatch.current(ctx,request["assignment"])):
        raise Error("stale_validation","This check deadline or service authorization has ended.",409)
    binding = request.get("assignment")
    if row["run"] and not binding and dispatch.legacy_grants(ctx,row["actor"],request["service"]["provider"]) is not None:
        raise Error("stale_validation","The service is now managed. Recheck under its current grant.",409)
    if not jobs._requester(ctx.db, {"generation":ctx.generation,"instance":ctx.instance,"community":ctx.community}, job):
        raise Error("stale_validation","The requester no longer has authority.",409)
    from .verification import is_suspended, check_suspended
    if is_suspended(ctx,request["subject"]["checker_sha256"]) or check_suspended(ctx,request["check"]):
        raise Error("stale_validation","The frozen validator or plan was suspended.",409)
    manifest = ctx.get("manifest",request["subject"]["manifest"])["data"]
    if manifest.get("withdrawn"):
        raise Error("evidence_unavailable","Materials were withdrawn.",409)
    return request, manifest


def take(ctx,run,provider):
    grants = [g for g in dispatch.authorized(ctx,ctx.actor) if g["kind"] == provider]
    legacy = dispatch.legacy_grants(ctx,ctx.actor,provider)
    identities = grants or ([admission.fixed_identity(ctx.actor,provider)] if legacy is None else [])
    repeat_empty_poll = bool(identities)
    for grant in identities:
        if not admission.poll(ctx,grant):
            repeat_empty_poll = False  # First contact, reconnect or a changed credential/grant.
    prior = ctx.db.execute("""SELECT s.* FROM service_checks s JOIN verifier_jobs j ON j.id=s.job
        WHERE s.project=? AND s.actor=? AND s.run=? AND s.result IS NULL AND s.epoch=j.starts
        AND j.generation=? AND j.state='running' AND json_extract(s.request,'$.service.provider')=?""",
        (ctx.project,ctx.actor,run,ctx.generation,provider)).fetchall()
    for row in prior:
        try:
            request,_ = _scope(ctx,row)
        except Error as exc:
            if exc.code not in ("stale_validation","evidence_unavailable"):
                raise
            continue
        return {"request":request,"request_sha256":row["digest"]}
    rows = ctx.db.execute("""SELECT s.*,d.request_id AS dispatch_id,j.created AS queued_at,j.deadline AS job_deadline
        FROM service_checks s JOIN verifier_jobs j ON j.id=s.job LEFT JOIN service_dispatch d ON d.request_id=s.id
        LEFT JOIN records rev ON rev.id=json_extract(s.request,'$.subject.revision') AND rev.project=s.project
        WHERE s.project=? AND s.run IS NULL AND s.result IS NULL
        AND s.epoch=j.starts AND j.generation=? AND j.state='running' AND j.deadline>?
        AND (d.deadline IS NULL OR d.deadline>?)
        AND ((s.actor=? AND json_extract(s.request,'$.service.provider')=?) OR s.actor='')
        ORDER BY j.created - coalesce(json_extract(rev.data,'$.contract.priority'),0)
              - 5*coalesce(json_extract(s.request,'$.check.required'),1),j.created,s.rowid""",
        (ctx.project,ctx.generation,ctx.now,ctx.now,ctx.actor,provider))
    waiting = {}
    reservations = {}
    for row in rows:
        # Even without a grant, examining a candidate can register a fair turn
        # or end a stale check. Keep the ordinary audit trail in those cases.
        repeat_empty_poll = False
        request = json.loads(row["request"])
        if row["dispatch_id"] is None:
            # An unclaimed check staged before per-check scheduling has only its
            # outer job deadline. Preserve that lease while admitting it to the ledger.
            ctx.db.execute("""INSERT INTO service_dispatch(request_id,try_no,created,deadline,updated,resource_json)
                VALUES(?,?,?,?,?,'{}')""",(row["id"],request.get("check_attempt",1),row["queued_at"],
                                           row["job_deadline"],ctx.now))
        service = request["service"]
        pool = grants if service.get("routing") == "authorized" else legacy
        grant = amounts = None
        if pool is not None:
            service = dispatch.requirements(ctx, request)
            for option in pool:
                amounts = dispatch.matching_rule(option,request["check"],service)
                if amounts is None:
                    continue
                if option["id"] not in waiting:
                    admission.note_waiter(ctx,option,row["id"],amounts)
                    waiting[option["id"]] = amounts
                    reservations[option["id"]] = dispatch.reservations(ctx,option["id"])
                active = reservations[option["id"]]
                first = waiting[option["id"]]
                if amounts is not first and admission.would_delay(active,option,first,amounts):
                    continue
                if (not admission.capacity_reason(active,ctx.project,option,amounts)
                        and not admission.earlier_turn(ctx,option,active,amounts)):
                    grant = option
                    break
            if grant is None:
                continue
        try:
            _scope(ctx,row)
        except Error as exc:
            if exc.code not in ("stale_validation","evidence_unavailable"):
                raise
            dispatch.terminal(ctx,row["id"],exc.code)
            continue
        if grant:
            admission.consume(ctx,grant)
        return dispatch.bind(ctx,row,request,run,grant,amounts)
    ctx.repeat_empty_validation_poll = repeat_empty_poll
    return {"request":None}


def check_replayed_admission(ctx, response):
    request = response.get("request")
    if request:
        row = ctx.db.execute("SELECT * FROM service_checks WHERE id=? AND project=? AND actor=? AND digest=?",
            (request["id"],ctx.project,ctx.actor,response["request_sha256"])).fetchone()
        if row is None:
            raise Error("stale_validation","This admission has been superseded.",409)
        _scope(ctx,row)


def control(ctx,action,body):
    from . import jobs
    job = jobs._job(ctx,body.get("job"))
    if not can_control(ctx, job["requester"]):
        raise Error("forbidden","This job belongs to another requester.",403)
    row = ctx.db.execute(dispatch.DETAIL + " WHERE s.id=? AND s.job=? AND s.project=? AND s.epoch=?",
                         (body.get("id"),job["id"],ctx.project,job["starts"])).fetchone()
    if (not row or job["state"] != "running" or job["generation"] != ctx.generation
            or job["reason"] != "awaiting_services" or job["deadline"] <= ctx.now):
        raise Error("stale_validation","Select a check from the active job epoch.",409)
    request = json.loads(row["request"])
    if action == "validation-cancel":
        if row["result"] is not None:
            raise Error("stale_validation","This check has already finished.",409)
        dispatch.terminal(ctx,row["id"],"check_cancelled")
    else:
        if (not row["result"] or json.loads(row["result"])["outcome"] != "infra_error"
                or row["try_no"] >= request["check"]["service"].get("max_attempts",1)):
            raise Error("retry_unavailable","Retry requires an infrastructure error and a remaining attempt.",409)
        dispatch.retry(ctx,row,request,"operator_retry")
    ctx.audit(action,row["id"],{"job":job["id"],"attempt":row["try_no"]})
    return jobs._public(ctx,job)


def validate_report(report, expected_rule):
    allowed = {"outcome","reason","scope","limitations","artifacts","environment","measurements","rule_sha256"}
    if (not isinstance(report,dict) or set(report)-allowed or len(store.canonical(report))>16384
            or report.get("outcome") not in ("pass","fail","inconclusive","infra_error","skipped")
            or any(not isinstance(report.get(k),str) or not report[k].strip() for k in ("reason","scope","limitations"))
            or report.get("rule_sha256") != expected_rule):
        invalid("Supply a bounded service report with the frozen rule digest, outcome, reason, scope and limits")
    artifacts = report.get("artifacts",{})
    if not isinstance(artifacts,dict) or len(artifacts)>32 or any(
            not isinstance(v,str) or not SHA.fullmatch(v) or len(k)>160 for k,v in artifacts.items()):
        invalid("Result artifact references require names and SHA-256 digests")


def handle(ctx, action, body):
    ensure(ctx.db)
    if action in ("validation-monitor","validation-diagnostic"):
        from . import validation_monitor
        return validation_monitor.page(ctx,body) if action == "validation-monitor" else validation_monitor.detail(ctx,body)
    if action == "validation-services":
        from . import validators
        services = []
        for (name,version),path in validators.installed().items():
            if not path.name.endswith(".async.json"):
                continue
            source = validators.source_bytes(path)
            if source is None:
                continue
            desc = validators.scoped_descriptor(ctx,(name,version),source)
            if desc is None:
                continue
            managed = dispatch.legacy_grants(ctx,desc["actor"],desc["provider"])
            binding = managed[0] if managed else admission.fixed_identity(desc["actor"],desc["provider"])
            poll = admission.contact(ctx,binding)
            pending = dispatch.eligible_queue(ctx,desc["actor"],desc["provider"],
                                              grant=managed[0] if managed else None, fixed_rule=(name,version))
            services.append({"id":name,"version":version,**desc,"last_poll":poll,
                             "pending":pending})
        for grant in dispatch.authorized(ctx):
            poll = admission.contact(ctx,grant)
            stats = usage(ctx,grant["id"])
            services.append({"id":grant["id"],"version":grant["version"],"provider":grant["kind"],
                "actor":grant["actor"],"rules":grant["rules"],"routing":"authorized","protocol":PROTOCOL,
                "capacity":grant["project_capacity"],"last_poll":poll,"usage":stats,
                "pending":stats["eligible_queue"]})
        return {"services":services,"observed_at":ctx.now}
    if action == "my-validation":
        from .jobs import _public
        from .member_feedback import owned_claim
        from .workflow import integer, string
        claim = owned_claim(ctx,string(body,"claim",128))
        limit = integer(body,"limit",10,1,25)
        before = 2**63 - 1
        if "cursor" in body:
            prior = ctx.db.execute("SELECT rowid FROM verifier_jobs WHERE id=? AND claim=? AND project=?",
                                   (string(body,"cursor",128),claim["id"],ctx.project)).fetchone()
            if not prior:
                invalid("Unknown cursor for this submission")
            before = prior[0]
        rows = ctx.db.execute("SELECT * FROM verifier_jobs WHERE project=? AND claim=? AND rowid<? "
                              "ORDER BY rowid DESC LIMIT ?",(ctx.project, claim["id"], before, limit+1)).fetchall()
        return {"jobs":[_public(ctx,r) for r in rows[:limit]],"next_cursor":rows[limit-1]["id"] if len(rows)>limit else None}
    if action in ("validation-cancel","validation-retry"):
        return control(ctx, action, body)
    run = body.get("run")
    if not isinstance(run,str) or not re.fullmatch(r"[A-Za-z0-9_.:/%-]{1,256}",run):
        invalid("Supply the immutable pipeline run identifier")
    if action == "validation-take":
        if set(body) != {"run","provider"} or body["provider"] not in PROVIDERS:
            invalid("Supply a configured provider")
        ctx.db.execute("INSERT INTO service_pulses VALUES(?,?,?,?,?) ON CONFLICT(project,actor,provider) "
                       "DO UPDATE SET generation=excluded.generation,last_poll=excluded.last_poll",
                       (ctx.project,ctx.actor,body["provider"],ctx.generation,ctx.now))
        return take(ctx,run,body["provider"])
    if not isinstance(body.get("id"),str) or not re.fullmatch("[0-9a-f]{32}",body["id"]):
        invalid("Supply the assigned service request identifier")
    row = ctx.db.execute("SELECT * FROM service_checks WHERE project=? AND actor=? AND id=? AND run=?",
                         (ctx.project,ctx.actor,body.get("id"),run)).fetchone()
    if not row:
        raise Error("unknown_validation","No matching service execution.",404)
    if body.get("request_sha256") != row["digest"]:
        raise Error("subject_mismatch","Receipt must bind the exact service request.",409)
    request, manifest = _scope(ctx,row)
    if action == "validation-file":
        name = body.get("path")
        if not isinstance(name,str) or name not in request["files"]:
            raise Error("file_not_granted","File outside this fixed check.",403)
        raw = entry_bytes(manifest["files"][name])
        if store.digest(raw) != request["files"][name]["sha256"]:
            raise Error("evidence_corrupt","File checksum differs.",409)
        return {"path":name,"base64":base64.b64encode(raw).decode(),"sha256":store.digest(raw)}
    if action == "validation-progress":
        percent, log = body.get("percent"), body.get("log","")
        if type(percent) is not int or not row["progress"] <= percent <= 100 or not isinstance(log,str) or len(log)>2048:
            invalid("Supply monotonic progress and a diagnostic excerpt up to 2048 characters")
        dispatch.progress(ctx,row,percent,log)
        return {"id":row["id"],"progress":percent}
    report = body.get("result")
    validate_report(report, request["service"]["rule_sha256"])
    result = {**report,"execution_record":{"request":row["id"],"request_sha256":row["digest"],
              "actor":ctx.actor,"provider":request["service"]["provider"],"run":run,"epoch":row["epoch"],
              "received":ctx.now,"log":row["log"]}}
    if request.get("assignment"):
        result["execution_record"]["assignment"] = request["assignment"]
    if "artifacts" in result:
        result["output_artifacts"] = result.pop("artifacts")
    ctx.db.execute("UPDATE service_checks SET result=?,progress=100 WHERE id=?", (store.canonical(result).decode(),row["id"]))
    ctx.db.execute("UPDATE service_dispatch SET updated=? WHERE request_id=?", (ctx.now,row["id"]))
    return {"id":row["id"],"outcome":result["outcome"]}


def export(ctx):
    ensure(ctx.db)
    return {"attempt_history":[json.loads(r[0]) for r in ctx.db.execute(
            "SELECT details FROM service_attempt_history WHERE project=? ORDER BY rowid",(ctx.project,))],
            "executions":[{**dict(r),"events":dispatch.events(ctx,r["id"]),"request":json.loads(r["request"]),
                           "result":json.loads(r["result"]) if r["result"] else None}
                          for r in ctx.db.execute("SELECT * FROM service_checks WHERE project=? ORDER BY rowid",(ctx.project,))]}


def erase_project(db, project):
    ensure(db)
    db.execute("DELETE FROM service_progress WHERE request_id IN (SELECT id FROM service_checks WHERE project=?)",(project,))
    db.execute("DELETE FROM service_dispatch WHERE request_id IN (SELECT id FROM service_checks WHERE project=?)",(project,))
    db.execute("DELETE FROM service_attempt_history WHERE project=?",(project,))
    for table in ("validation_wait_turns","validation_contacts","service_pulses"):
        db.execute("DELETE FROM "+table+" WHERE project=?",(project,))
    db.execute("DELETE FROM service_checks WHERE project=?",(project,))


def verify_receipts(payload,index):
    """Cross-check the report, service ledger and exact material pointers even offline."""
    from .exchange import insist
    items = payload.get("modules",{}).get("async_validation",{}).get("executions",[])
    ledger = {row["id"]:row for row in items}
    insist(len(ledger)==len(items),"Duplicate service execution")
    history = payload.get("modules",{}).get("async_validation",{}).get("attempt_history",[])
    previous = set()
    active = {(r["job"],r["epoch"],r["name"]):r for r in items}
    for attempt in history:
        req = json.loads(attempt["request"])
        key = (attempt["job"],attempt["epoch"],attempt["name"])
        final = active.get(key)
        insist(final and attempt["id"]==req["id"] and req["id"] not in previous and req["id"] not in ledger
               and attempt["digest"]==store.digest(store.canonical(req))
               and req["project"]==payload["project"]==attempt["project"] and req["job"]==attempt["job"]
               and req["check"]==final["request"]["check"] and req["subject"]==final["request"]["subject"]
               and req["epoch"]==attempt["epoch"] and req["generation"]==final["request"]["generation"]
               and 1<=attempt["try_no"]==req["check_attempt"]<final["request"]["check_attempt"],
               "Previous service attempt differs from its job or frozen input")
        previous.add(req["id"])
    for row in index.values():
        if row["kind"] != "report":
            continue
        data = row["data"]
        specs = {c["id"]:c for c in data["plan"].get("checks",[]) if isinstance(c,dict)}
        for check in data["checks"]:
            if check.get("execution") != "async_service":
                continue
            execution = check.get("execution_record")
            if not execution and check["outcome"] in ("infra_error","fail"):
                continue  # Controller can diagnose missing local inputs or an uninstalled rule.
            if not execution and check["outcome"] == "skipped":
                if check.get("reason") == "checker_suspended":
                    continue
                insist(not check["required"] and any(entry["job"] == data["job"] and entry["epoch"] == data["epoch"]
                    and entry["name"] == check["id"] and entry["result"] and entry["result"].get("outcome") == "skipped"
                    and entry["request"]["check"] == specs.get(check["id"])
                    for entry in items),"Missing optional scheduling disposition")
                continue
            external = ledger.get(execution["request"]) if execution else None
            insist(external is not None,"External report missing its service execution")
            req = external["request"]
            service = req["service"]
            frozen = req["check"]["service"]
            if frozen.get("routing") == "authorized" or "assignment" in req:
                assignment = req.get("assignment") or {}
                insist(service == {**frozen,"actor":assignment.get("actor"),"provider":assignment.get("provider")}
                       and isinstance(assignment.get("id"),str) and type(assignment.get("grant_revision")) is int
                       and type(assignment.get("service_revision")) is int,"Invalid service assignment")
                if "rule" in assignment:
                    registered = assignment["rule"]
                    insist((registered["id"],registered["version"],registered["rule_sha256"]) ==
                           (check["id"],check["version"],service["rule_sha256"]) and assignment.get("version")
                           and assignment.get("protocol") == PROTOCOL and execution.get("assignment") == assignment,
                           "Execution service, rule or environment differs from the admitted snapshot")
            else:
                insist(service == frozen,"Service differs from frozen descriptor")
            insist(store.digest(store.canonical(req))==execution["request_sha256"]==external["digest"]
                   and req["id"]==external["id"] and req["job"]==data["job"]==external["job"]
                   and req["epoch"]==external["epoch"]==data["epoch"] and req["project"]==payload["project"]
                   and req.get("instance",payload["instance"])==payload["instance"] and req["generation"]==data["generation"]
                   and all(req["subject"][k]==data[k] for k in ("revision","claim","attempt","manifest","manifest_sha256",
                                                                 "subject_sha256","input_digest","plan_sha256","checker_sha256"))
                   and check["rule_sha256"]==service["rule_sha256"]
                   and frozen==check["service"] and service["actor"]==execution["actor"]==external["actor"]
                   and service["provider"]==execution["provider"] and execution["run"]==external["run"]
                   and all(check.get(k)==v for k,v in req["check"].items())
                   and all(check.get(k)==v for k,v in external["result"].items()),
                   "External validation receipt differs from its frozen request or report")
            manifest = index[data["manifest"]]["data"]
            if not manifest.get("withdrawn"):
                insist(all(all(meta[k]==manifest["files"][name][k] for k in ("sha256","size"))
                           for name,meta in req["files"].items()),"External input file digest differs")
