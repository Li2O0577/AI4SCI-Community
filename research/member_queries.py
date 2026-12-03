"""Participant reads scoped to the exact execution principal and responsible owner."""
from . import github, integration, verification
from .member_feedback import owned_claim
from .store import Error
from .workflow import integer, invalid, string


def attempts(ctx, body):
    filters = set() if ctx.agent else {"revision", "active", "after_review"}
    if set(body) - ({"attempt", "limit", "cursor"} | filters) or ("attempt" in body and len(body) > 1):
        invalid("Supply an attempt ID, or use limit and cursor to page this principal's attempts")
    limit = integer(body, "limit", 25, 1, 100)
    scope = "r.kind='attempt' AND r.project=? AND r.actor=? AND r.owner=?"
    params = [ctx.project, ctx.actor, ctx.owner]
    if "attempt" in body:
        scope += " AND r.id=?"
        params.append(string(body, "attempt", 128))
    joined = " FROM records r LEFT JOIN workflow_attempts a ON a.id=r.id AND a.project=r.project"
    if "revision" in body:
        scope += " AND json_extract(r.data,'$.revision')=?"
        params.append(string(body, "revision", 128))
    if "active" in body:
        if type(body["active"]) is not bool:
            invalid("active must be a boolean")
        if body["active"]:
            scope += " AND a.status IN ('running','blocked') AND a.generation=? AND a.expires_at>?"
            params.extend((ctx.generation, ctx.now))
    if "after_review" in body:
        review = ctx.get("review", string(body, "after_review", 128))
        owned_claim(ctx, review["data"]["claim"])
        scope += " AND r.rowid>(SELECT rowid FROM records WHERE id=?)"
        params.append(review["id"])
    if "cursor" in body:
        cursor = ctx.db.execute("SELECT r.rowid" + joined + " WHERE " + scope + " AND r.id=?",
                                (*params, string(body, "cursor", 128))).fetchone()
        if not cursor:
            invalid("Unknown cursor for this principal's attempts")
        scope += " AND r.rowid<?"
        params.append(cursor[0])
    rows = ctx.db.execute(
        "SELECT r.id, r.created, a.status, a.reason, a.expires_at, a.generation" + joined + " WHERE " + scope +
        " ORDER BY r.rowid DESC LIMIT ?", (*params, limit + 1)).fetchall()
    if "attempt" in body and not rows:
        raise Error("not_found", "No matching attempt for this execution identity.", 404)
    items = []
    for row in rows[:limit]:
        attempt = ctx.get("attempt", row["id"])
        data = attempt["data"]
        status = row["status"]
        if status is None:
            status = "completed" if data.get("executor_kind") == "manual" else "unknown"
        if status in ("running", "blocked") and (
                row["generation"] != ctx.generation or row["expires_at"] <= ctx.now):
            status = "expired"
        claims = [r[0] for r in ctx.db.execute(
            "SELECT id FROM records WHERE project=? AND actor=? AND owner=? AND kind='claim' "
            "AND json_extract(data,'$.attempt')=? ORDER BY rowid DESC LIMIT 11",
            (ctx.project, ctx.actor, ctx.owner, row["id"]))]
        items.append({"attempt": row["id"], "revision": data["revision"], "status": status,
                      "reason": row["reason"] or "", "expires_at": row["expires_at"],
                      "input_digest": data["input_digest"], "started_at": row["created"],
                      "claims": claims[:10], "more_claims": len(claims) > 10,
                      **integration.attempt_advisory(ctx, attempt)})
        if not ctx.agent:
            revision = ctx.get("revision", data["revision"])
            items[-1]["title"] = revision["data"]["title"]
            items[-1]["kind"] = revision["data"]["kind"]
            items[-1]["research_pr"] = bool(revision["data"].get("contract", {}).get("github"))
            if status in ("running", "blocked"):
                keys = ("revision", "slot", "epoch", "generation", "input_snapshot", "input_digest")
                items[-1]["ticket"] = {**{key:data[key] for key in keys}, "attempt":row["id"],
                                       "expires_at":row["expires_at"]}
    return {"attempts": items, "next_cursor": items[-1]["attempt"] if len(rows) > limit else None}


def result(ctx, body):
    if set(body) != {"claim"}:
        invalid("Specify the submitted claim ID")
    identifier = string(body, "claim", 128)
    claim = owned_claim(ctx, identifier)
    data = claim["data"]
    report = verification._reviewable_report(ctx, identifier)
    review = verification._latest(ctx, "review", identifier)
    state = integration.current_state(ctx, claim)
    revision = ctx.get("revision", data["revision"])
    source_id = revision["data"].get("source")
    binding = github.binding_status(ctx, ctx.get("source", source_id)) if source_id else None
    effect = None
    if report and github.has_ledger(ctx.db):
        observed = ctx.db.execute("SELECT report,head,state,remote_id,reason FROM auth.github_effects "
                                  "WHERE project=? AND claim=? AND report=?",
                                  (ctx.project, identifier, report["id"])).fetchone()
        effect = dict(observed) if observed else None
    return {"claim": identifier, "attempt": data["attempt"], "revision": data["revision"],
            "manifest": data["manifest"],
            "verification": {"report": report["id"] if report else None,
                             "outcome": report["data"]["aggregate_outcome"] if report else "unchecked",
                             "provenance": report["data"].get("provenance") if report else None},
            "review": {"review": review["id"] if review else None,
                       "verdict": review["data"]["verdict"] if review else None,
                       "report": review["data"]["report"] if review else None},
            "adoption": {"decision": state["decision"], "status": state["adoption"],
                         "needs_review": state["needs_review"]},
            "github": {"binding": binding, "check_projection": effect}}
