"""Project-scoped research PR admission. GitHub owns final branch protection and merge."""
import hashlib
import json
import re
from urllib.parse import quote

from . import integration, store
from .artifacts import entry_bytes

ACTIONS = {"github-member-map": ("admin",), "github-merge-handoff": ("integrator",), "github-my-pr": ("member",), "github-merge-readiness": ("integrator", "lead")}
READS = {"github-my-pr", "github-merge-readiness"}
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,127}\Z")
ATTEMPT = re.compile(r"^AI4SCI-Attempt: ([a-f0-9]{32})\r?$", re.M)
MAX_AGE = 120


def stop(reason, message):
    raise store.Error(reason, message, 409)


def policy(value, outputs):
    from . import github
    from .contracts import require
    require(isinstance(value, dict) and set(value)-{"auto_self_check", "merge_mode"} == {"repository", "repository_id", "base_branch",
            "head_prefix", "allow_forks", "required_checks", "merge"}, "Invalid GitHub research PR policy")
    require(value.get("merge_mode","maintainer") in ("maintainer","service_queue"),
            "Choose maintainer or service_queue merge mode")
    require(type(value.get("auto_self_check",False)) is bool, "auto_self_check must be a boolean")
    require(isinstance(value["repository"], str) and github.SLUG.fullmatch(value["repository"])
            and type(value["repository_id"]) is int and 0 < value["repository_id"] < 2**63,
            "Specify repository slug and numeric GitHub repository ID")
    for name in ("base_branch", "head_prefix"):
        ref = value[name]
        require(isinstance(ref, str) and BRANCH.fullmatch(ref) and ".." not in ref and "//" not in ref,
                "Invalid GitHub branch or branch prefix")
    checks = value["required_checks"]
    require(isinstance(checks, list) and len(checks) <= 16 and all(isinstance(c,dict)
            and set(c) == {"name","app_id"} and isinstance(c["name"],str) and 0 < len(c["name"]) <= 128
            and type(c["app_id"]) is int and 0 < c["app_id"] < 2**63 for c in checks)
            and len({(c["name"],c["app_id"]) for c in checks}) == len(checks), "Pin each required check name and App ID")
    require(not any(c["name"] == "AI4SCI research admission" for c in checks),
            "Configure the queue admission check on the branch; select independent research checks here")
    require(type(value["allow_forks"]) is bool and value["merge"] == "protected_merge_commit",
            "Use a protected branch and an ordinary merge commit")
    require(not any(p["path"].startswith((".git/", ".github/")) for p in outputs),
            "Research PRs cannot change repository governance or workflow files")


def validate_project(ctx, spec):
    if not spec:
        return
    from .github_connections import admitted
    if not any(not r.get("repo") or r["repo"].lower()==spec["repository"].lower()
               for r in admitted(ctx,spec["repository_id"])):
        stop("github_scope", "Configure the project installation for this repository before publishing")


def tree_files(api, commit, paths, *, info=None):
    """Use the base installation only. Reject partial trees, symlinks and submodules."""
    from . import github
    if info is None:
        info = api.repo("/git/commits/" + commit)
    tree = info["tree"]["sha"]
    if info["sha"] != commit or not github.SHA.fullmatch(tree):
        stop("github_tree_mismatch", "Unexpected immutable commit or tree")
    result = api.repo("/git/trees/" + tree + "?recursive=1")
    if result.get("sha") != tree or result.get("truncated") is not False:
        stop("github_tree_incomplete", "The entire immutable tree could not be verified")
    entries = {e["path"]:e["sha"] for e in result["tree"] if e["path"] in paths and e["type"] == "blob"
               and e["mode"] in ("100644","100755") and github.SHA.fullmatch(e["sha"])}
    if set(entries) != set(paths):
        stop("github_material_unavailable", "Expected regular files at the fixed Git commit")
    return entries, [p["sha"] for p in info["parents"]]


def enrich(api, cfg, snapshot):
    """Outside the DB lock; bracket the mutable PR-files API by authoritative PR reads."""
    from . import github
    from .contracts import artifact_path
    pr = snapshot
    count = pr["changed_files"]
    if type(count) is not int or not 0 < count <= 100:
        return {"unavailable": "unsupported_change_count"}
    files = api.repo(f"/pulls/{pr['number']}/files?per_page=100")
    if len(files) != count or any(f.get("status") not in ("added", "modified")
        or not artifact_path(f.get("filename")) for f in files):
        return {"unavailable":"only_declared_added_or_modified_files"}
    expected = {f["filename"]:f["sha"] for f in files}
    if len(expected) != count:
        return {"unavailable":"ambiguous_changed_paths"}
    head, _ = tree_files(api, pr["head_sha"], expected)
    if head != expected:
        return {"unavailable":"changed_files_differ_from_head"}
    facts = {"blobs":head}
    if pr["merged"] and isinstance(pr["merge_commit_sha"],str) and github.SHA.fullmatch(pr["merge_commit_sha"]):
        merged, parents = tree_files(api, pr["merge_commit_sha"], expected)
        facts.update(merged_blobs=merged, merge_parents=parents)
    elif pr["state"] == "open":
        runs = api.repo(f"/commits/{pr['head_sha']}/check-runs?filter=latest&per_page=100")
        if runs["total_count"] != len(runs["check_runs"]) or len(runs["check_runs"]) > 100:
            return {"unavailable":"incomplete_check_runs"}
        facts["checks"] = [{"app_id":r["app"]["id"], "name":r["name"], "id":r["id"], "status":r["status"],
                             "conclusion":r["conclusion"]} for r in runs["check_runs"] if r["head_sha"] == pr["head_sha"]]
        branch = api.repo("/branches/" + quote(pr["base_ref"], safe=""))
        facts["protected"] = (branch["name"] == pr["base_ref"] and branch.get("protected") is True
                              and branch["commit"]["sha"] == pr["base_sha"])
    if github.observe(api, cfg, "pr", pr["number"]) != snapshot:
        stop("github_pr_changed", "PR changed while reading evidence; repeat reconciliation")
    return facts


def latest(ctx, kind, key, value):
    row = ctx.db.execute("SELECT id FROM records WHERE project=? AND kind=? AND json_extract(data,?)=? ORDER BY rowid DESC LIMIT 1",
                         (ctx.project, kind, "$."+key, value)).fetchone()
    return ctx.get(kind, row["id"]) if row else None


def responsible_member_active(ctx, owner):
    return ctx.db.execute("""SELECT 1 FROM auth.members WHERE project=? AND actor=? AND agent=0
        AND role='member' AND token_hash IS NOT NULL AND generation=? AND expires>?""",
                          (ctx.project, owner, ctx.generation, ctx.now)).fetchone() is not None


def retire_inactive_member_links(ctx):
    # Append a new mapping version before a later grant can make an old PR
    # eligible again. The previous mapping stays attached to sealed submissions.
    rows = ctx.db.execute("""SELECT id, json_extract(data,'$.member') AS member FROM records
        WHERE rowid IN (SELECT max(rowid) FROM records WHERE project=? AND kind='github_identity'
            GROUP BY json_extract(data,'$.member'))
        AND json_extract(data,'$.generation')=? AND json_extract(data,'$.user_id') IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM auth.members m WHERE m.project=? AND m.actor=json_extract(records.data,'$.member')
            AND m.role='member' AND m.agent=0 AND m.token_hash IS NOT NULL AND m.generation=? AND m.expires>?)""",
                          (ctx.project, ctx.generation, ctx.project, ctx.generation, ctx.now)).fetchall()
    for row in rows:
        ctx.put("github_identity", {"member": row["member"], "user_id": None, "generation": ctx.generation,
                "previous": row["id"], "reason": "responsible_member_inactive"})


def member_authority_reasons(ctx, binding):
    reasons = []
    if not responsible_member_active(ctx, binding["owner"]):
        reasons.append("responsible_member_inactive")
    identity = latest(ctx, "github_identity", "member", binding["owner"])
    if not identity or identity["id"] != binding["data"]["mapping"] or identity["data"]["generation"] != ctx.generation:
        reasons.append("identity_reauthorization_needed")
    return reasons


def map_member(ctx, body):
    from . import github
    owner = body.get("member")
    user = body.get("user_id")
    if not isinstance(owner,str) or not ctx.db.execute("SELECT 1 FROM auth.members WHERE project=? AND actor=? "
            "AND role='member' AND agent=0", (ctx.project,owner)).fetchone():
        raise store.Error("invalid_member", "Select a project member")
    if user is not None:
        if not responsible_member_active(ctx, owner):
            raise store.Error("invalid_member", "Link an active project member.", 409)
        github.positive(user, "user_id")
        # An account can represent one current responsible member in this project.
        other = latest(ctx, "github_identity", "user_id", user)
        if other and other["data"]["member"] != owner:
            active = latest(ctx, "github_identity", "member", other["data"]["member"])
            if other["id"] == active["id"] and active["data"]["generation"] == ctx.generation:
                stop("github_identity_in_use", "Revoke the previous member mapping first")
    prior = latest(ctx, "github_identity", "member", owner)
    if body.get("previous") != (prior and prior["id"]):
        stop("github_identity_changed", "Reload the previous mapping before changing it")
    row = ctx.put("github_identity", {"member":owner,"user_id":user,"generation":ctx.generation,"previous":body.get("previous")})
    return {"mapping":row["id"],"member":owner,"user_id":user}


def observation(ctx, repo, number):
    row = ctx.db.execute("SELECT snapshot,checked FROM github_objects WHERE project=? AND repo=? AND kind='pr' AND number=?",
                         (ctx.project,repo,number)).fetchone()
    if not row:
        return {},0
    from .github_connections import fresh
    snapshot=json.loads(row["snapshot"])
    pending = ctx.db.execute("SELECT 1 FROM github_inbox WHERE project=? AND repo=? AND installation=? "
                             "AND kind='pr' AND number=? AND state IN ('pending','failed') LIMIT 1",
                             (ctx.project,repo,snapshot.get("installation"),number)).fetchone()
    return snapshot, row["checked"] if not pending and fresh(ctx,repo,snapshot) else 0


def blob_id(raw):
    """GitHub's SHA-1 Git object ID, alongside the platform manifest's SHA-256."""
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def pr_binding(ctx, repo, installation, pr_id):
    row=ctx.db.execute("""SELECT id FROM records WHERE project=? AND kind='github_submission'
        AND json_extract(data,'$.repository_id')=? AND json_extract(data,'$.installation')=?
        AND json_extract(data,'$.pr_id')=? ORDER BY rowid DESC LIMIT 1""",
        (ctx.project,repo,installation,pr_id)).fetchone()
    return ctx.get("github_submission",row["id"]) if row else None


def bind(ctx, body, mode, claim, revision, manifest):
    from . import github
    spec = revision["data"].get("contract",{}).get("github")
    ref = body.get("github_pr")
    if not spec and ref is None:
        return {}
    if not spec or mode != "submit" or not isinstance(ref,dict) or set(ref) != {"number","head","base"}:
        stop("github_pr_binding", "Supply the leased task PR number, head and base for a GitHub contract")
    number = github.positive(ref["number"],"pr")
    pr, checked = observation(ctx, spec["repository_id"], number)
    facts = pr.get("research",{})
    identity = latest(ctx,"github_identity","member",ctx.owner)
    if not checked or not 0 <= ctx.now-checked <= MAX_AGE or "blobs" not in facts:
        stop("github_refresh_needed", "Sync the PR and inspect changed-file and head observations")
    if not identity or identity["data"]["generation"] != ctx.generation or not identity["data"]["user_id"] or pr["author_id"] != identity["data"]["user_id"]:
        stop("github_identity_mismatch","The PR author must match the operator-verified responsible member")
    if (ref["head"] != pr["head_sha"] or ref["base"] != pr["base_sha"] or pr["state"] != "open" or pr["merged"]
        or pr["attempt_markers"] != [body["attempt"]] or pr["repo"] != spec["repository"]
        or pr["base_ref"] != spec["base_branch"] or not (pr.get("head_ref") or "").startswith(spec["head_prefix"])
        or (pr["head_repo_id"] != spec["repository_id"] and not spec["allow_forks"])):
        stop("github_pr_binding", "Check PR marker, repository, branch, state and fixed head/base")
    validate_project(ctx, spec)
    entries = ctx.get("manifest", manifest)["data"]["files"]
    allowed = {item["path"] for item in revision["data"]["contract"]["outputs"]}
    if set(entries) != set(facts["blobs"]) or not set(entries) <= allowed:
        stop("github_material_mismatch","Submit the exact set of changed, declared deliverables")
    for name, entry in entries.items():
        raw = entry_bytes(entry)
        if blob_id(raw) != facts["blobs"][name]:
            stop("github_material_mismatch","File bytes differ at " + name)
    previous = pr_binding(ctx,pr["base_repo_id"],pr["installation"],pr["id"])
    old_head = ctx.db.execute("SELECT 1 FROM records WHERE project=? AND kind='github_submission' AND "
        "json_extract(data,'$.repository_id')=? AND json_extract(data,'$.pr_id')=? AND json_extract(data,'$.head')=?", (ctx.project,spec["repository_id"],pr["id"],ref["head"])).fetchone()
    if old_head or (previous and (previous["owner"] != ctx.owner or previous["data"]["task"] != revision["data"]["task"])):
        stop("github_duplicate_submission","PR version already sealed or PR belongs to another task or member")
    data = {"claim":claim,"manifest":manifest,"revision":revision["id"],"task":revision["data"]["task"],
            "attempt":body["attempt"],"pr_id":pr["id"],"pr":number,"repository_id":spec["repository_id"],
            "head":ref["head"],"base":ref["base"],"head_repository":pr["head_repo_id"],"author_id":pr["author_id"],
            "mapping":identity["id"],"installation":pr["installation"],"blobs":facts["blobs"],
            "observed_at":checked,"previous":previous and previous["id"]}
    if spec.get("auto_self_check"):
        from . import jobs
        try:
            job = jobs.handle(ctx,"check-queue",{"claim":claim})["job"]
            data["auto_check"] = {"state":"queued","job":job,"provenance":"author_self_check"}
        except store.Error as exc:
            if exc.code != "budget_exhausted":
                raise
            data["auto_check"] = {"state":"deferred","reason":exc.code,"provenance":"author_self_check"}
    return {"github_submission":ctx.put("github_submission",data)["id"],
            **({"auto_check":data["auto_check"]} if "auto_check" in data else {})}


def readiness(ctx, claim, science=None):
    binding = latest(ctx,"github_submission","claim",claim["id"])
    if not binding:
        return {"binding":None,"claim":claim["id"],"ready":False,"reasons":["not_a_research_pr"]}
    d = binding["data"]
    spec = ctx.get("revision",d["revision"])["data"]["contract"]["github"]
    pr, checked = observation(ctx,d["repository_id"],d["pr"])
    facts = pr.get("research",{})
    if science is None:
        science = integration.current_state(ctx,claim)
    reasons = []
    from .github_connections import admitted
    if not admitted(ctx,d["repository_id"],d["installation"]):
        reasons.append("installation_inactive")
    reasons.extend(member_authority_reasons(ctx, binding))
    if not pr.get("merged") and (pr.get("attempt_markers") != [d["attempt"]]
            or not (pr.get("head_ref") or "").startswith(spec["head_prefix"])):
        reasons.append("pr_contract_changed")
    if not checked or not 0 <= ctx.now-checked <= MAX_AGE:
        reasons.append("sync_needed")
    if (pr.get("id"),pr.get("head_sha"),pr.get("head_repo_id"),pr.get("author_id"),pr.get("base_ref")) != (
            d["pr_id"], d["head"], d["head_repository"], d["author_id"], spec["base_branch"]):
        reasons.append("pr_subject_changed")
    if pr.get("base_sha") != d["base"] and not pr.get("merged"):
        reasons.append("base_changed")
    if pr.get("state") != "open" or pr.get("draft") is not False or pr.get("merged"):
        reasons.append("pr_not_open_for_merge")
    if not facts.get("protected") or pr.get("mergeable") is not True or pr.get("mergeable_state") != "clean":
        reasons.append("repository_rules_pending")
    if facts.get("blobs") != d["blobs"]:
        reasons.append("material_changed")
    for c in spec["required_checks"]:
        checks = [r for r in facts.get("checks",[]) if (r["app_id"],r["name"]) == (c["app_id"],c["name"])]
        if (len(checks) != 1 or type(checks[0]["id"]) is not int or checks[0]["id"] <= 0
                or checks[0]["status"] != "completed" or checks[0]["conclusion"] != "success"):
            reasons.append("check_required: "+c["name"])
    if science["adoption"] != "adopted" or science["needs_review"]:
        reasons.append("expert_adoption_needed")
    receipt = latest(ctx,"github_merge_receipt","binding",binding["id"])
    release = receipt and receipt["data"]
    approval = release and release.get("handoff")
    approved_decision = ctx.get("github_merge_handoff",approval)["data"]["decision"] if approval else None
    merge_needs_review = bool(pr.get("merged") and (not release or release["result"] != "materials_matched"
        or release.get("member_authority_unconfirmed") or not approval
        or approved_decision != science["decision"] or science["adoption"] != "adopted"
        or science["needs_review"]))
    auto_check = d.get("auto_check")
    if auto_check and auto_check.get("job"):
        from . import jobs
        auto_check = {**auto_check, **jobs.handle(ctx,"check-status",{"job":auto_check["job"]})}
    return {**({"auto_check":auto_check} if auto_check else {}),
            "binding":binding["id"],"claim":claim["id"],"pr":d["pr"],"head":d["head"],"base":d["base"],
            "observed_at":checked,"current_head":pr.get("head_sha"),"current_base":pr.get("base_sha"),
            "ready":not reasons,"reasons":reasons,"checks":facts.get("checks",[]),
            "adoption":science["adoption"],"decision":science["decision"],"merged":pr.get("merged"),
            "repository_merge_needs_review":merge_needs_review,
            "merge_receipt_id":receipt and receipt["id"], "merge_receipt":receipt and receipt["data"]}


def different_checks(facts, approval):
    checks = facts.get("checks", [])
    return any([c for c in checks if (c["name"], c["app_id"]) == (old["name"], old["app_id"])] != [old]
               for old in approval["checks"])


def decision_checks_changed(ctx, decision):
    receipt = decision.get("github_checks")
    if not receipt:
        return False
    binding = ctx.get("github_submission", receipt["binding"])["data"]
    pr, checked = observation(ctx, binding["repository_id"], binding["pr"])
    if pr.get("merged"):
        merged = latest(ctx, "github_merge_receipt", "binding", receipt["binding"])
        if not merged:
            return True
        outcome = merged["data"]
        policy = ctx.get("revision",binding["revision"])["data"]["contract"]["github"]
        if policy.get("merge_mode")=="service_queue":
            witness = outcome.get("queue_admission")
            if not witness or witness["candidate"] != pr.get("merge_commit_sha") or witness["head"] != binding["head"]:
                return True
        return not (outcome["result"] == "materials_matched" and outcome.get("handoff")
                    and ctx.get("decision",ctx.get("github_merge_handoff",outcome["handoff"])["data"]["decision"])["data"] == decision
                    and outcome.get("changed_checks_before_merge") is not True
                    and not outcome.get("member_authority_unconfirmed")
                    and outcome.get("queue_admission_unconfirmed") is not True
                    and pr.get("merge_commit_sha") == outcome["merge_sha"])
    if not checked or not 0 <= ctx.now - checked <= MAX_AGE:
        return True
    if (pr.get("head_sha"), pr.get("base_sha")) != (receipt["head"], receipt["base"]):
        return True
    return different_checks(pr.get("research",{}),receipt)


def require_checks_for_adoption(ctx, claim, policy):
    assessment = readiness(ctx,claim)
    reasons = [r for r in assessment["reasons"] if r not in ("expert_adoption_needed","repository_rules_pending")]
    if reasons:
        stop("github_acceptance_pending", "Research PR acceptance is pending: "+", ".join(reasons))
    required = {(check["app_id"],check["name"]) for check in policy["required_checks"]}
    return {**{key:assessment[key] for key in ("binding","head","base","observed_at")},
            "checks":[run for run in assessment["checks"] if (run["app_id"],run["name"]) in required]}


def handoff(ctx, assessment, body):
    if not assessment["ready"] or any(body.get(k) != assessment[k] for k in ("head","base","decision")):
        stop("github_merge_not_ready","Refresh exact PR versions, required checks and expert decision")
    old = latest(ctx,"github_merge_handoff","binding",assessment["binding"])
    data = {k:assessment[k] for k in ("binding","claim","head","base","checks","decision","observed_at")}
    data["generation"] = ctx.generation
    if old and all(old["data"].get(k)==v for k,v in data.items() if k!="observed_at"):
        return {"handoff":old["id"],**old["data"]}
    return {"handoff":ctx.put("github_merge_handoff",data)["id"],**data}


def record_merge(ctx, pr, previous=None):
    if not pr["merged"]:
        return
    exact = ctx.db.execute("SELECT id FROM records WHERE project=? AND kind='github_submission' "
                           "AND json_extract(data,'$.pr_id')=? AND json_extract(data,'$.head')=? "
                           "AND json_extract(data,'$.head_repository')=? AND json_extract(data,'$.repository_id')=? "
                           "AND json_extract(data,'$.installation')=? ORDER BY rowid DESC LIMIT 1",
                           (ctx.project,pr["id"],pr["head_sha"],pr["head_repo_id"],pr["base_repo_id"],pr["installation"])).fetchone()
    row = ctx.get("github_submission",exact["id"]) if exact else pr_binding(ctx,pr["base_repo_id"],pr["installation"],pr["id"])
    if not row:
        return
    d = row["data"]
    facts = pr.get("research",{})
    material_available = "merge_parents" in facts and "merged_blobs" in facts
    spec = ctx.get("revision",d["revision"])["data"]["contract"]["github"]
    equal = (material_available and exact is not None and facts["merged_blobs"] == d["blobs"] and facts["merge_parents"] == [d["base"], d["head"]]
             and pr["base_ref"] == spec["base_branch"] and pr["author_id"] == d["author_id"])
    data = {"binding":row["id"],"claim":d["claim"],"pr":d["pr"],"head":d["head"],"base":d["base"],
            "merge_sha":pr["merge_commit_sha"],"parents":facts.get("merge_parents"),"blobs":facts.get("merged_blobs"),
            "result":"materials_matched" if equal else "integration_differs","generation":ctx.generation}
    if not material_available:
        data.update(result="materials_unavailable",reason=facts.get("unavailable","missing_merge_evidence"))
    approval = latest(ctx,"github_merge_handoff","binding",row["id"])
    data["handoff"] = approval["id"] if approval and approval["data"]["generation"] == ctx.generation else None
    last = latest(ctx,"github_merge_receipt","binding",row["id"])
    # GitHub and the local membership transaction cannot commit atomically.
    # Preserve uncertainty from the first observation, without retroactively
    # disturbing a merge already reconciled under valid authority.
    if last and last["data"].get("merge_sha") == data["merge_sha"]:
        authority_reasons = last["data"].get("member_authority_unconfirmed")
    else:
        authority_reasons = member_authority_reasons(ctx, row)
    if authority_reasons:
        data["member_authority_unconfirmed"] = authority_reasons
    if not exact:
        data.update(observed_head=pr["head_sha"],observed_head_repository=pr["head_repo_id"])
    if last and last["data"].get("merge_sha")==data["merge_sha"]:
        if "changed_checks_before_merge" in last["data"]:
            data["changed_checks_before_merge"] = last["data"]["changed_checks_before_merge"]
    elif previous and not previous.get("merged") and approval:
        decision = ctx.get("decision",approval["data"]["decision"])["data"].get("github_checks")
        if decision:
            data["changed_checks_before_merge"] = (
                (previous.get("head_sha"),previous.get("base_sha"))!=(d["head"],d["base"])
                or different_checks(previous.get("research",{}),decision))
    if spec.get("merge_mode")=="service_queue":
        unchanged = last and all(last["data"].get(k)==data[k] for k in ("merge_sha","generation","handoff"))
        prior = last["data"] if unchanged else {}
        if "queue_admission" in prior:
            witness = prior["queue_admission"]
        elif data["handoff"] and prior.get("queue_admission_unconfirmed") is not True:
            from .merge_queue import confirmed_admission
            witness = confirmed_admission(ctx,row["id"],approval["data"]["decision"],d["head"],data["merge_sha"])
        else:
            witness = None
        data.update(queue_admission=witness,queue_admission_unconfirmed=witness is None)
    if not last or last["data"] != data:
        ctx.put("github_merge_receipt",data)
    observe_merge_alert(ctx,readiness(ctx,ctx.get("claim",d["claim"])))


def observe_merge_alert(ctx, assessment):
    if not assessment.get("repository_merge_needs_review") or not assessment["merge_receipt"]:
        return
    receipt = assessment["merge_receipt"]
    fingerprint = store.digest(store.canonical([assessment["merge_receipt_id"],assessment["decision"],
                                                assessment["adoption"]]))
    if not latest(ctx,"github_merge_alert","fingerprint",fingerprint):
        ctx.put("github_merge_alert",{"fingerprint":fingerprint,"receipt":assessment["merge_receipt_id"],
            "binding":assessment["binding"],"claim":assessment["claim"],"pr":assessment["pr"],
            "merge_sha":receipt["merge_sha"],"adoption":assessment["adoption"],"result":receipt["result"]})


def acknowledge_alert(ctx, body):
    from .workflow import string
    alert = ctx.get("github_merge_alert",body.get("alert"))
    reason = string(body,"reason",500)
    prior = latest(ctx,"github_merge_acknowledgement","alert",alert["id"])
    record = prior or ctx.put("github_merge_acknowledgement",{"alert":alert["id"],"reason":reason})
    return {"acknowledgement":record["id"],"alert":alert["id"]}


def handle(ctx, action, body):
    if action == "github-member-map":
        return map_member(ctx,body)
    claim = ctx.get("claim",body.get("claim"))
    if action == "github-my-pr" and (claim["owner"] != ctx.owner or claim["actor"] != ctx.actor):
        raise store.Error("forbidden","Only your own research PR binding is visible",403)
    assessment = readiness(ctx,claim)
    return handoff(ctx, assessment, body) if action == "github-merge-handoff" else assessment
