"""Material handoffs on approved execution edges, independent of scientific premises."""
import base64
import json

from . import contracts, integration, workflow
from .artifacts import entry_bytes
from .store import Error, canonical, digest

CHUNK_BYTES = 65536
CONDITIONS = ("submitted", "verified", "adopted", "merged")


def validate(ctx, node, nodes):
    rules = node.get("handoffs", {})
    dependencies = node.get("depends_on", [])
    if (not isinstance(rules, dict) or not rules.keys() <= set(dependencies)
            or len(rules) > 16 or len(set(dependencies)) != len(dependencies)):
        workflow.invalid("Select distinct execution prerequisites and configure up to 16 material handoffs")
    for key, rule in rules.items():
        if (not isinstance(rule, dict) or set(rule) - {"condition", "files", "submission"}
                or rule.get("condition") not in CONDITIONS):
            workflow.invalid("Specify submitted, verified, adopted or merged for each handoff")
        names = rule.get("files")
        if (not isinstance(names, list) or not all(contracts.artifact_path(n) for n in names)
                or len(set(names)) != len(names)):
            workflow.invalid("Select distinct deliverable paths for the handoff")
        upstream = ctx.get("revision", workflow.string(nodes[key], "revision", 128))
        contract = upstream["data"].get("contract")
        if rule["condition"] == "merged" and not (contract or {}).get("github"):
            workflow.invalid("The merged handoff condition requires a GitHub research task")
        outputs = {x["path"] for x in contract["outputs"]} if contract else upstream["data"]["required_outputs"]
        if set(names) - set(outputs):
            workflow.invalid("Only declared outputs of the fixed upstream revision can be handed off")
        if "submission" in rule:
            claim = ctx.get("claim", workflow.string(rule, "submission", 128))
            if claim["data"]["revision"] != upstream["id"]:
                workflow.invalid("The selected submission must belong to this upstream task version")


def selected_manifest(ctx, manifest, names):
    """Load only authorized file contents for file-backed sources."""
    from . import blobstore
    from .verification import _integrity
    row = ctx.db.execute("""SELECT data FROM records WHERE project=? AND kind='manifest' AND id=?
        AND json_extract(data,'$.storage')='filesystem' AND NOT EXISTS
        (SELECT 1 FROM auth.tombstones WHERE project=? AND manifest=?)""",
        (ctx.project, manifest, ctx.project, manifest)).fetchone()
    if row:
        package = json.loads(row["data"])
        descriptors = {k: {"size": e["size"], "sha256": e["sha256"]} for k, e in package["files"].items()}
        valid = package["digest"] == digest(canonical(descriptors))
        if valid:
            for name in descriptors if names is None else names:
                if name in descriptors:
                    blobstore.read_range(blobstore.root(ctx.db), ctx.project, descriptors[name], 0, 0)
    else:
        package = ctx.get("manifest", manifest)["data"]
        valid = _integrity(package)
    if not valid:
        raise Error("evidence_corrupt", "Manifest differs from its digest", 409)
    return package


def receipt(ctx, revision, rule):
    explicit = rule is not None
    rule = rule or {"condition": "submitted", "files": []}
    identifier = rule.get("submission")
    if identifier is None:
        row = ctx.db.execute("SELECT id FROM records WHERE project=? AND kind='claim' "
                             "AND json_extract(data,'$.revision')=? ORDER BY rowid DESC LIMIT 1",
                             (ctx.project, revision)).fetchone()
        identifier = row[0] if row else None
    item = {"revision": revision, "submission": identifier}
    if explicit:
        item.update(condition=rule["condition"], files=[])
    if identifier is None:
        return item
    row = ctx.get("claim", identifier)
    claim = row["data"]
    # A verified, adopted or merged receipt relies on the whole upstream
    # evidence package, even when the consumer may read only one file.
    evidence_names = rule["files"] if explicit and rule["condition"] == "submitted" else None
    state = integration.local_state(ctx, row, evidence_names)
    if state["unavailable_evidence"]:
        return {**item, "blocked": "material_unavailable"}
    if state["withdrawal"] or state["replacement"] or corrected(ctx,identifier):
        return {**item, "blocked": "upstream_withdrawn"}
    upstream = ctx.get("revision", revision)["data"]
    if workflow.head(ctx, "revision", upstream["task"]) != revision:
        return {**item, "blocked": "upstream_revision_changed"}
    if not explicit:
        return item
    from .verification import _reviewable_report
    try:
        manifest = selected_manifest(ctx, claim["manifest"], rule["files"])
        if manifest.get("revision") != revision:
            return {**item, "blocked": "material_unavailable"}
    except Error as exc:
        if exc.code not in {"evidence_corrupt", "evidence_unavailable", "input_unavailable", "not_found"}:
            raise
        return {**item, "blocked": "material_unavailable"}
    item.update(manifest=claim["manifest"], manifest_digest=manifest["digest"])
    for name in rule["files"]:
        entry = manifest["files"].get(name)
        if entry is None:
            return {**item, "blocked": "selected_file_missing"}
        item["files"].append({"name": name, "size": entry["size"], "sha256": entry["sha256"]})
    if rule["condition"] == "verified":
        report = _reviewable_report(ctx, identifier)
        if (not report or report["data"]["aggregate_outcome"] != "pass"
                or report["data"]["manifest"] != item["manifest"]
                or report["data"]["provenance"] != "reviewer_requested" or state["needs_review"]):
            return {**item, "blocked": "awaiting_verification"}
        item["report"] = report["id"]
    if rule["condition"] in ("adopted", "merged"):
        if state["adoption"] != "adopted" or state["needs_review"]:
            return {**item, "blocked": "awaiting_adoption"}
        item["decision"] = state["decision"]
    if rule["condition"] == "merged":
        return merge_receipt(ctx, row, item, state)
    return item


def merge_receipt(ctx, claim, item, state):
    from . import github_research
    assessment = github_research.readiness(ctx, claim, science=state)
    pending = {"sync_needed", "pr_subject_changed", "material_changed", "identity_reauthorization_needed"}
    unavailable = {**item, "blocked": "awaiting_confirmed_merge"}
    if not assessment.get("merged") or pending.intersection(assessment["reasons"]):
        return unavailable
    binding = ctx.get("github_submission", assessment["binding"])
    latest = github_research.latest(ctx, "github_merge_receipt", "binding", binding["id"])
    if not latest:
        return unavailable
    observed = latest["data"]
    pr, _ = github_research.observation(ctx, binding["data"]["repository_id"], binding["data"]["pr"])
    expected = {"claim": claim["id"], "head": binding["data"]["head"], "base": binding["data"]["base"],
                "generation": ctx.generation}
    if (binding["data"]["manifest"] != item["manifest"] or binding["data"]["revision"] != item["revision"]
            or observed.get("result") != "materials_matched" or not observed.get("handoff")
            or observed.get("merge_sha") != pr.get("merge_commit_sha")
            or any(observed.get(k) != v for k, v in expected.items())):
        return unavailable
    handoff = ctx.get("github_merge_handoff", observed["handoff"])["data"]
    if (any(handoff.get(k) != v for k, v in expected.items())
            or handoff["binding"] != binding["id"] or handoff["decision"] != item["decision"]):
        return unavailable
    return {**item, "github_submission": binding["id"], "merge_handoff": observed["handoff"],
            "merge_receipt": latest["id"], "merge_sha": observed["merge_sha"]}


def task_node(ctx, plan, revision):
    if getattr(ctx, "_map_index", (False,))[0] != plan["id"]:
        nodes = plan["data"]["nodes"]
        ctx._map_index = plan["id"], {n["revision"]: n for n in nodes.values() if n["type"] == "task"}
    return ctx._map_index[1].get(revision)


def direct(ctx, plan, revision):
    nodes = plan["data"]["nodes"]
    node = task_node(ctx, plan, revision)
    if node is None:
        return {}
    edges = [receipt(ctx, nodes[key]["revision"], node.get("handoffs", {}).get(key))
             for key in node.get("depends_on", [])]
    return {"plan": plan["id"], "prerequisites": edges}


def material_sources(ctx, inputs):
    ids = [r["manifest"] for r in inputs.get("input_manifests", [])]
    if not ids:
        return []
    rows = ctx.db.execute("SELECT id FROM records WHERE project=? AND kind='claim' AND "
                          "json_extract(data,'$.manifest') IN (SELECT value FROM json_each(?))",
                          (ctx.project,json.dumps(ids)))
    return [r["id"] for r in rows]


def sources(ctx, inputs):
    edges = [e["submission"] for e in inputs.get("execution", {}).get("prerequisites", []) if e.get("submission")]
    return edges + material_sources(ctx,inputs)


def corrected(ctx, claim):
    return bool(ctx.db.execute("SELECT 1 FROM records WHERE project=? AND kind='claim' "
                               "AND json_extract(data,'$.revision_of')=? LIMIT 1",(ctx.project,claim)).fetchone())


def receipt_set(edges):
    # The order in which an expert selected prerequisites or paths has no meaning.
    by_revision = {}
    for edge in edges:
        if "files" in edge:
            edge = {**edge, "files": sorted(edge["files"], key=lambda f: f["name"])}
        by_revision[edge["revision"]] = edge
    return by_revision


def fixed_selections(ctx, plan_id, revision, plan=None):
    # Exports and search pages can compare many submissions against the same immutable maps.
    if not hasattr(ctx, "_fixed_selections"):
        ctx._fixed_selections = {}
    if plan_id not in ctx._fixed_selections:
        nodes = (plan or ctx.get("research_plan", plan_id))["data"]["nodes"]
        by_revision = {}
        for node in nodes.values():
            pins = {nodes[key]["revision"]: rule["submission"] for key, rule in node.get("handoffs", {}).items()
                    if "submission" in rule}
            if pins:
                by_revision[node["revision"]] = pins
        ctx._fixed_selections[plan_id] = by_revision
    return ctx._fixed_selections[plan_id].get(revision, {})


def route_changed(ctx, plan, inputs, live):
    frozen = inputs.get("execution", {})
    old = frozen.get("prerequisites", [])
    if any(edge.get("blocked") or not edge["submission"] for edge in live):
        return True
    if not old or not live:
        return bool(old) != bool(live)
    if old != live and receipt_set(old) != receipt_set(live):
        return True
    if frozen["plan"] != plan["id"]:
        # Pinning an explicit version can yield the same receipt as following the latest version.
        revision = inputs["revision"]
        return fixed_selections(ctx, frozen["plan"], revision) != fixed_selections(ctx, plan["id"], revision, plan)
    return False


def changed_basis(ctx, inputs, plan=None):
    """Walk frozen submissions only. New selected versions invalidate an edge without following it."""
    from .organization import current
    plan = plan or current(ctx)
    pending = [inputs]
    visited = set()
    while pending:
        frozen = pending.pop()
        execution = frozen.get("execution", {})
        old = execution.get("prerequisites", [])
        if "revision" in frozen:
            live = direct(ctx, plan, frozen["revision"]).get("prerequisites", [])
            if route_changed(ctx, plan, frozen, live):
                return True
        scientific = frozen.get("required_claims", [])
        if integration.changed_decisions(ctx, frozen):
            return True
        refs = frozen.get("input_manifests",[])
        for ref in refs:
            try:
                package = selected_manifest(ctx,ref["manifest"],None)
            except Error as exc:
                if exc.code in {"not_found","input_unavailable","evidence_unavailable","evidence_corrupt"}:
                    return True
                raise
            if package.get("digest") != ref["digest"] or package.get("revision") != ref["revision"]:
                return True
        pinned = material_sources(ctx,frozen)
        edges = [e["submission"] for e in old if e.get("submission")]
        for identifier in dict.fromkeys(scientific + pinned + edges):
            claim = ctx.get("claim", identifier)
            if identifier in scientific:
                state = integration.local_state(ctx, claim)
                if state["adoption"] != "adopted" or state["needs_review"] or state["replacement"] or state["withdrawal"]:
                    return True
            if identifier in pinned:
                state = integration.local_state(ctx,claim)
                if state["withdrawal"] or state["replacement"] or corrected(ctx,identifier):
                    return True
            if identifier not in visited:
                visited.add(identifier)
                pending.append(ctx.get("snapshot", claim["data"]["input_snapshot"])["data"]["inputs"])
    return False


def resolve(ctx, plan, revision):
    result = direct(ctx, plan, revision)
    for edge in result.get("prerequisites", []):
        if edge.get("submission") and not edge.get("blocked"):
            upstream = ctx.get("claim", edge["submission"])
            frozen = ctx.get("snapshot", upstream["data"]["input_snapshot"])["data"]["inputs"]
            if changed_basis(ctx, frozen, plan):
                edge["blocked"] = "upstream_inputs_changed"
    return result


def read_file(ctx, body):
    if set(body) - {"attempt", "manifest", "name", "offset"}:
        workflow.invalid("Specify an attempt, its authorized manifest, a file name and optional offset")
    attempt = workflow.owned_attempt(ctx, body)
    ticket = attempt["data"]
    if "slot" not in ticket:
        raise Error("stale_lease", "Material retrieval requires an active leased attempt", 409)
    workflow.current_lease(ctx, {**ticket, "attempt": attempt["id"]})
    snapshot = ctx.get("snapshot", ticket["input_snapshot"])["data"]
    if snapshot["digest"] != ticket["input_digest"] or snapshot["digest"] != digest(canonical(snapshot["inputs"])):
        raise Error("snapshot_mismatch", "The lease and input snapshot disagree", 409)
    manifest = workflow.string(body, "manifest", 128)
    name = workflow.string(body, "name", 160)
    fixed = snapshot["inputs"].get("execution", {}).get("prerequisites", [])
    def selected(edges):
        return next(((edge, f) for edge in edges if edge.get("manifest") == manifest
                     for f in edge.get("files", []) if f["name"] == name), (None, None))
    edge, file = selected(fixed)
    if not file:
        raise Error("not_found", "No such file was granted for this attempt", 404)
    from .organization import execution_inputs
    live = execution_inputs(ctx, ticket["revision"]).get("prerequisites", [])
    current, current_file = selected(live)
    if not current or current.get("blocked") or current_file != file or edge["submission"] != current["submission"]:
        raise Error("input_unavailable", "The original upstream material or its release is no longer current", 409)
    data = selected_manifest(ctx, manifest, [name])
    if data.get("digest") != edge["manifest_digest"] or name not in data["files"]:
        raise Error("input_unavailable", "The fixed material is unavailable", 409)
    offset = workflow.integer(body, "offset", 0, 0, file["size"])
    if data.get("storage") == "filesystem":
        from . import blobstore
        chunk = blobstore.read_range(blobstore.root(ctx.db), ctx.project, file, offset, CHUNK_BYTES)
    else:
        raw = entry_bytes(data["files"][name])
        if len(raw) != file["size"] or digest(raw) != file["sha256"]:
            raise Error("evidence_corrupt", "The selected bytes no longer match their receipt", 409)
        chunk = raw[offset:offset + CHUNK_BYTES]
    end = offset + len(chunk)
    return {**file, "revision": ticket["revision"], "attempt": attempt["id"], "input_snapshot": ticket["input_snapshot"],
            "manifest": manifest, "offset": offset, "next_offset": end if end < file["size"] else None,
            "base64": base64.b64encode(chunk).decode("ascii")}
