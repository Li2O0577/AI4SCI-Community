"""Read-only comparison of frozen evidence with GitHub's observed integration commit."""

from . import github, store
from .store import Error, canonical, digest
from .verification import _integrity


def operator_context(db, meta, project, service_actor=None):
    return store.Context(
        db,
        meta,
        {
            "project": project,
            "actor": "service/"+service_actor if service_actor else "github-compare",
            "owner": "instance-operator",
            "role": "observer",
            "agent": False,
        },
    )


def read_subject(ctx, report_id):
    report = ctx.get("report", report_id)["data"]
    claim = ctx.get("claim", report["claim"])["data"]
    revision = ctx.get("revision", report["revision"])["data"]
    source = ctx.get("source", revision.get("source"))["data"]
    manifest = ctx.get("manifest", report["manifest"])["data"]
    if (
        claim["manifest"] != report["manifest"]
        or claim["revision"] != report["revision"]
        or manifest.get("digest") != report["manifest_sha256"]
        or not manifest.get("files")
        or len(manifest["files"]) > revision.get("contract",{}).get("max_files",8)
        or not _integrity(manifest)
    ):
        raise Error("evidence_unavailable", "Expected an intact manifest for this fixed report.", 409)
    if source.get("source_mode") != "same_repository":
        raise Error("fork_comparison_disabled", "Public fork observations are metadata-only.", 409)
    entries = {
        path: {"sha256": entry["sha256"], "size": entry["size"]} for path, entry in manifest["files"].items()
    }
    return (
        source,
        entries,
        {
            "report": report_id,
            "claim": report["claim"],
            "revision": report["revision"],
            "source": revision["source"],
            "manifest": report["manifest"],
            "manifest_sha256": report["manifest_sha256"],
            "report_sha256": digest(canonical(report)),
        },
    )


def observe_target(api, cfg, source, target):
    pr = github.observe(api, cfg, "pr", source["pr"]["number"])
    fields = (
        "id",
        "state",
        "head_repo_id",
        "base_repo_id",
        "head_sha",
        "base_sha",
        "merged",
        "mergeable",
        "merge_commit_sha",
    )
    facts = {key: pr[key] for key in fields}
    if (
        pr["id"] != source["pr"]["id"]
        or pr["head_repo_id"] != source["head_repo_id"]
        or pr["base_repo_id"] != source["repository_id"]
        or (pr["head_sha"], pr["base_sha"]) != (source["head_sha"], source["base_sha"])
    ):
        return facts, "stale", "pr_input_moved"
    if target == "candidate" and (pr["state"] != "open" or pr["merged"] or pr["mergeable"] is not True):
        return facts, "unavailable", "no_ready_test_merge"
    if target == "merged" and not pr["merged"]:
        return facts, "unavailable", "pr_has_not_merged"
    sha = pr["merge_commit_sha"]
    if not isinstance(sha, str) or not github.SHA.fullmatch(sha):
        return facts, "unavailable", "missing_target_commit"
    return facts, None, None


def measure(api, cfg, source, target, entries, result):
    observed, outcome, reason = observe_target(api, cfg, source, target)
    result["observed_pr"] = observed
    if outcome:
        return outcome, reason
    commit_sha = observed["merge_commit_sha"]
    result["commit"] = commit_sha
    git = api.repo("/git/commits/" + commit_sha)
    if git["sha"] != commit_sha:
        return "unavailable", "remote_commit_identity_mismatch"
    parents = [p["sha"] for p in git["parents"]]
    if not all(isinstance(p, str) and github.SHA.fullmatch(p) for p in parents):
        return "unavailable", "invalid_parent_ids"
    tree = git["tree"]["sha"]
    if not isinstance(tree, str) or not github.SHA.fullmatch(tree):
        return "unavailable", "invalid_tree_id"
    exact = parents == [source["base_sha"], source["head_sha"]]
    result.update(tree=tree, parents=parents, exact_base_head_parents=exact)
    if target == "candidate" and not exact:
        return "stale", "candidate_parents_differ"
    result["construction"] = (
        "two-parent test merge observed through GitHub PR"
        if target == "candidate"
        else "GitHub reported merge result; integration strategy not inferred"
    )
    equivalent = True
    for path, entry in sorted(entries.items()):
        remote = github.file_digest(api, commit_sha, path)
        result["files"][path] = {"archived": entry, "observed": remote}
        if remote != entry:
            equivalent = False
    # Re-read after fetching fixed bytes. This is an as-observed receipt, not a merge lock.
    final, outcome, reason = observe_target(api, cfg, source, target)
    if outcome or (final["merge_commit_sha"], final["merged"]) != (
        observed["merge_commit_sha"],
        observed["merged"],
    ):
        result["final_pr"] = final
        return "stale", reason or "target_changed_during_comparison"
    return ("equivalent", "all_manifest_files_match") if equivalent else ("different", "file_bytes_differ")


def compare(state, report_id, target, api=None, *, cfg=None):
    if target not in ("candidate", "merged"):
        raise Error("invalid_target", "Expected candidate or merged.")
    cfg = cfg or github.config(state)
    api = api or github.AppAPI(cfg, allow_checks_write=False)
    with store.transaction(state) as (db, meta):
        github.active_project(db, cfg, meta)
        ctx = operator_context(db, meta, cfg["project"], cfg.get("actor"))
        source, entries, subject = read_subject(ctx, report_id)
        if source["repository_id"] != cfg["repo_id"] or source["installation"] != cfg["installation"]:
            raise Error("github_scope", "Bound source differs from configured installation.", 403)
        generation = ctx.generation
    result = {
        **subject,
        "target": target,
        "repository_id": source["repository_id"],
        "pr": source["pr"]["number"],
        "approved_head": source["head_sha"],
        "approved_base": source["base_sha"],
        "required_file_count": len(entries),
        "files": {},
        "method": "github-frozen-content-comparison/v1",
        "scope": "SHA-256 and length of archived manifest files",
        "limitations": "No code build, scientific recheck, adoption or merge. Conditional on observed PR state.",
    }
    try:
        outcome, reason = measure(api, cfg, source, target, entries, result)
    except (Error, KeyError, ValueError, TypeError, OSError) as exc:
        outcome, reason = "unavailable", getattr(exc, "code", "invalid_remote_response")
    result.update(outcome=outcome, reason=reason, generation=generation)
    fingerprint = digest(canonical(result))
    with store.transaction(state) as (db, meta):
        github.active_project(db, cfg, meta)
        ctx = operator_context(db, meta, cfg["project"], cfg.get("actor"))
        if ctx.generation != generation:
            raise Error("stale_generation", "Instance generation changed during comparison.", 409)
        read_subject(ctx, report_id)  # access and erasure may have changed during network reads
        old = db.execute(
            "SELECT id FROM records WHERE project=? AND kind='github_comparison' "
            "AND json_extract(data,'$.fingerprint')=?",
            (cfg["project"], fingerprint),
        ).fetchone()
        if old:
            return ctx.get("github_comparison", old["id"])
        receipt = ctx.put("github_comparison", {**result, "fingerprint": fingerprint})
        ctx.audit(
            "github-compare", receipt["id"], {"report": report_id, "target": target, "outcome": outcome}
        )
        return receipt
