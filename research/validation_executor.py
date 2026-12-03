"""Run a frozen operator rule in a credential-free service on a private exchange volume."""
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, contextmanager
from functools import lru_cache
import fcntl
import json
import hashlib
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from threading import Event

from . import blobstore, ci_service, contracts, controller_recovery as recovery, store


@contextmanager
def staging_lock(exchange, checksum):
    if not re.fullmatch("[0-9a-f]{64}", checksum):
        raise ValueError("Invalid exchange digest")
    # A bounded number of durable lock names also permits different controller
    # processes to retry the same ticket without erasing a live staging copy.
    with ci_service.lock_file(exchange / (".staging-lock-" + checksum[:2])) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def remove_slot_entry(path):
    # A malformed file or symbolic link can also block the reserved slot name.
    # Inspect the directory entry itself; never traverse a link during retirement.
    try:
        if stat.S_ISDIR(path.lstat().st_mode):
            shutil.rmtree(path)
        else:
            path.unlink()
    except FileNotFoundError:
        pass


def reap_retired(garbage):
    """A retired private tree can require an operator without blocking admissions."""
    try:
        if garbage.is_symlink() or not garbage.is_dir():
            remove_slot_entry(garbage)
            return
        entries = list(garbage.iterdir())
    except OSError as exc:
        recovery.diagnostic({"status":"cleanup_needs_operator","directory":garbage.name,"error":type(exc).__name__})
        return
    for entry in entries:
        discard_retired(entry)


def discard_retired(retired):
    try:
        remove_slot_entry(retired)
    except OSError as exc:
        recovery.diagnostic({"status":"cleanup_needs_operator","directory":retired.parent.name,"retired":retired.name,"error":type(exc).__name__})


def retire(exchange, checksum):
    with staging_lock(exchange, checksum):
        remove_slot_entry(exchange / (".stage-" + checksum))
        remove_slot_entry(exchange / checksum)
        recovery.forget(exchange / ".executor-recovery" / (checksum + ".json"))
        ci_service.sync_directory(exchange)


def stage(exchange, receipt, inputs):
    checksum = receipt["request_sha256"]
    request = receipt["request"]
    if store.digest(store.canonical(request)) != checksum:
        raise ValueError("Request digest differs")
    folder = exchange / checksum
    if folder.is_dir() and not folder.is_symlink():
        return folder
    with staging_lock(exchange, checksum):
        staging = exchange / (".stage-" + checksum)
        # Keep the unpublished request one level below the exchange's job namespace.
        # Existing observers use */request.json as their durable handoff signal.
        pending = staging / "slot"
        remove_slot_entry(staging)
        if folder.is_symlink():
            raise ValueError("Exchange slot must be a private directory")
        if folder.exists():
            if not folder.is_dir():
                raise ValueError("Invalid exchange slot")
            return folder
        try:
            (pending / "inputs").mkdir(parents=True, mode=0o700)
            copy_inputs(inputs, pending / "inputs", request["files"], durable=True)
            ci_service.write(pending / "request.json", store.canonical(request))
            pending.rename(folder)
            ci_service.sync_directory(staging)
            ci_service.sync_directory(exchange)
        finally:
            remove_slot_entry(staging)
        return folder


read_small = ci_service.read_small


def copy_inputs(source, destination, manifest, *, durable=False):
    """Copy exactly the frozen files without following any component symlinks."""
    if not isinstance(manifest, dict) or len(manifest) > blobstore.MAX_FILES:
        raise ValueError("Invalid number of input files")
    total = 0
    for name, meta in manifest.items():
        size = meta["size"]
        if not contracts.artifact_path(name) or type(size) is not int or not 0 <= size <= blobstore.MAX_BYTES:
            raise ValueError("Invalid input manifest")
        total += size
        if total > blobstore.MAX_BYTES:
            raise ValueError("Input manifest exceeds the platform material limit")
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        parts = Path(name).parts
        with ExitStack() as stack:
            directory = os.open(source, os.O_DIRECTORY | os.O_NOFOLLOW)
            stack.callback(os.close, directory)
            for part in parts[:-1]:
                directory = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                stack.callback(os.close, directory)
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                    raise ValueError("Input size differs from manifest")
                digest = hashlib.sha256()
                copied = 0
                with target.open("xb") as output:
                    while block := stream.read(min(blobstore.CHUNK, size + 1 - copied)):
                        output.write(block)
                        copied += len(block)
                        digest.update(block)
                    if durable:
                        output.flush()
                        os.fsync(output.fileno())
                if copied != size or digest.hexdigest() != meta["sha256"]:
                    raise ValueError("Input digest differs from manifest")
    if durable:
        for directory, _, _ in os.walk(destination, topdown=False):
            ci_service.sync_directory(directory)


def infrastructure(reason):
    return {"outcome": "infra_error", "scope": "Validation execution environment",
            "reason": reason, "limitations": "No scientific finding from this execution."}


@lru_cache(maxsize=64)
def runtime_info(interpreter):
    # Each configured interpreter supplies its own standard library and version.
    probe = ("import json,sys,sysconfig,site; print(json.dumps([sys.version.split()[0],"
             "sysconfig.get_path('stdlib'),sysconfig.get_path('platstdlib'),"
             "sysconfig.get_config_var('MULTIARCH'),site.getsitepackages()]))")
    raw = subprocess.check_output([interpreter, "-I", "-c", probe], env={}, timeout=5)
    return json.loads(raw)


def command_for(interpreter, inputs, timeout, memory_mib):
    from . import rule_runtime
    version, stdlib, platstdlib, arch, sites = runtime_info(interpreter)
    sites = [path for path in sites if Path(path).is_dir()]
    helper = Path(rule_runtime.__file__).resolve()
    interpreter = str(Path(interpreter).resolve(strict=True))
    if rule_runtime.landlock_version() >= 3:
        mode = "landlock"
        command = [interpreter, "-I", "-S", "-B", str(helper)]
        path = str(inputs)
    else:
        mode = "bubblewrap"
        bwrap = shutil.which("bwrap")
        if not bwrap:
            raise ValueError("Read-only job isolation requires Landlock or bubblewrap")
        command = [bwrap, "--die-with-parent", "--ro-bind", interpreter, interpreter,
                   "--ro-bind", str(helper), "/run-rule.py", "--ro-bind", str(inputs), "/inputs"]
        roots = {stdlib, platstdlib, "/lib64", "/usr/lib64", *sites}
        if arch:
            roots.update((f"/lib/{arch}", f"/usr/lib/{arch}"))
        for directory in sorted(roots):
            if Path(directory).is_dir():
                command.extend(("--ro-bind", directory, directory))
        for library in Path(stdlib).parent.glob("libpython*.so*"):
            command.extend(("--ro-bind", str(library.resolve()), str(library)))
        command.extend(("--remount-ro", "/", "--chdir", "/inputs", interpreter, "-I", "-S", "-B", "/run-rule.py"))
        path = "/inputs"
    return [*command, mode, path, str(timeout), str(memory_mib), str(os.getpid()), json.dumps(sites)], version, mode


def execute(rule, inputs, timeout, cancelled=lambda: False, *, interpreter=sys.executable,
            memory_mib=64, observation=None):
    """Execute only the installed rule in a bounded, credential-free subprocess."""
    try:
        command, version, mode = command_for(interpreter, inputs.resolve(), timeout, memory_mib)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return infrastructure("Rule isolation or toolchain unavailable: " + type(exc).__name__)
    if observation is not None:
        observation.update(python=version, isolation=mode, memory_mib=memory_mib)
    with tempfile.TemporaryFile() as source:
        source.write(rule.encode() if isinstance(rule, str) else rule)
        source.seek(0)
        process = subprocess.Popen(command, stdin=source, stdout=subprocess.PIPE, cwd=inputs,
                                   stderr=subprocess.DEVNULL, env={}, start_new_session=True)
    deadline = time.monotonic() + timeout
    raw = bytearray()
    try:
        with process.stdout, selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map() or process.poll() is None:
                if cancelled():
                    return None
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return infrastructure("Rule execution timed out")
                wait = min(0.2, remaining)
                if not selector.get_map():
                    time.sleep(wait)
                elif selector.select(wait):
                    block = os.read(process.stdout.fileno(), 16385 - len(raw))
                    if not block:
                        selector.unregister(process.stdout)
                    raw.extend(block)
                    if len(raw) > 16384:
                        return infrastructure("Rule report exceeded the protocol limit")
        if process.returncode:
            return infrastructure("Rule process failed")
        try:
            report = json.loads(raw)
            store.canonical(report)
        except (ValueError, UnicodeError, RecursionError):
            report = None
        if not isinstance(report, dict):
            return infrastructure("Rule emitted an invalid JSON report")
        return report
    finally:
        if process.poll() is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()


def rule_options(parser):
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--rule", type=Path, help="One operator-owned rule")
    selection.add_argument("--rules-dir", type=Path, help="Read-only directory of SHA256.py rules")


def select_rule(fixed, directory, digest):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid rule digest")
    return directory / (digest + ".py") if directory else fixed


def publish(folder, digest, report, observation=None):
    envelope = {"request_sha256": digest, "result": report}
    if observation and "isolation" in observation:
        envelope["executor"] = {**observation, "finished_at": time.time()}
    ci_service.write(folder / "result.json", store.canonical(envelope))


def run_staged(folder, pinned, rule_path, rules_dir, environment_map, memory_mib, stop, observe):
    req = json.loads(read_small(pinned / "request.json", 2 << 20))
    if store.digest(store.canonical(req)) != folder.name:
        raise ValueError("Exchange request digest differs")
    service = req["service"]
    expected = service["rule_sha256"]
    timeout = service["timeout_seconds"]
    if type(timeout) is not int or not 1 <= timeout <= 86400:
        raise ValueError("Invalid rule timeout")
    rule = read_small(select_rule(rule_path, rules_dir, expected), ci_service.MAX_RULE_BYTES, follow=True)
    if store.digest(rule) != expected:
        publish(pinned, folder.name, infrastructure("Installed rule digest differs from the frozen request"))
        return
    environment = req.get("assignment", {}).get("rule", {}).get("environment") or service.get("environment") or ""
    interpreter = sys.executable
    if environment_map is not None:
        interpreter = environment_map.get(environment)
        if not interpreter:
            raise ValueError("Requested execution environment is not installed")
    observed = {"environment": environment, "started_at": time.time()} if observe else None
    work = folder.parent / ".executor-work"
    ci_service.private_directory(work)
    with tempfile.TemporaryDirectory(dir=work) as workspace:
        inputs = Path(workspace) / "inputs"
        inputs.mkdir()
        copy_inputs(pinned / "inputs", inputs, req["files"])
        if observe:
            ci_service.write(pinned / "running.json", store.canonical({
                "request_sha256": folder.name, "started_at": observed["started_at"], "environment": environment,
                "executor_pid": os.getpid(), "interpreter": Path(interpreter).name}))
        def cancelled():
            try:
                return stop() or not pinned.samefile(folder)
            except FileNotFoundError:
                return True
        report = execute(rule, inputs, timeout, cancelled=cancelled, interpreter=interpreter,
                         memory_mib=memory_mib, observation=observed)
        if report is not None and not cancelled():
            publish(pinned, folder.name, report, observed)


def execute_one(folder, rule_path=None, rules_dir=None, *, environment_map=None, memory_mib=64,
                stop=lambda: False, observe=False):
    # Pin the original directory through publication, even if controller revocation
    # unlinks it and later creates a new directory with the same request digest.
    try:
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    try:
        pinned = Path("/proc/self/fd") / str(fd)
        try:
            run_staged(folder, pinned, rule_path, rules_dir, environment_map, memory_mib, stop, observe)
        except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError) as exc:
            if not stop() and folder.exists() and pinned.samefile(folder):
                reason = "Cannot verify staged inputs or execute rule: " + type(exc).__name__
                publish(pinned, folder.name, infrastructure(reason))
        finally:
            (pinned / "running.json").unlink(missing_ok=True)
    except FileNotFoundError:
        # Controller retired the slot while an atomic result was being prepared.
        pass
    finally:
        os.close(fd)


def published_folders(exchange):
    folders = []
    try:
        with os.scandir(exchange) as entries:
            for entry in entries:
                if not recovery.DIGEST.fullmatch(entry.name):
                    continue
                try:
                    if not entry.is_dir(follow_symlinks=False):
                        continue
                except FileNotFoundError:
                    continue
                except OSError:
                    # Leave a single uninspectable entry to its own attempt.
                    pass
                folders.append(Path(entry.path))
    except FileNotFoundError:
        return []
    return sorted(folders)


def supervise(args, stop):
    active = {}
    failures = {}
    scan_failures = 0
    next_scan = 0
    with ThreadPoolExecutor(args.concurrency) as workers:
        while not stop.is_set():
            folders = []
            if scan_failures < recovery.MAX_FAILURES and time.monotonic() >= next_scan:
                try:
                    folders = published_folders(args.exchange)
                except OSError as exc:
                    scan_failures += 1
                    next_scan = time.monotonic() + min(60, args.interval * 2 ** (scan_failures - 1))
                    recovery.diagnostic({"status":"exchange_scan_unavailable","failures":scan_failures,
                                         "error":type(exc).__name__}, stderr=True)
                else:
                    scan_failures = 0
                    present = set(folders)
                    failures = {path: record for path, record in failures.items() if path in present}
            running = {path for path, _ in active.values()}
            for folder in folders:
                if len(active) >= args.concurrency:
                    break
                if folder in running:
                    continue
                try:
                    if (folder / "result.json").exists():
                        continue
                except OSError:
                    # The individual worker applies the durable failure policy.
                    pass
                path = args.exchange / ".executor-recovery" / (folder.name + ".json")
                if folder not in failures:
                    saved = recovery.state(path)
                    if saved:
                        failures[folder] = saved
                previous = failures.get(folder)
                if previous and not recovery.ready(previous):
                    continue
                try:
                    ident = folder.lstat()
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    failures[folder] = {"failures":recovery.MAX_FAILURES, "error":"recovery_storage_unavailable",
                                        "next_at":0, "blocked":True}
                    recovery.diagnostic({"request_sha256":folder.name, "error":type(exc).__name__,
                                         "status":"recovery_directory_unavailable"}, stderr=True)
                    continue
                future = workers.submit(execute_one, folder, args.rule, args.rules_dir,
                                        environment_map=args.environment_map, memory_mib=args.memory_mib,
                                        stop=stop.is_set, observe=True)
                active[future] = folder, ident
            if not active:
                if not args.loop:
                    if failures or scan_failures:
                        raise SystemExit("One or more executor receipts could not be saved")
                    return
                stop.wait(args.interval)
                continue
            completed, _ = wait(active, timeout=args.interval, return_when=FIRST_COMPLETED)
            for future in completed:
                folder, ident = active.pop(future)
                path = args.exchange / ".executor-recovery" / (folder.name + ".json")
                try:
                    future.result()
                    failures.pop(folder, None)
                    recovery.forget(path)
                except Exception as exc:
                    code = type(exc).__name__
                    try:
                        # Serialize the late failure marker with retirement or replacement.
                        with staging_lock(args.exchange, folder.name):
                            if not os.path.samestat(ident, folder.stat()):
                                continue
                            record = recovery.failure(path, failures.get(folder), code, interval=args.interval)
                    except FileNotFoundError:
                        continue
                    except (OSError, ValueError):
                        record = {"failures": recovery.MAX_FAILURES, "error": "recovery_storage_unavailable",
                                  "next_at": 0, "blocked": True}
                    failures[folder] = record
                    recovery.diagnostic({"request_sha256": folder.name, **record}, stderr=True)


def local_budget(concurrency, memory_mib, *, proc=Path("/proc"), base=Path("/sys/fs/cgroup")):
    """Reject pool settings above visible host or container memory and PID quotas."""
    memory_limits = []
    pid_limits = []
    # On a containerized executor the root is usually its own cgroup. On a
    # host service inspect its hierarchy, including inherited parent limits.
    memberships = (proc / "self/cgroup").read_text().splitlines()
    for line in memberships:
        _, controllers, entry = line.split(":", 2)
        parts = Path(entry.lstrip("/"))
        if ".." in parts.parts:
            continue
        if not controllers:
            limits = [(base, "memory.max", memory_limits), (base, "pids.max", pid_limits)]
        else:
            limits = [(base / name, file, values) for name, file, values in (
                ("memory", "memory.limit_in_bytes", memory_limits), ("pids", "pids.max", pid_limits))
                      if name in controllers.split(",")]
        for root, filename, values in limits:
            for relative in (parts, *parts.parents):
                path = root / relative / filename
                if path.exists():
                    raw = path.read_text().strip()
                    if raw != "max":
                        values.append(int(raw))
    for line in (proc / "meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            memory_limits.append(int(line.split()[1]) * 1024)
            break
    required_mib = 64 + concurrency * (memory_mib + 8)
    if memory_limits and min(memory_limits) < required_mib * (1 << 20):
        raise ValueError(f"Pool needs at least {required_mib} MiB; lower concurrency or raise the memory limit")
    required_pids = 8 + 4 * concurrency
    if pid_limits and min(pid_limits) < required_pids:
        raise ValueError(f"Pool needs at least {required_pids} process slots; lower concurrency or raise the PID limit")


def read_environment_map(path):
    mapping = json.loads(read_small(path, 65536))
    if not isinstance(mapping, dict) or not mapping or not all(
            isinstance(v, str) and Path(v).is_absolute() and Path(v).is_file() and os.access(v, os.X_OK)
            for v in mapping.values()):
        raise ValueError("Expected a nonempty map of absolute Python executables")
    return mapping


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exchange", type=Path, required=True)
    rule_options(parser)
    parser.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=1, choices=range(1,65), metavar="1..64")
    parser.add_argument("--memory-mib", type=int, default=64, help="Per-rule address space limit")
    parser.add_argument("--environment-map", type=Path, help="Operator JSON mapping environment labels to absolute Python executables")
    args = parser.parse_args()
    if args.interval < 1 or not 32 <= args.memory_mib <= 65536:
        parser.error("Use a positive polling interval and a memory limit from 32 to 65536 MiB")
    if args.environment_map:
        try:
            args.environment_map = read_environment_map(args.environment_map)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    try:
        local_budget(args.concurrency, args.memory_mib)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    os.umask(0o077)
    args.exchange.mkdir(mode=0o700, parents=True, exist_ok=True)
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with ci_service.lock_file(args.exchange / "executor.lock") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        reap_retired(args.exchange / ".executor-work")
        supervise(args, stop)


if __name__ == "__main__":
    main()
