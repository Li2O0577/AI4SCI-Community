"""Human synthesis, withdrawal effects and provenance for pinned claim revisions."""

from collections import defaultdict, deque

from .validators import meets_policy
from .store import Error

SCHEMA = """
CREATE INDEX IF NOT EXISTS records_claim ON records(project, kind, json_extract(data,'$.claim'));
CREATE INDEX IF NOT EXISTS records_impact ON records(project, kind, json_extract(data,'$.target'));
"""
ACTIONS = {
    "withdraw": ("integrator",),
    "impacts": (),
    "reassess": ("integrator",),
    "resolve-objection": ("integrator",),
    "ledger": (),
    "attribution-dispute": ("lead", "member", "reviewer", "integrator"),
    "attribution-resolve": ("integrator",),
}
READS = {"impacts", "ledger"}


def text_field(body, key):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 8192:
        raise Error("field_required", f"{key} must be nonempty text, up to 8192 characters.", 422)
    return value


def matching(ctx, kind, field, value):
    # Field is a fixed internal JSON name, never a request-provided JSON path.
    rows = ctx.db.execute(
        f"SELECT id FROM records WHERE project=? AND kind=? AND json_extract(data,'$.{field}')=? ORDER BY rowid",
        (ctx.project, kind, value),
    )
    return [ctx.get(kind, row["id"]) for row in rows]


def acceptable_recovery_review(ctx, review_id):
    from .verification import meets_review_contract
    review = ctx.get("review", review_id)["data"]
    return meets_review_contract(ctx.get("revision", review["revision"])["data"], review)


def effective_resolution(ctx, record):
    data = record["data"]
    return data["outcome"] != "dismissed" or acceptable_recovery_review(ctx, data["review"])


def local_state(ctx, claim, evidence_names=None):
    decisions = matching(ctx, "decision", "claim", claim["id"])
    impacts = matching(ctx, "impact", "target", claim["id"])
    reassessments = matching(ctx, "reassessment", "target", claim["id"])
    disposition = decisions[-1]["data"]["decision"] if decisions else "proposed"
    withdrawal = next((d["id"] for d in reversed(decisions)
                       if d["data"]["decision"] == "adoption_retracted"), None)
    replacement = next((r["data"]["replacement"] for r in reversed(reassessments)
                        if r["data"].get("replacement")), None)
    from .work_inputs import selected_manifest
    try:
        selected_manifest(ctx, claim["data"]["manifest"], evidence_names)
        evidence_missing = False
    except Error as exc:
        if exc.code not in {"evidence_unavailable", "evidence_corrupt", "not_found", "input_unavailable"}:
            raise
        evidence_missing = True
    snapshot = ctx.get("snapshot", claim["data"]["input_snapshot"])["data"]["inputs"]
    stale_sources = changed_decisions(ctx, snapshot)
    objections = [row["id"] for row in ctx.db.execute(
        "SELECT id FROM records WHERE project=? AND kind='review' AND json_extract(data,'$.claim')=? "
        "AND json_extract(data,'$.verdict') IN ('oppose','revise') ORDER BY rowid", (ctx.project, claim["id"]))]
    resolved = {row["data"]["objection"]: row["data"]["outcome"]
                for row in matching(ctx, "objection_resolution", "claim", claim["id"]) if effective_resolution(ctx, row)}
    held = [identifier for identifier in objections if resolved.get(identifier) != "dismissed"]
    conflicting_reports = []
    if claim["data"]["kind"] in ("counterexample", "modular_counterexample", "research"):
        # Old stores can contain a disagreement predating report_conflict records.
        # Obtain a stable pair directly from immutable evidence without a read-time write.
        for outcome in ("pass", "fail"):
            row = ctx.db.execute(
                "SELECT id FROM records WHERE project=? AND kind='report' AND json_extract(data,'$.claim')=? "
                "AND json_extract(data,'$.aggregate_outcome')=? ORDER BY rowid DESC LIMIT 1",
                (ctx.project, claim["id"], outcome)).fetchone()
            if not row:
                conflicting_reports = []
                break
            conflicting_reports.append(row["id"])
    last_reassessment = {r["data"]["impact"]: r["data"] for r in reassessments}
    active = []
    for impact in impacts:
        trigger = impact["data"]["trigger"]
        resolution = last_reassessment.get(impact["id"])
        if (resolution and resolution["disposition"] == "reaffirmed"
                and acceptable_recovery_review(ctx, resolution["review"])
                and effective_resolution(ctx, ctx.get("objection_resolution", resolution["resolution"]))):
            continue
        if not resolution and resolved.get(trigger) == "dismissed" and impact["data"]["source"] == claim["id"]:
            continue
        active.append(impact["id"])
    from .github_research import decision_checks_changed
    stale_ci = bool(decisions and disposition == "adopted" and decision_checks_changed(ctx, decisions[-1]["data"]))
    return {"adoption": disposition, "needs_review": bool(held or active or conflicting_reports or evidence_missing or stale_sources or stale_ci),
            "changed_external_checks": stale_ci,
            "unavailable_evidence": evidence_missing, "changed_source_decisions": stale_sources,
            "decision": decisions[-1]["id"] if decisions else None, "open_objections": held,
            "conflicting_reports": conflicting_reports,
            "impacts": [r["id"] for r in impacts], "active_impacts": active, "withdrawal": withdrawal,
            "replacement": replacement}


def changed_decisions(ctx, snapshot):
    stale = []
    for receipt in snapshot.get("required_evidence", []):
        row = ctx.db.execute(
            "SELECT id FROM records WHERE project=? AND kind='decision' AND json_extract(data,'$.claim')=? "
            "ORDER BY rowid DESC LIMIT 1", (ctx.project, receipt["claim"])).fetchone()
        if not row or row["id"] != receipt["decision"]:
            stale.append(receipt["claim"])
    return stale


def attempt_advisory(ctx, attempt):
    snapshot = ctx.get("snapshot", attempt["data"]["input_snapshot"])["data"]["inputs"]
    impacts = matching(ctx, "impact", "target", attempt["id"])
    changed = changed_decisions(ctx, snapshot)
    blocker = ancestry_blocker(ctx, snapshot["required_claims"])
    from .work_inputs import changed_basis
    return {"needs_review": bool(blocker or changed or changed_basis(ctx, snapshot)), "blocking_dependency": blocker,
            "changed_source_decisions": changed, "impacts": [i["id"] for i in impacts]}



def ancestry_blocker(ctx, identifiers):
    pending = deque(identifiers)
    visited = set()
    while pending:
        identifier = pending.popleft()
        if identifier in visited:
            continue
        visited.add(identifier)
        claim = ctx.get("claim", identifier)
        state = local_state(ctx, claim)
        if state["adoption"] != "adopted" or state["needs_review"] or state["replacement"] or state["withdrawal"] or frozen_inputs_changed(ctx, claim):
            return identifier
        pending.extend(claim["data"].get("required_claims", []))
    return None


def frozen_inputs_changed(ctx, claim):
    from .organization import current
    from .work_inputs import changed_basis, task_node
    frozen = ctx.get("snapshot", claim["data"]["input_snapshot"])["data"]["inputs"]
    plan = current(ctx)
    if frozen.get("execution", {}).get("prerequisites") or frozen.get("input_manifests"):
        return changed_basis(ctx, frozen, plan)
    # Even a snapshot taken before the task was mapped has a current execution contract.
    node = task_node(ctx, plan, frozen["revision"])
    return bool(node and node.get("depends_on"))


def current_state(ctx, claim):
    state = local_state(ctx, claim)
    blocker = ancestry_blocker(ctx, claim["data"].get("required_claims", []))
    state["execution_inputs_changed"] = frozen_inputs_changed(ctx, claim)
    if state["execution_inputs_changed"]:
        state["needs_review"] = True
    if blocker:
        state["needs_review"] = True
        state["blocking_dependency"] = blocker
    if (state["adoption"] == "adopted" and state["needs_review"]
            or state["adoption"] == "proposed" and state["execution_inputs_changed"]):
        state["adoption"] = "needs_review"
    return state


def require_usable(ctx, ids):
    blocker = ancestry_blocker(ctx, ids)
    if blocker:
        raise Error("dependency_needs_review", f"Required claim {blocker} lacks current usable adoption.", 409)


def required_evidence(ctx, ids):
    """Capture the exact authority + evidence receipt for each adopted input."""
    require_usable(ctx, ids)
    receipts = []
    for identifier in ids:
        claim = ctx.get("claim", identifier)
        state = local_state(ctx, claim)
        decision = ctx.get("decision", state["decision"])
        data = decision["data"]
        receipts.append({"claim": identifier, "revision": data["revision"], "manifest": data["manifest"],
                         "review": data["review"], "report": data["report"], "decision": decision["id"],
                         "scope": data["scope"]})
    return receipts


def adoption_gate(ctx, claim, revision, review, report):
    require_usable(ctx, claim["data"].get("required_claims", []))
    state = current_state(ctx, claim)
    if state["withdrawal"] or state["needs_review"] or state["replacement"]:
        raise Error("revision_requires_correction", "Submit a corrected claim revision for fresh review.", 409)
    if revision["data"]["kind"] == "synthesis":
        if claim["data"].get("open_gaps") != [] or not claim["data"].get("compatibility"):
            raise Error("unresolved_synthesis", "Synthesis needs a complete scope analysis.", 409)
        snapshot = ctx.get("snapshot", claim["data"]["input_snapshot"])["data"]["inputs"]
        if snapshot.get("required_evidence") != required_evidence(ctx, revision["data"]["required_claims"]):
            raise Error("source_decision_changed", "Review a new submission against the current source decisions.", 409)


def descendants(ctx, identifier):
    outgoing = defaultdict(list)
    for claim in ctx.rows("claim"):
        from .work_inputs import sources
        inputs = ctx.get("snapshot", claim["data"]["input_snapshot"])["data"]["inputs"]
        for source in set(inputs.get("required_claims", []) + sources(ctx,inputs)):
            outgoing[source].append(claim["id"])
    # One shortest path per affected subject and trigger. Other edges remain in the frozen claims.
    paths = {identifier: [identifier]}
    pending = deque([identifier])
    while pending:
        source = pending.popleft()
        for target in outgoing[source]:
            if target not in paths:
                paths[target] = [*paths[source], target]
                pending.append(target)
    return paths


def propagate(ctx, claim, event, reason, include_source):
    paths = descendants(ctx, claim["id"])
    impact_ids = []

    def flag(kind, target, path):
        impact = ctx.put("impact", {"trigger": event, "source": claim["id"], "target": target,
                                   "target_kind": kind, "path": path, "reason": reason})
        impact_ids.append(impact["id"])

    for target, path in paths.items():
        if include_source or target != claim["id"]:
            flag("claim", target, path)
    for row in ctx.db.execute(
            "SELECT id FROM workflow_attempts WHERE project=? AND status IN ('running','blocked')",
            (ctx.project,)):
        attempt = ctx.get("attempt", row["id"])
        snapshot = ctx.get("snapshot", attempt["data"]["input_snapshot"])
        from .work_inputs import sources
        frozen = snapshot["data"]["inputs"]
        affected = [paths[source] for source in frozen["required_claims"] + sources(ctx,frozen) if source in paths]
        if affected:
            flag("attempt", attempt["id"], min(affected, key=len) + [attempt["id"]])
    return impact_ids


def compare_math_reports(ctx, claim, report):
    # A pass/fail disagreement on the same frozen subject and rule requires review.
    # Timeouts, unavailable infrastructure and structural synthesis checks can legitimately vary.
    outcome = report["data"]["aggregate_outcome"]
    if claim["data"]["kind"] not in ("counterexample", "modular_counterexample", "research") or outcome not in ("pass", "fail"):
        return
    other = "fail" if outcome == "pass" else "pass"
    earlier = ctx.db.execute(
        "SELECT id FROM records WHERE project=? AND kind='report' AND json_extract(data,'$.claim')=? "
        "AND json_extract(data,'$.aggregate_outcome')=? ORDER BY rowid DESC LIMIT 1",
        (ctx.project, claim["id"], other)).fetchone()
    if not earlier:
        return
    conflict = ctx.put("report_conflict", {"claim": claim["id"], "report": report["id"],
        "opposing_report": earlier["id"], "revision": claim["data"]["revision"], "manifest": claim["data"]["manifest"]})
    propagate(ctx, claim, conflict["id"], "Conflicting outcomes on the same fixed submission and verification plan.", include_source=True)


def checker_impacts(ctx, claim, event_id, reason):
    return propagate(ctx, claim, event_id, reason, include_source=True)


def withdraw(ctx, body):
    claim = ctx.get("claim", text_field(body, "claim"))
    previous = ctx.get("decision", text_field(body, "decision"))
    state = local_state(ctx, claim)
    if ctx.agent or ctx.owner == claim["owner"]:
        raise Error("independent_authority_required", "Withdrawal needs a separate authorized human.", 403)
    if state["decision"] != previous["id"] or state["adoption"] != "adopted":
        raise Error("decision_conflict", "Only the current adoption can be withdrawn.", 409)
    reason = text_field(body, "rationale")
    data = previous["data"]
    withdrawal = ctx.put("decision", {
        "claim": claim["id"], "revision": data["revision"], "manifest": data["manifest"],
        "report": data["report"], "review": data["review"], "policy": data["policy"],
        "policy_sha256": data["policy_sha256"], "scope": data["scope"], "previous": previous["id"],
        "decision": "adoption_retracted", "rationale": reason,
        "authority": {"actor": ctx.actor, "owner": ctx.owner, "role": ctx.role, "project": ctx.project},
    })["id"]
    impact_ids = propagate(ctx, claim, withdrawal, reason, include_source=False)
    ctx.audit("withdraw", withdrawal, {"claim": claim["id"], "impacts": len(impact_ids)})
    return {"decision": withdrawal, "impacts": impact_ids}


def resolve_objection(ctx, body):
    """Disposition addresses exactly one adverse review, bound to the current decision/evidence."""
    from .verification import _latest, _reviewable_report
    objection = ctx.get("review", text_field(body, "objection"))
    claim = ctx.get("claim", objection["data"]["claim"])
    if objection["data"]["verdict"] not in ("revise", "oppose"):
        raise Error("not_objection", "Choose an adverse review on this claim.", 422)
    if ctx.agent or ctx.owner in (claim["owner"], objection["owner"]):
        raise Error("independent_authority_required", "Disposition needs a separate authorized human.", 403)
    prior = matching(ctx, "objection_resolution", "objection", objection["id"])
    if prior and effective_resolution(ctx, prior[-1]):
        raise Error("already_resolved", "This objection already has a recorded disposition.", 409)
    previous = _latest(ctx, "decision", claim["id"])
    previous_id = previous["id"] if previous else None
    if "previous_decision" not in body or body["previous_decision"] != previous_id:
        raise Error("decision_conflict", "Supply the current decision ID, or null for a proposed claim.", 409)
    review = _latest(ctx, "review", claim["id"])
    report = _reviewable_report(ctx, claim["id"])
    if body.get("review") != review["id"] or body.get("report") != report["id"] or review["data"]["report"] != report["id"]:
        raise Error("stale_evidence", "Examine the latest review and report for this claim.", 409)
    outcome = body.get("outcome")
    if outcome not in ("dismissed", "requires_revision"):
        raise Error("invalid_disposition", "Use dismissed or requires_revision.", 422)
    if outcome == "dismissed":
        if not acceptable_recovery_review(ctx, review["id"]):
            raise Error("independence_required", "Contract requires independently declared review.", 409)
        if (review["data"]["verdict"] != "support" or review["owner"] == claim["owner"] or
                not meets_policy(report["data"]) or report["data"]["provenance"] == "author_self_check"):
            raise Error("insufficient_review", "Dismissal requires current nonauthor support and a passing reviewer check.", 409)
    if not matching(ctx, "impact", "trigger", objection["id"]):
        # Pre-hardening reviews had no materialized graph. Record today's observed
        # edges before handling them; timestamps do not pretend to be the review date.
        propagate(ctx, claim, objection["id"], objection["data"]["rationale"], include_source=True)
    resolution = ctx.put("objection_resolution", {"claim": claim["id"], "objection": objection["id"],
        **({"previous_resolution":prior[-1]["id"]} if prior else {}),
        "review": review["id"], "report": report["id"], "previous_decision": previous_id,
        "outcome": outcome, "rationale": text_field(body, "rationale")})
    ctx.audit("resolve-objection", resolution["id"], {"objection": objection["id"]})
    return {"resolution": resolution["id"], "outcome": outcome}


def reaffirm(ctx, claim, impact, body):
    """Only a dismissed, unchanged upstream premise may be reaffirmed in place."""
    from .verification import _latest, _reviewable_report, is_suspended
    if impact["data"]["source"] == claim["id"]:
        raise Error("source_objection", "Use resolve-objection on the source.", 409)
    resolutions = matching(ctx, "objection_resolution", "objection", impact["data"]["trigger"])
    if (not resolutions or resolutions[-1]["data"]["outcome"] != "dismissed"
            or not effective_resolution(ctx, resolutions[-1])):
        raise Error("unresolved_trigger", "This impact requires corrected inputs or an explicit objection dismissal.", 409)
    state = local_state(ctx, claim)
    if not state["decision"] or state["decision"] != body.get("previous_decision"):
        raise Error("decision_conflict", "Supply the current target adoption ID.", 409)
    if (state["adoption"] != "adopted" or state["withdrawal"] or state["replacement"] or
            state["changed_source_decisions"] or state["unavailable_evidence"] or state["open_objections"] or
            state["changed_external_checks"] or state["conflicting_reports"] or frozen_inputs_changed(ctx, claim)):
        raise Error("revision_requires_correction", "The pinned claim, inputs or evidence still require correction.", 409)
    require_usable(ctx, claim["data"].get("required_claims", []))
    latest = _latest(ctx, "review", claim["id"])
    report = _reviewable_report(ctx, claim["id"])
    if (body.get("review") != latest["id"] or latest["data"]["report"] != report["id"] or
            latest["data"]["verdict"] != "support" or latest["owner"] == claim["owner"] or
            not meets_policy(report["data"]) or report["data"]["provenance"] == "author_self_check" or
            is_suspended(ctx, report["data"]["checker_sha256"])):
        raise Error("stale_evidence", "Current supporting review and usable evidence are required.", 409)
    if not acceptable_recovery_review(ctx, latest["id"]):
        raise Error("independence_required", "Contract requires independently declared review.", 409)
    return {"review": latest["id"], "report": report["id"], "decision": state["decision"],
            "resolution": resolutions[-1]["id"]}


def reassess(ctx, body):
    impact = ctx.get("impact", text_field(body, "impact"))
    target = impact["data"]["target"]
    if impact["data"]["target_kind"] != "claim":
        raise Error("ongoing_attempt", "Submit a new attempt with corrected inputs.", 409)
    claim = ctx.get("claim", target)
    if ctx.agent or ctx.owner == claim["owner"]:
        raise Error("independent_authority_required", "Reassessment requires a separate authorized human.", 403)
    disposition = body.get("disposition")
    if disposition not in ("requires_revision", "superseded", "reaffirmed"):
        raise Error("invalid_disposition", "Use requires_revision, superseded, or reaffirmed.", 422)
    replacement = None
    if disposition == "superseded":
        replacement = ctx.get("claim", text_field(body, "replacement"))
        require_usable(ctx, [replacement["id"]])
        old_task = ctx.get("revision", claim["data"]["revision"])["data"]["task"]
        new_task = ctx.get("revision", replacement["data"]["revision"])["data"]["task"]
        if old_task != new_task or replacement["id"] == target:
            raise Error("incompatible_replacement", "Replacement must address the same task.", 409)
    previous = matching(ctx, "reassessment", "impact", impact["id"])
    previous_id = previous[-1]["id"] if previous else None
    if body.get("previous") != previous_id:
        raise Error("reassessment_conflict", "Supply the latest reassessment ID.", 409)
    evidence = reaffirm(ctx, claim, impact, body) if disposition == "reaffirmed" else {}
    new = ctx.put("reassessment", {**evidence, "impact": impact["id"], "target": target, "previous": previous_id,
                                  "disposition": disposition, "rationale": text_field(body, "rationale"),
                                  "replacement": replacement["id"] if replacement else None})
    ctx.audit("reassess", new["id"], {"impact": impact["id"]})
    return {"reassessment": new["id"], "disposition": disposition}


CREDIT_ROLES = {"question": "conceptualization", "revision": "task_design", "contribution": "investigation",
                "report": "verification_request", "review": "semantic_review", "decision": "integration",
                "reassessment": "correction", "objection_resolution": "correction"}


def ledger(ctx):
    items = []
    for kind, role in CREDIT_ROLES.items():
        for record in ctx.rows(kind):
            data = record["data"]
            entry = {"subject": record["id"], "kind": kind, "actor": record["actor"],
                     "owner": record["owner"], "created": record["created"], "role": role}
            for key in ("claim", "revision", "attempt", "manifest", "ai_disclosure", "decision", "provenance"):
                if key in data:
                    entry[key] = data[key]
            if kind == "contribution" and ctx.get("claim", data["claim"])["data"]["kind"] == "synthesis":
                entry["role"] = "synthesis"
            items.append(entry)
    return {"entries": items, "disputes": ctx.rows("attribution_dispute"),
            "resolutions": ctx.rows("attribution_resolution")}


def dispute(ctx, body):
    kind = text_field(body, "kind")
    if kind not in CREDIT_ROLES:
        raise Error("invalid_subject", "Choose a record represented in the contribution ledger.", 422)
    subject = ctx.get(kind, text_field(body, "subject"))
    new = ctx.put("attribution_dispute", {"subject": subject["id"], "kind": kind,
                                         "original_owner": subject["owner"],
                                         "requested_credit": text_field(body, "requested_credit"),
                                         "rationale": text_field(body, "rationale")})
    ctx.audit("attribution-dispute", new["id"], {"subject": subject["id"]})
    return {"dispute": new["id"]}


def resolve(ctx, body):
    dispute = ctx.get("attribution_dispute", text_field(body, "dispute"))
    if ctx.agent or ctx.owner in {dispute["owner"], dispute["data"]["original_owner"]}:
        raise Error("separate_resolver", "A separate authorized person must resolve this dispute.", 403)
    if matching(ctx, "attribution_resolution", "dispute", dispute["id"]):
        raise Error("already_resolved", "This dispute already has a resolution.", 409)
    outcome = body.get("outcome")
    if outcome not in ("confirmed", "declined"):
        raise Error("invalid_outcome", "Use confirmed or declined.", 422)
    new = ctx.put("attribution_resolution", {"dispute": dispute["id"], "subject": dispute["data"]["subject"],
                                           "outcome": outcome, "requested_credit": dispute["data"]["requested_credit"],
                                           "rationale": text_field(body, "rationale")})
    ctx.audit("attribution-resolve", new["id"], {"dispute": dispute["id"]})
    return {"resolution": new["id"]}


def handle(ctx, action, body):
    if action == "impacts":
        return {"impacts": ctx.rows("impact"), "reassessments": ctx.rows("reassessment"),
                "objections": [ctx.unpack(r) for r in ctx.db.execute(
                    "SELECT * FROM records WHERE project=? AND kind='review' "
                    "AND json_extract(data,'$.verdict') IN ('oppose','revise') ORDER BY rowid", (ctx.project,))],
                "resolutions": ctx.rows("objection_resolution")}
    if action == "ledger":
        return ledger(ctx)
    actions = {"withdraw": withdraw, "reassess": reassess, "resolve-objection": resolve_objection, "attribution-dispute": dispute,
               "attribution-resolve": resolve}
    return actions[action](ctx, body)
