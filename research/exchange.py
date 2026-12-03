"""Inspect a research export offline and optionally rerun its installed, pinned math checks."""
import argparse
import base64
from collections import Counter
import json
from pathlib import Path
import sys

from .artifacts import entry_bytes
from .store import Error, canonical, digest
from . import verification, validators

FORMAT = "research.exchange/v1"
MATH = {"counterexample", verification.MODULAR}


class InvalidArchive(ValueError):
    pass


def insist(condition, message):
    if not condition:
        raise InvalidArchive(message)


def hash_json(value):
    return digest(canonical(value))


def checker_catalog(records, include_sources):
    result = {}
    for record in records:
        if record["kind"] != "revision":
            continue
        revision = record["data"]
        kind, pinned = revision["kind"], revision["checker_digest"]
        key = f"{kind}/{pinned}"
        if key in result:
            continue
        entry = {"kind": kind, "checker_sha256": pinned, "status": "installed_source_unavailable"}
        result[key] = entry
        source = None
        try:
            if kind in MATH:
                local = verification.checker_source(kind)
                if digest(local) == pinned:
                    source = local
            elif kind == "research":
                entry.update(status="digest_only", checks=revision["verification_plan"]["checks"],
                             protocol=validators.PROTOCOL)
            elif kind == "synthesis":
                from .workflow import synthesis_engine

                engine = synthesis_engine(revision["verification_plan"], pinned)
                if engine:
                    source = Path(engine.__file__).read_bytes()
        except OSError:
            pass  # Preserve historical exports when an installed checker was removed.
        if source is not None:
            entry.update(status="included" if include_sources else "digest_only",
                         source_sha256=digest(source), source_size=len(source))
            if include_sources:
                entry.update(encoding="base64", base64=base64.b64encode(source).decode("ascii"))
    return result


def attach(result, generation, include_sources=True):
    if type(include_sources) is not bool:
        raise Error("invalid_field", "include_checker_sources must be a boolean")
    records = result["records"]
    envelope = {
        "format": FORMAT, "canonicalization": "UTF-8 sorted JSON; compact separators; finite numbers",
        "generation": generation, "project": result["project"],
        "counts": dict(Counter(r["kind"] for r in records)),
        "record_order_sha256": hash_json([r["id"] for r in records]),
        "payload_sha256": hash_json(result),
        "checker_catalog": checker_catalog(records, include_sources),
    }
    envelope["receipt_sha256"] = hash_json(envelope)
    result["exchange"] = envelope
    return result


def archive_index(payload, expected_receipt):
    records = payload["records"]
    insist(payload["schema"] == "research.export/v1" and isinstance(records, list), "Unsupported export schema")
    insist(isinstance(payload.get("modules"), dict) and isinstance(payload.get("audit"), list),
           "Expected a full research export including audit and module data")
    index = {}
    for record in records:
        identifier = record["id"]
        insist(identifier not in index and isinstance(identifier, str), "Duplicate or invalid record ID")
        insist(record["project"] == payload["project"], "Cross-project record")
        index[identifier] = record

    envelope = payload.get("exchange")
    if envelope is None:
        insist(expected_receipt is None, "Legacy export has no exchange receipt")
        return index
    insist(envelope["format"] == FORMAT and envelope["project"] == payload["project"], "Invalid exchange header")
    receipt = hash_json({k: v for k, v in envelope.items() if k != "receipt_sha256"})
    insist(receipt == envelope["receipt_sha256"], "Exchange receipt differs")
    insist(expected_receipt is None or expected_receipt == receipt, "Trusted receipt differs")
    unsigned = {k: v for k, v in payload.items() if k != "exchange"}
    insist(envelope["payload_sha256"] == hash_json(unsigned), "Archive payload digest differs")
    insist(envelope["counts"] == dict(Counter(r["kind"] for r in records)), "Record count differs")
    insist(envelope["record_order_sha256"] == hash_json(list(index)), "Record order differs")
    revisions = {f"{r['data']['kind']}/{r['data']['checker_digest']}" for r in records if r["kind"] == "revision"}
    insist(set(envelope["checker_catalog"]) == revisions, "Checker inventory differs")
    for key, item in envelope["checker_catalog"].items():
        insist(key == f"{item['kind']}/{item['checker_sha256']}", "Checker identity differs")
        if item["status"] == "included":
            source = entry_bytes(item)
            insist(digest(source) == item["source_sha256"] and len(source) == item["source_size"],
                   "Embedded checker bytes differ")
            if item["kind"] in MATH:
                insist(digest(source) == item["checker_sha256"], "Embedded source differs from pinned checker")
        else:
            insist(item["status"] in {"digest_only", "installed_source_unavailable"} and "base64" not in item,
                   "Unexpected checker archive status")
    return index


# Every link in this map joins immutable subject versions in earlier rows of the export.
LINKS = {
    "github_identity": {"previous":"github_identity"},
    "github_submission": {"claim":"claim","revision":"revision","manifest":"manifest","attempt":"attempt",
                          "mapping":"github_identity","previous":"github_submission"},
    "github_merge_handoff": {"binding":"github_submission","claim":"claim","decision":"decision"},
    "github_merge_receipt": {"binding":"github_submission","claim":"claim"},
    "github_merge_alert": {"binding":"github_submission","claim":"claim","receipt":"github_merge_receipt"},
    "github_merge_acknowledgement": {"alert":"github_merge_alert"},
    "revision": {"question": "question", "parent": "revision", "source": "source"},
    "attempt": {"revision": "revision", "input_snapshot": "snapshot"},
    "material_withdrawal": {"manifest": "manifest"},
    "manifest": {"attempt": "attempt", "revision": "revision"},
    "claim": {"attempt": "attempt", "revision": "revision", "manifest": "manifest", "input_snapshot": "snapshot"},
    "contribution": {"attempt": "attempt", "revision": "revision", "manifest": "manifest", "claim": "claim"},
    "attempt_event": {"attempt": "attempt"},
    "report": {"claim": "claim", "revision": "revision", "manifest": "manifest", "attempt": "attempt"},
    "review": {"claim": "claim", "revision": "revision", "report": "report"},
    "decision": {"claim": "claim", "revision": "revision", "manifest": "manifest", "report": "report",
                 "review": "review", "previous": "decision"},
    "reassessment": {"impact": "impact", "previous": "reassessment", "target": "claim", "replacement": "claim"},
    "attribution_resolution": {"dispute": "attribution_dispute"},
}


def verify_handoff(ref, receipt, claim, rule):
    """Compare handoff bytes and authorities with earlier records under the approved plan."""
    if rule is None:
        insist(set(receipt) == {"revision", "submission"}, "Undeclared execution material grant")
        return
    condition = rule["condition"]
    insist(condition in {"submitted", "verified", "adopted", "merged"}
           and receipt.get("condition") == condition and "blocked" not in receipt,
           "Invalid execution dependency condition in snapshot")
    insist(rule.get("submission", receipt["submission"]) == receipt["submission"]
           and claim["manifest"] == receipt["manifest"], "Wrong pinned upstream submission or manifest")
    package = ref("manifest", "manifest", receipt)
    files = receipt["files"]
    insist([f["name"] for f in files] == rule["files"], "Handoff differs from authorized file selection")
    if not package.get("withdrawn"):
        insist(package["digest"] == receipt["manifest_digest"], "Execution manifest digest differs")
        for f in files:
            entry = package["files"].get(f["name"])
            insist(entry is not None and entry["sha256"] == f["sha256"] and entry["size"] == f["size"],
                   "Execution file digest or size differs")
    subject = {"claim": receipt["submission"], "revision": receipt["revision"], "manifest": receipt["manifest"]}
    if condition == "verified":
        report = ref("report", "report", receipt)
        insist(all(report[k] == v for k, v in subject.items()) and report["aggregate_outcome"] == "pass"
               and report["provenance"] == "reviewer_requested", "Execution verification does not match")
    if condition in ("adopted", "merged"):
        decision = ref("decision", "decision", receipt)
        insist(all(decision[k] == v for k, v in subject.items()) and decision["decision"] == "adopted",
               "Execution adoption does not match")
    if condition == "merged":
        binding = ref("github_submission", "github_submission", receipt)
        observed = ref("merge_receipt", "github_merge_receipt", receipt)
        handoff = ref("merge_handoff", "github_merge_handoff", receipt)
        insist(all(binding[k] == v for k, v in subject.items())
               and observed["binding"] == handoff["binding"] == receipt["github_submission"]
               and observed["handoff"] == receipt["merge_handoff"] and handoff["decision"] == receipt["decision"]
               and handoff["generation"] == observed["generation"] and observed["merge_sha"] == receipt["merge_sha"]
               and observed.get("queue_admission_unconfirmed") is not True
               and observed["result"] == "materials_matched" and observed["blobs"] == binding["blobs"]
               and observed["parents"] == [binding["base"], binding["head"]]
               and all(observed[k] == binding[k] == handoff[k] for k in ("head", "base", "claim")),
               "Execution merge does not match the expert handoff or candidate material")


def verify_refs(record, previous, positions):
    data, kind = record["data"], record["kind"]

    def ref(field, expected, mapping=data):
        key = mapping[field]
        insist(isinstance(key, str) and key in previous and previous[key]["kind"] == expected,
               f"{record['id']} has missing, forward or mistyped {field}")
        return previous[key]["data"]

    def upstream(items):
        for key in items:
            ref("id", "claim", {"id": key})

    if kind == "manifest" and data.get("withdrawn"):
        return
    for field, expected in LINKS.get(kind, {}).items():
        if field in {"parent", "source", "previous", "replacement"} and data.get(field) is None:
            continue
        ref(field, expected)
    if kind == "github_submission":
        binding_claim = ref("claim","claim")
        insist(all(binding_claim[k] == data[k] for k in ("attempt","revision","manifest")), "GitHub subject differs")
        identity = ref("mapping","github_identity")
        insist((identity["member"],identity["user_id"]) == (record["owner"],data["author_id"]), "GitHub identity differs")
        manifest = ref("manifest","manifest")
        if not manifest.get("withdrawn"):
            from .github_research import blob_id
            insist({p:blob_id(entry_bytes(v)) for p,v in manifest["files"].items()} == data["blobs"],
                   "Research PR Git blobs differ from the sealed materials")
    elif kind in ("github_merge_receipt","github_merge_handoff"):
        binding = ref("binding","github_submission")
        insist(all(data[k] == binding[k] for k in ("claim","head","base")), "Integration PR input differs")
        if kind == "github_merge_handoff":
            decision = ref("decision","decision")
            insist(decision["claim"] == data["claim"] and decision["decision"] == "adopted", "Invalid merge handoff")
        elif data.get("handoff"):
            insist(ref("handoff","github_merge_handoff")["binding"] == data["binding"],"Different handoff")
        if "queue_admission" in data:
            witness = data["queue_admission"]
            insist(data["queue_admission_unconfirmed"] is (witness is None),"Queue witness disposition differs")
            if witness is not None:
                decision = ref("decision","decision",witness)
                handoff = ref("handoff","github_merge_handoff")
                policy = ref("revision","revision",binding)["contract"]["github"]
                checks = witness["candidate_checks"]
                request = [data["binding"],witness["decision"]]
                key = [binding["repository_id"],data["generation"],"check"]
                insist(policy.get("merge_mode")=="service_queue" and witness["version"]==1
                       and witness["decision"]==handoff["decision"] and decision["claim"]==data["claim"]
                       and witness["candidate"]==data["merge_sha"] and witness["head"]==data["head"]
                       and witness["head"]!=witness["candidate"]
                       and [{"name":c["name"],"app_id":c["app_id"]} for c in checks]==policy["required_checks"]
                       and all(c["head_sha"]==data["merge_sha"] and type(c["run"]) is int and c["run"]>0 for c in checks)
                       and witness["head_operation"]==hash_json([*key,data["head"],request])
                       and witness["candidate_operation"]==hash_json([*key,data["merge_sha"],[*request,checks]]),
                       "Queue admission differs from the approved Git candidate")
        if data.get("result") == "materials_matched":
            insist(data["parents"] == [data["base"],data["head"]] and data["blobs"] == binding["blobs"],
                   "Merged evidence differs from its frozen parents or file manifest")
    elif kind == "revision":
        insist(hash_json({k: v for k, v in data.items() if k != "digest"}) == data["digest"], "Task digest differs")
        insist(hash_json(data["verification_plan"]) == data["plan_digest"], "Task verification plan differs")
        insist(hash_json(data["acceptance_policy"]) == data["policy_digest"], "Task policy differs")
        if data.get("template"):
            insist(ref("template", "template")["contract"] == data["contract"], "Template and contract differ")
        upstream(data["required_claims"])
        for material in data.get("input_manifests", []):
            manifest = ref("manifest", "manifest", material)
            insist(manifest.get("withdrawn") or material["digest"] == manifest["digest"], "Pinned input differs")
    elif kind == "snapshot":
        inputs = data["inputs"]
        revision = ref("revision", "revision", inputs)
        insist(data["digest"] == hash_json(inputs) and inputs["revision_digest"] == revision["digest"],
               "Input snapshot digest differs")
        insist(inputs["checker_digest"] == revision["checker_digest"] and inputs["policy_digest"] == revision["policy_digest"]
               and inputs["required_claims"] == revision["required_claims"], "Input snapshot contract differs")
        if inputs.get("source") is not None:
            insist(inputs["source_snapshot"] == ref("source", "source", inputs), "External source snapshot differs")
        insist(inputs.get("input_manifests", []) == revision.get("input_manifests", []), "Material inputs differ")
        if "execution" in inputs:
            execution = inputs["execution"]
            plan = ref("plan", "research_plan", execution)
            node = next(n for n in plan["nodes"].values() if n.get("revision") == inputs["revision"])
            expected = [plan["nodes"][k]["revision"] for k in node.get("depends_on", [])]
            insist(expected == [r["revision"] for r in execution["prerequisites"]], "Execution prerequisites differ")
            for key, item in zip(node.get("depends_on", []), execution["prerequisites"]):
                claim = ref("submission", "claim", item)
                insist(claim["revision"] == item["revision"], "Wrong upstream execution receipt")
                verify_handoff(ref, item, claim, node.get("handoffs", {}).get(key))
        for receipt in inputs.get("required_evidence", []):
            for field in ("claim", "revision", "manifest", "report", "review", "decision"):
                ref(field, field, receipt)
            decision = ref("decision", "decision", receipt)
            insist(all(decision[k] == receipt[k] for k in ("claim", "revision", "manifest", "report", "review", "scope")),
                   "Snapshot premise differs from its adopted decision")
    elif kind in {"attempt", "claim", "contribution"}:
        snapshot = ref("input_snapshot", "snapshot")
        insist(snapshot["digest"] == data["input_digest"] and snapshot["inputs"]["revision"] == data["revision"],
               "Attempt or submission differs from its input snapshot")
        if kind != "attempt":
            attempt = ref("attempt", "attempt")
            manifest = ref("manifest", "manifest")
            insist(attempt["input_snapshot"] == data["input_snapshot"], "Submission's attempt uses different inputs")
            insist(manifest.get("withdrawn") or (manifest["attempt"], manifest["revision"]) ==
                   (data["attempt"], data["revision"]), "Submission manifest belongs to another attempt")
        if kind == "claim" and ("revision_of" in data or "responds_to" in data):
            original = ref("revision_of", "claim")
            prior = previous[data["revision_of"]]
            insist((prior["actor"], prior["owner"]) == (record["actor"], record["owner"])
                   and original["attempt"] != data["attempt"] and data["submission_mode"] == "submit",
                   "Revision must use the author's own submission and a new leased attempt")
            insist(ref("revision", "revision", original)["task"] == ref("revision", "revision")["task"],
                   "Revision crosses tasks")
            insist(positions[original["revision"]] <= positions[data["revision"]],
                   "Revision uses an older task version than the original")
            replies = data.get("responds_to")
            insist(isinstance(replies, list) and 1 <= len(replies) <= 16
                   and all(isinstance(key, str) for key in replies) and len(set(replies)) == len(replies),
                   "Revision needs distinct review references")
            for key in replies:
                review = ref("id", "review", {"id": key})
                insist(review["claim"] == data["revision_of"], "Revision responds to another subject's review")
                insist(positions[key] < positions[data["attempt"]], "Revision lease predates the cited feedback")
    elif kind == "manifest" and not data.get("withdrawn"):
        insist(verification._integrity(data), "Artifact bytes or manifest digest differ")
    elif kind == "report":
        claim = ref("claim", "claim")
        revision = ref("revision", "revision")
        manifest = ref("manifest", "manifest")
        insist(all(data[k] == claim[k] for k in ("revision", "attempt", "manifest", "input_digest")),
               "Report is bound to another submission")
        insist(data["subject_sha256"] == hash_json(claim) and data["statement_checked"] == revision["statement"]
               and data["checker_sha256"] == revision["checker_digest"] and data["plan"] == revision["verification_plan"]
               and data["plan_sha256"] == revision["plan_digest"] and data["method"] == data["plan"]["method"],
               "Report method, subject or pinned predicate differs")
        insist(data["environment_sha256"] == hash_json(data["environment"]), "Report environment digest differs")
        if not manifest.get("withdrawn"):
            insist(data["manifest_sha256"] == manifest["digest"] and
                   data["witness_sha256"] == manifest["files"].get("witness.json", {}).get("sha256"),
                   "Report artifact digest differs")
        checks = data["checks"]
        insist(len(checks) > 0, "Missing check results")
        if data["aggregate_outcome"] == "pass":
            insist(any(c.get("required") for c in checks) and
                   all(c.get("outcome") == "pass" for c in checks if c.get("required")), "Missing required pass")
    elif kind in ("review", "decision"):
        report = ref("report", "report")
        insist(report["claim"] == data["claim"] and report["revision"] == data["revision"], "Review subject differs")
        if "report_sha256" in data:
            insist(hash_json(report) == data["report_sha256"], "Reviewed report digest differs")
        if kind == "decision":
            review = ref("review", "review")
            insist(review["claim"] == data["claim"] and review["report"] == data["report"]
                   and data["scope"] == review["scope"], "Decision scope or subject differs from review")
            if "review_sha256" in data:
                insist(hash_json(review) == data["review_sha256"], "Decision review digest differs")
            insist(hash_json(data["policy"]) == data["policy_sha256"], "Decision policy digest differs")
            insist(data["policy_sha256"] == ref("revision", "revision")["policy_digest"], "Wrong decision policy")
            if data["decision"] == "adopted":
                revision = ref("revision","revision")
                policy = revision.get("contract",{}).get("github")
                if policy:
                    receipt = data.get("github_checks")
                    insist(isinstance(receipt,dict), "Missing GitHub adoption check receipt")
                    binding = ref("binding","github_submission",receipt)
                    insist(binding["claim"] == data["claim"] and binding["head"] == receipt["head"]
                           and binding["base"] == receipt["base"], "GitHub adoption receipt points to another version")
                    insist(0 < receipt["observed_at"] <= record["created"],
                           "GitHub adoption observation outside the decision window")
                    required = {(item["name"],item["app_id"]) for item in policy["required_checks"]}
                    checks = receipt["checks"]
                    insist(len(checks) == len(required) and {(c["name"],c["app_id"]) for c in checks} == required
                           and all(c["status"] == "completed" and c["conclusion"] == "success"
                                   and type(c["id"]) is int and c["id"] > 0 for c in checks),
                           "GitHub adoption lacks a successful check from each required App")
                insist(validators.meets_policy(report) and review["verdict"] == "support",
                       "Adoption lacks required evidence or review")
    elif kind == "discussion":
        for field in ("root","reply_to"):
            if data.get(field):
                ref(field,"discussion")
        for key in data["quotes"]:
            ref("id","discussion",{"id":key})
        for attachment in data["attachments"]:
            manifest = ref("manifest","manifest",attachment)
            if not manifest.get("withdrawn"):
                file = manifest["files"][attachment["name"]]
                insist(file["sha256"] == attachment["sha256"], "Discussion attachment differs")
    elif kind == "discussion_link":
        ref("target",data["kind"])
        ref("post","discussion")
    elif kind == "problem_integration":
        ref("plan","research_plan")
        for source in data["sources"]:
            decision = ref("decision","decision",source)
            insist(all(decision[k] == source[k] for k in ("claim","review","report","revision","manifest","scope"))
                   and decision["decision"] == "adopted", "Problem integration cites an invalid adoption")
    elif kind == "report_conflict":
        first, second = ref("report", "report"), ref("opposing_report", "report")
        insist(all(first[k] == second[k] == data[k] for k in ("claim","revision","manifest"))
               and {first["aggregate_outcome"], second["aggregate_outcome"]} == {"pass","fail"},
               "Reported conflict does not compare opposite results on the same certificate")
    elif kind == "objection_resolution":
        claim = data["claim"]
        ref("claim", "claim")
        objection, review, report = ref("objection", "review"), ref("review", "review"), ref("report", "report")
        insist(all(r["claim"] == claim for r in (objection, review, report)) and
               objection["verdict"] in ("revise", "oppose") and review["report"] == data["report"],
               "Objection disposition references a different subject")
        if "previous_resolution" in data:
            previous_resolution = ref("previous_resolution", "objection_resolution")
            insist(previous_resolution["objection"] == data["objection"] and previous_resolution["claim"] == claim,
                   "Corrected disposition references a different objection")
        if data["previous_decision"] is not None:
            insist(ref("previous_decision", "decision")["claim"] == claim, "Disposition decision differs")
        insist(data["outcome"] in ("dismissed", "requires_revision"), "Unknown objection outcome")
        if data["outcome"] == "dismissed":
            insist(review["verdict"] == "support" and validators.meets_policy(report),
                   "Dismissal lacks supporting evidence")
    elif kind == "reassessment" and data["disposition"] == "reaffirmed":
        impact = ref("impact", "impact")
        resolution = ref("resolution", "objection_resolution")
        review, report, decision = ref("review", "review"), ref("report", "report"), ref("decision", "decision")
        insist(resolution["objection"] == impact["trigger"] and resolution["outcome"] == "dismissed"
               and impact["target"] == data["target"] and all(r["claim"] == data["target"] for r in (review, report, decision))
               and review["report"] == data["report"] and decision["decision"] == "adopted",
               "Reaffirmation evidence or disposition differs")
    elif kind == "impact":
        ref("source", "claim")
        ref("target", data["target_kind"])
        insist(data["trigger"] in previous and all(item in previous for item in data["path"]),
               "Unresolved withdrawal or impact path")
    elif kind == "attribution_dispute":
        ref("subject", data["kind"])


def replay_report(report, index, withdrawn, suspended):
    data = report["data"]
    revision = index[data["revision"]]["data"]
    manifest = index[data["manifest"]]["data"]
    kind = revision["kind"]
    row = {"report": report["id"], "claim": data["claim"], "revision": data["revision"],
           "recorded_outcome": data["aggregate_outcome"]}
    if manifest.get("withdrawn"):
        return dict(row, status="unavailable", reason="evidence_withdrawn")
    if data["claim"] in withdrawn:
        return dict(row, status="skipped", reason="claim_adoption_retracted")
    if data["checker_sha256"] in suspended:
        return dict(row, status="skipped", reason="checker_suspended_in_export")
    if kind == "research":
        if not revision["verification_plan"]["checks"]:
            return dict(row, status="skipped", reason="human_review_only")
        if any(c.get("execution") in ("external_service","async_service") for c in revision["verification_plan"]["checks"]):
            return dict(row,status="skipped",reason="external_service_requires_online_recheck")
        recomputed = validators.evaluate({"report":data, "result":None, "files":manifest["files"]})
        if any(c["outcome"] == "infra_error" for c in recomputed["checks"]):
            return dict(row, status="unavailable", reason="matching_validator_unavailable")
        insist(recomputed["checks"] == data["checks"] and recomputed["aggregate_outcome"] == data["aggregate_outcome"],
               "Replayed validation differs from the archived report")
        return dict(row, status="reproduced", outcome=data["aggregate_outcome"])
    if kind not in MATH:
        return dict(row, status="skipped", reason="offline_math_replay_only")
    try:
        local_hash = digest(verification.checker_source(kind))
    except OSError:
        local_hash = None
    if data["checker_sha256"] != local_hash:
        return dict(row, status="unavailable", reason="matching_installed_checker_unavailable")
    checks = data["checks"]
    insist(len(checks) == 1 and checks[0]["id"] == "integer_witness" and checks[0]["required"] is True
           and checks[0]["scope"] == "one supplied integer, exact arithmetic", "Unexpected witness check scope")
    check = checks[0]
    if check["outcome"] in {"skipped", "infra_error"}:
        return dict(row, status="skipped", reason="historical_check_did_not_reach_a_mathematical_result")
    witness = manifest["files"]["witness.json"]["text"]
    if kind == verification.MODULAR:
        params = revision["parameters"]
        insist(revision["statement"] == verification.modular_contract(params)["statement"],
               "Modular parameters do not express this statement")
        raw = canonical({"parameters": params, "witness": witness})
    else:
        insist(revision["statement"] == verification.TARGET, "Unrecognized teaching statement")
        raw = witness.encode("utf-8")
    result = verification.run_checker(raw, data["checker_sha256"], kind)
    if result["outcome"] == "infra_error":
        return dict(row, status="unavailable", reason=result["reason"])
    insist(all(result.get(k) == check.get(k) for k in ("outcome", "reason", "measurements"))
           and result["outcome"] == data["aggregate_outcome"], "Recomputed outcome or measurements differ")
    return dict(row, status="reproduced", outcome=result["outcome"], measurements=result.get("measurements"))


def inspect(payload, replay=False, expected_receipt=None):
    index = archive_index(payload, expected_receipt)
    previous = {}
    positions = {}
    for key, record in index.items():
        positions[key] = len(previous)
        verify_refs(record, previous, positions)
        previous[key] = record
    from .async_validation import verify_receipts
    verify_receipts(payload,index)
    withdrawn = {r["data"]["claim"] for r in index.values()
                 if r["kind"] == "decision" and r["data"]["decision"] == "adoption_retracted"}
    suspended = {r["data"]["sha256"] for r in index.values() if r["kind"] == "checker_notice"}
    checks = [replay_report(r, index, withdrawn, suspended) for r in index.values()
              if r["kind"] == "report"] if replay else []
    return {"integrity": "verified", "format": FORMAT if "exchange" in payload else "legacy-v1-no-archive-receipt",
            "project": payload["project"], "records": len(index),
            "receipt_sha256": payload.get("exchange", {}).get("receipt_sha256"), "replay": checks}


def unique_keys(items):
    result = {}
    for key, value in items:
        insist(key not in result, "Duplicate JSON key")
        result[key] = value
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--replay", action="store_true", help="Rerun only locally installed, digest-matched math checkers")
    parser.add_argument("--sha256", help="Trusted exchange receipt obtained independently of this export")
    args = parser.parse_args(argv)
    try:
        payload = json.loads(args.archive.read_text(encoding="utf8"), object_pairs_hook=unique_keys)
        result = inspect(payload, args.replay, args.sha256)
    except (Error, ValueError, KeyError, IndexError, TypeError, OSError, AttributeError, RecursionError) as exc:
        print(json.dumps({"integrity": "failed", "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if any(row["status"] != "reproduced" for row in result["replay"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
