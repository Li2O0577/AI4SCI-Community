"""Admin-only candidate discovery and transient previews for the single topic writer."""
import json

from . import topics
from .store import Error


# Project the catalogue in SQLite. Search only the same descriptive fields we show.
# Do not select r.data or JSON file values into a candidate or search response.
CATALOGUE = """
WITH manifest_claims AS MATERIALIZED (
    SELECT json_extract(data,'$.manifest') AS manifest, id
    FROM records WHERE project=:project AND kind='claim' AND (:kind='' OR :kind='manifest')
), subjects AS (
    SELECT r.rowid AS position, r.id, r.kind, r.created, r.data,
           COALESCE(json_extract(r.data,'$.claim'), m.id) AS claim_id,
           json_extract(r.data,'$.revision') AS revision_id
    FROM records r LEFT JOIN manifest_claims m ON r.kind='manifest' AND m.manifest=r.id
    WHERE r.project=:project AND r.kind IN (SELECT value FROM json_each(:kinds))
      AND (:kind='' OR r.kind=:kind)
), cards AS (
    SELECT s.*, substr(CASE s.kind
        WHEN 'revision' THEN json_extract(s.data,'$.title')
        WHEN 'research_plan' THEN '研究路线 · ' || json_extract(s.data,'$.changed')
        WHEN 'problem_integration' THEN json_extract(s.data,'$.summary')
        WHEN 'discussion' THEN json_extract(s.data,'$.title')
        WHEN 'claim' THEN json_extract(s.data,'$.statement')
        WHEN 'github_submission' THEN '科研 PR #' || json_extract(s.data,'$.pr') || ' · ' || json_extract(s.data,'$.head')
        WHEN 'github_merge_receipt' THEN '科研 PR 合入 #' || json_extract(s.data,'$.pr') || ' · ' || json_extract(s.data,'$.merge_sha')
        WHEN 'manifest' THEN '证据清单'
        WHEN 'report' THEN json_extract(s.data,'$.aggregate_outcome') || ' · ' || json_extract(s.data,'$.method')
        WHEN 'review' THEN json_extract(s.data,'$.verdict') || ' · ' || json_extract(s.data,'$.rationale')
        WHEN 'decision' THEN json_extract(s.data,'$.decision') || ' · ' || json_extract(s.data,'$.rationale')
        ELSE coalesce(json_extract(s.data,'$.reason'),json_extract(s.data,'$.contribution_kind'),
                      json_extract(s.data,'$.status'), json_extract(s.data,'$.kind'),s.kind)
        END,1,240) AS label,
        substr(coalesce(json_extract(rev.data,'$.title'),''),1,160) AS task_title,
        substr(coalesce(json_extract(c.data,'$.statement'),''),1,240) AS claim_statement
    FROM subjects s
    LEFT JOIN records rev ON rev.project=:project AND rev.kind='revision' AND rev.id=s.revision_id
    LEFT JOIN records c ON c.project=:project AND c.kind='claim' AND c.id=s.claim_id
)
SELECT id,kind,created,label,task_title,claim_statement,revision_id,claim_id,
       json_extract(data,'$.manifest') AS manifest_id, json_extract(data,'$.report') AS report_id,
       json_extract(data,'$.review') AS review_id, json_extract(data,'$.attempt') AS attempt_id
FROM cards
WHERE position < :before AND (:query='' OR id=:query OR
      instr(lower(label||' '||task_title||' '||claim_statement),lower(:query))>0)
ORDER BY position DESC LIMIT :count
"""


def candidates(ctx, body):
    if set(body) - {"kind", "cursor", "limit", "query"}:
        topics.invalid("Use kind, query, limit and cursor to find publication candidates.")
    kind, limit, query = body.get("kind", ""), body.get("limit", 25), body.get("query", "")
    if not isinstance(kind, str) or (kind and kind not in topics.RELEASABLE):
        topics.invalid("Unknown publication candidate kind.")
    if type(limit) is not int or not 1 <= limit <= 100 or not isinstance(query, str) or len(query) > 256:
        topics.invalid("Supply a limit of 1..100 and a search phrase of up to 256 characters.")
    before = 2**63 - 1
    if "cursor" in body:
        cursor = body["cursor"]
        if not isinstance(cursor, str) or not topics.ID.fullmatch(cursor):
            topics.invalid("Invalid candidate cursor.")
        row = ctx.db.execute("SELECT rowid,kind FROM records WHERE project=? AND id=?",
                             (ctx.project, cursor)).fetchone()
        if not row or row["kind"] not in topics.RELEASABLE or (kind and kind != row["kind"]):
            topics.invalid("Invalid candidate cursor.")
        before = row["rowid"]
    rows = ctx.db.execute(CATALOGUE, {"kind":kind, "kinds":json.dumps(sorted(topics.RELEASABLE)),
        "project":ctx.project, "before":before, "query":query.strip(), "count":limit + 1}).fetchall()
    items = []
    for row in rows[:limit]:
        links = {name: row[name + "_id"] for name in ("revision","claim","manifest","report","review","attempt")
                 if row[name + "_id"] and topics.ID.fullmatch(str(row[name + "_id"]))}
        item = {"id":row["id"], "kind":row["kind"], "created":row["created"], "label":row["label"] or row["kind"],
                "detail":" · ".join(filter(None, (row["task_title"], row["claim_statement"]))), "links":links}
        if row["kind"] == "manifest":
            item["files"] = topics.file_metadata(ctx, row["id"])
        items.append(item)
    return {"items":items, "next_cursor":items[-1]["id"] if len(rows) > limit else None}


def grants(ctx, settings):
    if not topics.active(settings, ctx.generation):
        return set(), set()
    allowed = settings["files"]
    withdrawn = {r[0] for r in ctx.db.execute("""SELECT manifest FROM auth.tombstones
        WHERE project=? AND manifest IN (SELECT value FROM json_each(?))""",
        (ctx.project, json.dumps(list(allowed))))}
    files = {(manifest, name) for manifest, names in allowed.items() if manifest not in withdrawn for name in names}
    return set(settings["records"]), files


def delta(old, new):
    return {"added": sorted(new - old), "kept": sorted(new & old), "removed": sorted(old - new)}


def reachability_warnings(ctx, draft, selected_files):
    # Publication.result requires both the claim and its revision. Approval of a
    # report or file alone is retained but does not give a visitor a route to it.
    rows = ctx.db.execute("""SELECT id,kind,json_extract(data,'$.revision') AS revision,
        json_extract(data,'$.claim') AS claim,json_extract(data,'$.manifest') AS manifest
        FROM records WHERE project=? AND id IN (SELECT value FROM json_each(?))""",
        (ctx.project, json.dumps(draft["records"]))).fetchall()
    revisions = {r["id"] for r in rows if r["kind"] == "revision"}
    claims = {r["id"]: r["manifest"] for r in rows if r["kind"] == "claim" and r["revision"] in revisions}
    inaccessible = sum(1 for r in rows if (r["kind"] == "claim" and r["id"] not in claims) or
                       (r["kind"] in ("report", "review", "decision", "contribution", "github_submission", "github_merge_receipt") and r["claim"] not in claims))
    warnings = []
    if inaccessible:
        warnings.append(f"{inaccessible} 项已选择的成果或关联记录缺少已公开的任务或成果，访客无法查看。")
    visible_manifests = set(claims.values())
    missing_files = sum(1 for manifest, _ in selected_files if manifest not in visible_manifests)
    if missing_files:
        warnings.append(f"{missing_files} 个已选择文件缺少已公开的成果入口，访客无法查看。")
    return warnings


def preview(ctx, body, prior, old):
    if "settings" not in body or set(body) - {"settings", "section", "id"}:
        topics.invalid("Supply settings and optionally a task or result page to preview.")
    section = body.get("section", "home")
    identifier = body.get("id")
    if section == "home":
        if "id" in body:
            topics.invalid("Home preview does not take a record ID.")
    elif section not in ("tasks", "results") or not isinstance(identifier, str) or not topics.ID.fullmatch(identifier):
        topics.invalid("Select home, or a tasks/results page with its record ID.")
    ctx.db.execute("PRAGMA query_only=ON")
    draft = topics.validate(ctx, body["settings"], prior, old)
    old_records, old_files = grants(ctx, old)
    new_records, new_files = grants(ctx, draft)
    file_changes = {kind:[{"manifest":key, "name":name} for key,name in pairs]
                    for kind,pairs in delta(old_files, new_files).items()}
    projection = None
    warnings = []
    if topics.active(draft, ctx.generation):
        warnings = reachability_warnings(ctx, draft, new_files)
        try:
            meta = {"generation": ctx.generation, "instance": ctx.instance, "community": ctx.community}
            projection = topics.project_view(ctx.db, meta, ctx.project, draft, section, identifier)
        except Error as exc:
            if exc.code != "not_found" or exc.status != 404:
                raise
            warnings.append("所选页面的任务或成果尚未获准公开。")
    return {"visible": projection is not None, "projection": projection, "warnings": warnings,
            "diff": {"records": delta(old_records, new_records), "files": file_changes}}
