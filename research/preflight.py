"""Check a prospective native deployment without opening or updating a live database."""
import argparse
from contextlib import closing
import ctypes
import fcntl
import json
import os
from pathlib import Path
import platform
import shutil
import sqlite3
import ssl
import subprocess
import sys
import tempfile

from . import attestation, store
from .handoff import client_package


def check_environment(directory, ca=None, *, executor_slots=None, memory_mib=64, environment_map=None):
    entries = []

    def probe(name, fn):
        try:
            result = fn()
        except (ImportError, OSError, RuntimeError, ValueError, sqlite3.Error, subprocess.SubprocessError, store.Error) as exc:
            entries.append({"check": name, "ok": False, "detail": str(exc)})
        else:
            entries.append({"check": name, "ok": True, "detail": result})

    def host():
        if platform.system() != "Linux" or platform.python_implementation() != "CPython" or sys.version_info < (3, 12):
            raise RuntimeError("Use Linux and CPython 3.12 or later for the community service")
        return platform.python_version()

    def filesystem():
        with tempfile.TemporaryDirectory(prefix="ai4sci-preflight-", dir=directory) as tmp:
            root = Path(tmp)
            with (root / "lock").open("wb") as lock, (root / "lock").open("rb") as other:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    pass
                else:
                    raise RuntimeError("Exclusive file locking was not enforced")
            with sqlite3.connect(root / "probe.db") as db:
                db.execute("PRAGMA synchronous=FULL")
                db.execute("ATTACH DATABASE ? AS authority", (str(root / "authority.db"),))
                db.execute("CREATE TABLE authority.sample(value)")
                db.execute("CREATE TABLE local(value)")
                db.execute("BEGIN IMMEDIATE")
                db.execute("INSERT INTO authority.sample VALUES(json_extract(?, '$.v'))", ('{"v":1}',))
                db.execute("INSERT INTO local SELECT value FROM authority.sample")
                db.commit()
                if db.execute("SELECT value FROM local").fetchone() != (1,):
                    raise RuntimeError("Attached SQLite transaction failed")
            os.replace(root / "probe.db", root / "renamed.db")
            fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            return {"sqlite": sqlite3.sqlite_version, "available_bytes": shutil.disk_usage(root).free}

    def assets():
        required = ("web/index.html", "web/topic.html", "checker.py")
        for name in required:
            if not (Path(__file__).parent / name).is_file():
                raise RuntimeError("Missing installed asset " + name)
        manifest, _ = client_package()
        return {"client_version": manifest["version"], "client_sha256": manifest["sha256"]}

    def openssl():
        version = subprocess.check_output(["openssl","version"], text=True, timeout=5).strip()
        message = b"AI4SCI preflight"
        with closing(sqlite3.connect(":memory:")) as probe_db:
            attestation.initialize(probe_db)
            private, public = probe_db.execute("SELECT private_pem,public_pem FROM instance_signer").fetchone()
            signature = attestation._signature(message,private)
            if not attestation._signature(message,public,signature):
                raise RuntimeError("Ed25519 verification failed for the temporary preflight key")
        return version

    def executor():
        from . import validation_executor
        validation_executor.local_budget(executor_slots, memory_mib)
        configured = validation_executor.read_environment_map(environment_map) if environment_map else {"default": sys.executable}
        environments = {}
        with tempfile.TemporaryDirectory(prefix="ai4sci-rule-preflight-", dir=directory) as temporary:
            inputs = Path(temporary).resolve()
            (inputs / "sample").write_text("17")
            # Run a built-in data rule through the same isolated interpreter used for a real job.
            rule = ("import json, pathlib, sys\n"
                    "value = int((pathlib.Path(sys.argv[1]) / 'sample').read_text())\n"
                    "print(json.dumps({'value': value + 1}))")
            for label, interpreter in configured.items():
                observation = {}
                result = validation_executor.execute(rule, inputs, 5, interpreter=interpreter,
                                                     memory_mib=memory_mib, observation=observation)
                if result != {"value": 18}:
                    reason = result.get("reason", "unexpected output") if isinstance(result, dict) else "no output"
                    raise RuntimeError(f"Execution environment {label}: {reason}")
                environments[label] = observation
        return {"slots": executor_slots, "per_job_memory_mib": memory_mib,
                "mount_available_bytes": shutil.disk_usage(directory).free, "environments": environments}

    probe("linux-python", host)
    if executor_slots is None:
        probe("local-filesystem-and-sqlite", filesystem)
        probe("validator-isolation-library", lambda: bool(ctypes.CDLL("libseccomp.so.2")))
        probe("openssl", openssl)
        probe("installed-client-and-web", assets)
        if ca is not None:
            probe("trusted-ca-bundle", lambda: ssl.create_default_context(cafile=ca).cert_store_stats())
    else:
        probe("pool-budget-and-isolated-calculation", executor)
    return {"protocol": "research.deployment-preflight/v1", "ok": all(x["ok"] for x in entries), "checks": entries}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path.cwd(),
                        help="Existing writable directory on the proposed state filesystem")
    parser.add_argument("--ca", type=Path, help="Check an operator-selected TLS CA bundle")
    parser.add_argument("--role", choices=("community", "executor"), default="community")
    parser.add_argument("--concurrency", type=int, choices=range(1, 65), metavar="1..64")
    parser.add_argument("--memory-mib", type=int, help="Per-rule address space limit")
    parser.add_argument("--environment-map", type=Path, help="Executor JSON mapping of environment labels to interpreters")
    args = parser.parse_args(argv)
    if args.role == "community" and any(v is not None for v in (args.concurrency, args.memory_mib, args.environment_map)):
        parser.error("Pool configuration options require --role executor")
    if args.role == "executor" and args.ca:
        parser.error("--ca validates the community TLS endpoint")
    if args.memory_mib is not None and not 32 <= args.memory_mib <= 65536:
        parser.error("--memory-mib must be between 32 and 65536")
    slots = (args.concurrency or 1) if args.role == "executor" else None
    result = check_environment(args.directory, args.ca, executor_slots=slots,
                               memory_mib=args.memory_mib or 64, environment_map=args.environment_map)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
