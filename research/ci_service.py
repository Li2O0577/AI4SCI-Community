"""Trusted controller for a pull-based validation service. No execution of submitted code."""
import argparse
import base64
from contextlib import contextmanager, nullcontext
import json
import os
import stat
import tempfile
from urllib.parse import quote
from pathlib import Path

from . import async_validation as protocol, blobstore, client, store


def actions_run(env):
    """Select one workflow execution and attempt from an Actions controller."""
    return f'{env["GITHUB_REPOSITORY"]}/actions/runs/{env["GITHUB_RUN_ID"]}/attempts/{env["GITHUB_RUN_ATTEMPT"]}'


def jenkins_run(env):
    """Jenkins job folders plus build number identify a controller execution."""
    return f'{quote(env["JOB_NAME"],safe="/")}/builds/{env["BUILD_NUMBER"]}'


def independent_run(env):
    return env["VALIDATION_RUN_ID"]


RUN_ID = {"github-actions":actions_run, "jenkins":jenkins_run, "independent":independent_run}


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_directory(path):
    """Persist each new directory entry before sending a request bound to its contents."""
    if path.is_symlink():
        raise ValueError("Private workspace must be a directory")
    if not path.is_dir():
        private_directory(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
        sync_directory(path.parent)


MAX_RULE_BYTES = 16 << 20


def read_small(path, maximum, *, follow=False):
    flags = os.O_RDONLY | os.O_NONBLOCK
    if not follow:
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected a regular file")
        with os.fdopen(fd, "rb", closefd=False) as source:
            data = source.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError("File exceeds limit")
        return data
    finally:
        os.close(fd)


@contextmanager
def lock_file(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Lock must be a regular file")
        yield fd
    finally:
        os.close(fd)


def write(path, data):
    tmp = tempfile.NamedTemporaryFile(dir=path.parent,delete=False)
    try:
        with tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name,path)
        sync_directory(path.parent)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


class InvalidMaterial(ValueError):
    """A bound request contains unusable input materials."""


class CredentialUnavailable(OSError):
    """The private project credential cannot currently be read."""


def checked_seal(sealed, binding):
    if sealed["request_sha256"] != binding["request_sha256"]:
        raise ValueError("Sealed report refers to a different request")
    report = sealed["result"]
    if "result_sha256" in sealed and store.digest(store.canonical(report)) != sealed["result_sha256"]:
        raise ValueError("Sealed report checksum differs")
    protocol.validate_report(report, binding["rule_sha256"])
    return report


def perform(args, *, sealed=None, binding=None):
    run = getattr(args, "run_id", None) or RUN_ID[args.provider](os.environ)
    try:
        token = read_small(args.token_file, 16384, follow=True).decode().strip()
    except (OSError, ValueError) as exc:
        raise CredentialUnavailable("Project credential unavailable") from exc
    work = args.work
    private_directory(work)
    ticket = work/"receipt.json"

    def call(action, body, key=None):
        try:
            response = client.call(args.url,token,args.project,action,{"run":run,**body},key)
        except (json.JSONDecodeError, UnicodeError) as exc:
            raise client.ApiError("unreadable_response", 502, "Server response could not be decoded") from exc
        if not isinstance(response, dict):
            raise client.ApiError("unreadable_response", 502, "Expected a service response")
        return response

    if args.command == "take":
        key = store.digest(store.canonical([args.provider,run]))
        result = call("validation-take",{"provider":args.provider},key)
        req = result["request"]
        if not req:
            return {"status":"idle"}
        checksum = store.digest(store.canonical(req))
        if (req["protocol"] != protocol.PROTOCOL or checksum != result["request_sha256"]
                or req["service"]["provider"] != args.provider or req["project"] != args.project):
            raise ValueError("Service request binding differs")
        if ticket.exists():
            try:
                previous = json.loads(read_small(ticket, 2 << 20))
            except (ValueError, RecursionError):
                if not getattr(args, "bind_receipt", None):
                    raise
                # A replay under the same persisted run and admission key can
                # restore unreadable JSON without allocating another attempt.
            else:
                if previous != result:
                    raise ValueError("This controller directory holds a different request")
        if getattr(args, "bind_receipt", None):
            args.bind_receipt(result)
        write(ticket,store.canonical(result))
        for name, meta in req["files"].items():
            from .contracts import artifact_path
            if not artifact_path(name):
                raise InvalidMaterial("Non-canonical input path")
            size = meta.get("size")
            if type(size) is not int or not 0 <= size <= blobstore.MAX_BYTES:
                raise InvalidMaterial("Invalid fixed material size")
            # HTTP v2 transports one file as base64 JSON. Bound the transient copies for
            # large materials across pool slots, leaving small files and heartbeats independent.
            transfer = getattr(args, "large_transfer", None) if size >= 256 * 1024 else None
            with transfer or nullcontext():
                data = call("validation-file", {"id": req["id"], "request_sha256": checksum, "path": name})
                try:
                    raw = base64.b64decode(data["base64"], validate=True)
                except (KeyError, ValueError, TypeError) as exc:
                    raise InvalidMaterial("Invalid encoded material") from exc
                if len(raw) != size or store.digest(raw) != meta["sha256"]:
                    raise InvalidMaterial("Validation input digest differs")
                target = work / "inputs" / name
                directory = work / "inputs"
                private_directory(directory)
                for component in Path(name).parts[:-1]:
                    directory = directory / component
                    private_directory(directory)
                write(target, raw)
                del data, raw
        return {"status":"ready","id":req["id"],"request_sha256":checksum,"inputs":len(req["files"])}
    if binding is None:
        saved = json.loads(read_small(ticket, 2 << 20))
        req = saved["request"]
        if (req["project"] != args.project or req["service"]["provider"] != args.provider
                or store.digest(store.canonical(req)) != saved["request_sha256"]):
            raise ValueError("Invalid saved request")
        binding = {"id": req["id"], "request_sha256": saved["request_sha256"],
                   "rule_sha256": req["service"]["rule_sha256"]}
    subject = {k: binding[k] for k in ("id","request_sha256")}
    expected = binding["rule_sha256"]
    if args.command == "progress":
        return call("validation-progress",{**subject,"percent":args.percent,"log":args.log})
    if sealed is None:
        report = json.loads(read_small(args.result, 16384))
        from .validation_executor import select_rule
        path = select_rule(args.rule,getattr(args,"rules_dir",None),expected)
        digest = store.digest(read_small(path, MAX_RULE_BYTES, follow=True))
        if digest != expected:
            raise ValueError("Trusted rule digest differs from the frozen contract")
        report = {**report, "rule_sha256": digest}
    else:
        # The network controller seals its checked result in its private volume before sending.
        report = checked_seal(sealed, binding)
    return call("validation-finish",{**subject,"result":report},
                store.digest(store.canonical(["finish",subject["id"],run])))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    for k in ("url","project"):
        ap.add_argument("--"+k,required=True)
    ap.add_argument("--provider",choices=RUN_ID,required=True)
    for k in ("work","token-file"):
        ap.add_argument("--"+k,type=Path,required=True)
    sub = ap.add_subparsers(dest="command",required=True)
    sub.add_parser("take")
    progress = sub.add_parser("progress")
    progress.add_argument("--percent",type=int,required=True)
    progress.add_argument("--log",default="")
    finish = sub.add_parser("finish")
    from .validation_executor import rule_options
    rule_options(finish)
    finish.add_argument("--result",type=Path,required=True)
    try:
        print(json.dumps(perform(ap.parse_args()),ensure_ascii=False))
    except (KeyError,OSError,ValueError,client.ApiError) as exc:
        ap.exit(1, f"{getattr(exc,'code','controller_error')}: {exc}\n")


if __name__ == "__main__":
    main()
