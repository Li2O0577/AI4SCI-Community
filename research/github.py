"""Project-scoped GitHub App installation routes. External writes are opt-in."""

import argparse
import base64
import fcntl
import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import subprocess
import tempfile
import sys
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, build_opener

from . import github_connections as connections, store
from .client import NoRedirect
from .store import Error, canonical, digest

SCHEMA = """
CREATE TABLE IF NOT EXISTS github_objects(
 project TEXT NOT NULL, repo INTEGER NOT NULL, kind TEXT NOT NULL, number INTEGER NOT NULL,
 snapshot TEXT NOT NULL, checked INTEGER NOT NULL, PRIMARY KEY(project,repo,kind,number));
"""
INBOX_SCHEMA = """CREATE TABLE IF NOT EXISTS github_inbox(
 project TEXT NOT NULL, repo INTEGER NOT NULL, installation INTEGER NOT NULL, delivery TEXT NOT NULL,
 hash TEXT NOT NULL, kind TEXT NOT NULL, number INTEGER NOT NULL, state TEXT NOT NULL,
 reason TEXT, PRIMARY KEY(project,repo,installation,delivery));
"""
SCHEMA += INBOX_SCHEMA
ACTIONS = {"github-bind": ("lead",), "github-status": (), "github-repositories": (), "github-project-check": ("integrator",)}
from . import github_research
ACTIONS.update(github_research.ACTIONS)
ACTIONS["github-queue-retry"] = ("admin",)
ACTIONS["github-queue-acknowledge"] = ("admin",)
READS = {"github-status","github-repositories"} | github_research.READS
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}\Z")
SHA = re.compile(r"[a-f0-9]{40}\Z")
AUTH_TABLE = """CREATE TABLE IF NOT EXISTS auth.github_effects(
 key TEXT PRIMARY KEY, project TEXT NOT NULL, repo INTEGER NOT NULL, installation INTEGER NOT NULL,
 report TEXT NOT NULL, claim TEXT NOT NULL, source TEXT NOT NULL, head TEXT NOT NULL,
 request TEXT NOT NULL, request_hash TEXT NOT NULL, state TEXT NOT NULL, remote_id INTEGER,
 reason TEXT, generation TEXT NOT NULL, native TEXT)"""
ALLOWED = {
    "issues": {"opened", "edited", "closed", "reopened", "transferred", "deleted", "labeled", "unlabeled"},
    "pull_request": {
        "opened",
        "edited",
        "closed",
        "reopened",
        "synchronize",
        "ready_for_review",
        "converted_to_draft",
        "enqueued",
        "dequeued",
    },
}


def positive(value, name):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise Error("invalid_github_field", name)
    return value


def config(state, **selection):
    return connections.select(state, **selection)


def legacy_config(state):
    try:
        return json.loads((Path(state) / "github.json").read_text())
    except FileNotFoundError:
        raise Error("github_unconfigured", "GitHub App installation has not been configured.", 503) from None


def secret_path(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise Error("github_secret_mode", "Secret files must be owner-readable only.")
    return str(path)


def identity(repo, repo_id, installation, app_id, key_file, secret_file):
    if not isinstance(repo, str) or not SLUG.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
        raise Error("invalid_repository", "Expected owner/name")
    info = {
        "repo": repo,
        "repo_id": positive(repo_id, "repo_id"),
        "installation": positive(installation, "installation"),
        "app_id": positive(app_id, "app_id"),
        "key_file": secret_path(key_file),
        "secret_file": secret_path(secret_file),
    }
    if len(Path(info["secret_file"]).read_bytes().rstrip(b"\r\n")) < 32:
        raise Error("weak_webhook_secret", "Use at least 32 secret bytes.")
    return info


def configure(state, project, repo, repo_id, installation, app_id, key_file, secret_file):
    state = Path(state)
    info = dict(identity(repo,repo_id,installation,app_id,key_file,secret_file), project=project)
    with store.transaction(state) as (db, meta):
        if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
            raise Error("unknown_project", "Create the project first.")
        info["instance"] = meta["instance"]
        db.execute(AUTH_TABLE)
        db.execute(
            """CREATE TABLE IF NOT EXISTS auth.github_registry(
                       project TEXT PRIMARY KEY, instance TEXT, app INTEGER, repo INTEGER, installation INTEGER)"""
        )
        if connections.exists(db,"github_repo_owners") and db.execute(
            "SELECT 1 FROM auth.github_repo_owners WHERE instance=? AND repo_id=?",(meta["instance"],repo_id)).fetchone():
            raise Error("github_route_conflict","This repository is managed by the service catalog.",409)
        binding = (project, meta["instance"], app_id, repo_id, installation)
        old = db.execute("SELECT * FROM auth.github_registry WHERE project=?", (project,)).fetchone()
        if old and tuple(old) != binding:
            raise Error(
                "github_installation_conflict", "Restored binding differs from the durable registry.", 409
            )
        if db.execute("SELECT 1 FROM auth.github_registry WHERE instance=? AND repo=? AND project!=?",
                      (meta["instance"],repo_id,project)).fetchone():
            raise Error("github_route_conflict","This repository belongs to another project.",409)
        # Publish the complete file while holding the writer lock. Its counterpart
        # must also be in the durable registry before a route can be used.
        from .ops import fsync_dir
        destination = state / "github.json"
        with tempfile.NamedTemporaryFile(dir=state, prefix=".github-config-") as staged:
            staged.write(canonical(info))
            staged.flush()
            os.fsync(staged.fileno())
            try:
                os.link(staged.name, destination)
            except FileExistsError:
                # A process can stop after the link but before the SQLite commit.
                # Only the exact original, private regular file may be reconciled.
                with os.fdopen(os.open(destination, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as existing:
                    mode = os.fstat(existing.fileno()).st_mode
                    if not stat.S_ISREG(mode) or mode & 0o077 or os.fstat(existing.fileno()).st_size>65536:
                        raise Error("github_installation_conflict","The local GitHub configuration differs.",409)
                    try:
                        matches = json.loads(existing.read(65537)) == info
                    except (ValueError, UnicodeError, RecursionError):
                        matches = False
                    if not matches:
                        raise Error("github_installation_conflict","The local GitHub configuration differs.",409)
            fsync_dir(state)
        db.execute("INSERT OR IGNORE INTO auth.github_registry VALUES(?,?,?,?,?)", binding)


def upgrade_inbox(db):
    # Preserve acknowledged and conflicting deliveries from single-repository deployments.
    keys = {row["name"] for row in db.execute("PRAGMA table_info(github_inbox)") if row["pk"]}
    if keys == {"installation","delivery"}:
        db.execute("ALTER TABLE github_inbox RENAME TO github_inbox_v1")
        db.execute(INBOX_SCHEMA)
        db.execute("INSERT INTO github_inbox SELECT * FROM github_inbox_v1")
        db.execute("DROP TABLE github_inbox_v1")


def active_project(db, cfg, meta):
    connections.active(db, meta, cfg)


def erase_project(db, project):
    # Keep stable external ids and request digest for the durable no-replay record.
    if has_ledger(db):
        db.execute(
            """UPDATE auth.github_effects SET request='{}',state='erased',reason=NULL,native=NULL
                   WHERE project=?""",
            (project,),
        )


def header(headers, name):
    if hasattr(headers, "get_all") and len(headers.get_all(name, [])) != 1:
        return ""
    return headers.get(name, "")


def receive(state, headers, raw):
    if not isinstance(raw, bytes) or len(raw) > 2 * 1024 * 1024:
        raise Error("payload_too_large", "Webhook exceeds transport limit", 413)
    try:
        obj = json.loads(raw)
        repo_id = positive(obj["repository"]["id"], "repo_id")
        installation = positive(obj["installation"]["id"], "installation")
    except (KeyError, TypeError, ValueError, RecursionError):
        raise Error("invalid_delivery", "Malformed repository delivery") from None
    try:
        cfg = config(state, repo_id=repo_id, installation=installation)
    except Error as exc:
        if exc.code == "github_unconfigured":
            raise Error("github_scope","No active route for this installation and repository.",403) from None
        raise
    try:
        secret = Path(secret_path(cfg["secret_file"])).read_bytes().rstrip(b"\r\n")
    except OSError:
        raise Error("github_secret_unavailable","Webhook credentials unavailable for this repository.",503) from None
    if len(secret)<32:
        raise Error("github_secret_unavailable","Rotate the repository webhook credential.",503)
    actual = "sha256=" + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(header(headers, "X-Hub-Signature-256").encode(), actual.encode()):
        raise Error("bad_signature", "Invalid delivery signature", 403)
    delivery, event = header(headers, "X-GitHub-Delivery"), header(headers, "X-GitHub-Event")
    if not re.fullmatch(r"[A-Za-z0-9-]{1,80}", delivery):
        raise Error("invalid_delivery", "Invalid delivery ID")
    try:
        if event == "merge_group" and obj.get("action") == "checks_requested":
            from . import merge_queue
            return merge_queue.receive(state, cfg, delivery, raw, obj)
        if event not in ALLOWED or obj.get("action") not in ALLOWED[event]:
            return {"state": "ignored"}
        kind = "issue" if event == "issues" else "pr"
        number = positive(obj["issue" if kind == "issue" else "pull_request"]["number"], "number")
    except (KeyError, TypeError, ValueError, RecursionError):
        raise Error("invalid_delivery", "Malformed event") from None
    with store.transaction(state) as (db, meta):
        active_project(db, cfg, meta)
        upgrade_inbox(db)
        existing = db.execute(
            "SELECT state,hash FROM github_inbox WHERE project=? AND repo=? AND installation=? AND delivery=?",
            (cfg["project"], cfg["repo_id"], cfg["installation"], delivery),
        ).fetchone()
        if existing:
            if existing["hash"] != digest(raw):
                raise Error("delivery_conflict", "A delivery ID already has different bytes", 409)
            return {"state": existing["state"], "duplicate": True}
        db.execute(
            "INSERT INTO github_inbox VALUES(?,?,?,?,?,?,?,'pending',NULL)",
            (cfg["project"], cfg["repo_id"], cfg["installation"], delivery, digest(raw), kind, number),
        )
        return {"state": "pending", "duplicate": False}


class AppAPI:
    """Restricted REST client. No arbitrary endpoints, redirects or token persistence."""

    def __init__(self, cfg, allow_checks_write=False):
        self.cfg = cfg
        self.allow_checks_write = allow_checks_write
        self.token = None
        self.until = 0
        self.opener = build_opener(NoRedirect())

    def request(self, path, token, data=None, *, method=None):
        req = Request(
            "https://api.github.com" + path,
            method=method,
            data=canonical(data) if data is not None else None,
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/vnd.github+json",
                "Content-Type": "application/json",
                "User-Agent": "ai4sci-community",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        try:
            with self.opener.open(req, timeout=12) as response:
                raw = response.read(4 * 1024 * 1024 + 1)
                if len(raw) > 4 * 1024 * 1024:
                    raise Error("github_size_limit", "Remote response exceeds limit", 502)
                return json.loads(raw)
        except HTTPError as exc:
            raise Error("github_http_" + str(exc.code), "GitHub rejected the scoped request.", 502) from None
        except (ValueError, OSError):
            raise Error("github_unavailable", "GitHub result unavailable or malformed.", 502) from None

    def jwt(self):
        def b64(raw):
            return base64.urlsafe_b64encode(raw).rstrip(b"=")

        now = int(time.time())
        signing = b".".join(
            (
                b64(canonical({"alg": "RS256", "typ": "JWT"})),
                b64(canonical({"iat": now - 60, "exp": now + 480, "iss": self.cfg["app_id"]})),
            )
        )
        try:
            sig = subprocess.run(
                ["openssl", "dgst", "-sha256", "-sign", secret_path(self.cfg["key_file"])],
                input=signing,
                capture_output=True,
                timeout=5,
                check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise Error("github_signing_failed", "Verify the configured App key and OpenSSL.", 503) from None
        return (signing + b"." + b64(sig)).decode()

    def repo(self, suffix, data=None):
        if data is not None and (suffix != "/check-runs" or not self.allow_checks_write):
            raise Error(
                "external_write_disabled", "This transport cannot write to that GitHub endpoint.", 403
            )
        return self.request("/repos/" + self.cfg["repo"] + suffix, self.installation_token(), data)

    def installation_token(self):
        now = time.monotonic()
        if not self.token or self.until < now:
            grant = self.request(
                "/app/installations/" + str(self.cfg["installation"]) + "/access_tokens",
                self.jwt(),
                {
                    "repository_ids": [self.cfg["repo_id"]],
                    "permissions": {
                        "issues": "read",
                        "pull_requests": "read",
                        "checks": "write" if self.allow_checks_write else "read",
                        "contents": "read",
                        "metadata": "read",
                    },
                },
            )
            self.token = grant["token"]
            self.until = now + 2400
        return self.token


def observe(api, cfg, kind, number):
    positive(number, "number")
    if kind not in ("issue", "pr"):
        raise Error("invalid_object", "Expected issue or pr")
    # Resolve the configured name to its stable identity, including after renames/transfers.
    if api.repo("")["id"] != cfg["repo_id"]:
        raise Error("github_scope", "Repository name no longer identifies the allowed repository", 409)
    item = api.repo(("/issues/" if kind == "issue" else "/pulls/") + str(number))
    if item["number"] != number or not isinstance(item["state"], str):
        raise Error("remote_mismatch", "Unexpected GitHub object", 502)
    result = {
        "id": positive(item["id"], "id"),
        "number": number,
        "state": item["state"],
        "updated_at": item["updated_at"],
        "title": item["title"],
    }
    if kind == "issue":
        if "pull_request" in item:
            raise Error("invalid_issue", "Expected an issue, received a pull request.", 409)
    else:
        head, base = item["head"], item["base"]
        if base["repo"]["id"] != cfg["repo_id"]:
            raise Error("github_scope", "PR base repository differs from the configured repository.", 409)
        origin = head.get("repo")
        if not isinstance(origin, dict):
            raise Error("unknown_head_repository", "Cannot pin the origin of the PR head.", 409)
        head_repo_id = positive(origin.get("id"), "head repository")
        same_repo = head_repo_id == cfg["repo_id"]
        if not same_repo and (
            origin.get("private") is not False
            or not isinstance(origin.get("full_name"), str)
            or not SLUG.fullmatch(origin["full_name"])
        ):
            raise Error(
                "unavailable_fork_origin", "Fork provenance requires an identifiable public fork.", 409
            )
        if not SHA.fullmatch(head["sha"]) or not SHA.fullmatch(base["sha"]):
            raise Error("invalid_remote_sha", "Expected a full Git SHA", 502)
        result.update(
            author_id=(item.get("user") or {}).get("id"),
            head_ref=head.get("ref"), base_ref=base.get("ref"), draft=item.get("draft"),
            changed_files=item.get("changed_files"), mergeable_state=item.get("mergeable_state"),
            attempt_markers=github_research.ATTEMPT.findall(item.get("body") or "")[:2],
            head_repo_id=head_repo_id,
            base_repo_id=cfg["repo_id"],
            head_repo=origin.get("full_name", cfg.get("repo")),
            source_mode="same_repository" if same_repo else "public_fork_read_only",
            head_sha=head["sha"],
            base_sha=base["sha"],
            mergeable=item.get("mergeable"),
            merged=bool(item["merged"]),
            merge_commit_sha=item.get("merge_commit_sha"),
        )
    return result


def persist_observation(db, cfg, kind, number, snapshot):
    db.execute(
        """INSERT INTO github_objects VALUES(?,?,?,?,?,?)
        ON CONFLICT(project,repo,kind,number) DO UPDATE SET snapshot=excluded.snapshot,checked=excluded.checked""",
        (cfg["project"], cfg["repo_id"], kind, number, canonical(snapshot).decode(), int(time.time())),
    )


def current(ctx, repo, kind, number, require_observed=True):
    row = ctx.db.execute(
        "SELECT snapshot,checked FROM github_objects WHERE project=? AND repo=? AND kind=? AND number=?",
        (ctx.project, repo, kind, positive(number, "number")),
    ).fetchone()
    if not row or (require_observed and not row["checked"]):
        raise Error(
            "github_observation_needed", "Fetch this issue and PR through the operator sync first.", 409
        )
    snapshot = json.loads(row[0])
    if require_observed and not connections.fresh(ctx,repo,snapshot):
        raise Error("github_observation_needed","Refresh the repository after its service grant changed.",409)
    return snapshot


def project_status(ctx):
    rows = ctx.db.execute(
        "SELECT repo,kind,number,checked,snapshot FROM github_objects WHERE project=?", (ctx.project,)
    )
    return [{**dict(r), "snapshot": json.loads(r["snapshot"])} for r in rows]


def has_ledger(db):
    return bool(db.execute("SELECT 1 FROM auth.sqlite_master WHERE name='github_effects'").fetchone())


def binding_status(ctx, source):
    """Latest locally observed PR state alongside the immutable binding."""
    d = source["data"]
    cache = ctx.db.execute("SELECT snapshot,checked FROM github_objects WHERE project=? AND repo=? "
                           "AND kind='pr' AND number=?", (ctx.project, d["repository_id"], d["pr"]["number"])).fetchone()
    latest = json.loads(cache["snapshot"]) if cache else {}
    freshness = "unknown"
    if cache and cache["checked"] and connections.fresh(ctx,d["repository_id"],latest) and d.get("head_repo_id") and latest.get("head_repo_id"):
        expected = (d["head_sha"], d["base_sha"], d["head_repo_id"])
        observed = (latest["head_sha"], latest["base_sha"], latest["head_repo_id"])
        freshness = "current" if expected == observed else "stale"
    return {"source": source["id"], "head": d["head_sha"], "freshness": freshness,
            "source_mode": d.get("source_mode", "unconfirmed_origin"),
            "as_of": cache["checked"] if cache else None, "merged": latest.get("merged")}


def handle(ctx, action, body):
    if action == "github-queue-acknowledge":
        return github_research.acknowledge_alert(ctx,body)
    if action == "github-queue-retry":
        from .merge_queue import request_retry
        return request_retry(ctx,body)
    if action in github_research.ACTIONS:
        return github_research.handle(ctx, action, body)
    if action == "github-repositories":
        return {"repositories":connections.repository_choices(ctx)}
    if action == "github-status":
        status = export(ctx)
        status["comparisons"] = ctx.rows("github_comparison")
        status["research_submissions"] = ctx.record_page({"limit":100,"order":"desc"},"github_submission")[0][::-1]
        status["merge_receipts"] = ctx.record_page({"limit":100,"order":"desc"},"github_merge_receipt")[0][::-1]
        if ctx.role == "admin":
            status["identity_mappings"] = ctx.rows("github_identity")
        for source in ctx.rows("source"):
            if source["data"].get("kind") == "github_pr_snapshot":
                status.setdefault("bindings", []).append(binding_status(ctx, source))
        return status
    if action == "github-bind":
        # Installation/repo/project identity comes only from the operator-observed rows.
        repo = positive(body.get("repository_id"), "repository_id")
        if not connections.admitted(ctx,repo):
            raise Error("github_scope","Repository is no longer active for this project.",403)
        issue = current(ctx, repo, "issue", body.get("issue"))
        pr = current(ctx, repo, "pr", body.get("pr"))
        if not pr.get("head_repo_id") or not pr.get("source_mode"):
            raise Error("github_observation_needed", "Refresh the origin metadata before binding.", 409)
        source = ctx.put(
            "source",
            {
                "kind": "github_pr_snapshot",
                "provider": "github.com",
                "repository_id": repo,
                "installation": pr["installation"],
                "issue": issue,
                "pr": pr,
                "head_sha": pr["head_sha"],
                "base_sha": pr["base_sha"],
                "repo": pr["repo"],
                "head_repo_id": pr["head_repo_id"],
                "head_repo": pr["head_repo"],
                "source_mode": pr["source_mode"],
                "ownership": "GitHub owns PR and commit state",
                "association": "project lead linked issue to PR",
                "verification_scope": (
                    "head evidence files only"
                    if pr["source_mode"] == "same_repository"
                    else "public fork metadata only; Check projection disabled"
                ),
            },
        )
        ctx.audit(action, source["id"], {"repository_id": repo})
        return {"source": source["id"], "head_sha": pr["head_sha"], "base_sha": pr["base_sha"]}
    report = ctx.get("report", body.get("report"))
    r = report["data"]
    claim = ctx.get("claim", r["claim"])
    revision = ctx.get("revision", claim["data"]["revision"])
    source = ctx.get("source", revision["data"].get("source"))
    d = source["data"]
    if not connections.admitted(ctx,d["repository_id"],d["installation"]):
        raise Error("github_scope","The bound repository installation is no longer active.",403)
    if d.get("head_repo_id") != d["repository_id"] or d.get("source_mode") != "same_repository":
        raise Error(
            "fork_projection_disabled",
            "Public fork bindings are metadata-only. No Check intent created.",
            409,
        )
    if claim["data"]["manifest"] != r["manifest"] or r["revision"] != revision["id"]:
        raise Error("evidence_mismatch", "Report binding differs from claim", 409)
    from .verification import is_suspended

    if is_suspended(ctx, r["checker_sha256"]):
        raise Error("checker_suspended", "Resolve the checker notice before projecting this report.", 409)
    if not has_ledger(ctx.db):
        raise Error("github_unconfigured", "Configure the GitHub App first", 503)
    key = digest(
        canonical(["github-check/v1", ctx.project, d["installation"], d["repository_id"], report["id"]])
    )
    outcome = r["aggregate_outcome"]
    conclusion = {
        "pass": "success",
        "fail": "failure",
        "infra_error": "action_required",
        "inconclusive": "neutral",
        "format_only": "neutral",
    }[outcome]
    payload = {
        "name": "AI4Sci / evidence",
        "head_sha": d["head_sha"],
        "external_id": key,
        "status": "completed",
        "conclusion": conclusion,
        "output": {
            "title": ("Research evidence: " if revision["data"]["kind"]=="research" else "Frozen mathematical evidence: ") + outcome,
            "summary": "Report "
            + report["id"]
            + "; revision "
            + revision["id"]
            + ". Method: "
            + r["method"]
            + ". Evidence origin: "
            + r["provenance"]
            + ". Files matched at the fixed head. Limits: "
            + r["limitations"]
            + " Merge candidate and community adoption are outside this check.",
        },
    }
    ctx.db.execute(
        "INSERT OR IGNORE INTO auth.github_effects VALUES(?,?,?,?,?,?,?,?,?,?,'planned',NULL,NULL,?,NULL)",
        (
            key,
            ctx.project,
            d["repository_id"],
            d["installation"],
            report["id"],
            claim["id"],
            source["id"],
            d["head_sha"],
            canonical(payload).decode(),
            digest(canonical(payload)),
            ctx.generation,
        ),
    )
    row = ctx.db.execute("SELECT state FROM auth.github_effects WHERE key=?", (key,)).fetchone()
    ctx.audit(action, report["id"], {"operation": key})
    return {"effect": key, "state": row["state"]}


def export(ctx):
    effects = []
    if has_ledger(ctx.db):
        effects = [
            dict(x)
            for x in ctx.db.execute(
                """SELECT key,repo,installation,report,claim,source,
                  head,state,remote_id,reason,request_hash,native FROM auth.github_effects WHERE project=?""",
                (ctx.project,),
            )
        ]
        for effect in effects:
            if effect["native"]:
                effect["native"] = json.loads(effect["native"])
    inbox = [
        dict(x)
        for x in ctx.db.execute(
            "SELECT installation,repo,delivery,kind,number,state,reason,hash FROM github_inbox WHERE project=?",
            (ctx.project,),
        )
    ]
    return {"objects": project_status(ctx), "deliveries": inbox, "effects": effects}


def recover_generation(db, generation):
    if has_ledger(db):
        db.execute("""UPDATE auth.github_effects SET state='unknown',reason='restore_requires_reconciliation'
                   WHERE state IN ('planned','sending','unknown','confirmed')""")
    # Cached observations stay available to read, but bindings must be refreshed first.
    db.execute("UPDATE github_objects SET checked=0")


def corroborate(api, row, cfg):
    found = None
    for page in range(1, 11):
        result = api.repo(
            f"/commits/{row['head']}/check-runs?filter=all&per_page=100&app_id={cfg['app_id']}&page={page}"
        )
        checks = result["check_runs"]
        for check in checks:
            if (
                check.get("external_id") == row["key"]
                and check.get("app", {}).get("id") == cfg["app_id"]
                and check.get("head_sha") == row["head"]
            ):
                payload = json.loads(row["request"])
                if any(check.get(field) != payload[field] for field in ("name", "status", "conclusion")):
                    raise Error("github_check_conflict", "Check Run was changed outside the projection.", 409)
                if found is not None and found["id"] != check["id"]:
                    raise Error("github_check_ambiguous", "Multiple Check Runs match one intent.", 409)
                found = native_snapshot(check)
        if len(checks) < 100:
            return found
    raise Error("github_scan_limit", "Check history exceeded the bounded reconciliation window.", 409)


def native_snapshot(run):
    return {
        "id": positive(run["id"], "check id"),
        "head_sha": run["head_sha"],
        "external_id": run["external_id"],
        "app": run["app"]["id"],
        "status": run["status"],
        "conclusion": run["conclusion"],
        "observed_at": int(time.time()),
    }


def transition(state, key, from_states, to_state, reason=None, native=None):
    with store.transaction(state) as (db, _):
        row = db.execute("SELECT state FROM auth.github_effects WHERE key=?", (key,)).fetchone()
        if not row or row["state"] not in from_states:
            return False
        db.execute(
            """UPDATE auth.github_effects SET state=?,reason=?,remote_id=COALESCE(?,remote_id),
                   native=COALESCE(?,native) WHERE key=?""",
            (
                to_state,
                reason,
                native["id"] if native else None,
                canonical(native).decode() if native else None,
                key,
            ),
        )
        return True


def file_digest(api, commit, path):
    item = api.repo("/contents/" + quote(path, safe="/") + "?ref=" + commit)
    if (
        not isinstance(item, dict)
        or item.get("type") != "file"
        or item.get("encoding") != "base64"
        or item.get("path") != path
    ):
        raise Error("unsupported_evidence_file", "GitHub did not return bytes for the exact file.", 409)
    try:
        raw = base64.b64decode("".join(item["content"].split()), validate=True)
    except (KeyError, ValueError, AttributeError, TypeError):
        raise Error("invalid_remote_bytes", "Invalid GitHub file bytes", 502) from None
    return {"size": len(raw), "sha256": digest(raw)}


def confirm_files(api, head, files):
    from .verification import _integrity

    if not _integrity(files) or not files["files"]:
        raise Error("evidence_unavailable", "Evidence unavailable or incomplete.", 409)
    for path, entry in files["files"].items():
        remote = file_digest(api, head, path)
        if remote["size"] != entry["size"] or remote["sha256"] != entry["sha256"]:
            raise Error("evidence_mismatch", "Evidence bytes differ at " + path, 409)


def publish_effect(state, cfg, api, key, write):
    with store.transaction(state) as (db, meta):
        row = dict(db.execute("SELECT * FROM auth.github_effects WHERE key=?", (key,)).fetchone())
        active_project(db, cfg, meta)
        generation = meta["generation"]
        actor = {
            "project": cfg["project"],
            "actor": "service/"+cfg["actor"] if cfg.get("actor") else "github-sync",
            "owner": "instance-operator",
            "role": "observer",
            "agent": False,
        }
        ctx = store.Context(db, meta, actor)
        pending = row["state"] == "planned" and row["generation"] == generation
        if not pending and row["state"] not in ("unknown", "sending", "planned"):
            return row["state"]
        if pending and write:
            source = ctx.get("source", row["source"])["data"]
            report = ctx.get("report", row["report"])["data"]
            manifest = ctx.get("manifest", report["manifest"])["data"]
            if (
                report["manifest_sha256"] != manifest.get("digest")
                or report["checker_sha256"]
                != ctx.get("revision", report["revision"])["data"]["checker_digest"]
            ):
                raise Error(
                    "evidence_mismatch", "Report and stored evidence do not share the frozen digests.", 409
                )
        if (
            row["project"] != cfg["project"]
            or row["installation"] != cfg["installation"]
            or row["repo"] != cfg["repo_id"]
        ):
            raise Error("github_scope", "Intent belongs to another repository.", 403)
    if digest(row["request"].encode()) != row["request_hash"]:
        raise Error("intent_digest_mismatch", "Projection request integrity mismatch", 409)
    found = corroborate(api, row, cfg)
    if found is not None:
        transition(state, key, ("planned", "unknown", "sending"), "confirmed", native=found)
        return "confirmed"
    if not pending:
        transition(state, key, ("planned", "unknown", "sending"), "unknown", "no_matching_remote_check")
        return "unknown"
    if not write:
        return "planned"

    latest = observe(api, cfg, "pr", source["pr"]["number"])
    if (
        latest["head_sha"] != source["head_sha"]
        or latest["base_sha"] != source["base_sha"]
        or latest["id"] != source["pr"]["id"]
        or latest["source_mode"] != "same_repository"
        or latest["head_repo_id"] != source["repository_id"]
    ):
        transition(state, key, ("planned",), "stale", "pr_versions_changed")
        return "stale"
    try:
        confirm_files(api, source["head_sha"], manifest)
    except Error as exc:
        if exc.code in (
            "evidence_mismatch",
            "evidence_unavailable",
            "github_http_404",
            "unsupported_evidence_file",
        ):
            transition(state, key, ("planned",), "blocked", exc.code)
            return "blocked"
        raise

    # Commit the intent BEFORE making a non-idempotent external call. Crashes retain
    # an ambiguous state forever unless the remote check can be positively identified.
    with store.transaction(state) as (db, meta):
        active_project(db, cfg, meta)
        if meta["generation"] != generation:
            raise Error("stale_generation", "Generation changed during preflight", 409)
        if (
            not db.execute(
                "SELECT 1 FROM records WHERE project=? AND id=? AND kind='report'",
                (cfg["project"], row["report"]),
            ).fetchone()
            or db.execute(
                "SELECT 1 FROM auth.tombstones WHERE project=? AND manifest=?",
                (cfg["project"], report["manifest"]),
            ).fetchone()
        ):
            raise Error("evidence_unavailable", "Evidence no longer available", 409)
        from .verification import is_suspended

        if is_suspended(store.Context(db, meta, actor), report["checker_sha256"]):
            db.execute(
                "UPDATE auth.github_effects SET state='blocked',reason='checker_suspended' WHERE key=? AND state='planned'",
                (key,),
            )
            return "blocked"
        changed = db.execute(
            "UPDATE auth.github_effects SET state='sending' WHERE key=? AND state='planned'", (key,)
        ).rowcount
    if not changed:
        return "reconcile"
    try:
        payload = json.loads(row["request"])
        created = api.repo("/check-runs", payload)
        if (
            created.get("head_sha") != row["head"]
            or created.get("external_id") != key
            or created.get("app", {}).get("id") != cfg["app_id"]
            or any(created.get(field) != payload[field] for field in ("name", "status", "conclusion"))
        ):
            raise Error("ambiguous_remote_result", "Check Run response does not match the intent.", 502)
        native = native_snapshot(created)
    except (Error, OSError, ValueError, TypeError, KeyError):
        transition(state, key, ("sending",), "unknown", "external_result_unknown")
        return "unknown"
    transition(state, key, ("sending",), "confirmed", native=native)
    return "confirmed"


def sync_objects(state, cfg, api, watch, publish, effect, expected_head):
    """Re-read authoritative objects serially. No network calls while holding DB write locks."""
    state = Path(state)
    result = {"objects": [], "effects": {}, "errors": []}
    # One worker per active state keeps stale HTTP responses from racing fresh reads.
    with (state / f"github-sync-{cfg['repo_id']}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Error("worker_busy", "Another GitHub sync is running", 409) from None
        with store.transaction(state) as (db, meta):
            active_project(db, cfg, meta)
            gen = meta["generation"]
            address = (cfg["project"], cfg["repo_id"])
            cache = db.execute("SELECT kind,number FROM github_objects WHERE project=? AND repo=?", address)
            objects = set(watch) | {tuple(r) for r in cache}
            research_enabled = db.execute("SELECT 1 FROM records WHERE project=? AND kind='revision' "
                    "AND json_extract(data,'$.contract.github.repository_id')=? LIMIT 1",address).fetchone()
            linked = {r[0] for r in db.execute("SELECT DISTINCT json_extract(data,'$.pr') FROM records "
                                               "WHERE project=? AND kind='github_submission' AND json_extract(data,'$.repository_id')=?",address)}
            inbox = db.execute(
                """SELECT kind,number,delivery FROM github_inbox WHERE project=? AND repo=? AND installation=?
                        AND state IN ('pending','failed') ORDER BY (state='failed'),rowid LIMIT 200""",
                (*address,cfg["installation"]),
            ).fetchall()
            objects.update((r["kind"], r["number"]) for r in inbox)
            if effect is None and expected_head is None:
                keys = db.execute(
                    """SELECT key FROM auth.github_effects WHERE project=? AND repo=?
                               AND installation=? AND state IN ('planned','sending','unknown')""", (*address,cfg["installation"]),
                ).fetchall()
            else:
                if not re.fullmatch(r"[a-f0-9]{64}", effect or "") or not SHA.fullmatch(expected_head or ""):
                    raise Error("github_effect_selector", "Supply both the effect key and expected full head SHA.")
                keys = db.execute(
                    "SELECT key FROM auth.github_effects WHERE project=? AND repo=? AND installation=? AND key=? AND head=?",
                    (*address, cfg["installation"], effect, expected_head),
                ).fetchall()
                if not keys:
                    raise Error("github_effect_selector", "No matching projection at that head.", 409)
        for kind, number in sorted(objects):
            reason = None
            try:
                snapshot = observe(api, cfg, kind, number)
                if kind == "pr" and research_enabled and (snapshot["attempt_markers"] or number in linked):
                    try:
                        snapshot["research"] = github_research.enrich(api, cfg, snapshot)
                    except (Error, KeyError, TypeError, ValueError) as exc:
                        # A stable merged PR remains a repository fact even if Git material is unavailable.
                        if not snapshot.get("merged") or observe(api,cfg,kind,number)!=snapshot:
                            raise
                        snapshot["research"] = {"unavailable":getattr(exc,"code","malformed_remote_material")}
                        result["errors"].append({"kind":kind,"number":number,"reason":snapshot["research"]["unavailable"]})
                snapshot.update(installation=cfg["installation"], repo=cfg["repo"])
                if cfg.get("service"):
                    snapshot["repository_route"] = connections.witness(cfg)
            except (Error, KeyError, TypeError, ValueError) as exc:
                reason = getattr(exc, "code", "malformed_remote_object")
                result["errors"].append({"kind": kind, "number": number, "reason": reason})
            with store.transaction(state) as (db, meta):
                active_project(db, cfg, meta)
                if gen != meta["generation"]:
                    raise Error("stale_generation", "Generation changed during synchronization.", 409)
                if reason is None:
                    previous = None
                    if kind=="pr" and snapshot.get("merged"):
                        old = db.execute("SELECT snapshot FROM github_objects WHERE project=? AND repo=? AND kind=? AND number=?",
                                         (*address,kind,number)).fetchone()
                        previous = json.loads(old["snapshot"]) if old else None
                    persist_observation(db, cfg, kind, number, snapshot)
                    if kind == "pr" and snapshot.get("research"):
                        from .github_compare import operator_context
                        github_research.record_merge(operator_context(db,meta,cfg["project"],cfg.get("actor")), snapshot, previous)
                    result["objects"].append({"kind": kind, "number": number})
                else:
                    db.execute(
                        """UPDATE github_objects SET checked=0 WHERE project=? AND repo=?
                               AND kind=? AND number=?""",
                        (*address, kind, number),
                    )
                # Only acknowledge deliveries that were present BEFORE the GET.
                for r in inbox:
                    if (r["kind"], r["number"]) == (kind, number):
                        db.execute(
                            "UPDATE github_inbox SET state=?,reason=? WHERE project=? AND repo=? AND installation=? AND delivery=?",
                            ("failed" if reason else "done", reason, *address, cfg["installation"], r["delivery"]),
                        )
        for row in keys:
            key = row["key"]
            try:
                result["effects"][key] = publish_effect(state, cfg, api, key, publish)
            except (Error, KeyError, TypeError, ValueError) as exc:
                result["errors"].append(
                    {"effect": key, "reason": getattr(exc, "code", "invalid_remote_result")}
                )
    from .membership import sync_links
    sync_links(state,cfg,api)
    return result


def backlog(state, cfg=None):
    """Local queue and freshness counts; never mint a token or contact GitHub."""
    cfg = cfg or config(state)
    with store.transaction(state) as (db, meta):
        active_project(db, cfg, meta)
        scope = (cfg["project"], cfg["repo_id"])
        deliveries = dict(db.execute(
            "SELECT state,count(*) FROM github_inbox WHERE project=? AND repo=? AND installation=? GROUP BY state", (*scope,cfg["installation"])))
        effects = dict(db.execute(
            "SELECT state,count(*) FROM auth.github_effects WHERE project=? AND repo=? AND installation=? GROUP BY state", (*scope,cfg["installation"])))
        objects = db.execute(
            """SELECT count(*),count(CASE WHEN checked=0 THEN 1 END),min(nullif(checked,0))
               FROM github_objects WHERE project=? AND repo=?""", scope).fetchone()
        return {"project": cfg["project"], "repo": cfg["repo"], "installation": cfg["installation"],
                "observed_at": int(time.time()), "delivery_counts": deliveries, "effect_counts": effects,
                "watched_objects": objects[0], "require_refresh": objects[1], "oldest_object_read": objects[2]}


def watch_scopes(state):
    with store.transaction(state) as (db,meta):
        return [(r["project"],r["repo_id"]) for r in connections.routes(db,meta)]


def record_cycle(state, cfg, result):
    if not cfg.get("service"):
        return
    from . import service_registry
    with store.transaction(state) as (db,meta):
        try:
            active_project(db,cfg,meta)
        except Error:
            return  # Lease/grant was changed while waiting for the remote read.
        failures = result.get("sync",{}).get("errors",[]) or result.get("queue",{}).get("errors",[])
        code = result.get("error") or (failures[0]["reason"] if failures else "")
        service_registry.observe(db,meta,cfg["project"],cfg["service"],"error" if code else "ok",code)


def run_cycle(state, cfg, api=None, *, watch=(), publish=False, effect=None, expected_head=None, automate=False):
    from .merge_queue import supervise
    result = {"project":cfg["project"],"repository_id":cfg["repo_id"]}
    try:
        reader = api or AppAPI(cfg,allow_checks_write=publish)
        if cfg.get("service"):
            with store.transaction(state) as (db,meta):
                active_project(db,cfg,meta)
            if reader.repo("")["id"]!=cfg["repo_id"]:
                raise Error("github_scope","Repository name differs from the authorized repository.",409)
        result["sync"] = sync_objects(state,cfg,reader,watch,publish,effect,expected_head)
        if automate:
            result["queue"] = supervise(state,cfg=cfg,api=api)
    except (Error,OSError,sqlite3.Error,ValueError,KeyError,TypeError) as exc:
        result["error"] = getattr(exc,"code","sync_error")
        raise
    finally:
        record_cycle(state,cfg,result)
    return result


def sync(state, watch=(), publish=False, api=None, *, effect=None, expected_head=None, cfg=None):
    return run_cycle(state,cfg or config(state),api,watch=watch,publish=publish,
                     effect=effect,expected_head=expected_head)["sync"]


def reconcile_scope(state, scope, automate, api_factory=None):
    project, repo_id = scope
    try:
        cfg = config(state,project=project,repo_id=repo_id)
        return run_cycle(state,cfg,api_factory(cfg) if api_factory else None,automate=automate)
    except (Error,OSError,sqlite3.Error,ValueError,KeyError,TypeError) as exc:
        return {"project":project,"repository_id":repo_id,"error":getattr(exc,"code","sync_error")}


def watch(state, interval, automate):
    """Refresh grants and schedule independent rounds without waiting for slow repositories."""
    from concurrent.futures import ThreadPoolExecutor
    due, running = {}, {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        while True:
            try:
                now = time.monotonic()
                scopes = set(watch_scopes(state))
                for scope in list(running):
                    if running[scope].done():
                        future = running.pop(scope)
                        due[scope] = now+interval
                        print(json.dumps(future.result()),flush=True)
                due = {scope:due.get(scope,0) for scope in scopes}
                for scope in sorted(scopes,key=lambda k:(due[k],k)):
                    if len(running)>=8:
                        break
                    if scope not in running and due[scope]<=now:
                        running[scope]=pool.submit(reconcile_scope,state,scope,automate)
            except (Error,OSError,sqlite3.Error) as exc:
                print(json.dumps({"status":"retry_pending","code":getattr(exc,"code","sync_error")}),flush=True)
            time.sleep(min(interval,2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", required=True, type=Path)
    subs = parser.add_subparsers(dest="command", required=True)
    setup = subs.add_parser("configure", help="Configure the original single-project installation")
    for name in ("project", "repo", "key-file", "secret-file"):
        setup.add_argument("--" + name, required=True)
    for name in ("repo-id", "installation", "app-id"):
        setup.add_argument("--" + name, required=True, type=int)
    named = subs.add_parser("profile",help="Provision a named repository and deployment-only credential references")
    for key in ("name","repo","key-file","secret-file"):
        named.add_argument("--"+key,required=True)
    for key in ("repo-id","installation","app-id"):
        named.add_argument("--"+key,required=True,type=int)
    named.add_argument("--rotate",action="store_true")
    migrate = subs.add_parser("migrate-legacy",help="Stage a legacy repository profile for explicit project authorization")
    migrate.add_argument("--name",required=True)
    refresh = subs.add_parser("sync")
    for name in ("issue", "pr"):
        refresh.add_argument("--" + name, type=int, action="append", default=[])
    refresh.add_argument(
        "--publish", action="store_true", help="Permit sending new durable Check Run intents"
    )
    refresh.add_argument("--effect", help="Process only this Check Run intent (requires --head)")
    refresh.add_argument("--head", help="Expected full Git commit for --effect")
    daemon = subs.add_parser("watch", help="Continuously reconcile inbound GitHub state")
    daemon.add_argument("--interval", type=int, default=60)
    pending = subs.add_parser("backlog", help="Local inbox, outbound state counts and observation freshness")
    compare_parser = subs.add_parser(
        "compare", help="Compare archived evidence with a candidate or merged commit (GET only)"
    )
    compare_parser.add_argument("--report", required=True)
    compare_parser.add_argument("--target", choices=("candidate", "merged"), required=True)
    for command in (refresh,pending,compare_parser):
        command.add_argument("--project")
        command.add_argument("--repo-id",type=int)
        command.add_argument("--service")
    args = vars(parser.parse_args())
    state = args.pop("state")
    cmd = args.pop("command")
    try:
        if cmd == "configure":
            configure(state, **args)
            print("GitHub App configured.")
            return 0
        if cmd == "profile":
            print(json.dumps(connections.profile(state,**args)))
            return 0
        if cmd == "migrate-legacy":
            old = legacy_config(state)
            with store.transaction(state) as (db,meta):
                active_project(db,old,meta)
            print(json.dumps(connections.profile(state,args["name"],**{k:old[k] for k in
                ("repo","repo_id","installation","app_id","key_file","secret_file")})))
            return 0
        cfg = config(state,**{k:args.get(k) for k in ("project","repo_id","service")}) if cmd!="watch" else None
        if cmd == "compare":
            from .github_compare import compare

            output = compare(state, args["report"], args["target"],cfg=cfg)
            print(json.dumps(output, indent=2))
            return 0 if output["data"]["outcome"] == "equivalent" else 1
        if cmd == "watch":
            if not 5 <= args["interval"] <= 3600:
                raise Error("github_interval", "Use a sync interval of 5 to 3600 seconds")
            watch(state,args["interval"],os.environ.get("AI4SCI_ENABLE_RESEARCH_QUEUE")=="1")
            return 0
        if cmd == "backlog":
            print(json.dumps(backlog(state,cfg), indent=2))
            return 0
        requested = [(kind, i) for kind in ("issue", "pr") for i in args[kind]]
        output = sync(state, requested, publish=args["publish"], effect=args["effect"], expected_head=args["head"],cfg=cfg)
        print(json.dumps(output, indent=2))
        return int(bool(output["errors"]))
    except (Error, OSError, sqlite3.Error) as exc:
        print(getattr(exc, "code", "operator_error"), str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
