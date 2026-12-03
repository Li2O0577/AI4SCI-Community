"""Pull fixed inputs and run an operator-owned data rule in a dedicated controller."""
import argparse
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from copy import copy
from contextlib import contextmanager
import fcntl
import json
import os
import re
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Lock
import time
import uuid

from . import async_validation, ci_service, client, controller_recovery as recovery, store, validation_executor


@contextmanager
def exclusive(directory):
    ci_service.private_directory(directory)
    with ci_service.lock_file(directory / "controller.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def collect(args, receipt):
    request = receipt["request"]
    expected = request["service"]["rule_sha256"]
    try:
        path = validation_executor.select_rule(args.rule,getattr(args,"rules_dir",None),expected)
        rule = ci_service.read_small(path, ci_service.MAX_RULE_BYTES, follow=True)
        installed = store.digest(rule)
    except (OSError,ValueError):
        installed = None
    if installed != expected:
        report = validation_executor.infrastructure("Installed rule unavailable or differs from the requested version")
        report["environment"] = {"requested_rule_sha256": expected, "installed_rule_sha256": installed,
                                 "rule_execution_confirmed": False}
        return report
    if args.result.exists():
        # A controller upgrade can resume an older private result with its original installed rule.
        previous = json.loads(validation_executor.read_small(args.result, 16384))
        if not isinstance(previous, dict):
            raise ValueError("Invalid legacy result")
        return previous
    if not args.exchange:
        with tempfile.TemporaryDirectory(dir=args.work) as temp:
            inputs = Path(temp)
            validation_executor.copy_inputs(args.work / "inputs", inputs, request["files"])
            return validation_executor.execute(rule, inputs, request["service"]["timeout_seconds"])
    folder = validation_executor.stage(args.exchange, receipt, args.work / "inputs")
    result_file = folder / "result.json"
    if not result_file.exists():
        failed = recovery.state(args.exchange / ".executor-recovery" / (folder.name + ".json"))
        if failed and failed["error"] != "recovery_storage_unavailable" and failed["failures"] >= recovery.MAX_FAILURES:
            return validation_executor.infrastructure("Offline executor exhausted its local recovery attempts")
        # An inaccessible optional executor ledger is not a failed computation.
        # A real envelope or the server-side deadline still resolves this attempt.
        return None
    envelope = json.loads(validation_executor.read_small(result_file, 17000))
    if not isinstance(envelope, dict) or envelope.get("request_sha256") != receipt["request_sha256"]:
        raise ValueError("Executor result refers to a different request")
    if not isinstance(envelope.get("result"), dict):
        raise ValueError("Expected an executor report")
    report = envelope["result"]
    runtime = envelope.get("executor")
    if runtime is not None:
        if (not isinstance(runtime, dict) or not isinstance(runtime.get("python"), str)
                or len(runtime["python"]) > 80 or not isinstance(runtime.get("environment"), str)
                or len(runtime["environment"]) > 160 or runtime.get("isolation") not in ("bubblewrap", "landlock")
                or type(runtime.get("memory_mib")) is not int or runtime["memory_mib"] < 1
                or any(type(runtime.get(k)) not in (float, int) or not 0 <= runtime[k] <= 10**12
                       for k in ("started_at", "finished_at"))):
            raise ValueError("Invalid executor runtime observation")
        data = {k: runtime[k] for k in ("python", "environment", "isolation", "memory_mib", "started_at", "finished_at")}
        environment = report.get("environment", {})
        if not isinstance(environment, dict) or "executor" in environment:
            environment = {"rule_environment": environment}
        observed = {**report, "environment": {**environment, "executor": data}}
        # Older rules may already use their entire bounded report budget.
        if len(store.canonical({**observed, "rule_sha256": expected})) <= 16384:
            report = observed
    return report


def progress_note(args, receipt):
    """The offline worker's last observed start is self-reported, never hardware telemetry."""
    if args.exchange:
        checksum = receipt["request_sha256"]
        folder = args.exchange / checksum
        if (folder / "result.json").is_file():
            return "Offline executor returned an envelope for inspection"
        try:
            marker = json.loads(validation_executor.read_small(folder / "running.json", 2048))
            if (isinstance(marker, dict) and marker.get("request_sha256") == checksum
                    and type(marker.get("executor_pid")) is int and type(marker.get("started_at")) in (int, float)):
                return f"Executor reported starting this attempt at {marker['started_at']} (PID {marker['executor_pid']})"
        except (OSError, ValueError, TypeError):
            pass
    return "Verified the fixed input manifest"


def cycle(args, workspace=None):
    """Advance one durable attempt. No process-wide run ID or shared mutable arguments."""
    args = copy(args)
    workspace = workspace or args.spool / "active"
    ci_service.private_directory(workspace)
    # Persist the route before the first potentially ambiguous network write.
    route = {"url": args.url.rstrip("/"), "project": args.project, "provider": args.provider}
    route_file = workspace / "route.json"
    anchor = recovery.anchor(workspace)
    if anchor and anchor["route"] != route:
        raise ValueError("The saved binding belongs to another route")
    existing_route = route_file.exists()
    if existing_route:
        try:
            saved_route = recovery.read(route_file, 8192)
        except (ValueError, UnicodeError):
            if not anchor:
                raise
            ci_service.write(route_file, store.canonical(route))
        else:
            if saved_route != route:
                raise ValueError("The saved run belongs to another project, provider or endpoint")
    else:
        ticket = workspace / "receipt.json"
        if not anchor and ticket.exists() and recovery.read(ticket, 2 << 20)["request"]["project"] != args.project:
            raise ValueError("The legacy receipt belongs to another project")
    if args.provider == "independent":
        run_file = workspace / "run"
        if not run_file.exists():
            if not anchor and (existing_route or any((workspace / name).exists() for name in
                                  ("receipt.json","prepared","inputs","sealed-result.json","result.json"))):
                raise ValueError("Bound attempt has lost its original run")
            # An empty pool directory can reuse its name. Bound rc2 directories
            # used unrelated run IDs and need an independent binding or backup.
            new_run = workspace.name if workspace.parent.parent == args.spool / "runs" else uuid.uuid4().hex
            ci_service.write(run_file, (anchor["run"] if anchor else new_run).encode())
        args.run_id = validation_executor.read_small(run_file, 128).decode()
        if not recovery.HEX.fullmatch(args.run_id):
            raise ValueError("Invalid saved run")
    else:
        args.run_id = ci_service.RUN_ID[args.provider](os.environ)
    if not existing_route:
        ci_service.write(route_file, store.canonical(route))
    if anchor and anchor["run"] != args.run_id:
        raise ValueError("Saved run does not match the original binding")
    receipt = None

    def bind_receipt(admitted):
        nonlocal anchor, receipt
        item = recovery.binding(admitted, route, args.run_id)
        if anchor is None:
            recovery.bind(workspace, item)
            anchor = item
        elif anchor != item:
            raise ValueError("Saved request differs from the original admission")
        receipt = admitted

    args.bind_receipt = bind_receipt
    args.work = workspace
    args.result = workspace / "result.json"

    def perform(command, *, sealed=None):
        args.command = command
        if command in ("finish", "progress") and anchor:
            return ci_service.perform(args, sealed=sealed, binding=anchor)
        return ci_service.perform(args, sealed=sealed)

    frozen = workspace / "sealed-result.json"
    if not frozen.exists():
        prepared = workspace / "prepared"
        report = None
        need_take = not prepared.exists()
        if not need_take:
            try:
                bind_receipt(recovery.read(workspace / "receipt.json", 2 << 20))
            except (FileNotFoundError, ValueError, KeyError, TypeError, RecursionError):
                if anchor:
                    report = validation_executor.infrastructure("Local controller receipt is damaged or incomplete")
                else:
                    # Older rc2 work needs an authoritative replay on its original run.
                    need_take = True
        # The authoritative take is replayable from the saved run even when
        # killed between binding, receipt publication and the last input write.
        if need_take and report is None:
            try:
                admission = perform("take")
            except ci_service.InvalidMaterial as exc:
                report = validation_executor.infrastructure(str(exc))
            except client.ApiError as exc:
                if exc.code != "evidence_corrupt":
                    raise
                report = validation_executor.infrastructure("Platform reported corrupt fixed material")
            else:
                if admission["status"] == "idle":
                    cleanup(args, workspace)
                    return {"status": "idle"}
        if receipt is None and (report is None or not anchor):
            bind_receipt(recovery.read(workspace / "receipt.json", 2 << 20))
        if not prepared.exists() and report is None:
            ci_service.write(prepared, anchor["request_sha256"].encode())
        if report is None:
            try:
                verified = validation_executor.read_small(prepared, 64).decode() == anchor["request_sha256"]
            except (FileNotFoundError, ValueError):
                verified = False
            if not verified:
                report = validation_executor.infrastructure("Controller preparation receipt is inconsistent")
        if report is None:
            args.percent, args.log = 5, progress_note(args, receipt)
            perform("progress")
        expected = anchor["rule_sha256"]
        try:
            if report is None:
                report = collect(args, receipt)
            if report is None:
                return {"status": "awaiting_executor", "request_sha256": receipt["request_sha256"],
                        "run": args.run_id, "id": receipt["request"]["id"]}
            if not isinstance(report, dict):
                raise ValueError("Expected a validation report")
            async_validation.validate_report({**report, "rule_sha256": expected}, expected)
        except (store.Error, OSError, TypeError, KeyError, ValueError, RecursionError) as exc:
            report = validation_executor.infrastructure("Cannot validate executor inputs or result: " + type(exc).__name__)
        result = {**report, "rule_sha256": expected}
        sealed = {"request_sha256": anchor["request_sha256"], "result": result,
                  "result_sha256": store.digest(store.canonical(result))}
        ci_service.write(frozen, store.canonical(sealed))
    try:
        sealed = recovery.read(frozen, 32768)
        if anchor:
            # rc2 seals predate both the independent binding and the result checksum.
            if "result_sha256" not in sealed:
                raise ValueError("Missing bound result checksum")
            ci_service.checked_seal(sealed, anchor)
    except (ValueError, KeyError, TypeError, FileNotFoundError, RecursionError, store.Error):
        if not anchor:
            raise
        # The original finish may already have committed. The server's original
        # finish key atomically accepts this infrastructure failure or preserves
        # the previously accepted result. Keep the damaged bytes for inspection.
        reason = validation_executor.infrastructure("Original sealed controller result is unreadable")
        fallback = {"request_sha256": anchor["request_sha256"], "result": {**reason, "rule_sha256": anchor["rule_sha256"]}}
        try:
            perform("finish", sealed=fallback)
            disposition = "infra_error"
        except client.ApiError as exc:
            if exc.code != "idempotency_conflict":
                raise
            disposition = "earlier_finish_retained"
        return {"status":"retry_pending", "error":"damaged_sealed_receipt", "terminal":True,
                "server_disposition":disposition}
    finished = perform("finish", sealed=sealed)
    cleanup(args, workspace)
    return {"status": "completed", "run": args.run_id, **finished}


def clear_exchange(args, workspace):
    ticket = workspace / "receipt.json"
    if not args.exchange or workspace.is_symlink() or not workspace.is_dir():
        return
    try:
        item = recovery.anchor(workspace)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        item = None
    checksum = item["request_sha256"] if item else None
    if not checksum:
        try:
            receipt = recovery.read(ticket, 2 << 20)
            digest = store.digest(store.canonical(receipt["request"]))
            if digest == receipt["request_sha256"]:
                checksum = digest
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            pass
    if not checksum:
        # rc2 recorded the admitted digest separately when preparation finished.
        # Recover it only after inspecting the actual scoped, content-addressed slot.
        try:
            prepared = validation_executor.read_small(workspace / "prepared", 64).decode()
            if recovery.DIGEST.fullmatch(prepared):
                folder = args.exchange / prepared
                if not folder.is_symlink():
                    request = recovery.read(folder / "request.json", 2 << 20)
                    project = workspace.parent.name if workspace.name != "active" else recovery.read(workspace / "route.json", 8192)["project"]
                    if request["project"] == project and store.digest(store.canonical(request)) == prepared:
                        checksum = prepared
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
    if checksum:
        validation_executor.retire(args.exchange, checksum)


def cleanup(args, workspace):
    clear_exchange(args, workspace)
    # Once a confirmed finish is removed from recovery, partial cleanup cannot resurrect it.
    garbage = args.spool / "cleanup"
    ci_service.private_directory(garbage)
    retired = garbage / uuid.uuid4().hex
    try:
        workspace.rename(retired)
    except OSError:
        if workspace.exists() or not retired.is_dir():
            raise
    try:
        ci_service.sync_directory(workspace.parent)
        ci_service.sync_directory(garbage)
    except OSError as exc:
        recovery.diagnostic({"status":"cleanup_needs_operator","retired":retired.name,"error":type(exc).__name__})
        return
    validation_executor.discard_retired(retired)


def attempt(args, project, token_file, workspace):
    scoped = copy(args)
    scoped.project, scoped.token_file = project, token_file
    try:
        return cycle(scoped, workspace)
    except (client.ApiError, OSError, ValueError, KeyError, TypeError, store.Error, RecursionError, subprocess.SubprocessError) as exc:
        code = getattr(exc, "code", type(exc).__name__)
        if code in ("stale_validation", "unknown_validation", "evidence_unavailable"):
            cleanup(args, workspace)
            return {"status": "fenced", "error": code}
        if isinstance(exc, ci_service.CredentialUnavailable) or (isinstance(exc, client.ApiError) and exc.status in (401, 403)):
            # Preserve the unknown-finish receipt across credential rotation. Stop the
            # physical work, and return the slot to other projects.
            clear_exchange(args, workspace)
            return {"status": "authorization_pending", "error": code}
        transient = isinstance(exc, OSError) or isinstance(exc, client.ApiError) and (exc.status >= 500 or exc.status in (408, 429))
        return {"status": "retry_pending", "error": code, "unavailable": transient,
                "terminal": not transient}


def routes(args):
    if args.projects_file:
        if args.token_file:
            raise ValueError("--token-file belongs to the single --project mode")
        spec = json.loads(ci_service.read_small(args.projects_file, 65536, follow=True))
        if not isinstance(spec, dict) or not spec:
            raise ValueError("Expected a nonempty object mapping each project to a credential filename")
        result = {}
        for project, filename in spec.items():
            if (not store.NAME.fullmatch(project)
                    or not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", filename)
                    or filename in (".", "..")):
                raise ValueError("Invalid project or credential filename")
            result[project] = args.projects_file.parent / filename
        return result
    if not store.NAME.fullmatch(args.project):
        raise ValueError("Invalid project name")
    if not args.token_file:
        raise ValueError("Supply --token-file for the selected project")
    return {args.project: args.token_file}


def recover(args, tokens, unreadable=None):
    work = {}
    for path in recovery.attempts(args.spool, set() if unreadable is None else unreadable):
        if path.name != "active":
            work[path] = path.parent.name
            continue
        project = None
        try:
            if path.is_dir() and not path.is_symlink():
                anchor = recovery.anchor(path)
                if anchor:
                    project = anchor["route"]["project"]
                elif (path / "route.json").exists():
                    project = recovery.read(path / "route.json", 8192)["project"]
                elif (path / "receipt.json").exists():
                    project = recovery.read(path / "receipt.json", 2 << 20)["request"]["project"]
            if not isinstance(project, str) or not store.NAME.fullmatch(project):
                project = None
        except (ValueError, KeyError, TypeError, OSError, RecursionError):
            project = None
        work[path] = project or (next(iter(tokens)) if len(tokens) == 1 else None)
    return work


def idle_delay(previous, interval, ceiling):
    """Bound consecutive empty probes without overriding a slower operator interval."""
    return max(interval, min(ceiling, previous * 2))


def has_local_receipt(path):
    try:
        return not path.is_symlink() and stat.S_ISREG((path / "receipt.json").lstat().st_mode)
    except OSError:
        return False


def supervise(args, tokens):
    """Poll assigned attempts independently and allocate free execution slots in project rotation."""
    args.large_transfer = Lock()
    rotation = deque(tokens)
    active = {}
    parked = {project: {} for project in tokens}
    failures = {}
    garbage = args.spool / "cleanup"
    validation_executor.reap_retired(garbage)
    unreadable = set()
    work = recover(args, tokens, unreadable)
    for project in sorted(unreadable):
        recovery.diagnostic({"project": project, "status":"recovery_directory_unavailable"})
    for path, project in work.items():
        record = recovery.state(recovery.state_file(args.spool, path))
        if project not in tokens:
            if project is not None:
                try:
                    clear_exchange(args, path)
                except (OSError, ValueError):
                    recovery.diagnostic({"attempt": recovery.key(args.spool,path), "status":"cleanup_needs_operator"})
            if project is None and record is None:
                try:
                    recovery.failure(recovery.state_file(args.spool, path), None, "unbound_legacy_route",
                                     interval=args.interval, terminal=True)
                except (OSError, ValueError):
                    recovery.diagnostic({"attempt": recovery.key(args.spool,path), "status":"recovery_storage_unavailable"})
            recovery.diagnostic({"status": "unbound_legacy_route" if project is None else "project_removed",
                                 "attempt": recovery.key(args.spool,path), "project": project})
        elif record:
            failures[path] = record
            parked[project][path] = record
        else:
            active[path] = project

    pending, due = {}, {}
    probing = {}
    idle_until = {}
    idle_delays = {}
    next_poll = 0
    with ThreadPoolExecutor(args.concurrency) as workers:
        while True:
            now = time.monotonic()
            if now >= next_poll:
                # Active receipts above a newly lowered limit drain before any new take.
                # One unconfirmed take per project avoids multiplying empty audited polls
                # by the number of local slots. A successful admission opens the next immediately.
                for _ in range(len(rotation)):
                    if len(active) >= args.concurrency:
                        break
                    project = rotation[0]
                    rotation.rotate(-1)
                    if "*" in unreadable or project in unreadable or project in probing.values():
                        continue
                    waiting = parked[project]
                    path = next((p for p, state in waiting.items()
                                 if recovery.ready(state)), None)
                    if path:
                        del waiting[path]
                    elif (idle_until.get(project, 0) > now or len(waiting) >= recovery.MAX_PARKED_PER_PROJECT
                          or any(s["blocked"] for s in waiting.values())):
                        continue
                    else:
                        parent = args.spool / "runs" / project
                        legacy = args.spool / "active"
                        try:
                            if parent.is_symlink() or parent.parent.is_symlink():
                                raise OSError("Invalid private workspace")
                            use_legacy = not args.projects_file and args.concurrency == 1 and not legacy.exists() and not legacy.is_symlink()
                        except OSError:
                            unreadable.add(project)
                            recovery.diagnostic({"project":project, "status":"recovery_directory_unavailable"})
                            continue
                        path = legacy if use_legacy else parent / uuid.uuid4().hex
                    active[path] = project
                    probing[path] = project
                # Wake at the actual project deadline when a previous HTTP probe
                # finished just after our timer tick. Recovery keeps its own clock.
                next_poll = min([now + args.interval] + [end for end in idle_until.values() if end > now])
            for path, project in active.items():
                if len(pending) >= args.concurrency:
                    break
                if path not in pending and due.get(path, 0) <= now:
                    pending[path] = workers.submit(attempt, args, project, tokens[project], path)
            wake = next_poll
            if len(pending) < args.concurrency:
                wake = min([wake] + [due[p] for p in active if p not in pending and p in due])
            delay = max(0, wake - time.monotonic())
            if not pending:
                if not args.loop:
                    return 1
                time.sleep(delay)
                continue
            done, _ = wait(pending.values(), timeout=delay, return_when=FIRST_COMPLETED)
            for path, future in list(pending.items()):
                if future not in done:
                    continue
                del pending[path]
                project = active[path]
                try:
                    result = future.result()
                except Exception as exc:
                    # Disk/cleanup failures are scoped to this private attempt.
                    result = {"status": "retry_pending", "error": type(exc).__name__, "unavailable": isinstance(exc,OSError)}
                status = result["status"]
                new_admission = probing.pop(path, None) is not None
                if status == "idle":
                    delay = idle_delay(idle_delays.get(project, 0), args.interval, args.idle_max_interval)
                    idle_delays[project] = delay
                    result["next_probe_seconds"] = delay
                    idle_until[project] = time.monotonic() + delay
                elif new_admission or status == "completed":
                    idle_delays.pop(project, None)
                    idle_until.pop(project, None)
                    if new_admission and status == "awaiting_executor":
                        next_poll = 0
                ledger = recovery.state_file(args.spool, path)
                if status in ("retry_pending","authorization_pending"):
                    blocked = status == "authorization_pending" or (result.get("unavailable", False)
                              and not has_local_receipt(path))
                    try:
                        record = recovery.failure(ledger, failures.get(path), result["error"], interval=args.interval,
                                                  terminal=result.get("terminal", False), blocked=blocked)
                    except (OSError, ValueError):
                        # A failed volume cannot persist more recovery work. Stay
                        # closed for this project's new admissions on this start.
                        record = {"failures": recovery.MAX_FAILURES, "error": "recovery_storage_unavailable",
                                  "next_at": 0, "blocked": True}
                    failures[path] = record
                    parked[project][path] = record
                    if record["failures"] >= recovery.MAX_FAILURES:
                        result["status"] = "quarantined"
                        try:
                            clear_exchange(args,path)
                        except (OSError, ValueError):
                            result["cleanup"] = "needs_operator"
                    result.update(record)
                    del active[path]
                    due.pop(path, None)
                else:
                    if failures.pop(path, None):
                        try:
                            recovery.forget(ledger)
                        except OSError:
                            result["cleanup"] = "recovery_ledger_unavailable"
                    if status in ("completed", "idle", "fenced"):
                        del active[path]
                        due.pop(path, None)
                        if status != "idle":
                            next_poll = 0
                    else:
                        due[path] = time.monotonic() + args.interval
                recovery.diagnostic({"project": project, "attempt": recovery.key(args.spool, path), **result})
                if not args.loop:
                    return int(status not in ("idle", "completed"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--project")
    selection.add_argument("--projects-file", type=Path, help="Private JSON mapping projects to credential filenames")
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--spool", type=Path, required=True)
    parser.add_argument("--concurrency", type=int, choices=range(1, 65), default=1, metavar="1..64")
    validation_executor.rule_options(parser)
    parser.add_argument("--provider", choices=ci_service.RUN_ID, default="independent")
    parser.add_argument("--exchange", type=Path, help="Private volume shared with the offline rule executor")
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=int, default=1)
    parser.add_argument("--idle-max-interval", type=int, choices=range(1,16), default=4, metavar="1..15",
                        help="Maximum idle backoff in seconds per project, with --interval as the floor")
    args = parser.parse_args()
    if args.interval < 1 or args.loop and args.provider != "independent":
        parser.error("Use a positive interval. CI providers run once per build.")
    if args.exchange and not args.loop:
        parser.error("Use --loop to collect results from a separate rule executor")
    if (args.concurrency > 1 or args.projects_file) and not (args.loop and args.exchange):
        parser.error("Use --loop and --exchange for a shared validation pool")
    try:
        tokens = routes(args)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    os.umask(0o077)
    if args.exchange:
        args.exchange.mkdir(mode=0o700, parents=True, exist_ok=True)
    with exclusive(args.spool):
        return supervise(args, tokens)


if __name__ == "__main__":
    sys.exit(main())
