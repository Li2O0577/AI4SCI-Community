"""Describe the work submitted separately from its verification or adoption."""
from .store import Error


def kind_for(data, revision_kind):
    """Older records inherit the type of their frozen task."""
    return data.get("contribution_kind", "synthesis" if revision_kind == "synthesis" else "counterexample")


def declared_kind(body, revision_kind):
    if revision_kind == "research":
        kind = body.get("contribution_kind", "research")
        if not isinstance(kind, str) or not kind.strip() or len(kind) > 80:
            raise Error("invalid_workflow_input", "Supply a short contribution label", 422)
        return {"contribution_kind":kind}
    if "contribution_kind" not in body:
        return {}
    kind = body["contribution_kind"]
    allowed = ("proof", "reproduction", "synthesis") if revision_kind == "synthesis" else ("reproduction", "counterexample")
    if kind not in allowed:
        raise Error("invalid_workflow_input",
                    "Select a contribution type supported by this fixed task: " + ", ".join(allowed), 422)
    return {"contribution_kind": kind}


def ledger(ctx):
    """Add attribution labels outside the byte-pinned synthesis checker module."""
    from . import integration
    result = integration.ledger(ctx)
    types = dict(ctx.db.execute(
        "SELECT id,json_extract(data,'$.contribution_kind') FROM records WHERE project=? AND kind='contribution'",
        (ctx.project,)))
    for entry in result["entries"]:
        if entry["kind"] == "contribution":
            declared = types[entry["subject"]]
            entry["contribution_kind"] = declared or ("synthesis" if entry["role"] == "synthesis" else "counterexample")
    return result
