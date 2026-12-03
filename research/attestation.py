"""Instance signatures for frozen verification reports and governance decisions.

Ed25519 operations and key serialization are delegated to OpenSSL 3. The caller
must pin a public key obtained independently of the research export.
"""

import argparse
import base64
import binascii
import hmac
import json
import os
import subprocess
import sys
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import store

KINDS = frozenset({"report", "decision"})
FORMAT = "research.instance-attestation/v1"
DOMAIN = FORMAT.encode("ascii") + b"\x00"


def _openssl(args, *, data=None, descriptors=(), verify=False):
    try:
        result = subprocess.run(["openssl", *args], input=data, pass_fds=descriptors, close_fds=True,
                                capture_output=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise store.Error("signer_unavailable", "OpenSSL 3 Ed25519 service unavailable.", 503) from exc
    if result.returncode == 0:
        return True if verify else result.stdout
    if verify and result.returncode == 1:
        return False
    raise store.Error("signer_failed", "OpenSSL could not complete the Ed25519 operation.", 503)


@contextmanager
def _memory_file(data):
    # OpenSSL pkeyutl -rawin requires a seekable message for Ed25519.
    # Anonymous descriptors keep signing keys out of named files, argv, and logs.
    with os.fdopen(os.memfd_create("research-attestation", os.MFD_CLOEXEC), "w+b") as fp:
        fp.write(data)
        fp.flush()
        fp.seek(0)
        yield fp.fileno()


def _signature(message, key_pem, signature=None):
    verifying = signature is not None
    with ExitStack() as resources:
        def add(data):
            return resources.enter_context(_memory_file(data))

        key, msg = add(key_pem), add(message)
        fds = [key, msg]
        args = ["pkeyutl", "-rawin", "-inkey", f"/proc/self/fd/{key}", "-in", f"/proc/self/fd/{msg}"]
        if verifying:
            sig = add(signature)
            fds.append(sig)
            args.extend(["-verify", "-pubin", "-sigfile", f"/proc/self/fd/{sig}"])
        else:
            args.append("-sign")
        return _openssl(args, descriptors=tuple(fds), verify=verifying)


def initialize(db, *, attached=False):
    """Initialize only during instance creation or explicit pre-attestation migration."""
    prefix = "auth." if attached else ""
    db.execute(f"CREATE TABLE IF NOT EXISTS {prefix}instance_signer ("
               "id INTEGER PRIMARY KEY CHECK(id=1), private_pem BLOB NOT NULL, "
               "public_pem BLOB NOT NULL, key_id TEXT NOT NULL)")
    if db.execute(f"SELECT 1 FROM {prefix}instance_signer WHERE id=1").fetchone():
        return
    private = _openssl(["genpkey", "-algorithm", "ED25519"])
    public = _openssl(["pkey", "-pubout"], data=private)
    der = _openssl(["pkey", "-pubin", "-pubout", "-outform", "DER"], data=public)
    db.execute(f"INSERT INTO {prefix}instance_signer VALUES(1,?,?,?)", (private, public, store.digest(der)))


def _payload(record, instance, community, generation, role):
    data = {k: v for k, v in record["data"].items() if k != "attestation"}
    return {
        "schema": FORMAT, "algorithm": "Ed25519", "subject_kind": record["kind"], "subject_id": record["id"],
        "instance": instance, "community": community, "project": record["project"], "generation": generation,
        "actor": record["actor"], "responsible_owner": record["owner"], "created": record["created"],
        "authority_role": role, "attesting_authority": "instance-operator",
        "content_sha256": store.digest(store.canonical(data)),
    }


def seal(ctx, identifier, kind, data):
    if kind not in KINDS or "attestation" in data:
        raise store.Error("invalid_attestation_subject", "Refusing pre-signed or unsupported record.")
    key = ctx.db.execute("SELECT private_pem,key_id FROM auth.instance_signer WHERE id=1").fetchone()
    if not key:
        raise store.Error("signer_unavailable", "Instance signing authority unavailable.", 503)
    record = {"id": identifier, "kind": kind, "data": data, "actor": ctx.actor, "owner": ctx.owner,
              "project": ctx.project, "created": ctx.now}
    payload = {**_payload(record, ctx.instance, ctx.community, ctx.generation, ctx.role), "key_id": key["key_id"]}
    signature = _signature(DOMAIN + store.canonical(payload), key["private_pem"])
    return {**data, "attestation": {"payload": payload, "signature": base64.b64encode(signature).decode("ascii")}}


def _valid(subject, envelope, instance, community, project, public, key_id):
    signed = envelope["payload"]
    if subject["project"] != project or signed["key_id"] != key_id:
        return False
    generation, role = signed["generation"], signed["authority_role"]
    if not isinstance(generation, str) or not generation or not isinstance(role, str):
        return False
    expected = {**_payload(subject, instance, community, generation, role), "key_id": key_id}
    if signed != expected:
        return False
    data = subject["data"]
    if "generation" in data and data["generation"] != generation:
        return False
    if subject["kind"] == "decision":
        authority = data["authority"]
        if (role != "integrator" or role != authority["role"] or authority["actor"] != subject["actor"]
                or authority["owner"] != subject["owner"] or authority["project"] != project):
            return False
    elif role not in ("member", "reviewer"):
        return False
    sig = base64.b64decode(envelope["signature"], validate=True)
    return len(sig) == 64 and _signature(DOMAIN + store.canonical(expected), public, signature=sig)


def verify_export(payload, public_key_pem):
    # Use the operator-supplied key, always. No key from the candidate export
    # participates in this decision. The key identifier is SHA-256(SPKI DER).
    der = _openssl(["pkey", "-pubin", "-pubout", "-outform", "DER"], data=public_key_pem)
    public = _openssl(["pkey", "-pubin", "-pubout", "-outform", "PEM"], data=public_key_pem)
    # RFC 8410 SubjectPublicKeyInfo for Ed25519: OID 1.3.101.112, 32 raw key bytes.
    if len(der) != 44 or not hmac.compare_digest(der[:12], bytes.fromhex("302a300506032b6570032100")):
        raise ValueError("Pinned key must be an Ed25519 SubjectPublicKeyInfo PEM.")
    verified, unsigned, invalid = [], [], []
    seen = set()
    for subject in payload["records"]:
        if subject["kind"] not in KINDS:
            if "attestation" in subject["data"]:
                invalid.append(subject["id"])
            continue
        identifier = subject["id"]
        if identifier in seen:
            invalid.append(identifier)
            continue
        seen.add(identifier)
        envelope = subject["data"].get("attestation")
        if envelope is None:
            unsigned.append(identifier)
            continue
        try:
            valid = _valid(subject, envelope, payload.get("instance"), payload["community"], payload["project"],
                           public, store.digest(der))
        except (ValueError, TypeError, KeyError, binascii.Error):
            valid = False
        (verified if valid else invalid).append(identifier)
    outcome = "verified" if verified and not unsigned and not invalid else "unsigned_or_invalid"
    return {"outcome": outcome, "schema": FORMAT, "key_id": store.digest(der),
            "verified": verified, "unsigned": unsigned, "invalid": invalid}


def _no_duplicates(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("Duplicate JSON key in export.")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="cmd", required=True)
    key = commands.add_parser("public-key", help="Read the public key directly from the active local authority.")
    key.add_argument("--state", type=Path, required=True)
    key.add_argument("--out", type=Path, required=True, help="A new PEM file.")
    verify = commands.add_parser("verify", help="Strict offline attestation check.")
    verify.add_argument("--public-key", type=Path, required=True, help="Operator-pinned Ed25519 SPKI PEM.")
    verify.add_argument("--export", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "public-key":
        with store.transaction(args.state) as (db, _):
            row = db.execute("SELECT public_pem,key_id FROM auth.instance_signer WHERE id=1").fetchone()
            if not row:
                raise ValueError("No instance signing authority.")
            with args.out.open("xb") as f:
                f.write(row["public_pem"])
            print(json.dumps({"key_id": row["key_id"], "out": str(args.out)}))
        return 0
    payload = json.loads(args.export.read_text(encoding="utf-8"), object_pairs_hook=_no_duplicates)
    result = verify_export(payload, args.public_key.read_bytes())
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["outcome"] == "verified" else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, store.Error) as exc:
        print(f"Verification or key access failed: {exc}", file=sys.stderr)
        sys.exit(2)
