"""Portable task contracts. Templates and releases contain data only."""
import csv
import io
import json
import math
import re
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from . import workflow, blobstore
from .store import canonical

FORMAT = "research.contract/v1"
MAX_FILES = 32
MAX_BYTES = 1024 * 1024
FORMATS = {"text", "markdown", "latex", "pdf", "json", "csv", "notebook", "code", "image", "binary", "reference"}
ACTIONS = {"template-save": ("lead",), "templates": (), "template-export": (), "validators": (), "material-file": (), "material-withdraw": ("admin",)}
READS = {"templates", "template-export", "validators", "material-file"}
SCHEMA = ""


def require(test, message):
    if not test:
        workflow.invalid(message)


def artifact_path(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,160}", name):
        return False
    path = PurePosixPath(name)
    return not path.is_absolute() and str(path) == name and name != "." and ".." not in path.parts


def schema(value, rule, inspect_only=False, depth=0):
    """Bounded JSON Schema vocabulary. Refuse every unsupported keyword at publication."""
    require(depth <= 16 and isinstance(rule, dict), "Invalid or excessively nested JSON Schema")
    require(not set(rule) - {"type", "properties", "required", "items", "enum", "additionalProperties",
                              "minimum", "maximum", "minItems", "maxItems"}, "Unsupported JSON Schema keyword")
    types = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
             "boolean": bool, "null": type(None)}
    kind = rule.get("type")
    require(isinstance(kind, str) and kind in types, "Specify a supported schema type")
    props, required = rule.get("properties", {}), rule.get("required", [])
    require(isinstance(props, dict) and isinstance(required, list) and all(isinstance(k, str) for k in required)
            and type(rule.get("additionalProperties", True)) is bool, "Invalid object schema")
    if "enum" in rule:
        require(isinstance(rule["enum"], list) and rule["enum"], "enum must contain values")
    for k in ("minimum", "maximum", "minItems", "maxItems"):
        if k in rule:
            require(type(rule[k]) in ((int,) if k.endswith("Items") else (int, float)), "Invalid numeric constraint")
    if inspect_only:
        for child in props.values():
            schema(None, child, True, depth+1)
        if "items" in rule:
            schema(None, rule["items"], True, depth+1)
        return
    require(isinstance(value, types[kind]) and not (kind in ("number", "integer") and type(value) is bool),
            f"Expected JSON {kind}")
    if "enum" in rule:
        require(any(canonical(value) == canonical(option) for option in rule["enum"]), "Value outside enum")
    if kind == "object":
        require(set(required) <= value.keys(), "Missing required JSON properties")
        require(rule.get("additionalProperties", True) or value.keys() <= props.keys(), "Unexpected JSON property")
        for key in props.keys() & value.keys():
            schema(value[key], props[key], depth=depth+1)
    if kind == "array":
        require(rule.get("minItems", 0) <= len(value) <= rule.get("maxItems", math.inf), "Array length outside contract")
        if "items" in rule:
            for item in value:
                schema(item, rule["items"], depth=depth+1)
    if kind in ("number", "integer"):
        require(rule.get("minimum", -math.inf) <= value <= rule.get("maximum", math.inf), "Number outside contract")


def normalize(raw, ctx=None):
    from . import validators
    require(isinstance(raw, dict) and raw.get("schema", FORMAT) == FORMAT and len(canonical(raw)) <= 32768,
            "Expected a research.contract/v1 object up to 32 KiB")
    allowed = {"schema", "background", "scope", "assumptions", "references", "inputs", "environment", "tools",
               "resources", "owner", "difficulty", "priority", "eligibility", "tags", "fields", "outputs", "max_files",
               "max_bytes", "storage", "checks", "review_rules", "domain", "goal", "acceptance", "assignment_mode", "github"}
    require(not set(raw) - allowed, "Use fields for community-defined metadata")
    require(raw.get("assignment_mode", "open") in ("open", "invited"), "Unknown assignment mode")
    require("difficulty" not in raw or raw["difficulty"] in ("introductory", "intermediate", "advanced"),
            "Choose a supported task difficulty")
    storage = raw.get("storage", "inline")
    require(storage in ("inline", "compressed", "filesystem"), "Unknown evidence storage policy")
    maximum = workflow.integer(raw, "max_bytes", workflow.MAX_EVIDENCE_BYTES, 1,
                               blobstore.MAX_BYTES if storage == "filesystem" else MAX_BYTES)
    count = workflow.integer(raw, "max_files", 8, 1, blobstore.MAX_FILES if storage == "filesystem" else MAX_FILES)
    outputs = raw.get("outputs")
    require(isinstance(outputs, list) and 1 <= len(outputs) <= count, "Specify deliverables within max_files")
    names = set()
    for item in outputs:
        require(isinstance(item, dict) and not set(item) - {"path","format","required","max_bytes","schema","description"}
                and artifact_path(item.get("path")) and isinstance(item.get("format"), str) and item["format"] in FORMATS,
                "Each output needs a normalized path and supported format")
        name = item["path"]
        require(name not in names and type(item.get("required", True)) is bool, "Duplicate or invalid output")
        workflow.integer(item, "max_bytes", maximum, 1, maximum)
        names.add(name)
        if "schema" in item:
            require(item["format"] == "json", "Schema requires JSON deliverable")
            schema(None, item["schema"], True)
    require(all(not names.intersection(map(str, PurePosixPath(n).parents)) for n in names), "Conflicting output paths")
    if "github" in raw:
        from .github_research import policy
        policy(raw["github"], outputs)
        require(not raw["github"].get("auto_self_check") or raw.get("checks"),
                "An automatic submission check requires a configured task validator")
    checks = raw.get("checks", [])
    require(isinstance(checks, list) and len(checks) <= 8, "Specify at most eight checks")
    ids = set()
    for check in checks:
        require(isinstance(check, dict) and not set(check) - {"id","version","artifact","artifacts","required","parameters","scheduling"}
                and type(check.get("required", True)) is bool and isinstance(check.get("artifact"), str)
                and check["artifact"] in names and isinstance(check.get("parameters", {}), dict), "Invalid check configuration")
        if "artifacts" in check:
            paths = check["artifacts"]
            require(isinstance(paths,list) and 1 <= len(paths) <= count and all(
                isinstance(p,str) and p in names for p in paths) and check["artifact"] in paths
                and len(set(paths)) == len(paths), "Select distinct declared inputs including the primary artifact")
        identity = workflow.key_name(check, "id")
        workflow.string(check, "version", 64)
        require(identity not in ids, "Duplicate check id")
        ids.add(identity)
        validators.pin(check, outputs, ctx)
    if "review_rules" in raw:
        workflow.string(raw,"review_rules")
    workflow.integer(raw, "priority", 0, 0, 100)
    for key in ("tags", "tools", "eligibility"):
        workflow.text_list(raw.get(key, []), key)
    require(isinstance(raw.get("resources", {}), dict) and all(type(v) in (int,float) and 0 <= v <= 10**12
            for v in raw.get("resources", {}).values()), "Resources require nonnegative numeric amounts")
    return {**raw, "schema": FORMAT, "max_bytes": maximum, "max_files": count, "checks": checks}


def check_file(raw, item):
    fmt = item["format"]
    require(0 < len(raw) <= item.get("max_bytes", MAX_BYTES), "Empty or oversized declared deliverable")
    if fmt == "pdf":
        require(raw.startswith(b"%PDF-"), "Missing PDF header")
    elif fmt == "image":
        require(raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
                or (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"), "Expected PNG, JPEG, GIF or WebP")
    elif fmt != "binary":
        try:
            text = raw.decode("utf-8")
            require(text.strip(), "Empty text deliverable")
            if fmt in {"json", "notebook", "reference"}:
                from .server import unique_keys, reject_constant
                obj = json.loads(text, object_pairs_hook=unique_keys, parse_constant=reject_constant)
                canonical(obj)
                if "schema" in item:
                    schema(obj, item["schema"])
                if fmt == "notebook":
                    require(isinstance(obj, dict) and obj.get("nbformat") == 4 and isinstance(obj.get("cells"), list),
                            "Expected Jupyter notebook version 4")
                if fmt == "reference":
                    require(isinstance(obj, dict) and isinstance(obj.get("url"), str) and urlsplit(obj["url"]).scheme
                            in ("http","https") and urlsplit(obj["url"]).hostname and isinstance(obj.get("version"), str)
                            and obj["version"].strip(), "Reference needs HTTP(S) URL and fixed version")
                    parsed = urlsplit(obj["url"])
                    if parsed.hostname in {"github.com","www.github.com","raw.githubusercontent.com"}:
                        require(re.fullmatch("[a-fA-F0-9]{40}",obj["version"]), "Use a full GitHub commit SHA")
                        parts = parsed.path.split("/")
                        if len(parts) > 4 and parts[3] in ("blob","raw","tree","commit"):
                            require(parts[4].lower()==obj["version"].lower(), "GitHub URL and version differ")
            if fmt == "csv":
                rows = csv.reader(io.StringIO(text, newline=""), strict=True)
                header = next(rows, [])
                require(header and all(len(row) == len(header) for row in rows), "Invalid rectangular CSV")
        except (ValueError, UnicodeError, csv.Error, RecursionError) as exc:
            workflow.invalid(f"Malformed {fmt} material: {str(exc)[:120]}")


def handle(ctx, action, body):
    from . import validators
    if action == "material-withdraw":
        return blobstore.withdraw(ctx, body)
    if action == "material-file":
        return blobstore.material_file(ctx, body)
    if action == "validators":
        return {"validators": validators.catalog(ctx)}
    if action == "templates":
        ids = ctx.db.execute("SELECT revision FROM workflow_heads WHERE project=? AND kind='template' ORDER BY name",
                             (ctx.project,))
        return {"templates": [ctx.get("template", row[0]) for row in ids]}
    if action == "template-export":
        row = ctx.get("template", workflow.string(body, "template", 128))
        return {"schema":"research.template/v1", "key":row["data"]["key"], "title":row["data"]["title"],
                "contract":row["data"]["contract"]}
    require(body.get("schema", "research.template/v1") == "research.template/v1", "Unsupported template version")
    key = workflow.key_name(body, "key")
    data = {"key":key, "title":workflow.string(body, "title"), "contract":normalize(body.get("contract"), ctx)}
    return {"template": workflow.store_revision(ctx, "template", key, body.get("parent"), data)}
