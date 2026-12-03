"""Execute a trusted data-checking rule in a restricted disposable validation container."""
import argparse
import json
import os
from contextlib import nullcontext
from pathlib import Path
import re
import selectors
import subprocess
import tempfile
import time
import uuid

from research import async_validation, ci_service, store, validation_executor

IMAGE = "python:3.12-slim-trixie@sha256:4a68d3169325c47e1bafbb86425220f03fbdff6f079a419e8d39407183288217"


def execute(inputs, rule, image=IMAGE, timeout=600, expected=None):
    if not re.fullmatch(r"[a-zA-Z0-9/._:-]+@sha256:[0-9a-f]{64}",image) or not 1 <= timeout <= 86400:
        raise ValueError("Use a digest-pinned rule image and a bounded time limit")
    name = "research-validation-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory(prefix="validation-rule-") as directory:
        copy = Path(directory)/"trusted_rule.py"
        raw = ci_service.read_small(rule, ci_service.MAX_RULE_BYTES, follow=True)
        if expected is not None and store.digest(raw) != expected:
            raise ValueError("Installed container rule differs from the fixed receipt")
        copy.write_bytes(raw)
        copy.chmod(0o444)
        # Only these two explicit mounts enter the network-isolated verifier.
        args = ["docker","run","--rm","--name",name,"--network=none","--read-only","--user","65534:65534",
                "--cap-drop=ALL","--security-opt=no-new-privileges","--cpus=1","--memory=256m","--pids-limit=64",
                "--tmpfs","/tmp:rw,noexec,nosuid,size=16m",
                "--mount",f"type=bind,src={inputs.resolve()},dst=/inputs,readonly",
                "--mount",f"type=bind,src={copy},dst=/rule.py,readonly",
                "--entrypoint","/usr/bin/timeout",image,"--signal=KILL",str(timeout),"python3","-I","-B","-S","/rule.py","/inputs"]
        proc = subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        try:
            raw = bytearray()
            deadline = time.monotonic()+timeout
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout,selectors.EVENT_READ)
                while True:
                    if not selector.select(max(0,deadline-time.monotonic())) or time.monotonic()>=deadline:
                        raise TimeoutError("Validation container exceeded its time allowance")
                    block = os.read(proc.stdout.fileno(),4096)
                    if not block:
                        break
                    raw.extend(block)
                    if len(raw)>16384:
                        raise ValueError("Validation container output exceeded 16 KiB")
            if proc.wait(timeout=max(0,deadline-time.monotonic())):
                raise RuntimeError("Validation container exited without a usable result")
            return json.loads(raw)
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
                subprocess.run(["docker","rm","-f",name],capture_output=True,timeout=30)


def select(args, ticket=None):
    if not args.receipt:
        if args.rules_dir:
            raise ValueError("A rules directory requires the authenticated CI receipt")
        return args.rule, args.timeout if args.timeout is not None else 600, None
    if ticket is None:
        ticket = json.loads(validation_executor.read_small(args.receipt,2 << 20))
    request = ticket["request"]
    if request["protocol"] != async_validation.PROTOCOL or store.digest(store.canonical(request)) != ticket["request_sha256"]:
        raise ValueError("CI receipt differs from the admitted request")
    service = request["service"]
    timeout = service["timeout_seconds"]
    if type(timeout) is not int or not 5 <= timeout <= 86400:
        raise ValueError("Invalid frozen execution limit")
    if args.timeout is not None:
        timeout = min(args.timeout,timeout)
    digest = service["rule_sha256"]
    return validation_executor.select_rule(args.rule,args.rules_dir,digest),timeout,digest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs",type=Path,required=True)
    validation_executor.rule_options(parser)
    parser.add_argument("--receipt",type=Path,help="Use the rule digest and time limit from the CI admission")
    parser.add_argument("--image",default=IMAGE)
    parser.add_argument("--timeout",type=int,help="Optional operator cap in seconds")
    args=parser.parse_args()
    try:
        ticket = json.loads(validation_executor.read_small(args.receipt,2 << 20)) if args.receipt else None
        rule,timeout,expected=select(args, ticket)
        with tempfile.TemporaryDirectory() if ticket is not None else nullcontext() as directory:
            inputs = args.inputs
            if directory is not None:
                # Docker mounts only the frozen files. The private parent protects
                # the copy on the host; the container's mapped user needs read access.
                inputs = Path(directory) / "inputs"
                inputs.mkdir()
                validation_executor.copy_inputs(args.inputs, inputs, ticket["request"]["files"])
                for path in [inputs, *inputs.rglob("*")]:
                    path.chmod(0o755 if path.is_dir() else 0o644)
            result=execute(inputs,rule,args.image,timeout,expected)
    except (OSError,KeyError,TypeError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        result={"outcome":"infra_error","reason":str(exc)[:600],"scope":"validation container",
                "limitations":"No scientific conclusion reported"}
    print(json.dumps(result,allow_nan=False))


if __name__=="__main__":
    main()
