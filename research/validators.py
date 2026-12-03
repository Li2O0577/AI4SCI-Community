"""Dispatch only operator-installed, content-pinned research.validator/v1 adapters."""
import base64
import json
import os
import platform
import re
import subprocess
import sys
import time
from pathlib import Path

from .artifacts import entry_bytes
from .store import Error, canonical, digest

PROTOCOL = "research.validator/v1"
NAME = re.compile(r"([A-Za-z0-9][A-Za-z0-9._-]{0,79})--([A-Za-z0-9][A-Za-z0-9._-]{0,39})\.py\Z")


def installed():
    roots = [Path(__file__).with_name("installed_validators")]
    if os.environ.get("AI4SCI_VALIDATORS"):
        roots.append(Path(os.environ["AI4SCI_VALIDATORS"]))
    result = {}
    for directory in roots:
        for path in [*directory.glob("*.py"), *directory.glob("*.async.json")]:
            match = NAME.fullmatch(path.name.removesuffix(".async.json") + ".py" if path.name.endswith(".async.json") else path.name)
            if match:
                key = match.groups()
                if key in result:
                    raise Error("duplicate_validator", "Conflicting installed validator identity", 503)
                result[key] = path
    return result


def source_bytes(path):
    if path is not None:
        try:
            return path.read_bytes()
        except OSError:
            pass
    return None


def scoped_descriptor(ctx, identity, source):
    """Resolve a fixed async rule using project authority before exposing it or pinning it."""
    from . import async_validation, validation_dispatch
    if ctx is None:
        return None
    try:
        desc = async_validation.descriptor(json.loads(source))
    except (ValueError, Error):
        # Invalid operator input cannot make unrelated projects lose their catalog.
        return None
    if not ctx.db.execute("""SELECT 1 FROM auth.members WHERE project=? AND actor=? AND role='verifier'
        AND agent=0 AND token_hash IS NOT NULL AND generation=? AND expires>?""",
        (ctx.project,desc["actor"],ctx.generation,ctx.now)).fetchone():
        return None
    grants = validation_dispatch.legacy_grants(ctx, desc["actor"], desc["provider"])
    if grants is not None and not any((rule["id"],rule["version"]) == identity and
            rule["rule_sha256"] == desc["rule_sha256"] for grant in grants for rule in grant["rules"]):
        return None
    return desc


def catalog(ctx=None):
    items = []
    for identity,path in sorted(installed().items()):
        source = source_bytes(path)
        if source is None:
            continue
        protocol = PROTOCOL
        if path.name.endswith(".async.json"):
            if scoped_descriptor(ctx,identity,source) is None:
                continue
            protocol = "research.validation-service/v2"
        items.append({"id":identity[0], "version":identity[1], "sha256":digest(source),"protocol":protocol})
    if ctx is not None:
        from .validation_dispatch import authorized
        pooled = {(r["id"],r["version"],r["rule_sha256"]) for g in authorized(ctx) for r in g["rules"]}
        items.extend({"id":n,"version":v,"sha256":sha,"protocol":"research.validation-service/v2",
                      "routing":"authorized"} for n,v,sha in sorted(pooled))
    return items


def pool_pin(check, outputs, ctx):
    from . import async_validation, validation_dispatch
    raw = check.get("scheduling", {})
    if (not isinstance(raw, dict) or set(raw) - {"rule_sha256","timeout_seconds","queue_timeout_seconds",
                                                  "max_attempts","environment","resources"}):
        raise Error("invalid_schedule", "Unknown validation scheduling requirements", 422)
    timeout = raw.get("timeout_seconds",300)
    queued = raw.get("queue_timeout_seconds",timeout)
    attempts = raw.get("max_attempts",2)
    resources = raw.get("resources",{})
    environment = raw.get("environment","")
    if (any(type(v) is not int or not 5 <= v <= 86400 for v in (timeout,queued))
            or type(attempts) is not int or not 1 <= attempts <= 3
            or not isinstance(environment,str) or len(environment)>160
            or not isinstance(resources,dict) or len(resources)>32
            or any(not isinstance(k,str) or len(k)>80 or type(v) not in (int,float) or not 0<=v<=10**12
                   for k,v in resources.items())):
        raise Error("invalid_schedule", "Check time limits, attempts, resource quantities and environment", 422)
    grants = validation_dispatch.authorized(ctx) if ctx else []
    digests = {r["rule_sha256"] for grant in grants for r in grant["rules"]
               if (r["id"],r["version"]) == (check["id"],check["version"])}
    selected = raw.get("rule_sha256")
    if selected is None and len(digests)==1:
        selected = next(iter(digests))
    if not isinstance(selected,str) or not async_validation.SHA.fullmatch(selected) or selected not in digests:
        raise Error("validator_unavailable", "Authorize a service for the exact rule, version and digest",422)
    paths = set(check.get("artifacts",[check["artifact"]]))
    service = {"protocol":async_validation.PROTOCOL,"routing":"authorized","rule_sha256":selected,
               "formats":sorted({o["format"] for o in outputs if o["path"] in paths}),
               "timeout_seconds":timeout, "queue_timeout_seconds":queued, "max_attempts":attempts,
               "resources":resources, "environment":environment}
    if not any(validation_dispatch.matching_rule(grant,check,service) is not None for grant in grants):
        raise Error("validator_unavailable","No authorized service matches the requested formats, resources and environment",422)
    return {**check, "required":check.get("required",True), "sha256":digest(canonical(service)),
            "execution":"async_service", "service":service}


def pin(check, outputs=(), ctx=None):
    path = installed().get((check["id"], check["version"]))
    if "scheduling" in check or not path:
        return pool_pin(check, outputs, ctx)
    source = source_bytes(path)
    if source is None:
        raise Error("validator_unavailable","The selected validator is unavailable.",409)
    if path.name.endswith(".async.json"):
        service = scoped_descriptor(ctx,(check["id"],check["version"]),source)
        if service is None:
            return pool_pin(check,outputs,ctx)
        return {**check, "required":check.get("required", True), "sha256":digest(source),
                "execution":"async_service", "service":service}
    if "artifacts" in check:
        raise Error("invalid_validator_input", "This adapter supports one artifact only.", 422)
    remote = source.startswith(b"# research.validator/v1 external-service\n")
    return {**check, "required":check.get("required", True), "sha256":digest(source),
            **({"execution":"external_service"} if remote else {})}


def plan(contract, statement, ctx=None):
    checks = [pin(c,contract["outputs"],ctx) for c in contract["checks"]]
    return {"id":"research.validation-plan/v1", "method":PROTOCOL, "subject":statement,
            "required_outputs":[o["path"] for o in contract["outputs"] if o.get("required", True)], "checks":checks}


def invoke(check, files, report):
    subject = report["subject_sha256"]
    path = installed().get((check["id"], check["version"]))
    source = source_bytes(path)
    unavailable = {"outcome":"infra_error", "reason":"Pinned validator unavailable", "scope":check["artifact"]}
    if source is None or digest(source) != check["sha256"]:
        return unavailable
    if check["artifact"] not in files:
        return {"outcome":"fail", "reason":"Declared input absent", "scope":check["artifact"]}
    entry = files[check["artifact"]]
    req = {"protocol":PROTOCOL, "subject":subject, "validator":{"id":check["id"],"version":check["version"]},
           "input":{k:report[k] for k in ("claim","revision","manifest","manifest_sha256","attempt","input_digest")},
           "parameters":check.get("parameters", {}),
           "artifact":{"path":check["artifact"], "sha256":entry["sha256"],
                       "base64":base64.b64encode(entry_bytes(entry)).decode()}}
    try:
        proc = subprocess.run([sys.executable,"-I","-B","-c", source.decode()], input=canonical(req),
                              capture_output=True, timeout=4, env={}, check=True)
        if len(proc.stdout) > 16384:
            raise ValueError()
        result = json.loads(proc.stdout)
        if not isinstance(result, dict) or result.get("subject") != subject or result.get("protocol") != PROTOCOL:
            return {**unavailable, "reason": "Validator reply must bind the request protocol and subject"}
        if result.get("outcome") not in ("pass", "fail", "inconclusive", "infra_error"):
            return {**unavailable, "reason": "Validator reply has an unsupported outcome"}
        for field in ("reason", "scope", "limitations"):
            if not isinstance(result.get(field), str) or not result[field]:
                return {**unavailable, "reason": f"Validator reply requires a nonempty string in {field}"}
        canonical(result)
        return {k:result[k] for k in ("outcome","reason","scope","limitations","measurements","environment") if k in result}
    except (ValueError, OSError, subprocess.SubprocessError, RecursionError):
        return {**unavailable, "reason":"Validator process or reply failed"}


def evaluate(prepared):
    report = prepared["report"]
    failure = prepared["result"]
    material = {"id":"artifact-integrity", "required":True, "category":"format",
                "scope":"Frozen artifact bytes and contract admission", "outcome":"pass", "reason":"Manifest reproduced"}
    if failure:
        material.update(failure)
    checks = [material]
    if not failure:
        for spec in report["plan"]["checks"]:
            if spec["id"] in prepared.get("suspended_checks", []):
                result = {"outcome":"skipped","reason":"checker_suspended","scope":spec["artifact"]}
            elif spec.get("execution") == "async_service":
                result = prepared.get("service_results", {}).get(spec["id"], {
                    "outcome":"infra_error", "reason":"Authenticated service receipt unavailable",
                    "scope":spec["artifact"]})
            else:
                result = invoke(spec, prepared["files"], report)
            checks.append({**spec, **result, "category":"domain"})
    required = [c for c in checks[1:] if c["required"]]
    outcome = next((c["outcome"] for c in checks if c["required"] and c["outcome"] != "pass"),
                   "pass" if required else "format_only")
    environment = {"python":platform.python_version(), "system":platform.system(), "arch":platform.machine(),
                   "protocol":PROTOCOL}
    return {**report, "checks":checks, "aggregate_outcome":outcome,
            "execution_status":"failed" if outcome == "infra_error" else "completed",
            "domain_validation":"not_requested" if not report["plan"]["checks"] else "see_checks",
            "limitations":"Only the declared artifacts and check scopes were evaluated. Scientific review is separate.",
            "environment":environment, "environment_sha256":digest(canonical(environment)), "finished":int(time.time())}


def meets_policy(report):
    if report.get("method") != PROTOCOL:
        return report["aggregate_outcome"] == "pass"
    specs = report["plan"]["checks"]
    checks = report["checks"]
    if not checks or checks[0].get("id") != "artifact-integrity" or checks[0]["outcome"] != "pass":
        return False
    return (len(checks) == len(specs)+1
            and all(all(c.get(k) == s.get(k) for k in ("id","version","sha256","artifact","required"))
                    and (not s["required"] or c["outcome"] == "pass") for s,c in zip(specs,checks[1:]))
            and report["aggregate_outcome"] == ("pass" if any(s["required"] for s in specs) else "format_only"))
