"""Portable project configuration. All import operations are local and transactional."""
import copy
import json
import re
from . import contracts, evidence_budget, github_connections, github_research, jobs, membership, organization, store, topics, validators, workflow

ACTIONS = {f"config-{verb}": ("admin",) for verb in ("inventory", "export", "preview", "import")}
READS = {"config-inventory", "config-export", "config-preview"}
FORMAT = "research.community-configuration/v1"
MAX_BYTES = 1024 * 1024
KINDS = {"questions": ("question", "question_key"), "templates": ("template", "key"), "tasks": ("revision", "task")}
SECTIONS = {*KINDS, "nodes", "profile", "admission", "quotas"}
PROFILE = ("name", "summary", "goal", "scope", "demo", "roadmap", "participation", "theme")
QUESTION = ("title", "scope", "success_criteria", "assumptions")
TASK = ("title", "statement", "acceptance", "slots", "lease_seconds", "reserve_bytes", "demo")
NODE = ("type", "title", "parent", "question", "task", "depends_on", "summary", "handoffs")
PIN = re.compile(r"[0-9a-f]{64}\Z")
SENSITIVE = {"password", "token", "accesstoken", "apikey", "privatekey", "secret", "credential", "credentials",
             "authorization", "credentialref", "configref", "clientsecret", "webhooksecret", "refreshtoken",
             "inputmanifests", "requiredclaims", "contentbase64", "tokenhash", "idtoken", "bearertoken"}
SECRET_TEXT = re.compile(r"-----BEGIN [^-\n]*PRIVATE KEY-----|\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}|"
                         r"\bBearer\s+[A-Za-z0-9._=-]{16,}|https?://[^/\s@]+:[^/\s@]+@", re.I)


def reject(message, code="invalid_configuration", status=422):
    raise store.Error(code, message, status)


def fields(obj, allowed, location):
    if not isinstance(obj, dict) or set(obj) - set(allowed):
        reject(f"Unexpected fields in {location}.")
    return obj


def pick(data, keys):
    return {key: data[key] for key in keys if key in data}


def safe(value, depth=0):
    if depth > 36:
        reject("Configuration nesting exceeds the limit.")
    if isinstance(value, dict):
        for key, child in value.items():
            name = re.sub(r"[^a-z0-9]", "", key.lower())
            if name in SENSITIVE or name.endswith(("apikey", "accesstoken", "refreshtoken", "webhooksecret",
                                                   "privatekey", "password", "tokenfile", "secretfile",
                                                   "secretaccesskey", "clientsecret", "githubtoken")):
                reject("Remove credentials or private runtime references from descriptive configuration.")
            safe(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            safe(child, depth + 1)
    elif isinstance(value, str) and SECRET_TEXT.search(value):
        reject("Remove credential-bearing text from configuration.")


def index(ctx):
    return {section: dict(ctx.db.execute("SELECT name,revision FROM workflow_heads WHERE project=? AND kind=? ORDER BY name",
                          (ctx.project, kind))) for section, (kind, _) in KINDS.items()}


def selection(ctx, heads):
    return {**{k: list(v) for k, v in heads.items()},
            "nodes": sorted(organization.current(ctx)["data"]["nodes"]),
            "profile": bool(topics.latest(ctx.db, ctx.project)), "admission": True, "quotas": True}


def ref(mapping, key, message):
    if not isinstance(key, str) or key not in mapping:
        reject(message, "missing_reference")
    return mapping[key]


def pin_rule(ctx, check, outputs):
    if hasattr(validators, "pool_pin"):
        return validators.pin(check, outputs, ctx)
    return validators.pin(check)


def pin_digest(check):
    return check.get("service", {}).get("rule_sha256") or check["sha256"]


def select_contract(ctx, contract, pinned, repositories, requirements):
    contract = copy.deepcopy(contract)
    contract.pop("owner", None)
    if "github" in contract:
        github = contract["github"]
        source = (github.pop("repository"), github.pop("repository_id"))
        github["repository_slot"] = repositories.setdefault(source, f"repository-{len(repositories)+1}")
    for check in contract["checks"]:
        key = (check["id"], check["version"])
        spec = pinned.get(check["id"])
        rule = check.get("scheduling", {}).get("rule_sha256")
        # An admitted template can carry its exact digest even while its source
        # service is unavailable. The target still binds every rule in target_contract().
        if spec is not None or rule is None:
            spec = spec or pin_rule(ctx, check, contract["outputs"])
            rule = pin_digest(spec)
            if spec.get("service", {}).get("routing") == "authorized":
                check["scheduling"] = {**check.get("scheduling", {}), "rule_sha256": rule}
        if key in requirements and rule != requirements[key]:
            reject("Selected configurations use different contents for the same validator version.")
        requirements[key] = rule
    return contract


def quota_config(ctx, task_keys):
    out = {"tasks": {}, "evidence_bytes": evidence_budget.usage(ctx)["cap"],
           "metadata_bytes": evidence_budget.metadata_usage(ctx)["cap"], "verifier_starts": jobs._budget(ctx)["limit"]}
    for record in organization.heads(ctx, "resource_quota"):
        item = record["data"]
        if item["revision"] is None:
            out["project"] = item["limits"]
        elif item["revision"] in task_keys:
            out["tasks"][task_keys[item["revision"]]] = item["limits"]
    return out


def export_package(ctx, selected):
    fields(selected, SECTIONS, "selection")
    sources = index(ctx)
    nodes = organization.current(ctx)["data"]["nodes"]
    available = selection(ctx, sources)
    ids = {}
    for section in (*KINDS, "nodes"):
        keys = selected.get(section, [])
        if not isinstance(keys, list) or any(not isinstance(k, str) or k not in available[section] for k in keys
                                             ) or len(keys) != len(set(keys)):
            reject(f"Select existing distinct {section}.")
        if section in KINDS:
            ids[section] = {sources[section][k]: k for k in keys}
    for section in ("profile", "admission", "quotas"):
        if type(selected.get(section, False)) is not bool:
            reject(f"Specify a boolean for {section}.")
    out = {"format": FORMAT, "questions": {}, "templates": {}, "tasks": {}, "nodes": {}}
    requirements, repositories, implicit = {}, {}, {}
    for key in sorted(selected.get("questions", [])):
        out["questions"][key] = pick(ctx.get("question", sources["questions"][key])["data"], QUESTION)
    for key in sorted(selected.get("templates", [])):
        data = ctx.get("template", sources["templates"][key])["data"]
        out["templates"][key] = {"title": data["title"], "contract": select_contract(
            ctx, data["contract"], {}, repositories, requirements)}
    for key in sorted(selected.get("tasks", [])):
        data = ctx.get("revision", sources["tasks"][key])["data"]
        if data.get("kind") != "research" or any(data.get(f) for f in ("required_claims", "input_manifests", "source")):
            reject(f"Task {key} uses a legacy task or frozen research evidence. Export a reusable generic template instead.")
        task = pick(data, TASK)
        question = data["question"]
        if question in ids["questions"]:
            task["question"] = ids["questions"][question]
        elif ctx.get("question", question)["data"].get("origin") == "task-publication":
            # Multiple tasks may reuse the same originally implicit question.
            if question not in implicit:
                name = "implicit-" + key
                while name in out["questions"] or name in sources["questions"]:
                    name = workflow.key_name({"key": "q-" + store.digest(name.encode())[:32]}, "key")
                implicit[question] = name if len(name) <= 100 else "q-" + store.digest(name.encode())[:32]
                out["questions"][implicit[question]] = pick(ctx.get("question", question)["data"], QUESTION)
            task["question"] = implicit[question]
        else:
            reject(f"Select the current named question used by {key}. A superseded revision requires expert review.")
        pinned = {c["id"]: c for c in data["verification_plan"]["checks"]}
        contract = select_contract(ctx, data["contract"], pinned, repositories, requirements)
        if data.get("template"):
            template_key = ref(ids["templates"], data["template"], f"Select the exact current template used by {key}.")
            if out["templates"][template_key]["contract"] != contract:
                reject(f"Template content no longer matches {key}.")
            task["template"] = template_key
        else:
            task["contract"] = contract
        out["tasks"][key] = task
    for key in sorted(selected.get("nodes", [])):
        node = nodes[key].copy()
        if node.get("revision"):
            node["task"] = ref(ids["tasks"], node.pop("revision"), f"Select the current task referenced by node {key}.")
        if node.get("question"):
            node["question"] = ref({**ids["questions"], **implicit}, node["question"], f"Select the question on node {key}.")
        for related in [node.get("parent"), *node.get("depends_on", [])]:
            if related and related not in selected["nodes"]:
                reject(f"Select related node {related} for {key}.")
        if any("submission" in rule for rule in node.get("handoffs", {}).values()):
            reject(f"Node {key} is pinned to scientific evidence. Define an unpinned configuration for reuse.")
        out["nodes"][key] = node
    if selected.get("profile"):
        profile = topics.latest(ctx.db, ctx.project)
        if not profile:
            reject("No project profile has been configured.")
        out["profile"] = pick(json.loads(profile["data"]), PROFILE)
    if selected.get("admission"):
        membership.ensure(ctx.db)
        out["admission"] = membership.policy(ctx.db, ctx.project)["mode"]
    if selected.get("quotas"):
        out["quotas"] = quota_config(ctx, ids["tasks"])
    out["rules"] = [{"id": k[0], "version": k[1], "rule_sha256": v} for k, v in sorted(requirements.items())]
    safe(out)
    if len(store.canonical(out)) > MAX_BYTES:
        reject("Select a smaller configuration (maximum 1 MiB).")
    return out

def portable_shapes(package):
    fields(package, {*SECTIONS, "format", "rules"}, "configuration")
    if package.get("format") != FORMAT:
        reject("Unsupported configuration format. Select a v1 configuration package.", "incompatible_version")
    safe(package)
    for section in (*KINDS, "nodes"):
        items = package.get(section)
        if not isinstance(items, dict) or len(items) > 2048:
            reject(f"Expected a bounded mapping in {section}.")
        for key, item in items.items():
            workflow.key_name({"key": key}, "key")
            allowed = {"questions": QUESTION, "templates": ("title", "contract"),
                       "tasks": (*TASK, "template", "contract", "question"), "nodes": NODE}
            fields(item, allowed[section], section)
    if "profile" in package:
        fields(package["profile"], PROFILE, "profile")
    if "admission" in package and package["admission"] not in membership.MODES:
        reject("Unknown member admission policy.")
    if "quotas" in package:
        quotas = fields(package["quotas"], ("tasks", "project", "evidence_bytes", "metadata_bytes", "verifier_starts"), "quota")
        if not isinstance(quotas.get("tasks", {}), dict) or set(quotas.get("tasks", {})) - set(package["tasks"]):
            reject("Task quotas must refer to selected tasks.")
    rules = {}
    if not isinstance(package.get("rules"), list):
        reject("Expected pinned validation rule requirements.")
    for item in package["rules"]:
        fields(item, ("id", "version", "rule_sha256"), "rule")
        key = workflow.key_name(item, "id"), workflow.string(item, "version", 64)
        if key in rules or not isinstance(item.get("rule_sha256"), str) or not PIN.fullmatch(item["rule_sha256"]):
            reject("Supply one SHA-256 per validator version.")
        rules[key] = item["rule_sha256"]
    return rules


def target_contract(ctx, raw, rules, bindings, needed, problems):
    if not isinstance(raw, dict) or "owner" in raw or not isinstance(raw.get("checks", []), list):
        reject("Expected a portable contract without a source owner.")
    out = dict(raw)
    if "github" in raw:
        spec = dict(raw["github"])
        if "repository" in spec or "repository_id" in spec:
            reject("GitHub policies must use a symbolic repository_slot.")
        slot = workflow.key_name(spec, "repository_slot")
        del spec["repository_slot"]
        needed.add(slot)
        binding = bindings.get(slot)
        if not binding:
            problems.append(f"Bind {slot} to an operator-authorized GitHub repository.")
        else:
            spec.update(binding)
            try:
                github_research.policy(spec, raw.get("outputs", []))
                if not any(r["repository_id"] == spec["repository_id"] and r["repository"].lower() == spec["repository"].lower()
                           for r in repositories(ctx)):
                    reject("Choose a repository currently authorized by this project.", "github_scope")
            except store.Error as err:
                problems.append(f"{slot}: {err}")
        out["github"] = spec
    for check in raw.get("checks", []):
        key = workflow.key_name(check, "id"), workflow.string(check, "version", 64)
        if key not in rules:
            reject(f"Missing immutable rule digest for {key[0]} {key[1]}.")
        try:
            pinned = pin_rule(ctx, check, raw["outputs"])
            if pin_digest(pinned) != rules[key]:
                problems.append(f"Different installed content for rule {key[0]} {key[1]}.")
        except store.Error as err:
            problems.append(f"Install or authorize validator {key[0]} {key[1]}: {err}")
    return out


def conflicts(ctx, package):
    found = []
    for section, (kind, _) in KINDS.items():
        existing = ctx.db.execute("SELECT name FROM workflow_heads WHERE project=? AND kind=?", (ctx.project, kind))
        found.extend(f"{section}/{r[0]}" for r in existing if r[0] in package[section])
    found.extend(f"nodes/{k}" for k in organization.current(ctx)["data"]["nodes"] if k in package["nodes"])
    if "profile" in package and topics.latest(ctx.db, ctx.project):
        found.append("profile")
    membership.ensure(ctx.db)
    if "admission" in package and membership.policy(ctx.db, ctx.project)["version"]:
        found.append("admission")
    quotas = package.get("quotas", {})
    if "project" in quotas and workflow.head(ctx, "resource_quota", "project"):
        found.append("quotas/project")
    for key, table in [("evidence_bytes", "evidence_limits"), ("metadata_bytes", "submission_limits"),
                       ("verifier_starts", "verifier_limits")]:
        exists = ctx.db.execute("SELECT 1 FROM auth.sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if key in quotas and exists and ctx.db.execute(f"SELECT 1 FROM auth.{table} WHERE project=?", (ctx.project,)).fetchone():
            found.append("quotas/" + key)
    return found


def create(ctx, package, rules, bindings, status):
    resolved, needed, affected = {}, set(), {}
    for section in ("templates", "tasks"):
        resolved[section] = {}
        for key, item in package[section].items():
            if "contract" in item:
                problems = []
                resolved[section][key] = target_contract(ctx, item["contract"], rules, bindings, needed, problems)
                for reason in problems:
                    affected.setdefault(reason, set()).add(f"{section}/{key}")
    for key, task in package["tasks"].items():
        if isinstance(task.get("template"), str):
            for paths in affected.values():
                if "templates/" + task["template"] in paths:
                    paths.add("tasks/" + key)
    status["missing_services"] = sorted(affected)
    status["service_requirements"] = [{"message": reason, "objects": sorted(affected[reason])}
                                      for reason in status["missing_services"]]
    if bindings.keys() - needed:
        reject("Unrecognized repository binding.")
    if status["missing_services"] or status["conflicts"]:
        return
    questions = {k: workflow.publish_question(ctx, {**v, "question_key": k})["question"] for k, v in package["questions"].items()}
    templates = {}
    for k, v in package["templates"].items():
        templates[k] = contracts.handle(ctx, "template-save", {"key": k, "title": v["title"],
                                             "contract": resolved["templates"][k]})["template"]
    tasks = {}
    for k, v in package["tasks"].items():
        data = pick(v, TASK)
        if ("contract" in v) == ("template" in v):
            reject("Select a contract or a fixed template for each task.")
        if "contract" in v:
            data["contract"] = resolved["tasks"][k]
        else:
            data["template"] = ref(templates, v["template"], f"Missing template for {k}.")
        data["question"] = ref(questions, v.get("question"), f"Missing question for {k}.")
        tasks[k] = workflow.publish(ctx, {**data, "task": k})["revision"]
        frozen = ctx.get("revision", tasks[k])["data"]["verification_plan"]["checks"]
        for check in frozen:
            if pin_digest(check) != rules[(check["id"], check["version"])]:
                reject("Validator changed during import. Refresh deployment bindings and preview again.")
    if package["nodes"]:
        old = organization.current(ctx)
        nodes = dict(old["data"]["nodes"])
        for k, v in package["nodes"].items():
            n = dict(v)
            if "task" in n:
                n["revision"] = ref(tasks, n.pop("task"), f"Missing task for {k}.")
            if "question" in n:
                n["question"] = ref(questions, n["question"], f"Missing question for {k}.")
            if any("submission" in r for r in n.get("handoffs", {}).values()):
                reject("Handoffs cannot reference scientific evidence in a configuration.")
            for related in [n.get("parent"), *n.get("depends_on", [])]:
                if related and related not in package["nodes"]:
                    reject("Map relationships must be contained within the package.")
            nodes[k] = n
        organization.check_nodes(ctx, nodes)
        changed = sorted(package["nodes"])
        reason = "Administrator approved the project configuration import."
        proposal = ctx.put("plan_proposal", {"key": changed[0], "nodes": nodes, "previous": old["id"],
                                             "rationale": reason})["id"]
        plan = workflow.store_revision(ctx, "research_plan", "community", old["id"],
                        {"nodes": nodes, "proposal": proposal, "changed": changed[0], "affected": changed})
        ctx.put("plan_decision", {"proposal": proposal, "plan": plan, "decision": "approve", "rationale": reason})
    if "profile" in package:
        topics.handle(ctx, "topic-configure", {**package["profile"], "previous": None, "maintainers": [ctx.actor],
                                               "visibility": "private", "records": [], "files": {}, "credits": {}})
    if "admission" in package:
        membership.handle(ctx, "membership-policy", {"previous": None, "mode": package["admission"]})
    quotas = package.get("quotas", {})
    for k, limits in quotas.get("tasks", {}).items():
        organization.resource(ctx, "resource-limit", {"revision": tasks[k], "limits": limits})
    if "project" in quotas:
        organization.resource(ctx, "resource-limit", {"limits": quotas["project"]})
    if "verifier_starts" in quotas:
        jobs.handle(ctx, "check-budget-set", {"limit": quotas["verifier_starts"]})
    if "evidence_bytes" in quotas:
        evidence_budget.set_limit(ctx, quotas["evidence_bytes"])
    if "metadata_bytes" in quotas:
        evidence_budget.set_metadata_limit(ctx, quotas["metadata_bytes"])


def transfer(ctx, body, committing):
    fields(body, ("package", "bindings", "digest"), "import request")
    if len(store.canonical(body)) > MAX_BYTES + 8192:
        reject("Configuration request exceeds the bounded transfer limit.")
    package = body.get("package")
    if len(store.canonical(package)) > MAX_BYTES:
        reject("Configuration exceeds 1 MiB.")
    bindings = body.get("bindings", {})
    if not isinstance(bindings, dict) or len(bindings) > 64:
        reject("Specify up to 64 local repository bindings.")
    for key, value in bindings.items():
        workflow.key_name({"key": key}, "key")
        fields(value, ("repository", "repository_id"), "repository binding")
        if set(value) != {"repository", "repository_id"}:
            reject("A binding requires the local repository slug and numeric GitHub repository ID.")
    signature = store.digest(store.canonical([ctx.instance, ctx.project, package, bindings]))
    if committing and signature != body.get("digest"):
        reject("Preview the exact package and local bindings before importing.", "preview_required", 409)
    status = {"digest": signature, "ready": False, "conflicts": [], "missing_services": [], "issues": []}
    old = ctx.db.execute("SELECT id FROM records WHERE project=? AND kind='configuration_import' AND "
                         "json_extract(data,'$.digest')=? LIMIT 1", (ctx.project, signature)).fetchone()
    if old:
        return {**status, "ready": True, "receipt": old[0], "already_imported": True}
    initial_changes = ctx.db.total_changes
    ctx.db.execute("SAVEPOINT configuration_import")
    try:
        rules = portable_shapes(package)
        if not any(package.get(key) for key in SECTIONS):
            reject("Select at least one configuration object.")
        status["counts"] = {k: len(package[k]) for k in (*KINDS, "nodes")}
        status["conflicts"] = conflicts(ctx, package)
        create(ctx, package, rules, bindings, status)
        status["ready"] = not status["conflicts"] and not status["missing_services"]
        if committing and status["ready"]:
            status["receipt"] = ctx.put("configuration_import", {"digest": signature, "counts": status["counts"],
                "format": FORMAT, "package_sha256": store.digest(store.canonical(package))})["id"]
    except store.Error as exc:
        target = "missing_services" if exc.code in ("validator_unavailable", "github_scope", "service_unavailable") else "issues"
        status[target].append(f"{exc.code}: {exc}")
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        status["issues"].append(f"Malformed configuration field ({type(exc).__name__}).")
    finally:
        if not committing or not status["ready"]:
            ctx.db.execute("ROLLBACK TO configuration_import")
            ctx.db.discarded_changes += ctx.db.total_changes - initial_changes
        ctx.db.execute("RELEASE configuration_import")
    if committing and not status["ready"]:
        reject("Resolve the preview before importing: " + "; ".join(status["issues"] + status["missing_services"] +
                                                                   status["conflicts"])[:800], "configuration_blocked", 409)
    return status


def repositories(ctx):
    """Restrict portable slot bindings to names verified for this target project."""
    return [
        {"repository": route["name"], "repository_id": route["id"]}
        for route in github_connections.repository_choices(ctx)
        if route["name"]
    ]


def handle(ctx, action, body):
    if ctx.agent:
        reject("Configuration management requires a human project administrator.", "forbidden", 403)
    if action == "config-inventory":
        return {"format": FORMAT, "selection": selection(ctx, index(ctx)), "repositories": repositories(ctx)}
    if action == "config-export":
        fields(body, ("selection",), "export request")
        return {"package": export_package(ctx, body.get("selection"))}
    return transfer(ctx, body, action == "config-import")
