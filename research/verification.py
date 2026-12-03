"""Versioned mathematical evidence, semantic reviews and community decisions."""
import json
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import validators
from .artifacts import entry_bytes
from .checker import METHOD, TARGET
from .store import Error, canonical, digest

SCHEMA = ""
ACTIONS = {"check": ("member", "reviewer"), "review": ("reviewer",),
           "suspend-checker": ("lead",), "decide": ("integrator",), "queue": (), "review_queue": ()}
READS = {"queue", "review_queue"}
SOURCE = Path(__file__).with_name("checker.py")
LIMITATION = ("Checks one integer witness against the frozen predicate with exact arithmetic. "
              "Free-text arguments, semantic correspondence and any additional claims require review.")
PLAN = "integer-witness-plus-semantic-review/v1"
POLICY = "human-decision-with-semantic-review/v1"


def checker_digest():
    return digest(SOURCE.read_bytes())


MODULAR = "modular_counterexample"


def checker_source(kind):
    common = SOURCE.read_bytes()
    if kind == MODULAR:
        # Suppress the legacy entry point when assembling this second, independently
        # pinned worker. Only administrator-installed source bytes are concatenated.
        return b'__name__ = "checker_common"\n' + common + b"\n" + SOURCE.with_name("checker_modular.py").read_bytes()
    return common


def modular_contract(parameters):
    if not isinstance(parameters, dict) or set(parameters) != {"coefficients", "modulus", "residue"}:
        raise Error("invalid_parameters", "Supply ascending integer coefficients, modulus and residue.", 422)
    coeffs = parameters["coefficients"]
    modulus, residue = parameters["modulus"], parameters["residue"]
    if (not isinstance(coeffs, list) or not 1 <= len(coeffs) <= 32 or
            any(type(c) is not int or abs(c) > 10**9 for c in coeffs) or
            type(modulus) is not int or not 2 <= modulus <= 10**6 or
            type(residue) is not int or not 0 <= residue < modulus):
        raise Error("invalid_parameters", "Use 1..32 integer coefficients (absolute value <= 10^9), "
                    "modulus in [2,1000000] and residue in [0,modulus).", 422)
    return {"statement": f"For every integer n, P(n) = {residue} (mod {modulus}), "
                         f"where P has ascending integer coefficients {coeffs}.",
            "checker_digest": digest(checker_source(MODULAR)), "method": "modular-horner-witness/v1",
            "plan": "modular-counterexample-plus-semantic-review/v1", "parameters": parameters}


def _field(body, key, limit=12000):
    value = body.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise Error("invalid_field", key)
    return value


def _choice(body, key, choices):
    value = _field(body, key, 64)
    if value not in choices:
        raise Error("invalid_choice", key)
    return value


def _latest(ctx, kind, claim):
    # rowid breaks ties for same-second operations and is part of this local store's
    # insertion order. id and timestamp alone are not monotone revision pointers.
    row = ctx.db.execute(
        "SELECT id FROM records WHERE project=? AND kind=? AND json_extract(data,'$.claim')=? "
        "ORDER BY rowid DESC LIMIT 1", (ctx.project, kind, claim)).fetchone()
    return ctx.get(kind, row["id"]) if row else None


def _reviewable_report(ctx, claim):
    # Once a reviewer has requested a check, a later author self-check must not
    # invalidate that evidence or change the review queue's verification channel.
    row = ctx.db.execute(
        "SELECT id FROM records WHERE project=? AND kind='report' AND json_extract(data,'$.claim')=? "
        "ORDER BY (json_extract(data,'$.provenance')='reviewer_requested') DESC, rowid DESC LIMIT 1",
        (ctx.project, claim)).fetchone()
    return ctx.get("report", row["id"]) if row else None


def _result(outcome, reason):
    return {"outcome": outcome, "reason": reason}


def run_checker(raw, expected_digest, kind="counterexample"):
    """Only packaged, digest-matched bytes become code. Contributor bytes go to stdin."""
    try:
        source = checker_source(kind)
        if digest(source) != expected_digest:
            return _result("infra_error", "pinned_checker_unavailable")
        with tempfile.TemporaryDirectory(prefix="research-check-") as work:
            run = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", source.decode("utf8")],
                input=raw, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=work, close_fds=True, env={}, timeout=4, check=False)
        if run.returncode:
            return _result("infra_error", "checker_process_failed")
        result = json.loads(run.stdout)
        if not isinstance(result, dict) or result.get("outcome") not in {"pass", "fail", "inconclusive"}:
            return _result("infra_error", "checker_protocol_error")
        if not isinstance(result.get("reason"), str):
            return _result("infra_error", "checker_protocol_error")
        if result["outcome"] == "pass":
            facts = result.get("measurements")
            if not isinstance(facts, dict) or type(facts.get("n")) is not int or result["reason"] != "counterexample":
                return _result("infra_error", "checker_protocol_error")
            if kind == MODULAR:
                if (any(type(facts.get(key)) is not int for key in ("value_mod_m", "modulus", "expected_residue"))
                        or facts["value_mod_m"] == facts["expected_residue"]):
                    return _result("infra_error", "checker_protocol_error")
            elif type(facts.get("value")) is not int or facts.get("remainder_mod_2") != 1:
                return _result("infra_error", "checker_protocol_error")
        return result
    except subprocess.TimeoutExpired:
        return _result("inconclusive", "wall_time_limit")
    except (OSError, ValueError, UnicodeError):
        return _result("infra_error", "checker_unavailable_or_invalid_output")


def _integrity(manifest):
    files = manifest.get("files")
    if not isinstance(files, dict):
        return False
    for entry in files.values():
        try:
            raw = entry_bytes(entry)
        except (TypeError, ValueError):
            return False
        if entry.get("sha256") != digest(raw) or entry.get("size") != len(raw):
            return False
    descriptor = {name: {"sha256": entry["sha256"], "size": entry["size"]}
                  for name, entry in files.items()}
    return digest(canonical(descriptor)) == manifest.get("digest")


def is_suspended(ctx, sha):
    return bool(ctx.db.execute(
        "SELECT 1 FROM records WHERE project=? AND kind='checker_notice' "
        "AND json_extract(data,'$.sha256')=?", (ctx.project, sha)).fetchone())


def check_digests(check):
    return {v for v in (check.get("sha256"),check.get("service",{}).get("rule_sha256")) if v}


def check_suspended(ctx, check):
    return any(is_suspended(ctx,sha) for sha in check_digests(check))


def suspend_checker(ctx, body):
    from . import integration
    sha = _field(body, "sha256", 64)
    revisions = [r["data"] for r in ctx.rows("revision")]
    affected = set()
    known = False
    for revision in revisions:
        checks = revision["verification_plan"].get("checks",[])
        whole = sha == revision["checker_digest"] and (revision["kind"] != "research" or checks)
        matching = [c for c in checks if isinstance(c,dict) and sha in check_digests(c)]
        if whole or matching:
            known = True
        if whole or any(c.get("required",True) for c in matching):
            affected.add(revision["checker_digest"])
    if not known:
        raise Error("unknown_checker", "No project task references this checker.", 404)
    reason = _field(body, "reason")
    notice = ctx.put("checker_notice", {"sha256":sha,"reason":reason})
    for claim_id in {r["data"]["claim"] for r in ctx.rows("report") if r["data"].get("checker_sha256") in affected}:
        integration.checker_impacts(ctx, ctx.get("claim", claim_id), notice["id"], reason)
    return {"notice": notice["id"], "sha256": sha}


def prepare_check(ctx, body):
    claim = ctx.get("claim", _field(body, "claim"))
    if ctx.role == "member" and ctx.owner != claim["owner"]:
        raise Error("self_check_only", "Member checks must be on their own contribution.", 403)
    revision = ctx.get("revision", claim["data"]["revision"])
    manifest = ctx.get("manifest", claim["data"]["manifest"])
    if manifest["data"].get("withdrawn"):
        raise Error("evidence_unavailable", "The evidence manifest was withdrawn.", 409)
    files = manifest["data"]["files"]
    spec = revision["data"]
    kind = spec["kind"]
    raw = b""
    result = None
    if is_suspended(ctx, spec["checker_digest"]):
        result = _result("skipped", "checker_suspended")
    elif (not _integrity(manifest["data"]) or manifest["data"]["revision"] != revision["id"] or
            manifest["data"]["attempt"] != claim["data"]["attempt"]):
        result = _result("infra_error", "stored_evidence_integrity")
    elif kind == "research":
        pass  # Contract plugins execute outside the database transaction.
    elif kind == "synthesis":
        from .integration import ancestry_blocker
        from .workflow import synthesis_engine
        engine = synthesis_engine(spec["verification_plan"], spec["checker_digest"])
        if engine is None:
            result = _result("infra_error", "pinned_checker_unavailable")
        elif ancestry_blocker(ctx, spec["required_claims"]):
            result = _result("inconclusive", "source_needs_review")
        else:
            result = engine.synthesis_check(ctx, claim, revision, manifest, body)
    elif kind not in ("counterexample", MODULAR):
        result = _result("skipped", "no_matching_math_plan")
    elif "witness.json" not in files:
        result = _result("fail", "missing_witness")
    elif kind == MODULAR:
        parameters = spec["parameters"]
        if modular_contract(parameters)["statement"] != spec["statement"]:
            result = _result("infra_error", "predicate_mismatch")
        raw = canonical({"witness": files["witness.json"]["text"], "parameters": parameters})
    elif spec["statement"] != TARGET:
        result = _result("skipped", "no_matching_math_plan")
    else:
        raw = files["witness.json"]["text"].encode("utf8")
    report = {
        "claim": claim["id"], "revision": revision["id"], "manifest": manifest["id"],
        "manifest_sha256": manifest["data"]["digest"],
        "input_digest": claim["data"]["input_digest"], "attempt": claim["data"]["attempt"],
        "witness_sha256": files.get("witness.json", {}).get("sha256"),
        "subject_sha256": digest(canonical(claim["data"])), "statement_checked": spec["statement"],
        "plan": spec["verification_plan"], "plan_sha256": digest(canonical(spec["verification_plan"])),
        "method": spec["verification_plan"]["method"], "checker_sha256": spec["checker_digest"],
        "acceptance_policy": spec["acceptance"], "generation": ctx.generation,
        "execution_authority": "instance-installed-checker", "requester": ctx.actor,
        "responsible_owner": ctx.owner, "trust_domain": "instance-operator",
        "provenance": "author_self_check" if ctx.owner == claim["owner"] else "reviewer_requested",
        "independence": "not_established_by_machine_run", "started": int(time.time()),
    }
    held = [c["id"] for c in spec["verification_plan"].get("checks",[]) if kind == "research" and check_suspended(ctx,c)]
    return {"kind": kind, "result": result, "raw": raw, "report": report, "suspended_checks":held,
            "files":files if kind == "research" else {}}


def evaluate(prepared):
    if prepared["kind"] == "research":
        return validators.evaluate(prepared)
    report = prepared["report"]
    result = prepared["result"]
    if result is None:
        result = run_checker(prepared["raw"], report["checker_sha256"], prepared["kind"])
    synthesis = prepared["kind"] == "synthesis"
    aggregate = "inconclusive" if result["outcome"] == "skipped" else result["outcome"]
    environment = {"python": platform.python_version(), "arch": platform.machine(),
                   "system": platform.system(), "kernel": platform.release()}
    if not synthesis:
        environment["sandbox_policy"] = {"method": "seccomp allowlist, isolated Python, empty environment",
                                          "cpu_seconds": 2, "wall_seconds": 4, "address_space_bytes": 128 << 20}
    scope = "one supplied integer, exact arithmetic" if not synthesis else "completeness of source references"
    check_id = "integer_witness" if not synthesis else "synthesis_reference_audit"
    return {**report,
            "execution_status": "failed" if aggregate == "infra_error" else "completed",
            "checks": [{"id": check_id, "required": True, "scope": scope, **result}],
            "aggregate_outcome": aggregate,
            "limitations": result.get("limitations", "Logical integration requires human review." if synthesis else LIMITATION),
            "environment": environment, "environment_sha256": digest(canonical(environment)),
            "finished": int(time.time())}


def _review(ctx, body):
    if ctx.agent:
        raise Error("human_required", "Semantic review requires a human role.", 403)
    claim = ctx.get("claim", _field(body, "claim"))
    if not body.get("report"):
        spec = ctx.get("revision", claim["data"]["revision"])["data"]
        if spec["kind"] != "research" or spec["verification_plan"]["checks"]:
            raise Error("report_required", "Review the declared validator report for this claim", 422)
        prepared = prepare_check(ctx, {"claim":claim["id"]})
        report = ctx.put("report", validators.evaluate(prepared))
    else:
        report = ctx.get("report", _field(body, "report"))
    if report["data"]["claim"] != claim["id"] or report["data"]["revision"] != claim["data"]["revision"]:
        raise Error("subject_mismatch", "Report belongs to another fixed subject.", 409)
    if _reviewable_report(ctx, claim["id"])["id"] != report["id"]:
        raise Error("stale_report", "Review the most recent report on this claim.", 409)
    independence = body.get("independence", "unknown")
    if independence not in ("independent", "shared_control", "unknown"):
        raise Error("invalid_disclosure", "independence")
    same_owner = ctx.owner == claim["owner"]
    if independence == "independent" and same_owner:
        raise Error("self_review", "The same responsible owner cannot declare independent review.", 409)
    changes = {"requested_changes": _field(body, "requested_changes", 8192)} if "requested_changes" in body else {}
    review = ctx.put("review", {
        **changes,
        "claim": claim["id"], "revision": claim["data"]["revision"], "report": report["id"],
        "report_sha256": digest(canonical(report["data"])),
        "verdict": _choice(body, "verdict", ("support", "revise", "oppose")),
        "scope": _field(body, "scope"), "rationale": _field(body, "rationale"),
        "relationship": _field(body, "relationship"), "same_owner": same_owner,
        "independence_declaration": independence, "authority_role": ctx.role,
    })
    if review["data"]["verdict"] in ("oppose", "revise"):
        from .integration import propagate
        propagate(ctx, claim, review["id"], review["data"]["rationale"], include_source=True)
    ctx.audit("review", review["id"], {"claim": claim["id"]})
    return {"review": review["id"]}


def meets_review_contract(revision, review):
    return (revision.get("contract", {}).get("review_rules") != "independent"
            or review.get("independence_declaration") == "independent")


def _decide(ctx, body):
    if ctx.agent:
        raise Error("human_required", "Adoption requires a human decision.", 403)
    claim = ctx.get("claim", _field(body, "claim"))
    review = ctx.get("review", _field(body, "review"))
    if review["data"]["claim"] != claim["id"]:
        raise Error("subject_mismatch", "Review belongs to another claim.", 409)
    report = ctx.get("report", review["data"]["report"])
    revision = ctx.get("revision", claim["data"]["revision"])
    latest_review = _latest(ctx, "review", claim["id"])
    latest_report = _reviewable_report(ctx, claim["id"])
    if latest_review["id"] != review["id"] or latest_report["id"] != report["id"]:
        raise Error("stale_evidence", "Re-examine the most recent evidence and review.", 409)
    previous = _latest(ctx, "decision", claim["id"])
    previous_id = previous["id"] if previous else None
    if body.get("previous") != previous_id:
        raise Error("decision_conflict", "Expected previous decision does not match.", 409)
    disposition = _choice(body, "decision", ("adopted", "deferred", "rejected"))
    if ctx.owner == claim["owner"]:
        raise Error("self_decision", "Contributor cannot decide their own submission.", 403)
    github_evidence = {}
    if disposition == "adopted":
        if policy := revision["data"].get("contract",{}).get("github"):
            from .github_research import require_checks_for_adoption
            github_evidence["github_checks"] = require_checks_for_adoption(ctx, claim, policy)
        if not _integrity(ctx.get("manifest", claim["data"]["manifest"])["data"]):
            raise Error("evidence_unavailable", "The evidence is unavailable or damaged.", 409)
        if review["owner"] == claim["owner"] or report["data"]["provenance"] == "author_self_check":
            raise Error("self_review", "An author self-check cannot satisfy the adoption policy.", 409)
        from . import integration
        integration.adoption_gate(ctx, claim, revision, review, report)
        spec = revision["data"]
        pinned = spec["checker_digest"]
        if is_suspended(ctx, pinned) or (spec["kind"]=="research" and any(
                c["required"] and check_suspended(ctx,c) for c in spec["verification_plan"]["checks"])):
            raise Error("checker_suspended", "This checker version needs re-examination.", 409)
        from .workflow import synthesis_engine
        if spec["kind"] == "research":
            installed = pinned == digest(canonical(spec["verification_plan"]["checks"]))
            if not meets_review_contract(spec, review["data"]):
                raise Error("independence_required", "Contract requires independently declared review", 409)
        elif spec["kind"] == "synthesis":
            installed = synthesis_engine(spec["verification_plan"], pinned) is not None
        else:
            installed = digest(checker_source(spec["kind"])) == pinned
        if (not validators.meets_policy(report["data"]) or
                review["data"]["verdict"] != "support" or
                not installed):
            raise Error("adoption_gate", "Current evidence does not meet the frozen policy.", 409)
    decision = ctx.put("decision", {
        **github_evidence, "claim": claim["id"], "revision": revision["id"], "manifest": claim["data"]["manifest"],
        "review": review["id"], "report": report["id"], "decision": disposition,
        "policy": revision["data"]["acceptance_policy"], "acceptance": revision["data"]["acceptance"],
        "policy_sha256": revision["data"]["policy_digest"],
        "report_sha256": digest(canonical(report["data"])), "review_sha256": digest(canonical(review["data"])),
        "authority": {"actor": ctx.actor, "owner": ctx.owner, "role": ctx.role, "project": ctx.project},
        "scope": review["data"]["scope"], "rationale": _field(body, "rationale"),
        "previous": previous_id,
    })
    impacts = []
    if previous and previous["data"]["decision"] == "adopted":
        from .integration import propagate
        impacts = propagate(ctx, claim, decision["id"], decision["data"]["rationale"], include_source=False)
    ctx.audit("decide", decision["id"], {"claim": claim["id"], "decision": disposition})
    return {"decision": decision["id"], "disposition": disposition, "impacts": impacts}


def _queue(ctx, body):
    revision = None
    if "revision" in body:
        body = dict(body)
        revision = ctx.get("revision", _field(body, "revision"))["id"]
        del body["revision"]
        body.setdefault("limit", 25)
    claims, cursor = ctx.record_page(body, "claim", revision=revision)
    items = []
    for claim in claims:
        report = _reviewable_report(ctx, claim["id"])
        review = _latest(ctx, "review", claim["id"])
        decision = _latest(ctx, "decision", claim["id"])
        from .integration import current_state
        projection = current_state(ctx, claim)
        spec = ctx.get("revision",claim["data"]["revision"])["data"]
        items.append({"manual_review":spec["kind"]=="research" and not spec["verification_plan"]["checks"],
                      "claim": claim["id"], "revision": claim["data"]["revision"],
                      "author": claim["owner"], "submitted_at": claim["created"],
                      "statement_excerpt": claim["data"]["statement"][:240],
                      "revision_of": claim["data"].get("revision_of"),
                      "report": report["id"] if report else None,
                      "outcome": report["data"]["aggregate_outcome"] if report else "unchecked",
                      "review": review["id"] if review else None,
                      "decision": decision["id"] if decision else None,
                      "disposition": projection["adoption"], **projection})
    return {"items": items, "next_cursor": cursor}


def handle(ctx, action, body):
    roles = ACTIONS[action]
    if roles:
        ctx.need(*roles)
    return {"suspend-checker": suspend_checker, "review": _review, "decide": _decide, "queue": _queue,
            "review_queue": _queue}[action](ctx, body)
