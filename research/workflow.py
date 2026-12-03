"""Versioned task contracts, fenced execution slots, and UTF-8 evidence packages."""
import re
from pathlib import Path, PurePosixPath
import time

from . import evidence_budget
from .artifacts import entry_bytes
from .contributions import declared_kind

from .store import Error, canonical, digest

ACTIONS = {
    "question-publish": ("lead",),
    "publish": ("lead",),
    "task-state": ("lead",),
    "bundle": (),
    "tasks": (),
    "task-context": ("member",),
    "input-file": ("member",),
    "my-attempts": ("member",),
    "my-result": ("member",),
    "my-feedback": ("member",),
    "claim": ("member",),
    "heartbeat": ("member",),
    "block": ("member",),
    "release": ("member",),
    "submit": ("member",),
    "late": ("member",),
    "manual": ("member",),
    "budget": (),
    "budget-set": ("admin",),
    "metadata-budget-set": ("admin",),
    "reap": ("lead", "admin"),
}
READS = {"input-file", "task-context", "bundle", "tasks", "budget", "my-attempts", "my-result", "my-feedback"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS workflow_heads(
    project TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
    revision TEXT NOT NULL REFERENCES records(id),
    PRIMARY KEY(project,kind,name)
);
CREATE TABLE IF NOT EXISTS workflow_attempts(
    id TEXT PRIMARY KEY REFERENCES records(id), project TEXT NOT NULL,
    revision TEXT NOT NULL REFERENCES records(id), slot INTEGER NOT NULL,
    actor TEXT NOT NULL, generation TEXT NOT NULL, epoch INTEGER NOT NULL,
    expires_at INTEGER NOT NULL, started_at INTEGER NOT NULL, status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '', finished_at INTEGER,
    UNIQUE(project,revision,slot,generation,epoch)
);
CREATE INDEX IF NOT EXISTS idx_workflow_slot
    ON workflow_attempts(project,revision,slot,generation,epoch DESC);
"""

ACTIVE_ATTEMPTS_INDEX = """
CREATE INDEX IF NOT EXISTS workflow_live_attempts ON workflow_attempts(project,generation,actor)
    WHERE status IN ('running','blocked');
"""
SCHEMA += ACTIVE_ATTEMPTS_INDEX + evidence_budget.SCHEMA

MAX_FILES = 8
MAX_EVIDENCE_BYTES = 128 * 1024
MAX_SLOTS = 32
DEFAULT_LEASE = 900
MAX_LEASE = 86400
SHA_METHOD = "sha256/canonical-json-v1"


def invalid(message):
    raise Error("invalid_workflow_input", message, 422)


def string(body, key, limit=8192):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        invalid(f"{key} must be a nonempty string of at most {limit} characters")
    return value


def integer(body, key, default, minimum, maximum):
    value = body.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        invalid(f"{key} must be an integer in [{minimum}, {maximum}]")
    return value


def key_name(body, field):
    name = string(body, field, 100)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        invalid(f"{field} must be an ASCII identifier")
    return name


def head(ctx, kind, name):
    row = ctx.db.execute(
        "SELECT revision FROM workflow_heads WHERE project=? AND kind=? AND name=?",
        (ctx.project, kind, name),
    ).fetchone()
    return row["revision"] if row else None


def store_revision(ctx, kind, key, parent, data):
    if head(ctx, kind, key) != parent:
        raise Error("revision_conflict", "Supply the current revision ID as parent", 409)
    data["parent"] = parent
    data["digest"] = digest(canonical(data))
    revision = ctx.put(kind, data)["id"]
    ctx.db.execute(
        """INSERT INTO workflow_heads VALUES(?,?,?,?)
           ON CONFLICT(project,kind,name) DO UPDATE SET revision=excluded.revision""",
        (ctx.project, kind, key, revision),
    )
    return revision


def publish_question(ctx, body):
    key = key_name(body, "question_key")
    data = {
        "question_key": key,
        "title": string(body, "title"),
        "scope": string(body, "scope"),
        "success_criteria": string(body, "success_criteria"),
        "assumptions": body.get("assumptions", []),
    }
    text_list(data["assumptions"], "assumptions")
    return {"question": store_revision(ctx, "question", key, body.get("parent"), data)}


def synthesis_digest(plan, module_name="synthesis_v3.py"):
    code_hash = digest(Path(__file__).with_name(module_name).read_bytes())
    return digest(canonical({"plan": plan, "structural_checker_module_sha256": code_hash}))


def synthesis_engine(plan, pinned):
    """Select only packaged source bytes that reproduce the published contract digest."""
    from . import synthesis_legacy, synthesis_v2, synthesis_v3
    for module in (synthesis_v3, synthesis_v2, synthesis_legacy):
        if synthesis_digest(plan, Path(module.__file__).name) == pinned:
            return module
    return None


def pinned_materials(ctx, items, include_files=False):
    from .verification import _integrity

    if not isinstance(items, list) or len(items) > 8:
        invalid("input_manifests must contain at most 8 pinned upstream manifests")
    resolved = []
    for item in items:
        if not isinstance(item, dict):
            invalid("Each input manifest needs an originating revision and manifest ID")
        revision = string(item, "revision", 128)
        manifest = ctx.get("manifest", string(item, "manifest", 128))
        data = manifest["data"]
        if data.get("withdrawn") or data.get("revision") != revision:
            raise Error("input_unavailable", "Pinned manifest is unavailable or belongs to another revision", 409)
        if not _integrity(data):
            raise Error("evidence_corrupt", "Pinned input artifact failed its content digest check", 409)
        if any(row["manifest"] == manifest["id"] for row in resolved):
            invalid("Repeated input manifest")
        ref = {"manifest": manifest["id"], "revision": revision, "digest": data["digest"]}
        if item.get("digest", ref["digest"]) != ref["digest"]:
            raise Error("digest_mismatch", "Input manifest digest no longer agrees with the task", 409)
        if include_files and data.get("storage") == "filesystem":
            ref["files"] = {name: {"sha256": entry["sha256"], "size": entry["size"]}
                            for name, entry in data["files"].items()}
            ref["read_action"] = "material-file"
        elif include_files:
            ref["files"] = data["files"]
        from .work_inputs import changed_basis
        if changed_basis(ctx,{"input_manifests":[ref]}):
            raise Error("input_unavailable","The pinned material or its upstream basis requires review",409)
        resolved.append(ref)
    return resolved


def publish(ctx, body):
    from .verification import METHOD, PLAN, POLICY, TARGET, checker_digest

    task = key_name(body, "task")
    title = string(body, "title")
    acceptance = string(body, "acceptance")
    from . import contracts, validators
    template_id = body.get("template")
    contract = None
    if template_id is not None:
        if "contract" in body:
            invalid("Select a fixed template or supply an inline contract")
        contract = ctx.get("template", string(body, "template", 128))["data"]["contract"]
    elif "contract" in body:
        contract = contracts.normalize(body["contract"],ctx)
    kind = body.get("kind", "research" if contract is not None else "counterexample")
    if kind not in ("counterexample", "modular_counterexample", "synthesis", "research"):
        invalid("Unknown kind. Use kind=research for a custom task, or omit kind when supplying a contract or template.")
    if (kind == "research") != (contract is not None):
        invalid("A custom task uses kind=research and either contract or template.")
    modular = None
    if kind == "modular_counterexample":
        from .verification import modular_contract

        modular = modular_contract(body.get("parameters"))
        statement = body.get("statement", modular["statement"])
        if statement != modular["statement"]:
            invalid("Statement differs from the frozen modular predicate")
    else:
        statement = string(body, "statement")
    if contract and contract.get("github"):
        from .github_research import validate_project
        validate_project(ctx, contract["github"])
    if kind == "counterexample" and statement != TARGET:
        invalid("The installed checker is bound to its exact teaching proposition")
    parent = body.get("parent")
    if head(ctx, "revision", task) != parent:
        raise Error("revision_conflict", "Publish against the expected parent revision", 409)
    dependencies = body.get("required_claims", [])
    if not isinstance(dependencies, list) or len(dependencies) > 64 or any(
        not isinstance(item, str) for item in dependencies
    ) or len(dependencies) != len(set(dependencies)):
        invalid("required_claims must contain distinct claim revision IDs")
    if kind == "synthesis" and not dependencies:
        invalid("Synthesis requires at least one upstream claim revision")
    for dependency in dependencies:
        ctx.get("claim", dependency)

    question = body.get("question")
    if question is None and parent:
        question = ctx.get("revision", parent)["data"]["question"]
    if question is None:
        question = ctx.put("question", {
            "title": title, "scope": statement, "success_criteria": acceptance,
            "assumptions": [], "origin": "task-publication", "parent": None,
        })["id"]
    else:
        if not isinstance(question, str) or len(question) > 128:
            invalid("question must be a question revision ID")
        ctx.get("question", question)

    policy = {
        "revision": POLICY, "acceptance": acceptance, "semantic_review_required": True,
        "review_role": "reviewer", "decide_role": "integrator",
        "self_adoption": False,
    }
    outputs = ["argument.md"]
    if kind != "synthesis":
        outputs.insert(0, "witness.json")
    plan = {
        "id": PLAN if kind == "counterexample" else "human-synthesis/v1",
        "method": METHOD if kind == "counterexample" else "synthesis-reference-audit/v1",
        "subject": statement, "required_outputs": outputs,
    }
    checker = synthesis_digest(plan) if kind == "synthesis" else checker_digest()
    if modular:
        plan.update(id=modular["plan"], method=modular["method"], parameters=modular["parameters"])
        checker = modular["checker_digest"]
    if contract is not None:
        plan = validators.plan(contract, statement, ctx)
        outputs = plan["required_outputs"]
        checker = digest(canonical(plan["checks"]))
        policy["review_rules"] = contract.get("review_rules", "")
    source_id = body.get("source")
    if source_id is not None:
        source = ctx.get("source", string(body, "source", 128))["data"]
        if source.get("kind") != "github_pr_snapshot" or not all(
            isinstance(source.get(key), str) and re.fullmatch(r"[0-9a-f]{40}", source[key])
            for key in ("head_sha", "base_sha")
        ):
            invalid("source must identify a pinned GitHub PR snapshot")
    data = {
        "task": task, "source": source_id, "parameters": modular["parameters"] if modular else None,
        **({"contract":contract, "template":template_id} if contract is not None else {}),
        "reserve_bytes": integer(body, "reserve_bytes", contract["max_bytes"] if contract else MAX_EVIDENCE_BYTES,
                                 1, contract["max_bytes"] if contract else MAX_EVIDENCE_BYTES),
        "input_manifests": pinned_materials(ctx, body.get("input_manifests", [])),
        "question": question, "title": title, "statement": statement,
        "acceptance": acceptance, "kind": kind, "required_claims": dependencies,
        "slots": integer(body, "slots", 1, 1, MAX_SLOTS),
        "lease_seconds": integer(body, "lease_seconds", DEFAULT_LEASE, 1, MAX_LEASE),
        "required_outputs": outputs, "verification_plan": plan, "plan_digest": digest(canonical(plan)),
        "checker_digest": checker,
        "acceptance_policy": policy, "policy_digest": digest(canonical(policy)),
        "demo": body.get("demo", False),
    }
    owner = body.get("task_owner",contract.get("owner") if contract else None)
    if owner:
        from .organization import active_participants
        if owner not in [p["actor"] for p in active_participants(ctx) if not p["agent"]] and owner!=ctx.actor:
            invalid("Task owner must be the publishing lead or an active human project member")
        data["task_owner"]=owner
    if type(data["demo"]) is not bool:
        invalid("demo must be a boolean")
    return {"revision": store_revision(ctx, "revision", task, parent, data)}


def _existing_slot(ctx, revision, slot):
    return ctx.db.execute(
        """SELECT * FROM workflow_attempts
           WHERE project=? AND revision=? AND slot=? AND generation=?
           ORDER BY epoch DESC LIMIT 1""",
        (ctx.project, revision, slot, ctx.generation),
    ).fetchone()


def dependency_reason(ctx, blocker):
    from .integration import local_state
    state = local_state(ctx, ctx.get("claim", blocker))
    source = blocker
    cause_records = []
    if state["withdrawal"]:
        cause = "withdrawal"
        cause_records = [state["withdrawal"]]
    elif state["open_objections"]:
        cause = "objection"
        cause_records = [state["open_objections"][-1]]
    elif state["conflicting_reports"]:
        cause = "conflicting_reports"
        cause_records = state["conflicting_reports"]
    elif state["active_impacts"]:
        impact_id = state["active_impacts"][-1]
        impact = ctx.get("impact", impact_id)["data"]
        cause_records = [impact_id, impact["trigger"]]
        source = impact["source"]
        trigger = ctx.db.execute("SELECT kind FROM records WHERE project=? AND id=?",
                                 (ctx.project, impact["trigger"])).fetchone()
        cause = "impact"
        if trigger and trigger["kind"] == "review":
            cause = "objection"
        elif trigger and trigger["kind"] == "decision":
            event = ctx.get("decision", impact["trigger"])
            cause = "withdrawal" if event["data"]["decision"] == "adoption_retracted" else "changed_dependency"
    elif state["changed_source_decisions"]:
        cause = "changed_dependency"
    elif state["unavailable_evidence"] or state["replacement"]:
        cause = "unavailable_evidence"
    else:
        cause = "awaiting_adoption"
    return {"code": "dependency_needs_review", "message": "A necessary premise lacks current usable adoption.",
            "cause": cause, "claim": blocker, "source_claim": source, "cause_records": cause_records}


def claimability(ctx, revision, *, slot=None, available_budget=None):
    """Compute admission under the caller's transaction and server clock, without changing state."""
    from .integration import ancestry_blocker
    data = revision["data"]
    reasons = []
    latest = head(ctx, "revision", data["task"])
    if latest != revision["id"]:
        reasons.append({"code": "superseded_revision", "message": "New attempts require the current task revision.",
                        "current_revision": latest})
    from .organization import blockers
    reasons.extend(blockers(ctx,revision))
    coordination = task_state(ctx, revision["id"])
    if coordination["state"] != "ready":
        reasons.append({"code": "task_unavailable", "message": "Coordination has stopped new leases.",
                        "state": coordination["state"]})
    occupied = {r["slot"] for r in ctx.db.execute(
        "SELECT slot FROM workflow_attempts WHERE project=? AND revision=? AND generation=? AND expires_at>? "
        "AND status IN ('running','blocked')", (ctx.project, revision["id"], ctx.generation, ctx.now))}
    free = [i for i in range(1, data["slots"] + 1) if i not in occupied]
    eligible = slot if slot in free else (free[0] if slot is None and free else None)
    if eligible is None:
        reasons.append({"code": "slot_busy", "message": "All requested execution slots have live leases."})
    blocker = ancestry_blocker(ctx, data.get("required_claims", []))
    if blocker:
        reasons.append(dependency_reason(ctx, blocker))
    try:
        pinned_materials(ctx, data.get("input_manifests", []))
    except Error as exc:
        if exc.code not in {"not_found", "input_unavailable", "evidence_corrupt", "digest_mismatch"}:
            raise
        reasons.append({"code": "input_unavailable", "message": "Pinned input evidence is missing, withdrawn or damaged."})
    if available_budget is None:
        available_budget = evidence_budget.usage(ctx)["available"]
    if data.get("reserve_bytes", MAX_EVIDENCE_BYTES) > available_budget:
        reasons.append({"code": "budget_exhausted", "message": "Project evidence-byte budget cannot fund this reservation."})
    return {"claimable": not reasons, "reasons": reasons, "available_slots": len(free), "candidate_slot": eligible}


def snapshot_inputs(ctx, revision):
    data = revision["data"]
    required = data["required_claims"]
    evidence = []
    if required:
        from .integration import required_evidence
        evidence = required_evidence(ctx, required)
    from .organization import execution_inputs
    execution = execution_inputs(ctx,revision["id"])
    source_id = data.get("source")
    return {
        **({"execution":execution} if execution else {}),
        "revision": revision["id"], "revision_digest": data["digest"],
        "input_manifests": pinned_materials(ctx, data.get("input_manifests", [])),
        "question": data["question"], "required_claims": required, "required_evidence": evidence,
        "checker_digest": data["checker_digest"], "policy_digest": data["policy_digest"],
        "source": source_id, "source_snapshot": ctx.get("source", source_id)["data"] if source_id else None,
    }


def snapshot_for(ctx, revision, expected_input_digest=None):
    snapshot = snapshot_inputs(ctx, revision)
    input_digest = digest(canonical(snapshot))
    if expected_input_digest is not None and input_digest != expected_input_digest:
        raise Error("context_changed", "Inputs changed since preview. Fetch task-context and review the new preview.", 409)
    snapshot_id = ctx.put("snapshot", {"inputs": snapshot, "digest": input_digest})["id"]
    return snapshot_id, input_digest


def sweep(ctx, *, all_authority=False):
    from . import authority_lifecycle
    if all_authority:
        authority_lifecycle.reconcile(ctx)
    else:
        authority_lifecycle.cancel_attempts(ctx)
    rows = ctx.db.execute(
        """SELECT * FROM workflow_attempts WHERE project=? AND status IN ('running','blocked')
           AND (generation<>? OR expires_at<=?)""", (ctx.project, ctx.generation, ctx.now),
    ).fetchall()
    for row in rows:
        finish(ctx, row, "expired", "generation changed or server deadline passed")
    return {"expired": len(rows)}


def recover_generation(db, new_generation):
    evidence_budget.recover_generation(db, new_generation, int(time.time()))


def task_state(ctx, revision):
    row = ctx.db.execute(
        "SELECT id FROM records WHERE project=? AND kind='task_state' AND json_extract(data,'$.revision')=? "
        "ORDER BY rowid DESC LIMIT 1", (ctx.project, revision)).fetchone()
    if not row:
        return {"state": "ready", "event": None}
    event = ctx.get("task_state", row["id"])
    return {"state": event["data"]["state"], "event": event["id"], "reason": event["data"]["reason"]}


def set_task_state(ctx, body):
    revision = ctx.get("revision", string(body, "revision", 128))
    current = task_state(ctx, revision["id"])
    desired = string(body, "state", 20)
    if desired not in {"ready", "blocked", "closed", "retired"}:
        invalid("Unknown coordination state")
    if current["event"] != body.get("previous"):
        raise Error("task_state_conflict", "Task state changed; read the task package again.", 409)
    if desired == current["state"]:
        raise Error("unchanged", "Choose a new coordination state.", 409)
    event = ctx.put("task_state", {"revision": revision["id"], "state": desired,
                                  "previous": current["event"], "reason": string(body,"reason")})
    return {"event": event["id"], "state": desired, "revision": revision["id"]}


def claim(ctx, body, *, offer=None):
    revision = ctx.get("revision", string(body, "revision", 128))
    data = revision["data"]
    slot = integer(body, "slot", 1, 1, data["slots"]) if "slot" in body else None
    sweep(ctx)
    observed = claimability(ctx, revision, slot=slot)
    if observed["reasons"]:
        reason = observed["reasons"][0]
        raise Error(reason["code"], reason["message"], 409)
    slot = observed["candidate_slot"]
    previous = _existing_slot(ctx, revision["id"], slot)
    epoch = previous["epoch"] + 1 if previous else 1
    expected = body.get("expected_input_digest")
    if "expected_input_digest" in body and (not isinstance(expected, str) or not re.fullmatch("[0-9a-f]{64}", expected)):
        invalid("expected_input_digest must be the lowercase SHA-256 from the task-context preview")
    snapshot_id, input_digest = snapshot_for(ctx, revision, expected)
    expires_at = ctx.now + data["lease_seconds"]
    ticket = {
        "revision": revision["id"], "slot": slot, "epoch": epoch, "generation": ctx.generation,
        "input_snapshot": snapshot_id, "input_digest": input_digest, "expires_at": expires_at,
    }
    attempt = ctx.put("attempt", {
        **ticket, "executor_kind": "delegated_agent" if ctx.agent else "member",
        "responsible_owner": ctx.owner,
    })["id"]
    ctx.db.execute(
        """INSERT INTO workflow_attempts
           (id,project,revision,slot,actor,generation,epoch,expires_at,started_at,status)
           VALUES(?,?,?,?,?,?,?,?,?,'running')""",
        (attempt, ctx.project, revision["id"], slot, ctx.actor, ctx.generation, epoch, expires_at, ctx.now),
    )
    evidence_budget.reserve(ctx, attempt, data.get("reserve_bytes", MAX_EVIDENCE_BYTES))
    from .organization import record_acceptance
    response = record_acceptance(ctx, revision, attempt, offer)
    return {**ticket, "attempt": attempt, **({"offer_response": response} if offer is not None else {})}


def owned_attempt(ctx, body):
    identifier = string(body, "attempt", 128)
    attempt = ctx.get("attempt", identifier)
    if attempt["actor"] != ctx.actor or attempt["owner"] != ctx.owner:
        raise Error("forbidden", "Only the original execution identity may report this attempt", 403)
    return attempt


def current_lease(ctx, body):
    attempt = owned_attempt(ctx, body)
    expected = attempt["data"]
    for field in ("revision", "slot", "epoch", "generation", "input_snapshot", "input_digest"):
        if type(body.get(field)) is not type(expected[field]) or body[field] != expected[field]:
            raise Error("stale_lease", f"Ticket field {field} differs from stored attempt", 409)
    current = _existing_slot(ctx, expected["revision"], expected["slot"])
    if (
        current is None or current["id"] != attempt["id"] or expected["generation"] != ctx.generation
        or current["expires_at"] <= ctx.now or current["status"] not in ("running", "blocked")
    ):
        raise Error("stale_lease", "Lease expired, ended or replaced; check the current assignment.", 409)
    return attempt, current


def finish(ctx, row, status, reason):
    from . import transfers
    transfers.clean(ctx.db, row["id"])
    ctx.db.execute(
        "UPDATE workflow_attempts SET status=?,reason=?,finished_at=? WHERE project=? AND id=?",
        (status, reason, ctx.now, ctx.project, row["id"]),
    )
    if status in ("expired", "cancelled", "revoked"):
        evidence_budget.release(ctx, row["id"], reason)
    ctx.put("attempt_event", {"attempt": row["id"], "status": status, "reason": reason})


def coordinate(ctx, action, body):
    attempt, row = current_lease(ctx, body)
    if action == "release":
        finish(ctx, row, "cancelled", string(body, "reason"))
        return {"attempt": row["id"], "status": "cancelled"}
    revision = ctx.get("revision", row["revision"])["data"]
    status = "blocked" if action == "block" else "running"
    reason = string(body, "reason") if action == "block" else ""
    if action == "heartbeat" and body.get("preserve_status") is True:
        status, reason = row["status"], row["reason"]
    expires_at = ctx.now + revision["lease_seconds"]
    ctx.db.execute(
        "UPDATE workflow_attempts SET status=?,reason=?,expires_at=? WHERE project=? AND id=?",
        (status, reason, expires_at, ctx.project, row["id"]),
    )
    ctx.put("attempt_event", {"attempt": row["id"], "status": status, "reason": reason, "expires_at": expires_at})
    from .integration import attempt_advisory
    return {"attempt": attempt["id"], "status": status, "expires_at": expires_at, **attempt_advisory(ctx, attempt)}


def evidence_package(revision, files):
    from . import contracts
    contract = revision["data"].get("contract", {})
    count = contract.get("max_files", MAX_FILES)
    maximum = contract.get("max_bytes", MAX_EVIDENCE_BYTES)
    specs = {item["path"]:item for item in contract.get("outputs", [])}
    if not isinstance(files, dict) or not 1 <= len(files) <= count:
        invalid(f"files must contain 1..{count} artifacts")
    if not set(revision["data"]["required_outputs"]).issubset(files):
        invalid("Evidence package lacks required outputs")
    entries = {}
    descriptor = {}
    total = 0
    for name, content in files.items():
        path = PurePosixPath(name)
        if (not re.fullmatch(r"[A-Za-z0-9_./-]{1,160}", name) or path.is_absolute()
                or str(path) != name or ".." in path.parts or "." == name):
            invalid("Artifact paths must be normalized relative POSIX names")
        if isinstance(content, str):
            encoded = {"text": content}
        elif isinstance(content, dict) and set(content) == {"base64", "encoding"}:
            encoded = content
        else:
            invalid("Artifact content must be UTF-8 text or a base64 data object")
        try:
            raw = entry_bytes(encoded)
        except ValueError:
            invalid("Invalid artifact encoding")
        total += len(raw)
        if total > maximum:
            invalid(f"Evidence package exceeds {maximum} bytes")
        if name in specs:
            contracts.check_file(raw, {"max_bytes": maximum, **specs[name]})
        elif name in revision["data"]["required_outputs"] and (not isinstance(content, str) or not content.strip()):
            invalid(f"Required artifact {name} is empty")
        descriptor[name] = {"sha256": digest(raw), "size": len(raw)}
        entries[name] = {**descriptor[name], **encoded}
    for name in entries:
        if any(str(parent) in entries for parent in PurePosixPath(name).parents):
            invalid("An artifact path cannot also be another artifact's directory")
    return {"files": entries, "digest": digest(canonical(descriptor)), "algorithm": SHA_METHOD}, total


def manual_attempt(ctx, body):
    revision = ctx.get("revision", string(body, "revision", 128))
    if revision["data"].get("contract", {}).get("assignment_mode") == "invited":
        raise Error("invitation_required", "Accept a current invitation to submit to this task.", 409)
    from .organization import blockers
    reasons = blockers(ctx,revision)
    if reasons:
        raise Error(reasons[0]["code"],reasons[0]["message"],409)
    snapshot_id, input_digest = snapshot_for(ctx, revision)
    return ctx.put("attempt", {
        "revision": revision["id"], "input_snapshot": snapshot_id, "input_digest": input_digest,
        "executor_kind": "manual", "generation": ctx.generation, "responsible_owner": ctx.owner,
        "coordination": "unleased",
    })


def late_attempt(ctx, body):
    from .authority_lifecycle import late_fenced
    attempt = owned_attempt(ctx, body)
    row = ctx.db.execute(
        "SELECT * FROM workflow_attempts WHERE project=? AND id=?", (ctx.project, attempt["id"]),
    ).fetchone()
    if row and (row["status"] == "revoked" or row["generation"] != ctx.generation or late_fenced(ctx, attempt["id"])):
        raise Error("stale_lease", "Execution authorization ended; obtain a new assignment.", 409)
    if row is None or row["status"] not in ("expired", "cancelled"):
        raise Error("not_late", "Use this route only for an expired or cancelled attempt", 409)
    for field in ("revision", "input_digest", "input_snapshot"):
        if body.get(field) != attempt["data"][field]:
            raise Error("subject_mismatch", f"Late submission changed pinned field {field}", 409)
    # Different request keys may race on a released slot. The immutable claim
    # also covers attempts sealed before this check existed.
    if ctx.db.execute("SELECT 1 FROM records WHERE project=? AND kind='claim' "
                      "AND json_extract(data,'$.attempt')=? LIMIT 1", (ctx.project, attempt["id"])).fetchone():
        raise Error("attempt_already_submitted", "This attempt already has a sealed submission.", 409)
    return attempt


def text_list(values, name):
    if not isinstance(values, list) or len(values) > 64 or any(
        not isinstance(v, str) or not v.strip() or len(v) > 8192 for v in values
    ):
        invalid(f"{name} must be a list of up to 64 nonempty strings of at most 8192 characters")


def self_check(body):
    value = body.get("self_check")
    if value is None:
        return None
    if len(canonical(value)) > 4096:
        raise Error("self_check_too_large", "self_check exceeds 4096 canonical UTF-8 JSON bytes", 413)
    if isinstance(value, str) and value.strip():
        return value
    if (not isinstance(value, dict) or "summary" not in value
            or set(value) - {"summary", "method", "limitations", "artifact"}
            or any(not isinstance(v, str) or not v.strip() for v in value.values())):
        invalid("self_check needs nonempty text or an object with summary and optional method, limitations, artifact")
    if "artifact" in value and (not isinstance(body.get("files"), dict) or value["artifact"] not in body["files"]):
        invalid("self_check.artifact must reference a file in this sealed submission")
    return value


def submit(ctx, body, mode):
    from .member_feedback import revision_link

    lease = None
    sweep(ctx)
    if mode == "manual":
        attempt = manual_attempt(ctx, body)
    elif mode == "late":
        attempt = late_attempt(ctx, body)
    else:
        attempt, lease = current_lease(ctx, body)
    fields = {"revision", "attempt", "generation", "epoch", "slot", "input_snapshot", "input_digest",
              "expires_at", "files", "statement", "scope", "ai_disclosure", "self_check", "compatibility",
              "assumptions", "open_gaps", "contribution_kind", "revision_of", "responds_to", "github_pr"}
    if set(body) - fields:
        invalid("Unknown submission field; submit additional material as a named artifact")
    check = self_check(body)
    snapshot = attempt["data"]
    revision = ctx.get("revision", snapshot["revision"])
    from .work_inputs import changed_basis
    frozen = ctx.get("snapshot", snapshot["input_snapshot"])["data"]["inputs"]
    if changed_basis(ctx, frozen):
        raise Error("execution_inputs_changed", "Release this ticket and obtain current inputs before submitting.", 409)
    link = revision_link(ctx, body, attempt, revision, mode)
    statement, scope = string(body, "statement"), string(body, "scope")
    ai_disclosure = string(body, "ai_disclosure")
    contribution_type = declared_kind(body, revision["data"]["kind"])
    synthesis = {}
    if revision["data"]["kind"] == "synthesis":
        synthesis["compatibility"] = string(body, "compatibility")
        for field in ("assumptions", "open_gaps"):
            values = body.get(field)
            text_list(values, field)
            synthesis[field] = values
    from . import transfers
    package, size = evidence_package(revision, transfers.resolve(ctx, attempt["id"], body.get("files")))
    if size > revision["data"].get("reserve_bytes", MAX_EVIDENCE_BYTES):
        raise Error("reservation_exceeded", "Evidence exceeds this task revision's byte limit", 409)
    reservation = None
    if lease:
        reservation = ctx.db.execute(
            "SELECT id FROM evidence_reservations WHERE project=? AND attempt=? AND state='held'",
            (ctx.project, attempt["id"]),
        ).fetchone()
    # Manual, late and previously issued M1 attempts reserve in the sealing transaction.
    key = reservation["id"] if reservation else evidence_budget.reserve(ctx, attempt["id"], size)
    if revision["data"].get("contract",{}).get("storage")=="compressed":
        from .artifacts import compress_manifest
        package = compress_manifest(package)
    elif revision["data"].get("contract", {}).get("storage") == "filesystem":
        from . import blobstore
        package = blobstore.seal(ctx, package)
    manifest = ctx.put("manifest", {**package, "attempt": attempt["id"], "revision": revision["id"]})["id"]
    evidence_budget.settle(ctx, key, manifest, size)
    references = {
        "attempt": attempt["id"], "revision": revision["id"], "manifest": manifest,
        "input_snapshot": snapshot["input_snapshot"], "input_digest": snapshot["input_digest"],
    }
    claim_id = ctx.put("claim", {
        **references, **synthesis, **link, "submission_mode": mode, "statement": statement, "scope": scope, "kind": revision["data"]["kind"],
        "required_claims": revision["data"]["required_claims"], "responsible_owner": ctx.owner,
        "self_check": check, "scientific_status": "proposed",
    })["id"]
    from .github_research import bind
    github_binding = bind(ctx, body, mode, claim_id, revision, manifest)
    contribution = ctx.put("contribution", {
        **contribution_type, **references, "claim": claim_id, "role": "synthesis" if synthesis else "investigation",
        "submission_mode": mode,
        "ai_disclosure": ai_disclosure, "responsible_owner": ctx.owner,
    })["id"]
    if evidence_budget.metadata_usage(ctx)["available"] < 0:
        raise Error("metadata_budget_exhausted", "Project submission-record byte budget exceeded", 409)
    if lease:
        finish(ctx, lease, "completed", "evidence package sealed")
    elif mode == "manual":
        ctx.put("attempt_event", {"attempt": attempt["id"], "status": "completed", "mode": mode})
    return {"claim": claim_id, "manifest": manifest, "contribution": contribution, "revision": revision["id"], **link, **github_binding}


def handle(ctx, action, body):
    if action == "question-publish":
        return publish_question(ctx, body)
    if action == "publish":
        return publish(ctx, body)
    if action == "task-state":
        return set_task_state(ctx, body)
    if action == "tasks":
        if set(body) - {"limit", "cursor"}:
            invalid("Use limit and cursor for task discovery")
        paged = bool(body) or ctx.agent
        cursor = key_name(body, "cursor") if "cursor" in body else ""
        limit = integer(body, "limit", 25, 1, 100) if paged else None
        sql = "SELECT name,revision FROM workflow_heads WHERE project=? AND kind='revision' AND name>? ORDER BY name"
        rows = ctx.db.execute(sql + (" LIMIT ?" if paged else ""),
                              (ctx.project, cursor, limit + 1) if paged else (ctx.project, cursor)).fetchall()
        next_cursor = rows[limit - 1]["name"] if paged and len(rows) > limit else None
        available = evidence_budget.usage(ctx)["available"]
        tasks = []
        for row in rows[:limit]:
            revision = ctx.get("revision", row["revision"])
            tasks.append({**revision, "coordination": task_state(ctx, revision["id"]),
                          "claimability": claimability(ctx, revision, available_budget=available)})
        return {"tasks": tasks, "next_cursor": next_cursor}
    if action == "input-file":
        from .work_inputs import read_file
        return read_file(ctx, body)
    if action == "task-context":
        from . import task_context
        return task_context.read(ctx, body)
    if action == "bundle":
        revision = ctx.get("revision", string(body, "revision", 128))
        admission = claimability(ctx, revision)
        missing = any(r["code"] == "input_unavailable" for r in admission["reasons"])
        return {**revision, "coordination": task_state(ctx, revision["id"]), "claimability": admission,
                "input_materials": [] if missing else pinned_materials(
                    ctx, revision["data"].get("input_manifests", []), include_files=True)}
    if action == "my-feedback":
        from .member_feedback import feedback
        return feedback(ctx, body)
    if action in ("my-attempts", "my-result"):
        from . import member_queries
        return member_queries.attempts(ctx, body) if action == "my-attempts" else member_queries.result(ctx, body)
    if action == "claim":
        return claim(ctx, body)
    if action in ("block", "heartbeat", "release"):
        return coordinate(ctx, action, body)
    if action in ("submit", "late", "manual"):
        return submit(ctx, body, action)
    if action == "budget":
        return {**evidence_budget.usage(ctx), "submission_metadata": evidence_budget.metadata_usage(ctx)}
    if action == "metadata-budget-set":
        return evidence_budget.set_metadata_limit(ctx, body.get("cap"))
    if action == "budget-set":
        sweep(ctx)
        return evidence_budget.set_limit(ctx, body.get("cap"))
    if action == "reap":
        return sweep(ctx, all_authority=True)
    raise Error("unknown_action", "No such workflow action", 404)


def export(ctx):
    attempts = ctx.db.execute(
        "SELECT * FROM workflow_attempts WHERE project=? ORDER BY started_at,id", (ctx.project,)
    )
    heads = ctx.db.execute(
        "SELECT * FROM workflow_heads WHERE project=? ORDER BY kind,name", (ctx.project,)
    )
    ledger = ctx.db.execute(
        "SELECT * FROM evidence_reservations WHERE project=? ORDER BY created,id", (ctx.project,)
    )
    return {"workflow_attempts": [dict(row) for row in attempts], "workflow_heads": [dict(row) for row in heads],
            "submission_metadata_budget": evidence_budget.metadata_usage(ctx),
            "evidence_budget": evidence_budget.usage(ctx), "evidence_reservations": [dict(row) for row in ledger]}
