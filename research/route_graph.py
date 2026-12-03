"""Read-only relationships for the research map, using each task's fixed revision."""
import json


def relationships(nodes, revisions, claims, material_titles):
    """Both subject tables and individual material references are prefiltered by the caller."""
    by_revision = {node["revision"]: key for key, node in nodes.items() if node.get("revision")}
    science, materials = [], []
    for revision, target in by_revision.items():
        required, inputs = revisions.get(revision, ([], []))
        for identifier in required:
            if identifier in claims:
                source, title = claims[identifier]
                science.append({"source": by_revision.get(source), "target": target,
                                "claim": identifier, "title": title[:180]})
        for ref in inputs:
            source = ref["revision"]
            if source in material_titles:
                materials.append({"source": by_revision.get(source), "target": target,
                                  "revision": source, "title": material_titles[source]})
    return {"scientific_links": science, "material_links": materials}


def project_links(ctx, nodes):
    ids = [node["revision"] for node in nodes.values() if node.get("revision")]
    rows = ctx.db.execute(
        "SELECT id,json_extract(data,'$.required_claims'),json_extract(data,'$.input_manifests') "
        "FROM records WHERE project=? AND kind='revision' AND id IN (SELECT value FROM json_each(?))",
        (ctx.project, json.dumps(ids)))
    revisions = {r[0]: (json.loads(r[1] or "[]"), json.loads(r[2] or "[]")) for r in rows}
    required = {claim for claims, _ in revisions.values() for claim in claims}
    rows = ctx.db.execute("SELECT id,json_extract(data,'$.revision'),substr(json_extract(data,'$.statement'),1,180) "
                          "FROM records WHERE project=? AND kind='claim' AND id IN (SELECT value FROM json_each(?))",
                          (ctx.project, json.dumps(sorted(required))))
    claims = {r[0]: (r[1], r[2]) for r in rows}
    sources = {ref["revision"] for _, inputs in revisions.values() for ref in inputs}
    titles = dict(ctx.db.execute("SELECT id,json_extract(data,'$.title') FROM records WHERE project=? "
                                 "AND kind='revision' AND id IN (SELECT value FROM json_each(?))",
                                 (ctx.project, json.dumps(sorted(sources)))))
    return relationships(nodes, revisions, claims, titles)
