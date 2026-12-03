"""Member-side adapter. Only the v1 HTTP transport is shared with the control application."""
from contextlib import contextmanager
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import threading
import sys
import tempfile
import time
import uuid
from urllib.error import URLError

from research.client import ApiError, call


# Only named application errors whose submit transaction is guaranteed to roll back.
# An intermediary's generic HTTP status cannot establish the outcome.
CORRECTABLE_REJECTIONS = {
    (413, "self_check_too_large"), (413, "metadata_too_large"),
    (422, "invalid_workflow_input"), (409, "reservation_exceeded"),
    (409, "github_refresh_needed"), (409, "github_pr_binding"),
    (409, "github_material_mismatch"), (409, "github_identity_mismatch"),
    (409, "metadata_budget_exhausted"), (409, "budget_exhausted"),
}


@contextmanager
def work_lock(work):
    """Serialize durable request changes, including correction following a rejection."""
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Both locking APIs release on process exit, including after a lost response.
    with (work / ".runner.lock").open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def sync_directory(path):
    if hasattr(os, "O_DIRECTORY"):
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


def save(path, value, exclusive=False):
    # Atomic replacement prevents partial tickets and request bodies after interruption.
    payload = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    fd, tmp = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            os.link(tmp, path)
        else:
            os.replace(tmp, path)
        sync_directory(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def local_git(repository, args, limit):
    """Read local Git objects with no hooks, replacement objects, lazy fetch or external diff."""
    environment = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_LAZY_FETCH="1",
                       GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    argv = ["git","--no-optional-locks","--literal-pathspecs","-c","protocol.allow=never",
            "-c","core.fsmonitor=false","-C",str(repository),*args]
    with subprocess.Popen(argv, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        timer = threading.Timer(30,proc.kill)
        timer.start()
        try:
            raw = proc.stdout.read(limit+1)
            if len(raw) > limit:
                proc.kill()
                raise ValueError("Git object or change list exceeds the task limit")
            if proc.wait() != 0:
                raise ValueError("Cannot read the two fixed commits and their common history locally")
        finally:
            timer.cancel()
    return raw


def git_files(args, contract):
    if not contract.get("github"):
        raise ValueError("submit-pr requires a frozen GitHub task contract")
    for oid in (args.head,args.base):
        if not re.fullmatch(r"[a-f0-9]{40}",oid):
            raise ValueError("Use full head and base commit IDs")
        if local_git(args.repository,["cat-file","-t",oid],32) != b"commit\n":
            raise ValueError("Both inputs must identify commits")
    bases = local_git(args.repository,["merge-base","--all",args.base,args.head],128).splitlines()
    if len(bases) != 1 or not re.fullmatch(rb"[a-f0-9]{40}",bases[0]):
        raise ValueError("Expected a single merge base for the PR diff")
    delta = local_git(args.repository,["diff-tree","--no-commit-id","--raw","-z","--no-abbrev","--no-renames",
        "--no-ext-diff","--no-textconv","-r",bases[0].decode(),args.head,"--"],32768)
    changes = delta.split(b"\0")
    if changes.pop() or len(changes)%2 or not 0 < len(changes)//2 <= min(100,contract["max_files"]):
        raise ValueError("PR change set is empty or exceeds the allowed file count")
    allowed = {item["path"]:item for item in contract["outputs"]}
    files = {}
    remaining = contract["max_bytes"]
    for meta, path in zip(changes[::2],changes[1::2]):
        header = re.fullmatch(rb":[0-7]{6} 100(?:644|755) [a-f0-9]{40} ([a-f0-9]{40}) [AM]",meta)
        name = path.decode("ascii")
        if (not header or name not in allowed or not re.fullmatch(r"[A-Za-z0-9._/-]{1,160}",name)
                or name.startswith(("/",".git/",".github/")) or ".." in PurePosixPath(name).parts
                or str(PurePosixPath(name)) != name):
            raise ValueError("PR may only add or modify regular files named by the task contract")
        oid = header[1].decode()
        cap = min(remaining,allowed[name].get("max_bytes",remaining))
        raw = local_git(args.repository,["cat-file","blob",oid],cap)
        if hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest() != oid:
            raise ValueError("Local Git blob does not match its object ID")
        remaining -= len(raw)
        files[name] = {"encoding":"base64","base64":base64.b64encode(raw).decode("ascii")}
    if any(item.get("required",True) and item["path"] not in files for item in contract["outputs"]):
        raise ValueError("Every required deliverable must be included in the PR change set")
    return files


def manifest(args, contract=None):
    limits = contract or {}
    maximum = limits.get("max_bytes", 131072)
    count = limits.get("max_files", 8)
    data = read(args.metadata)
    required = {"statement", "scope", "ai_disclosure"}
    allowed = required | {"self_check", "assumptions", "open_gaps", "compatibility", "contribution_kind"}
    if (not isinstance(data, dict) or not required <= set(data) <= allowed
            or any(not isinstance(data.get(k), str) or not data[k].strip() for k in required)):
        raise ValueError("Metadata needs statement, scope, ai_disclosure and supported optional fields")
    if getattr(args, "action", None) == "submit-pr":
        return {**data,"files":git_files(args,limits)}
    files = {}
    total = 0
    for encoding, values in (("text", args.text), ("binary", args.binary)):
        for value in values:
            logical, separator, source = value.partition("=")
            target = PurePosixPath(logical)
            if (not separator or not source or not re.fullmatch(r"[A-Za-z0-9._/-]{1,160}", logical)
                    or target.is_absolute() or ".." in target.parts or str(target) != logical
                    or logical == "." or logical in files):
                raise ValueError("Specify a unique relative LOGICAL_PATH=LOCAL_FILE")
            local = Path(source)
            if not stat.S_ISREG(local.stat().st_mode):
                raise ValueError("Select regular evidence files")
            with local.open("rb") as stream:
                raw = stream.read(maximum + 1 - total)
            total += len(raw)
            if total > maximum or len(files) >= count:
                raise ValueError(f"Package exceeds {count} artifacts or {maximum} raw bytes")
            files[logical] = raw.decode("utf8") if encoding == "text" else {
                "encoding": "base64", "base64": base64.b64encode(raw).decode("ascii")}
    if not files:
        raise ValueError("Select at least one explicit artifact")
    return {**data, "files": files}


def stage_files(rpc, attempt, files, frozen):
    refs = {}
    for name, content in files.items():
        text = isinstance(content, str)
        raw = content.encode("utf8") if text else base64.b64decode(content["base64"], validate=True)
        identity = {"size":len(raw), "sha256":hashlib.sha256(raw).hexdigest()}
        old = frozen.get(name)
        if isinstance(old,dict) and "upload" in old:
            if any(old[k] != v for k,v in identity.items()):
                raise ValueError("Frozen request differs. Retry the saved request unchanged")
            refs[name] = old
            continue
        begin = {"attempt":attempt, "name":name, **identity, "representation":"text" if text else "binary"}
        try:
            session = rpc("upload-begin", begin)
        except ApiError as exc:
            if exc.code != "upload_conflict":
                raise
            previous = rpc("upload-status", {"attempt":attempt,"name":name})
            rpc("upload-discard", {"attempt":attempt,"upload":previous["id"]})
            session = rpc("upload-begin", begin)
        offset = session["received"]
        step = session["chunk_size"]
        if not 0 <= offset <= len(raw) or step != 262144:
            raise ValueError("Invalid upload continuation")
        while offset < len(raw):
            chunk = raw[offset:offset+step]
            result = rpc("upload-part", {"attempt":attempt,"upload":session["id"],"offset":offset,
                         "sha256":hashlib.sha256(chunk).hexdigest(),"base64":base64.b64encode(chunk).decode()})
            if not offset + len(chunk) <= result["received"] <= len(raw):
                raise ValueError("Invalid upload acknowledgement")
            offset = result["received"]
        refs[name] = {"upload":session["id"], **identity}
    return refs


def keepalive(args):
    if not 1 <= args.duration <= 86400 or not 1 <= args.interval <= 3600:
        raise ValueError("Choose a duration of 1–86400 seconds and an interval of 1–3600 seconds")
    deadline = time.monotonic() + args.duration
    renewals = 0
    while True:
        try:
            # A member may pause, submit, rotate the token or stop this process between renewals.
            with work_lock(args.work):
                receipt = execute(args)
            renewals += 1
        except (URLError, ConnectionError, TimeoutError, ApiError) as exc:
            if isinstance(exc, ApiError) and exc.status not in (502, 503, 504):
                raise
            delay = min(5, args.interval)
            if time.monotonic() + delay >= deadline:
                raise
            time.sleep(delay)
            continue
        delay = min(args.interval, max(1, (receipt["expires_at"] - time.time()) / 3))
        if receipt.get("needs_review") or time.monotonic() + delay >= deadline:
            return {"renewals": renewals, "last": receipt}
        time.sleep(delay)


def command(args):
    if args.action == "keepalive":
        return keepalive(args)
    with work_lock(args.work):
        return execute(args)


def json_digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf8")).hexdigest()


def checked_bundle(rpc, revision):
    bundle = rpc("bundle", {"revision": revision})
    frozen = {k: v for k, v in bundle["data"].items() if k != "digest"}
    if bundle["id"] != revision or json_digest(frozen) != bundle["data"]["digest"]:
        raise ValueError("Task bundle revision or digest differs")
    return bundle


def read_context(rpc, query):
    page = rpc("task-context", query)
    context = dict(page, scientific_premises=list(page["scientific_premises"]))
    offset = 0
    while context["next_offset"] is not None:
        next_offset = context["next_offset"]
        if type(next_offset) is not int or next_offset != len(context["scientific_premises"]) or not offset < next_offset <= 64:
            raise ValueError("Invalid task context cursor")
        offset = next_offset
        page = rpc("task-context", {**query, "offset": offset})
        identity = ("mode", "revision", "revision_digest", "attempt", "input_snapshot", "input_digest")
        if any(context[k] != page[k] for k in identity):
            raise ValueError("Task context changed during paging; repeat the read before working")
        context["scientific_premises"].extend(page["scientific_premises"])
        context["next_offset"] = page["next_offset"]
        context["status"] = page["status"]
        context["material_inputs"] = page["material_inputs"]
    premises = context["scientific_premises"]
    if len(premises) != context["total_premises"] or len(premises) > 64:
        raise ValueError("Incomplete task context")
    for premise in premises:
        projected = {k: v for k, v in premise.items() if k != "projection_sha256"}
        if json_digest(projected) != premise["projection_sha256"]:
            raise ValueError("Scientific prerequisite digest differs")
    return context


def context_for_attempt(rpc, work, ticket, bundle=None):
    context = read_context(rpc, {"attempt": ticket["attempt"]})
    if context["mode"] != "fixed" or any(
            context[k] != ticket[k] for k in ("attempt", "revision", "input_snapshot", "input_digest")):
        raise ValueError("Context does not match the fixed claim receipt; stop work")
    if bundle is None:
        bundle = read(work / "bundle.json")
    contract = bundle["data"]
    sources = [p["claim"]["id"] for p in context["scientific_premises"]]
    materials = [{k: item[k] for k in ("revision", "manifest", "digest")} for item in context["material_inputs"]]
    if (context["revision_digest"] != contract["digest"] or sources != contract.get("required_claims", [])
            or materials != contract.get("input_manifests", [])):
        raise ValueError("Context does not match the locally verified task contract")
    preview = work / "context-preview.json"
    if preview.exists() and read(preview)["input_digest"] != context["input_digest"]:
        raise ValueError("Attempt and inspected preview use different inputs; stop work and inspect the lease")
    fixed = work / "context-fixed.json"
    if not fixed.exists():
        save(fixed, context, exclusive=True)
    elif read(fixed)["input_digest"] != context["input_digest"]:
        raise ValueError("Saved context and server receipt differ; stop work")
    return context


def preview_context(args, rpc, state):
    preview = args.work / "context-preview.json"
    if not preview.exists() and (state or any(p.name not in (".runner.lock", "coordination") for p in args.work.iterdir())):
        raise ValueError("Use an empty work directory to inspect a new context; use context after claiming")
    context = read_context(rpc, {"revision": args.revision})
    if context["mode"] != "preview" or context["revision"] != args.revision:
        raise ValueError("Preview does not match the requested task revision")
    entry = dict(context, service_url=args.url, project=args.project)
    if preview.exists():
        saved = read(preview)
        if any(saved[k] != entry[k] for k in ("service_url", "project", "revision", "input_digest")):
            raise ValueError("Input or project changed; inspect the new preview in a fresh work directory")
    else:
        save(preview, entry, exclusive=True)
    return context


def input_index(context, bundle=None):
    status = context["status"]
    fixed = context["mode"] == "fixed"
    handoffs = (context.get("execution") or {}).get("prerequisites", [])
    blocked = any(edge.get("blocked") or not edge.get("submission") for edge in handoffs)
    review = bool(status["needs_review"] or status["revision_superseded"] or blocked)

    def file_info(action, manifest, name, descriptor):
        item = {"name": name, "size": descriptor["size"], "sha256": descriptor["sha256"]}
        if not review:
            item["required_scope"] = action
            destination = "./input-"+json_digest([manifest,name])[:12]+"-"+PurePosixPath(name).name
            item["download_args"] = [action, "--output", destination, "--", manifest, name]
        return item

    direct = []
    sources = {item["manifest"]:item for item in (bundle or {}).get("input_materials", [])}
    for ref in context["material_inputs"]:
        item = dict(ref)
        source = sources.get(ref["manifest"])
        item["files"] = None
        item["file_index"] = "claimed_bundle" if source is not None else "inspect_after_claim"
        if source is not None:
            if (source["revision"], source["digest"]) != (ref["revision"],ref["digest"]):
                raise ValueError("Local material index differs from the fixed input receipt")
            item["files"] = [file_info("material-file", ref["manifest"], name, data)
                             for name, data in source["files"].items()]
        direct.append(item)

    route = []
    for edge in handoffs:
        item = {k:v for k,v in edge.items() if k != "files"}
        if not item.get("submission") and not item.get("blocked"):
            item["blocked"] = "awaiting_upstream_submission"
        item["files"] = [file_info("input-file", edge["manifest"], f["name"], f) for f in edge.get("files", [])]
        route.append(item)
    return {"mode": context["mode"], "revision": context["revision"], "attempt": context["attempt"],
            "input_snapshot": context["input_snapshot"], "input_digest": context["input_digest"],
            "current_status": status, "download_state": "review_required" if review else
                ("check_active_lease_and_scope" if fixed else "claim_first"),
            "contract_materials": direct, "route_handoffs": route,
            "scientific_premises": [{"claim":p["claim"]["id"],"revision":p["revision"]}
                                    for p in context["scientific_premises"]]}


def coordination_write(args, rpc, action, body):
    # Preserve both intent and key across an unknown response. A profile update's
    # previous field and an offer's immutable ID distinguish new operations.
    folder = args.work / "coordination"
    folder.mkdir(mode=0o700, exist_ok=True)
    intent = {"project": args.project, "url": args.url, "action": action, "body": body}
    ref = json_digest(intent)
    path = folder / f"{ref}-request.json"
    if not path.exists():
        save(path, {**intent, "key": uuid.uuid4().hex}, exclusive=True)
    request = read(path)
    response = rpc(action, request["body"], request["key"])
    save(folder / f"{ref}-receipt.json", response)
    return response


def download_input(args, rpc, ticket):
    context = context_for_attempt(rpc, args.work, ticket)
    matching = [item for source in (context.get("execution") or {}).get("prerequisites", [])
                if source.get("manifest") == args.manifest for item in source.get("files", [])
                if item["name"] == args.name]
    if not matching:
        raise ValueError("Choose a named file from this attempt's fixed execution prerequisites")
    expected = matching[0]
    binding = {"attempt": ticket["attempt"], "revision": ticket["revision"], "input_snapshot": ticket["input_snapshot"]}
    return download_file(args, rpc, "input-file", expected, {"attempt": ticket["attempt"]}, binding)


def download_material(args, rpc, ticket):
    bundle = read(args.work / "bundle.json")
    for source in bundle.get("input_materials", []):
        if source["manifest"] == args.manifest and args.name in source["files"]:
            return download_file(args, rpc, "material-file", source["files"][args.name], {"attempt": ticket["attempt"]}, {})
    for action in ("submit", "late"):
        receipt = args.work / f"{action}-receipt.json"
        if receipt.exists() and read(receipt)["manifest"] == args.manifest:
            files = read(args.work / f"{action}-request.json")["body"]["files"]
            if args.name in files:
                item = files[args.name]
                if isinstance(item, dict) and "upload" in item:
                    expected = {k:item[k] for k in ("sha256","size")}
                    return download_file(args, rpc, "material-file", expected, {}, {})
                raw = item.encode("utf8") if isinstance(item, str) else base64.b64decode(item["base64"], validate=True)
                expected = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
                return download_file(args, rpc, "material-file", expected, {}, {})
    raise ValueError("Select a file from this bundle's input manifests or the local submission receipt")


def download_file(args, rpc, action, expected, authorization, binding):
    output = args.output
    # Write into a private temporary file. Never use remote filenames as paths
    # and never replace existing local work, including on interrupted transfers.
    resume = getattr(args,"resume_download",False)
    if output.exists():
        raise FileExistsError("Choose a new output path")
    if resume:
        identity_key = json_digest([str(args.work.resolve()),str(output.absolute()),args.manifest,args.name,expected,authorization])
        temp = output.parent / (".ai4sci-"+identity_key+".partial")
        fd = os.open(temp,os.O_RDWR|os.O_CREAT|getattr(os,"O_NOFOLLOW",0),0o600)
    else:
        fd, temp = tempfile.mkstemp(prefix=".input-", dir=output.parent)
    keep = resume
    try:
        with os.fdopen(fd, "r+b") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Use a private, regular continuation file")
            offset = info.st_size
            checksum = hashlib.sha256()
            if offset > expected["size"]:
                keep = False
                raise ValueError("Saved continuation exceeds the frozen size")
            for block in iter(lambda: stream.read(262144),b""):
                checksum.update(block)
            while True:
                query = {"manifest": args.manifest, "name": args.name, "offset": offset}
                page = rpc(action, {**query, **authorization})
                identity = {**query, **binding, "size": expected["size"], "sha256": expected["sha256"]}
                if any(page.get(k) != v for k, v in identity.items()):
                    raise ValueError("Input response differs from the pinned file or attempt")
                chunk = base64.b64decode(page["base64"], validate=True)
                new_offset = offset + len(chunk)
                if new_offset > expected["size"]:
                    raise ValueError("Input exceeds pinned size")
                stream.write(chunk)
                checksum.update(chunk)
                if page["next_offset"] is None:
                    break
                if not chunk or page["next_offset"] != new_offset:
                    raise ValueError("Invalid input continuation")
                offset = new_offset
            if new_offset != expected["size"] or checksum.hexdigest() != expected["sha256"]:
                keep = False
                raise ValueError("Downloaded bytes do not match the fixed scientific material")
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temp, output)
        keep = False
        sync_directory(output.parent)
    finally:
        if not keep:
            Path(temp).unlink(missing_ok=True)
    return {**identity, "file": str(output)}


def acquire(args, rpc, state):
    work = args.work
    offer = args.offer if args.action == "accept" else None
    if state and state.get("offer") != offer:
        raise ValueError("Working copy belongs to a different claim or assignment")
    if offer and not state:
        offered = rpc("my-offers", {})["offers"]
        selected = next((row for row in offered if row["id"] == offer), None)
        if not selected:
            raise ValueError("This invitation is unavailable; read offers for the current assignments")
        revision = selected["data"]["revision"]
    else:
        revision = state["revision"] if offer else args.revision
    if state is None:
        if any(entry.name not in (".runner.lock", "context-preview.json", "coordination") for entry in work.iterdir()):
            raise ValueError("Choose an empty work directory for each new attempt")
        state = {"url": args.url, "project": args.project, "revision": revision, "key": uuid.uuid4().hex}
        if offer:
            state["offer"] = offer
        preview_path = work / "context-preview.json"
        if preview_path.exists():
            preview = read(preview_path)
            if (preview["service_url"], preview["project"], preview["revision"]) != (args.url, args.project, revision):
                raise ValueError("Inspected preview belongs to a different URL, project or revision")
            state["expected_input_digest"] = preview["input_digest"]
        save(work / "claim-request.json", state, exclusive=True)
    if state["revision"] != revision:
        raise ValueError("Working copy belongs to another revision")

    bundle_path = work / "bundle.json"
    if not bundle_path.exists():
        bundle = checked_bundle(rpc, revision)
        references = [{k: item[k] for k in ("manifest", "revision", "digest")}
                      for item in bundle.get("input_materials", [])]
        if references != bundle["data"].get("input_manifests", []):
            raise ValueError("Pinned input materials unavailable; inspect the task before claiming")
        # Save the complete pinned inputs before the server could commit a lease.
        save(bundle_path, bundle, exclusive=True)
    body = {"revision": revision}
    if "expected_input_digest" in state:
        body["expected_input_digest"] = state["expected_input_digest"]
    if offer:
        body.pop("revision")
        response = rpc("task-respond", {**body, "offer": offer, "answer": "accept"}, state["key"])
        save(work / "offer-response.json", response)
        ticket = response["ticket"]
    else:
        ticket = rpc("claim", body, state["key"])
    if ticket["revision"] != revision:
        raise ValueError("Server issued ticket for another revision")
    ticket_path = work / "ticket.json"
    if ticket_path.exists() and read(ticket_path) != ticket:
        raise ValueError("Claim receipt differs from the original attempt")
    if not ticket_path.exists():
        save(ticket_path, ticket, exclusive=True)
    receipt = {"attempt": ticket["attempt"], "revision": revision, "bundle": str(bundle_path),
               "expires_at": ticket["expires_at"]}
    if "expected_input_digest" in state:
        if ticket["input_digest"] != state["expected_input_digest"]:
            raise ValueError("Claimed inputs differ from the preview; inspect the saved ticket and release the lease")
        context = context_for_attempt(rpc, work, ticket)
        receipt.update(input_digest=context["input_digest"], input_snapshot=context["input_snapshot"],
                       context=str(work / "context-fixed.json"), context_status=context["status"])
    return receipt


def lease_action(work, rpc, action, body):
    # A lost heartbeat reuses the outstanding key. Another acknowledged heartbeat
    # is a new lease renewal. Keep each completed request and receipt together.
    pending = work / (action + "-request.json")
    request = read(pending) if pending.exists() else None
    if request and (work / f"{action}-rejected-{request['key']}.json").exists():
        # Recover an interruption between durable archival and retiring the request.
        pending.unlink()
        sync_directory(work)
        request = None
    if request is None:
        request = {"body": body, "key": uuid.uuid4().hex}
        save(pending, request, exclusive=True)
    elif request["body"] != body:
        raise ValueError(f"Frozen {action} request differs. Repeat the original command")

    try:
        result = rpc(action, request["body"], request["key"])
    except ApiError as exc:
        if action == "release" and (exc.status, exc.code) in {
            (422, "invalid_workflow_input"), (413, "metadata_too_large"),
        }:
            # These action-specific failures precede lease cancellation and budget release.
            rejection = {"http": exc.status, "code": exc.code, "message": str(exc)}
            save(work / f"release-rejected-{request['key']}.json", {**request, "rejection": rejection})
            pending.unlink()
            sync_directory(work)
        raise
    save(work / f"{action}-receipt.json", result)
    if action in ("heartbeat","block"):
        save(work / f"{action}-{request['key']}.json", {**request, "receipt": result})
        pending.unlink()
        sync_directory(work)
    return result


def execute(args):
    work = args.work
    token = args.token_file.read_text(encoding="utf8").strip()
    if not token:
        raise ValueError("Empty delegated credential")

    def rpc(action, body, key=None):
        return call(args.url, token, args.project, action, body, key=key)

    name = args.action
    keyfile = work / "claim-request.json"
    state = read(keyfile) if keyfile.exists() else None
    if state and (state["url"], state["project"]) != (args.url, args.project):
        raise ValueError("URL or project differs from this working copy")
    if name == "provider-heartbeat":
        return rpc("executor-heartbeat", {"ttl_seconds":args.ttl_seconds})
    if name in ("discover", "status"):
        body = {k: v for k, v in vars(args).items() if k in ("limit", "cursor", "attempt") and v is not None}
        return rpc("tasks" if name == "discover" else "my-attempts", body)
    if name == "bundle":
        return checked_bundle(rpc, args.revision)
    if name == "inputs":
        if args.revision:
            context = read_context(rpc, {"revision":args.revision})
            if context["mode"]!="preview" or context["revision"]!=args.revision:
                raise ValueError("Preview does not match the requested task revision")
            return input_index(context)
        if not state or not (work / "ticket.json").exists():
            raise ValueError("Use inputs REVISION for a preview or inputs in your claimed work directory")
        bundle = read(work / "bundle.json")
        context = context_for_attempt(rpc, work, read(work / "ticket.json"), bundle)
        return input_index(context, bundle)
    if name == "context":
        if args.revision:
            return preview_context(args, rpc, state)
        if not state or not (work / "ticket.json").exists():
            raise ValueError("Supply a revision to preview, or use a working copy with a saved claim receipt")
        return context_for_attempt(rpc, work, read(work / "ticket.json"))
    if name == "updates":
        query = {k:v for k,v in vars(args).items() if k in ("cursor","limit") and v is not None}
        updates = {"discussions": rpc("discussion-updates", query)}
        if args.claim:
            updates["validation"] = rpc("my-validation", {"claim":args.claim})
            updates["feedback"] = rpc("my-feedback", {"claim":args.claim})
        save(work / "updates.json", updates)
        return updates
    if name in ("search", "discussions"):
        fields = ("limit", "cursor", "query", "kind", "domain", "tag", "min_priority", "claimable",
                  "category", "subject", "thread")
        body = {k: v for k, v in vars(args).items() if k in fields and v is not None}
        return rpc("task-search" if name == "search" else "knowledge-search", body)
    if name == "offers":
        return rpc("my-offers", {"include_closed": True} if args.history else {})
    if name == "profile":
        return coordination_write(args, rpc, "resource-profile", read(args.input))
    if name == "apply":
        return coordination_write(args, rpc, "task-apply", {"revision": args.revision, "reason": args.reason})
    if name == "decline":
        return coordination_write(args, rpc, "task-respond", {"offer": args.offer, "answer": "decline"})
    if name in ("claim", "accept"):
        return acquire(args, rpc, state)
    if name in ("result", "feedback", "pr-status", "validation"):
        claim = args.claim
        if not claim:
            receipt = work / ("late-receipt.json" if args.late else "submit-receipt.json")
            if not receipt.exists():
                raise ValueError("Supply --claim ID or use a working copy with a submission receipt")
            claim = read(receipt)["claim"]
        if name == "validation":
            page = {k: v for k, v in vars(args).items() if k in ("cursor", "limit") and v is not None}
            return rpc("my-validation", {"claim": claim, **page})
        if name == "pr-status":
            return rpc("github-my-pr", {"claim": claim})
        if name == "result":
            return rpc("my-result", {"claim": claim})
        query = {"claim": claim}
        if args.review:
            query["review"] = args.review
        if args.cursor:
            query["cursor"] = args.cursor
        feedback = rpc("my-feedback", query)
        if feedback["claim"] != claim or not re.fullmatch(r"[a-f0-9]{32}", claim):
            raise ValueError("Feedback does not match the requested submission")
        snapshot = work / f"feedback-{claim}-{json_digest(feedback)}.json"
        if not snapshot.exists():
            save(snapshot, feedback, exclusive=True)
        return feedback

    ticket = read(work / "ticket.json")
    if not state or ticket["revision"] != state["revision"]:
        raise ValueError("Local ticket revision differs from working copy")
    if name == "material-file":
        return download_material(args, rpc, ticket)
    if name == "input-file":
        return download_input(args, rpc, ticket)
    if name == "keepalive":
        return lease_action(work, rpc, "heartbeat", {**ticket, "preserve_status": True})
    if name in ("heartbeat","resume"):
        return lease_action(work, rpc, "heartbeat", ticket)
    if name=="pause":
        return lease_action(work, rpc, "block", {**ticket,"reason":args.reason})
    if name == "release":
        return lease_action(work, rpc, name, {**ticket, "reason": args.reason})

    action = "late" if args.late else "submit"
    key = work / (action + "-request.json")
    if key.exists():
        frozen = read(key)
        archive = work / f"{action}-rejected-{frozen['key']}.json"
        if archive.exists():
            # The confirmed atomic rejection was saved before a previous process exited.
            key.unlink()
            sync_directory(work)
    if name in ("submit","submit-pr"):
        body = {**ticket, **manifest(args, read(work / "bundle.json")["data"].get("contract"))}
        if args.chunked:
            if args.late:
                raise ValueError("Chunked staging requires a current lease")
            frozen = read(key)["body"]["files"] if key.exists() else {}
            body["files"] = stage_files(rpc, ticket["attempt"], body["files"], frozen)
        if any(value is not None for value in (args.pr, args.head, args.base)):
            if (args.late or args.pr is None or args.pr < 1 or
                    not all(isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{40}", sha)
                            for sha in (args.head, args.base))):
                raise ValueError("PR submission requires --pr NUMBER, --head SHA and --base SHA on an active attempt")
            body["github_pr"] = {"number": args.pr, "head": args.head, "base": args.base}
        if args.revision_of or args.responds_to:
            if args.late or not args.revision_of or not args.responds_to:
                raise ValueError("Use --revision-of with --responds-to on a newly claimed attempt")
            body.update(revision_of=args.revision_of, responds_to=args.responds_to)
        if key.exists():
            if read(key)["body"] != body:
                raise ValueError("Frozen request differs. Retry the saved request unchanged")
        else:
            save(key, {"key": uuid.uuid4().hex, "body": body}, exclusive=True)
    saved = read(key)
    try:
        result = rpc(action, saved["body"], saved["key"])
    except ApiError as exc:
        # A confirmed input rejection leaves no committed request at the server. Keep
        # the rejected package for audit and allow a corrected one in this working copy.
        if (exc.status, exc.code) in CORRECTABLE_REJECTIONS:
            rejection = {"http": exc.status, "code": exc.code, "message": str(exc)}
            save(work / f"{action}-rejected-{saved['key']}.json", {**saved, "rejection": rejection})
            key.unlink()
            sync_directory(work)
        raise
    save(work / (action + "-receipt.json"), result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--token-file", required=True, type=Path)
    parser.add_argument("--work", required=True, type=Path)
    ops = parser.add_subparsers(dest="action", required=True)
    discover = ops.add_parser("discover", help="List current project task revisions and reasons for availability")
    status = ops.add_parser("status", help="Query attempts owned by the authenticated member or agent")
    status.add_argument("--attempt", help="Look up one exact attempt")
    for listing in (discover, status):
        listing.add_argument("--limit", type=int, help="Page size (1–100)")
        listing.add_argument("--cursor", help="Opaque next_cursor returned by the preceding page")
    search = ops.add_parser("search", help="Filter current task revisions by contract, priority and availability")
    for field in ("query", "kind", "domain", "tag"):
        search.add_argument("--" + field)
    search.add_argument("--min-priority", type=int)
    search.add_argument("--claimable", action="store_true", default=None)
    discussions = ops.add_parser("discussions", help="Find relevant research discussion or failure experience")
    for field in ("query", "category", "subject", "thread"):
        discussions.add_argument("--" + field)
    for listing in (search, discussions):
        listing.add_argument("--limit", type=int)
        listing.add_argument("--cursor")
    profile = ops.add_parser("profile", help="Register your self-reported capabilities and availability")
    profile.add_argument("--input", type=Path, required=True, help="JSON with environment, tags, available, previous")
    apply = ops.add_parser("apply", help="Apply for a specific version with a reason")
    apply.add_argument("revision")
    apply.add_argument("--reason", required=True)
    offers = ops.add_parser("offers", help="Read invitations issued to this member or delegated agent")
    offers.add_argument("--history", action="store_true")
    for name in ("accept", "decline"):
        invitation = ops.add_parser(name, help=f"{name.title()} an offered assignment")
        invitation.add_argument("offer")
    download = ops.add_parser("input-file", help="Download and verify one authorized, fixed upstream file")
    material = ops.add_parser("material-file", help="Download a sealed personal file or explicit full-manifest input")
    for files in (download, material):
        files.add_argument("manifest")
        files.add_argument("name")
        files.add_argument("--resume",dest="resume_download",action="store_true",help="Keep verified-transfer progress after a network interruption")
        files.add_argument("--output", type=Path, required=True, help="New local file, in an existing directory")
    bundle = ops.add_parser("bundle", help="Inspect this exact task revision and its input materials")
    ops.add_parser("provider-heartbeat", help="Report registered executor availability").add_argument("--ttl-seconds",type=int,default=120)
    bundle.add_argument("revision")
    inputs = ops.add_parser("inputs", help="List contract materials and authorized route handoffs with download arguments")
    inputs.add_argument("revision", nargs="?", help="Preview this revision, or omit it to inspect a fixed attempt")
    context = ops.add_parser("context", help="Save the scientific and material context of a preview or claimed attempt")
    context.add_argument("revision", nargs="?", help="Preview this fixed revision before claiming it")
    updates = ops.add_parser("updates", help="Read replies in your discussions and optionally your submission's validation and review")
    updates.add_argument("--claim")
    updates.add_argument("--limit", type=int)
    updates.add_argument("--cursor")
    renew = ops.add_parser("keepalive", help="Renew a working lease periodically, preserving pauses. Stops on review or loss of authority.")
    renew.add_argument("--duration", type=int, required=True, help="Maximum monitoring period in seconds (1–86400)")
    renew.add_argument("--interval", type=int, default=60, help="Maximum seconds between renewals (1–3600)")
    ops.add_parser("heartbeat", help="Renew this working copy's lease once and read impact warnings")
    ops.add_parser("resume",help="Return a paused live lease to running and renew it")
    ops.add_parser("pause",help="Mark a live lease blocked and renew it").add_argument("--reason",required=True)
    release = ops.add_parser("release", help="Return this working copy's lease")
    release.add_argument("--reason", required=True)
    result = ops.add_parser("result", help="Read verification, review, adoption and repository status")
    feedback = ops.add_parser("feedback", help="Read and save actionable feedback for your own submission")
    feedback.add_argument("--review", help="Read the exact review and its associated report")
    feedback.add_argument("--cursor", help="Read the next page of outstanding objections")
    pr_status = ops.add_parser("pr-status", help="Inspect the bound research PR for your own submission")
    validation = ops.add_parser("validation", help="Inspect authenticated validation service progress for your submission")
    validation.add_argument("--cursor")
    validation.add_argument("--limit", type=int)
    for query in (result, feedback, pr_status, validation):
        select = query.add_mutually_exclusive_group()
        select.add_argument("--claim", help="Query an explicitly selected own claim")
        select.add_argument("--late", action="store_true", help="Query the claim from the local late receipt")
    claim = ops.add_parser("claim", help="Download and claim this exact task revision")
    claim.add_argument("revision")
    submit = ops.add_parser("submit", help="Seal and submit selected files")
    git_submit = ops.add_parser("submit-pr", help="Seal all declared PR changes from fixed local Git commits")
    git_submit.add_argument("--repository",required=True,type=Path,help="Member clone or bare Git repository")
    git_submit.set_defaults(late=False)
    for operation in (submit,git_submit):
        fixed = operation is git_submit
        operation.add_argument("--chunked",action="store_true",help="Resume artifact transfer in SHA-256 checked 256 KiB chunks")
        operation.add_argument("--pr",type=int,required=fixed,help="Research PR number")
        operation.add_argument("--head",required=fixed,help="Exact 40-hex PR head commit")
        operation.add_argument("--base",required=fixed,help="Exact 40-hex target base commit observed for the PR")
        operation.add_argument("--metadata", type=Path, required=True)
        operation.add_argument("--revision-of", help="Respond to this original own submission from a fresh attempt")
        operation.add_argument("--responds-to", action="append", metavar="RECORD_ID", help="Review/objection addressed; repeat as needed")
    submit.add_argument("--text", action="append", default=[], metavar="LOGICAL=LOCAL")
    submit.add_argument("--binary", action="append", default=[], metavar="LOGICAL=LOCAL")
    submit.add_argument("--late", action="store_true", help="Send a separate late contribution on the original attempt")
    retry = ops.add_parser("retry", help="Repeat the saved request after a lost response")
    retry.add_argument("--late", action="store_true")
    try:
        result = command(parser.parse_args(argv))
    except ApiError as exc:
        info = {"http": exc.status, "code": exc.code, "message": str(exc)}
        if exc.code == "stale_lease":
            info["next"] = "For a revision, claim the current task version in a fresh directory. Separate late evidence uses submit --late."
        if (exc.status, exc.code) == (409, "context_changed"):
            info["next"] = "The preview no longer matches. No lease was created. Inspect context REVISION in a new directory before claiming."
        print(json.dumps(info, ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
