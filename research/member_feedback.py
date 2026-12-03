"""Author-facing scientific feedback and validated, append-only revision links."""
from . import integration, verification
from .store import Error, canonical, digest
from .workflow import head, invalid, string

MAX_RESPONSES = 16
OBJECTION_PAGE = 4


def owned_claim(ctx, identifier):
    row = ctx.db.execute(
        "SELECT * FROM records WHERE project=? AND actor=? AND owner=? AND kind='claim' AND id=?",
        (ctx.project, ctx.actor, ctx.owner, identifier)).fetchone()
    if not row:
        raise Error("not_found", "No matching submission for this execution identity.", 404)
    return ctx.unpack(row)


def bound_review(ctx, claim, identifier):
    row = ctx.db.execute(
        "SELECT * FROM records WHERE project=? AND kind='review' AND id=? AND json_extract(data,'$.claim')=?",
        (ctx.project, identifier, claim)).fetchone()
    if not row:
        raise Error("not_found", "No matching review for this submission.", 404)
    return ctx.unpack(row)


def review_view(record):
    data = record["data"]
    return {"review": record["id"], "created": record["created"],
            **{k: data[k] for k in ("claim", "revision", "report", "report_sha256", "scope", "verdict", "rationale")},
            "requested_changes": data.get("requested_changes", data["rationale"] if data["verdict"] == "revise" else None)}


def report_view(record):
    if not record:
        return {"report": None, "outcome": "unchecked", "checks": []}
    data = record["data"]
    # In particular, synthesis checks can contain receipts for other authors' claims.
    # Expose only the acting member's own diagnostics and the declared scientific scope.
    fields = ("id", "outcome", "reason", "scope", "limitations", "measurements", "open_gaps")
    return {"report": record["id"], "outcome": data["aggregate_outcome"],
            **{k: data[k] for k in ("claim", "revision", "manifest", "method", "limitations", "provenance",
                                    "subject_sha256", "manifest_sha256", "checker_sha256")},
            "checks": [{k: check[k] for k in fields if k in check} for check in data["checks"]]}


def adoption_view(ctx, claim, state):
    reasons = []
    for field, code in (("open_objections", "adverse_review"), ("active_impacts", "active_impact"),
                        ("conflicting_reports", "conflicting_reports"), ("unavailable_evidence", "evidence_unavailable"),
                        ("changed_source_decisions", "premise_decision_changed"), ("blocking_dependency", "premise_unusable"),
                        ("execution_inputs_changed", "execution_inputs_changed"), ("withdrawal", "adoption_retracted"), ("replacement", "replacement_adopted")):
        if state.get(field):
            reasons.append(code)
    result = {"status": state["adoption"], "decision": state["decision"], "needs_review": state["needs_review"],
              "reasons": reasons, "conflicting_reports": state["conflicting_reports"],
              "changed_required_claims": state["changed_source_decisions"]}
    if state["active_impacts"]:
        impact = ctx.get("impact", state["active_impacts"][-1])
        event = impact["data"]
        trigger = ctx.db.execute("SELECT kind FROM records WHERE project=? AND id=?",
                                 (ctx.project, event["trigger"])).fetchone()
        basis = {"impact": impact["id"], "created": impact["created"], "trigger_kind": trigger["kind"]}
        if event["source"] == claim["id"]:
            # A local notice, adverse review or certificate conflict directly affects the author's own claim.
            basis["trigger"] = event["trigger"]
        elif len(event["path"]) >= 2 and event["path"][-2] in claim["data"]["required_claims"]:
            # The direct input was pinned in this claim. Keep remote authors' review text, IDs and paths private.
            basis["affected_required_claim"] = event["path"][-2]
        result["latest_impact"] = basis
    if state["decision"]:
        data = ctx.get("decision", state["decision"])["data"]
        result.update({k: data[k] for k in ("claim", "revision", "manifest", "report", "review", "rationale", "scope")})
        result["disposition"] = data["decision"]
    return result


def feedback(ctx, body):
    if set(body) - {"claim", "review", "cursor"}:
        invalid("Specify your submission, optionally a review on it or an open-objection page cursor.")
    identifier = string(body, "claim", 128)
    claim = owned_claim(ctx, identifier)
    data = claim["data"]
    if "review" in body:
        review = bound_review(ctx, identifier, string(body, "review", 128))
        report = ctx.get("report", review["data"]["report"])
    else:
        review = verification._latest(ctx, "review", identifier)
        report = verification._reviewable_report(ctx, identifier)
    state = integration.current_state(ctx, claim)
    open_ids = list(reversed(state["open_objections"]))
    if "cursor" in body:
        cursor = string(body, "cursor", 128)
        if cursor not in open_ids:
            invalid("Open objections changed or cursor is invalid; read the first page again.")
        open_ids = open_ids[open_ids.index(cursor) + 1:]
    page = open_ids[:OBJECTION_PAGE]
    objections = []
    for key in page:
        item = review_view(bound_review(ctx, identifier, key))
        resolutions = integration.matching(ctx, "objection_resolution", "objection", key)
        if resolutions:
            resolution = resolutions[-1]
            item["resolution"] = {"id": resolution["id"], "outcome": resolution["data"]["outcome"],
                                  "effective": integration.effective_resolution(ctx, resolution),
                                  "rationale": resolution["data"]["rationale"]}
        objections.append(item)
    task = ctx.get("revision", data["revision"])["data"]["task"]
    return {"claim": identifier, "subject_sha256": digest(canonical(data)), "attempt": data["attempt"],
            "manifest": data["manifest"], "revision": data["revision"], "revision_of": data.get("revision_of"),
            "responds_to": data.get("responds_to", []), "verification": report_view(report),
            "review": review_view(review) if review else None, "open_objections": objections,
            "next_cursor": page[-1] if len(open_ids) > OBJECTION_PAGE else None,
            "adoption": adoption_view(ctx, claim, state),
            "resubmit": {"mode": "new_lease", "task": task, "current_revision": head(ctx, "revision", task)}}


def revision_link(ctx, body, attempt, revision, mode):
    if "revision_of" not in body and "responds_to" not in body:
        return {}
    if ctx.agent and not ctx.db.execute(
            "SELECT 1 FROM auth.members m,json_each(m.scopes) s WHERE m.project=? AND m.actor=? AND s.value='my-feedback'",
            (ctx.project, ctx.actor)).fetchone():
        raise Error("scope_denied", "Responding to feedback requires explicit my-feedback delegation.", 403)
    if mode != "submit":
        invalid("Claim a fresh lease on the same task before submitting a revision.")
    parent = string(body, "revision_of", 128)
    replies = body.get("responds_to")
    if (not isinstance(replies, list) or not 1 <= len(replies) <= MAX_RESPONSES or
            any(not isinstance(key, str) or not 1 <= len(key) <= 128 for key in replies) or
            len(replies) != len(set(replies))):
        invalid("responds_to requires 1..16 distinct review or objection IDs on the original submission.")
    prior = ctx.db.execute(
        "SELECT old_revision.rowid AS old_position, json_extract(old_revision.data,'$.task') AS task FROM records c "
        "JOIN records old_revision ON old_revision.id=json_extract(c.data,'$.revision') AND old_revision.project=c.project "
        "WHERE c.project=? AND c.kind='claim' AND c.id=? AND c.actor=? AND c.owner=?",
        (ctx.project, parent, ctx.actor, ctx.owner)).fetchone()
    if not prior or prior["task"] != revision["data"]["task"]:
        invalid("The original must be your own submission on the same task.")
    # rowid distinguishes actions in the same second and refers to the existing records in this database.
    position = ctx.db.execute("SELECT rowid FROM records WHERE id=?", (revision["id"],)).fetchone()[0]
    if position < prior["old_position"]:
        invalid("The new submission must use the same or a later revision of the task.")
    matches = ctx.db.execute(
        "SELECT count(*) FROM records r WHERE r.project=? AND r.kind='review' AND json_extract(r.data,'$.claim')=? "
        "AND r.id IN (SELECT value FROM json_each(?)) AND r.rowid < (SELECT rowid FROM records WHERE id=?)",
        (ctx.project, parent, canonical(replies).decode(), attempt["id"])).fetchone()[0]
    if matches != len(replies):
        invalid("Claim a fresh lease after the cited reviews and respond only to reviews of your original submission.")
    return {"revision_of": parent, "responds_to": replies}
