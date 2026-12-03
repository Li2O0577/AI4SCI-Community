"""Project-delegated projections of a task's direct, fixed scientific prerequisites."""
from . import integration, workflow
from .store import Error, canonical, digest


PAGE_PREMISES = 4
MAX_PAGE_BYTES = 256 * 1024
MATERIAL_ERRORS = {"not_found", "input_unavailable", "evidence_corrupt", "digest_mismatch"}


def projection(row, fields):
    return {"id": row["id"], **{key: row["data"][key] for key in fields if key in row["data"]}}


def scientific_premise(ctx, receipt):
    # A required claim grants the adopted scientific account. It does not grant its files,
    # submitting identity, review relationships, checker environment or transitive inputs.
    claim = ctx.get("claim", receipt["claim"])
    revision = ctx.get("revision", receipt["revision"])
    question = ctx.get("question", revision["data"]["question"])
    report = ctx.get("report", receipt["report"])
    review = ctx.get("review", receipt["review"])
    decision = ctx.get("decision", receipt["decision"])
    expected = {"claim": claim["id"], "revision": revision["id"]}
    if (any(any(row["data"].get(k) != value for k, value in expected.items()) for row in (report, review, decision))
            or claim["data"]["revision"] != revision["id"]
            or any(row["data"].get("manifest") != receipt["manifest"] for row in (claim, report, decision))
            or review["data"].get("report") != report["id"]
            or decision["data"].get("review") != review["id"] or decision["data"].get("report") != report["id"]):
        raise Error("snapshot_mismatch", "Stored scientific receipt does not match its subject and decision.", 409)
    subject = projection(claim, ("statement", "scope", "kind", "assumptions", "open_gaps", "compatibility"))
    checks = [{key: check[key] for key in ("id", "method", "scope", "outcome", "reason") if key in check}
              for check in report["data"]["checks"]]
    item = {
        "claim": subject, "revision": revision["id"], "revision_digest": revision["data"]["digest"],
        "question": projection(question, ("scope", "assumptions")),
        "report": {**projection(report, ("method", "limitations", "checker_sha256", "provenance")),
                   "outcome": report["data"]["aggregate_outcome"], "checks": checks},
        "review": projection(review, ("verdict", "scope", "rationale")),
        "decision": projection(decision, ("decision", "scope", "rationale")),
    }
    return {**item, "projection_sha256": digest(canonical(item))}


def material_index(ctx, inputs):
    materials = []
    for reference in inputs:
        try:
            workflow.pinned_materials(ctx, [reference])
            status = "available"
        except Error as exc:
            if exc.code not in MATERIAL_ERRORS:
                raise
            status = exc.code
        materials.append({**reference, "status": status})
    return materials


def read(ctx, body):
    keys = set(body) - {"offset"}
    if keys not in ({"revision"}, {"attempt"}):
        workflow.invalid("Supply one fixed revision to preview or one of your attempts to read its inputs.")
    offset = workflow.integer(body, "offset", 0, 0, 64)
    attempt_id = snapshot_id = None
    if "attempt" in keys:
        attempt_id = workflow.string(body, "attempt", 128)
        row = ctx.db.execute("SELECT id FROM records WHERE project=? AND kind='attempt' AND id=? AND actor=? AND owner=?",
                             (ctx.project, attempt_id, ctx.actor, ctx.owner)).fetchone()
        if not row:
            raise Error("not_found", "No matching attempt for this execution identity.", 404)
        attempt = ctx.get("attempt", attempt_id)["data"]
        snapshot_id = attempt["input_snapshot"]
        saved = ctx.get("snapshot", snapshot_id)["data"]
        inputs = saved["inputs"]
        input_digest = digest(canonical(inputs))
        if input_digest != saved["digest"] or input_digest != attempt["input_digest"] or inputs["revision"] != attempt["revision"]:
            raise Error("snapshot_mismatch", "Attempt and stored snapshot do not match.", 409)
        revision = ctx.get("revision", inputs["revision"])
    else:
        revision = ctx.get("revision", workflow.string(body, "revision", 128))
        if workflow.head(ctx, "revision", revision["data"]["task"]) != revision["id"]:
            raise Error("superseded_revision", "Preview the current task revision or read an existing attempt.", 409)
        if workflow.task_state(ctx, revision["id"])["state"] != "ready":
            raise Error("task_unavailable", "Coordination has stopped new work on this revision.", 409)
        try:
            inputs = workflow.snapshot_inputs(ctx, revision)
        except Error as exc:
            if exc.code == "dependency_needs_review":
                # Existing internal diagnostics can name a transitive claim outside this grant.
                raise Error(exc.code, "A necessary premise or its upstream basis lacks usable adoption.", 409) from exc
            raise
        input_digest = digest(canonical(inputs))

    direct = inputs.get("required_claims", [])
    receipts = inputs.get("required_evidence", [])
    if [item["claim"] for item in receipts] != direct:
        raise Error("context_receipts_unavailable", "Historical snapshot lacks the exact adoption receipts for these inputs.", 409)
    if offset > len(receipts):
        workflow.invalid("offset exceeds the number of direct scientific prerequisites")
    materials = material_index(ctx, inputs.get("input_manifests", []))
    blocker = integration.ancestry_blocker(ctx, direct) if attempt_id else None
    changed = integration.changed_decisions(ctx, inputs) if attempt_id else []
    unavailable = any(item["status"] != "available" for item in materials)
    status = {"needs_review": bool(blocker or changed or unavailable),
              "dependency_cause": workflow.dependency_reason(ctx, blocker)["cause"] if blocker else None,
              "blocking_direct_claim": blocker if blocker in direct else None,
              "changed_source_decisions": changed, "material_unavailable": unavailable,
              "revision_superseded": workflow.head(ctx, "revision", revision["data"]["task"]) != revision["id"]}
    result = {
        "schema": "task-context/v1", "mode": "fixed" if attempt_id else "preview",
        "attempt": attempt_id, "input_snapshot": snapshot_id, "input_digest": input_digest,
        "revision": revision["id"], "revision_digest": inputs["revision_digest"],
        "question": projection(ctx.get("question", inputs["question"]), ("title", "scope", "assumptions", "success_criteria")),
        "status": status, "material_inputs": materials, "scientific_premises": [], "offset": offset,
        "total_premises": len(receipts), "next_offset": None,
    }
    if "contract" in revision["data"]:
        result["contract"] = revision["data"]["contract"]
    from . import organization, work_inputs
    fixed = inputs.get("execution", {})
    plan = organization.current(ctx)
    live = work_inputs.resolve(ctx, plan, revision["id"]) if attempt_id else fixed
    if fixed or live:
        status["plan_changed"] = fixed.get("plan") != live.get("plan")
        edges = live.get("prerequisites", [])
        status["execution_inputs_changed"] = bool(attempt_id and work_inputs.route_changed(ctx, plan, inputs, edges))
        if status["execution_inputs_changed"] or any(edge.get("blocked") or not edge["submission"] for edge in edges):
            status["needs_review"] = True
    if fixed:
        result["execution"] = fixed
        nodes = ctx.get("research_plan",fixed["plan"])["data"]["nodes"]
        key = next(k for k,n in nodes.items() if n.get("revision")==revision["id"])
        path = []
        while key:
            item = nodes[key]
            path.append({"key":key,**{k:item[k] for k in ("type","title","summary") if k in item}})
            key = item.get("parent")
        result["research_path"] = list(reversed(path))
    page = result["scientific_premises"]
    for receipt in receipts[offset:offset + PAGE_PREMISES]:
        page.append(scientific_premise(ctx, receipt))
        if len(canonical(result)) > MAX_PAGE_BYTES - 2:  # allow a two-digit continuation offset
            page.pop()
            if not page:
                raise Error("context_too_large", "One prerequisite exceeds the context page limit. Ask the lead for a narrower contract.", 413)
            break
    if offset + len(page) < len(receipts):
        result["next_offset"] = offset + len(page)
    if len(canonical(result)) > MAX_PAGE_BYTES:
        raise Error("context_too_large", "The fixed question exceeds the readable context limit.", 413)
    return result
