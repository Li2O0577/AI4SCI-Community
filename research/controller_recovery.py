"""Private, persistent retry state for the validation controller and offline executor."""
import argparse
import json
from pathlib import Path
import re
import sys
import time

from . import ci_service, store

MAX_FAILURES = 5
MAX_PARKED_PER_PROJECT = 32
HEX = re.compile(r"[0-9a-f]{32}")
DIGEST = re.compile(r"[0-9a-f]{64}")


def diagnostic(event, *, stderr=False):
    """Losing the supervisor's log destination must not interrupt durable work."""
    try:
        print(json.dumps(event), file=sys.stderr if stderr else sys.stdout, flush=True)
    except OSError:
        pass


def read(path, maximum):
    return json.loads(ci_service.read_small(path, maximum))


def key(spool, path):
    parts = path.relative_to(spool).parts
    if parts == ("active",):
        return "active"
    if len(parts) == 3 and parts[0] == "runs" and store.NAME.fullmatch(parts[1]) and HEX.fullmatch(parts[2]):
        return parts[1] + "." + parts[2]
    raise ValueError("Unknown local attempt")


def state_file(spool, path):
    return spool / "recovery" / (key(spool, path) + ".json")


def state(path):
    try:
        if path.parent.is_symlink():
            raise OSError("Invalid retry directory")
        data = read(path, 4096)
        if (not isinstance(data, dict) or type(data["failures"]) is not int or not 1 <= data["failures"] <= MAX_FAILURES
                or type(data["next_at"]) not in (int, float) or not 0 <= data["next_at"] <= 2**53
                or type(data["blocked"]) is not bool):
            raise ValueError("Invalid retry ledger")
        code = data.get("error")
        if not isinstance(code,str) or re.fullmatch(r"[A-Za-z0-9_.-]{1,80}",code) is None:
            raise ValueError("Invalid retry error code")
        # The operator's diagnostics must never echo unexpected local fields.
        return {k:data[k] for k in ("failures","error","next_at","blocked")}
    except FileNotFoundError:
        return None
    except OSError:
        return {"failures": MAX_FAILURES, "error": "recovery_storage_unavailable", "next_at": 0, "blocked": True}
    except (ValueError, KeyError, TypeError, RecursionError):
        return {"failures": MAX_FAILURES, "error": "invalid_retry_ledger", "next_at": 0, "blocked": False}


def ready(record):
    now = time.time()
    # NTP adjustments or a future timestamp cannot extend a local retry by hours.
    record["next_at"] = min(record["next_at"], now + 60)
    return record["failures"] < MAX_FAILURES and record["next_at"] <= now


def failure(path, previous, error, *, interval, blocked=False, terminal=False):
    count = MAX_FAILURES if terminal else min(MAX_FAILURES, (previous or {}).get("failures", 0) + 1)
    error = error if isinstance(error,str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}",error) else "unknown_error"
    data = {"failures": count, "error": error, "next_at": time.time() + min(60, interval * 2 ** (count - 1)),
            "blocked": blocked}
    ci_service.private_directory(path.parent)
    ci_service.write(path, store.canonical(data))
    return data


def forget(path):
    if path.parent.is_symlink():
        raise OSError("Invalid retry directory")
    try:
        path.unlink()
    except FileNotFoundError:
        return
    ci_service.sync_directory(path.parent)


def binding(receipt, route, run):
    req, digest = receipt["request"], receipt["request_sha256"]
    if (not isinstance(req, dict) or req["project"] != route["project"]
            or req["service"]["provider"] != route["provider"] or store.digest(store.canonical(req)) != digest
            or not HEX.fullmatch(req["id"]) or not DIGEST.fullmatch(req["service"]["rule_sha256"])):
        raise ValueError("Invalid private receipt binding")
    return {"route": route, "run": run, "id": req["id"], "request_sha256": digest,
            "rule_sha256": req["service"]["rule_sha256"]}


def anchor(work):
    try:
        raw = read(work / "binding.json", 16384)
    except FileNotFoundError:
        return None
    item = raw["binding"]
    if (store.digest(store.canonical(item)) != raw["sha256"] or not HEX.fullmatch(item["id"])
            or not DIGEST.fullmatch(item["request_sha256"]) or not DIGEST.fullmatch(item["rule_sha256"])):
        raise ValueError("Invalid saved binding")
    return item


def bind(work, item):
    saved = anchor(work)
    if saved is None:
        ci_service.write(work / "binding.json", store.canonical({"binding": item, "sha256": store.digest(store.canonical(item))}))
    elif item != saved:
        raise ValueError("Local request changed after binding")


def attempts(spool, unreadable):
    legacy = spool / "active"
    try:
        legacy.lstat()
    except FileNotFoundError:
        pass
    except OSError:
        unreadable.add("*")
        return
    else:
        yield legacy
    runs = spool / "runs"
    try:
        if runs.is_symlink():
            raise OSError("Invalid pool runs directory")
        projects = sorted(runs.iterdir())
    except FileNotFoundError:
        return
    except OSError:
        unreadable.add("*")
        return
    for project in projects:
        if not store.NAME.fullmatch(project.name):
            continue
        try:
            if project.is_symlink():
                raise OSError("Invalid project workspace")
            paths = sorted(project.iterdir())
        except OSError:
            unreadable.add(project.name)
            continue
        yield from (p for p in paths if HEX.fullmatch(p.name))


def main(argv=None):
    from .validation_controller import exclusive
    parser = argparse.ArgumentParser(description="Inspect or resume a validation controller's private attempts")
    parser.add_argument("--spool", required=True, type=Path)
    parser.add_argument("action", choices=("list", "resume"))
    parser.add_argument("attempt", nargs="?")
    args = parser.parse_args(argv)
    if (args.action == "resume") != bool(args.attempt):
        parser.error("resume requires the exact attempt key shown by list")
    with exclusive(args.spool):
        unreadable = set()
        for attempt in attempts(args.spool, unreadable):
            name = key(args.spool, attempt)
            path = state_file(args.spool, attempt)
            record = state(path)
            if args.action == "list" and record:
                print(json.dumps({"attempt": name, **record}))
            elif name == args.attempt:
                if record:
                    forget(path)
                print(json.dumps({"attempt":name, "status":"resume_requested" if record else "already_eligible"}))
                return
        for project in sorted(unreadable):
            print(json.dumps({"project": project, "status": "recovery_directory_unavailable"}))
        if args.action == "resume":
            parser.error("No such parked attempt")


if __name__ == "__main__":
    main()
