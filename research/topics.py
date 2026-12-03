"""Explicit, version-pinned public projections. All other project data stays on the bearer API."""
import json
import re

from . import evidence_budget, github, integration, store, workflow

READS = {"topic-configuration", "topic-candidates", "topic-preview"}
ACTIONS = {action: ("admin",) for action in READS | {"topic-configure"}}
SCHEMA = ""
CONFIG = "topic_configuration"
PROFILE = ("name", "summary", "goal", "roadmap", "maintainers", "participation", "scope", "demo", "visibility", "theme")
RELEASABLE = {"revision", "claim", "manifest", "attempt", "attempt_event", "report", "review", "decision",
              "contribution", "source", "github_comparison", "github_submission", "github_merge_receipt", "impact", "reassessment", "objection_resolution",
              "task_state","research_plan","problem_integration","discussion"}
ID = re.compile(r"[a-f0-9]{32}\Z")


def invalid(message):
    raise store.Error("invalid_topic_configuration", message, 422)


def unavailable():
    raise store.Error("not_found", "Public resource unavailable.", 404)


def bounded_text(value, limit):
    return isinstance(value, str) and 0 < len(value.strip()) <= limit and len(value) <= limit


def text_list(value, limit):
    return isinstance(value, list) and 0 < len(value) <= 24 and all(bounded_text(x, limit) for x in value)


def latest(db, project):
    return db.execute("SELECT id,data FROM records WHERE project=? AND kind=? ORDER BY rowid DESC LIMIT 1",
                      (project, CONFIG)).fetchone()


def active(settings, generation):
    return bool(settings and settings["visibility"] == "public" and settings["generation"] == generation)


def handle(ctx, action, body):
    from . import publication_editor
    if action == "topic-candidates":
        return publication_editor.candidates(ctx, body)
    prior = latest(ctx.db, ctx.project)
    settings = json.loads(prior["data"]) if prior else None
    if action == "topic-configuration":
        return {"configuration": prior["id"] if prior else None, "settings": settings,
                "active": active(settings, ctx.generation),
                "requires_reauthorization": bool(settings and settings["generation"] != ctx.generation)}
    if action == "topic-preview":
        return publication_editor.preview(ctx, body, prior, settings)
    draft = validate(ctx, body, prior, settings)
    return {"configuration": ctx.put(CONFIG, draft)["id"]}


def validate(ctx, body, prior, previous_settings):
    if not isinstance(body, dict):
        invalid("Supply the complete proposed configuration.")
    # Read-only drafts must meet the same outer record-size limit as topic-configure.
    if len(store.canonical(body)) > 32768:
        raise store.Error("metadata_too_large", "Request metadata exceeds 32768 canonical UTF-8 JSON bytes", 413)
    if set(body) - {*PROFILE, "records", "files", "previous", "credits"} or "previous" not in body:
        invalid("Specify the documented publication fields and the expected previous configuration.")
    if body["previous"] != (prior["id"] if prior else None):
        raise store.Error("topic_head_changed", "Review the current configuration before replacing it.", 409)
    for field, limit in (("name",120), ("summary",1500), ("goal",3000), ("scope",1000)):
        if not bounded_text(body.get(field), limit):
            invalid(f"Invalid {field}.")
    if (body.get("visibility") not in ("public","private") or type(body.get("demo")) is not bool
            or not text_list(body.get("roadmap"), 1000) or not text_list(body.get("maintainers"), 120)):
        invalid("Supply visibility, demo, roadmap and maintainers.")
    if body.get("theme", "forest") not in ("forest", "ocean", "plum"):
        invalid("Choose a supported visual theme.")
    guide = body.get("participation")
    if (not isinstance(guide, dict) or set(guide) != {"version","steps"}
            or not bounded_text(guide["version"], 64) or not text_list(guide["steps"], 2000)):
        invalid("Supply a versioned participation guide.")
    ids = body.get("records")
    if (not isinstance(ids, list) or len(ids) > 256 or any(not isinstance(i, str) or not ID.fullmatch(i) for i in ids)
            or len(ids) != len(set(ids))):
        invalid("Select at most 256 distinct immutable record IDs.")
    types = {r["id"]: r["kind"] for r in ctx.db.execute(
        "SELECT id,kind FROM records WHERE project=? AND id IN (SELECT value FROM json_each(?))",
        (ctx.project, json.dumps(ids)))}
    if len(types) != len(ids) or set(types.values()) - RELEASABLE:
        invalid("Every approved record must be a releasable record in this project.")
    files = body.get("files")
    if not isinstance(files, dict):
        invalid("Specify explicit file grants, using an empty object for none.")
    for manifest, names in files.items():
        if (types.get(manifest) != "manifest" or not isinstance(names,list) or len(names) > 128
                or any(not bounded_text(n,256) for n in names) or len(set(names)) != len(names)):
            invalid("Specify selected manifests and distinct member file names.")
        actual = {item["name"] for item in file_metadata(ctx, manifest)}
        # Taking a topic off-line must still work after an approved file was erased.
        # Never introduce a new missing file grant, or activate any such grant again.
        if body["visibility"] == "private" and previous_settings:
            actual.update(previous_settings["files"].get(manifest, []))
        if set(names) - actual:
            invalid("Unrecognized or withdrawn evidence file.")
    credits = body.get("credits", {})
    if (not isinstance(credits, dict) or len(credits) > 256 or
            any(not store.NAME.fullmatch(actor) or not bounded_text(alias,120) for actor,alias in credits.items())):
        invalid("credits maps project actor identifiers to approved display names.")
    return {**body, "credits": credits, "generation": ctx.generation}


def file_metadata(ctx, manifest):
    rows = ctx.db.execute("""SELECT f.key AS name, json_extract(f.value,'$.size') AS size,
        json_extract(f.value,'$.sha256') AS sha256 FROM records r, json_each(r.data,'$.files') f
        WHERE r.project=? AND r.kind='manifest' AND r.id=? AND NOT EXISTS (
            SELECT 1 FROM auth.tombstones t WHERE t.project=r.project AND t.manifest=r.id)
        ORDER BY f.key""", (ctx.project, manifest))
    return [dict(row) for row in rows]


def public_profile(project, settings):
    return {"project": project, **{key: settings[key] for key in PROFILE if key in settings}}


def directory(db, generation):
    rows = db.execute("""SELECT r.project,r.data FROM records r WHERE r.kind=? AND r.rowid=(
        SELECT max(v.rowid) FROM records v WHERE v.project=r.project AND v.kind=r.kind) ORDER BY r.project""", (CONFIG,))
    topics = []
    for row in rows:
        profile = json.loads(row["data"])
        if active(profile, generation):
            topics.append({"project":row["project"], **{k:profile[k] for k in ("name","summary","demo","visibility")}})
    return {"topics": topics}


class Publication:
    """Allowlist both ends of each navigable edge before emitting it."""
    def __init__(self, ctx, settings):
        self.ctx = ctx
        self.settings = settings
        # File contents are loaded separately, only for the requested result page.
        rows = ctx.db.execute("""SELECT id,kind,actor,owner,created,CASE
            WHEN kind='manifest' THEN '{}'
            WHEN kind='claim' THEN json_remove(data,'$.self_check')
            ELSE data END AS data FROM records WHERE project=? AND id IN (SELECT value FROM json_each(?))
            ORDER BY rowid""", (ctx.project, json.dumps(settings["records"])))
        self.rows = {row["id"]: {**dict(row), "data": json.loads(row["data"])} for row in rows}
        self.available_budget = evidence_budget.usage(ctx)["available"]

    def get(self, identifier, kind):
        row = self.rows.get(identifier)
        return row if row and row["kind"] == kind else None

    def visible_claim(self, identifier):
        row = self.get(identifier, "claim")
        return row if row and self.get(row["data"]["revision"], "revision") else None

    def related(self, kind, field, identifier):
        return [r for r in self.rows.values() if r["kind"] == kind and r["data"].get(field) == identifier]

    def published_stage(self, revision):
        claims = self.related("claim","revision",revision["id"])
        if not claims:
            for attempt in self.related("attempt","revision",revision["id"]):
                row = self.ctx.db.execute("SELECT status FROM workflow_attempts WHERE project=? AND id=? "
                                          "AND generation=? AND expires_at>?",
                                          (self.ctx.project,attempt["id"],self.ctx.generation,self.ctx.now)).fetchone()
                if row and row["status"] in ("running","blocked"):
                    return row["status"]
            return "published"
        claim = claims[-1]
        decisions = self.related("decision","claim",claim["id"])
        if decisions:
            state = integration.current_state(self.ctx,claim)
            if not self.get(state["decision"],"decision"):
                return "not_published"
            if state["adoption"] == "adopted" and self.related("github_submission","claim",claim["id"]):
                receipts = self.related("github_merge_receipt","claim",claim["id"])
                return "merged" if receipts and receipts[-1]["data"]["result"]=="materials_matched" else "awaiting_merge_observation"
            return state["adoption"]
        reviews = self.related("review","claim",claim["id"])
        if reviews:
            return reviews[-1]["data"]["verdict"]
        reports = self.related("report","claim",claim["id"])
        if reports:
            return "awaiting_review" if reports[-1]["data"]["aggregate_outcome"] in ("pass","format_only") else "check_attention"
        return "awaiting_validation" if revision["data"].get("contract",{}).get("checks") else "submitted"

    def overview(self, revision):
        data = revision["data"]
        availability = workflow.claimability(self.ctx, revision, available_budget=self.available_budget)
        reasons = []
        for item in availability["reasons"]:
            reason = {"code": item["code"]}
            if self.visible_claim(item.get("claim")):
                reason["claim"] = item["claim"]
                proofs = item.get("cause_records", [])
                if (self.visible_claim(item.get("source_claim")) and proofs
                        and all(key in self.rows for key in proofs)):
                    reason.update(cause=item["cause"], source_claim=item["source_claim"])
            current = item.get("current_revision")
            if self.get(current, "revision"):
                reason["current_revision"] = current
            reasons.append(reason)
        return {"id": revision["id"], "created": revision["created"],
                **{k:data[k] for k in ("title","task","kind","digest")},
                "published_stage": self.published_stage(revision),
                "coordination": workflow.task_state(self.ctx, revision["id"])["state"],
                "claimability": {"claimable":availability["claimable"], "available_slots":availability["available_slots"],
                                 "reasons": reasons}}

    def contributions(self, claim):
        from .contributions import kind_for

        d = claim["data"]
        credits = []
        for record in self.rows.values():
            if record["data"].get("claim") != claim["id"] or record["kind"] not in ("review", "contribution"):
                continue
            if record["kind"] == "review":
                category = "review"
            else:
                category = kind_for(record["data"], d["kind"])
            row = {"id":record["id"], "kind":category, "label":category, "created":record["created"],
                   "claim":claim["id"]}
            for field, original in (("author", record["actor"]), ("owner", record["owner"])):
                alias = self.settings["credits"].get(original)
                if alias:
                    row[field] = alias
            credits.append(row)
        return credits

    def task(self, identifier):
        revision = self.get(identifier,"revision")
        if not revision:
            unavailable()
        data = revision["data"]
        dependencies = []
        for key in data["required_claims"]:
            claim = self.visible_claim(key)
            dependencies.append({"claim":key,"label":claim["data"]["statement"]} if claim else {"label":"未公开的必要前提"})
        inputs = []
        if data.get("parameters"):
            inputs.append({"label":store.canonical(data["parameters"]).decode()})
        for ref in data.get("input_manifests", []):
            if self.get(ref["manifest"],"manifest") and self.get(ref["revision"],"revision"):
                link = {"manifest":ref["manifest"],"revision":ref["revision"],"label":"固定上游材料"}
                linked = next((c for c in self.related("claim", "manifest", ref["manifest"])
                               if self.visible_claim(c["id"])), None)
                if linked:
                    link["claim"] = linked["id"]
                inputs.append(link)
            else:
                inputs.append({"label":"未公开的输入材料"})
        attempts = []
        for row in self.related("attempt","revision",identifier):
            lease = self.ctx.db.execute("SELECT status,generation,expires_at FROM workflow_attempts WHERE project=? AND id=?",
                                        (self.ctx.project,row["id"])).fetchone()
            status = lease["status"] if lease else "manual"
            if lease and status in ("running","blocked") and (lease["generation"] != self.ctx.generation
                                                               or lease["expires_at"] <= self.ctx.now):
                status = "expired"
            item = {"id":row["id"],"created":row["created"],"status":status}
            events = self.related("attempt_event","attempt",row["id"])
            if events and not lease:
                item["status"] = events[-1]["data"]["status"]
            # Reason text only from individually approved immutable events.
            if events and events[-1]["data"]["status"] == item["status"] and events[-1]["data"].get("reason"):
                item["reason"] = events[-1]["data"]["reason"]
            attempts.append(item)
        results, contributions = [], []
        for claim in self.related("claim","revision",identifier):
            cd = claim["data"]
            summary = {"id":claim["id"], "statement":cd["statement"], "kind":cd["kind"],
                       "files":self.approved_files(cd["manifest"])}
            reports = self.related("report","claim",claim["id"])
            reviews = self.related("review","claim",claim["id"])
            if reports:
                latest = reports[-1]["data"]
                summary["outcome"] = latest["aggregate_outcome"]
                unsuccessful = next((c for c in latest["checks"] if c["outcome"] != "pass"),None)
                if unsuccessful:
                    summary["failure_reason"] = unsuccessful.get("reason", unsuccessful["outcome"])
            if reviews:
                summary.update({k:reviews[-1]["data"][k] for k in ("verdict","rationale")})
            results.append(summary)
            contributions.extend(self.contributions(claim))
        return {**self.overview(revision), "statement":data["statement"], "inputs":inputs, "dependencies":dependencies,
                **({"deliverables":data["contract"]["outputs"]} if "contract" in data else {}),
                "outputs":data["required_outputs"], "acceptance":data["acceptance"], "method":data["verification_plan"]["method"],
                "resources":{k:data[k] for k in ("slots","reserve_bytes","lease_seconds")}, "attempts":attempts,
                "results":results, "contributions":contributions}

    def github_status(self, revision, reports):
        src = self.get(revision["data"].get("source"),"source")
        if not src or src["data"].get("kind") != "github_pr_snapshot":
            return {"connected":False,"merge":"unknown","sync":"unknown"}
        source = src["data"]
        observed = github.binding_status(self.ctx, src)
        status = {"connected":True, "merge":"unknown", "sync":"unknown", "head":source["head_sha"],
                  "freshness":observed["freshness"], "as_of":observed["as_of"]}
        if observed["freshness"] == "current" and type(observed["merged"]) is bool:
            status["merge"] = "merged" if observed["merged"] else "not_merged"
        if reports and github.has_ledger(self.ctx.db):
            effect = self.ctx.db.execute(
                "SELECT state FROM auth.github_effects WHERE project=? AND source=? AND head=? "
                "AND report IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC LIMIT 1",
                (self.ctx.project, src["id"], source["head_sha"], json.dumps([r["id"] for r in reports]))).fetchone()
            if effect:
                status["sync"] = effect["state"]
        return status

    def pr_observations(self, claim):
        """Immutable, opt-in observations; current remote state is not part of a publication grant."""
        result = []
        for row in self.rows.values():
            data = row["data"]
            if data.get("claim") != claim["id"]:
                continue
            if row["kind"] == "github_submission" and data["revision"] == claim["data"]["revision"]:
                result.append({"kind": row["kind"], "id": row["id"], "pr": data["pr"],
                               "head": data["head"], "base": data["base"], "observed_at": data["observed_at"],
                               "scope": "submitted_files_at_head"})
            elif row["kind"] == "github_merge_receipt":
                result.append({"kind": row["kind"], "id": row["id"], "pr": data["pr"], "head": data["head"],
                               "base": data["base"], "merge_sha": data["merge_sha"], "comparison": data["result"],
                               "observed_at": row["created"], "scope": "submitted_files_and_merge_parents"})
        return result

    def approved_files(self, manifest):
        if not self.get(manifest,"manifest"):
            return []
        if self.ctx.db.execute("SELECT 1 FROM auth.tombstones WHERE project=? AND manifest=?",
                               (self.ctx.project,manifest)).fetchone():
            return []
        return self.settings["files"].get(manifest, [])

    def result(self, identifier):
        claim = self.visible_claim(identifier)
        if not claim:
            unavailable()
        data = claim["data"]
        revision = self.get(data["revision"],"revision")
        manifest = data["manifest"]
        files = []
        approved = self.approved_files(manifest)
        if approved:
            from . import blobstore
            archived = blobstore.approved_files(self.ctx, manifest, approved)
            for name in approved:
                if name in archived:
                    entry = archived[name]
                    files.append({"name":name, **{k:entry[k] for k in ("size","sha256","text","encoding","base64") if k in entry}})
        machine = []
        for r in self.related("report","claim",identifier):
            d = r["data"]
            machine.append({"id":r["id"], "created":r["created"], "outcome":d["aggregate_outcome"],
                            "method":d["method"], "limitations":d["limitations"], "provenance": d["provenance"],
                            "checks":[{k:c[k] for k in ("outcome","reason","scope") if k in c} for c in d["checks"]]})
        def summaries(kind, keys):
            return [{"id":r["id"], "created":r["created"], **{k:r["data"][k] for k in keys}}
                    for r in self.related(kind,"claim",identifier)]
        reviews = summaries("review",("verdict","rationale","scope","independence_declaration"))
        decisions = summaries("decision", ("decision","rationale","scope"))
        live = integration.current_state(self.ctx, claim)
        # Publishing an old decision never presents it as a still-current adoption.
        adoption = live["adoption"] if self.get(live["decision"],"decision") else "not_published"
        return {"id":identifier, "created":claim["created"], "revision":revision["id"],
                **{k:data[k] for k in ("statement","scope","kind")}, "files":files,
                "machine":machine, "reviews":reviews, "decisions":decisions, "adoption":adoption,
                "github":self.github_status(revision,machine),"pr_observations":self.pr_observations(claim),
                "contributions":self.contributions(claim)}

    def activity(self):
        activity = []
        for row in reversed(self.rows.values()):
            kind, data = row["kind"], row["data"]
            claim = self.visible_claim(row["id"] if kind == "claim" else data.get("claim"))
            if kind == "revision":
                revision = row
            elif claim:
                revision = self.get(claim["data"]["revision"],"revision")
            elif kind == "attempt_event":
                attempt = self.get(data["attempt"],"attempt")
                revision = self.get(attempt["data"]["revision"],"revision") if attempt else None
            else:
                revision = self.get(data.get("revision"),"revision")
            if not revision or kind not in ("revision","claim","review","decision","report","contribution","attempt",
                                            "attempt_event","task_state"):
                continue
            # Even a released review or decision cannot disclose an unpublished claim.
            if kind in ("review","decision","report","contribution") and not claim:
                continue
            event = {"id":row["id"], "kind":kind, "created":row["created"], "revision":revision["id"],
                     "label": revision["data"]["title"]}
            if claim:
                event["claim"] = claim["id"]
            activity.append(event)
        return activity

    def community(self, diagram=False):
        from .community import statuses, subtree
        from .route_graph import relationships
        plans = [r for r in self.rows.values() if r["kind"]=="research_plan"]
        plan = plans[-1] if plans else None
        nodes = {k:n for k,n in (plan["data"]["nodes"].items() if plan else [])
                 if not n.get("revision") or self.get(n["revision"],"revision")}
        graph = [{"key":k,"type":n["type"],"title":n["title"],"parent":n.get("parent") if n.get("parent") in nodes else None,
                  "depends_on":[dep for dep in n.get("depends_on",[]) if dep in nodes]} for k,n in nodes.items()]
        problems = []
        latest = {r["node"]:r for r in statuses(self.ctx)["problems"]} if plan else {}
        for key,live in latest.items():
            if key not in nodes or nodes[key]["type"] != "problem" or not self.get(live.get("integration"),"problem_integration"):
                continue
            event = self.rows[live["integration"]]["data"]
            if not self.get(event["plan"],"research_plan"):
                continue
            if event["plan"] != plan["id"] and subtree(plan["data"]["nodes"], key) != event["fingerprint"]:
                continue
            if all(self.visible_claim(s["claim"]) and self.get(s["decision"],"decision") for s in event["sources"]):
                problem = {"title":nodes[key]["title"],"state":live["state"],"summary":event["summary"],"gaps":event["gaps"]}
                if diagram:
                    problem.update(node=key, sources=[{"claim":s["claim"],"title":self.rows[s["claim"]]["data"]["statement"][:180]}
                                                      for s in event["sources"]])
                problems.append(problem)
        if diagram:
            for card in graph:
                original = nodes[card["key"]]
                if original.get("revision"):
                    card["revision"] = original["revision"]
                    card["stage"] = self.published_stage(self.rows[original["revision"]])
                card["handoffs"] = {key:{"condition":rule["condition"]} for key, rule in original.get("handoffs", {}).items()
                                    if key in nodes}
            revisions, claims, material_titles = {}, {}, {}
            for node in nodes.values():
                if not node.get("revision"):
                    continue
                revision = self.rows[node["revision"]]["data"]
                inputs = [r for r in revision.get("input_manifests", []) if self.get(r["manifest"], "manifest")
                          and self.get(r["revision"], "revision")]
                for ref in inputs:
                    material_titles[ref["revision"]] = self.rows[ref["revision"]]["data"]["title"]
                revisions[node["revision"]] = revision["required_claims"], inputs
                for identifier in revision["required_claims"]:
                    if claim := self.visible_claim(identifier):
                        claims[identifier] = (claim["data"]["revision"], claim["data"]["statement"])
            return {"nodes": graph, "problems": problems, **relationships(nodes, revisions, claims, material_titles)}
        posts = []
        for row in self.rows.values():
            if row["kind"]!="discussion":
                continue
            d=row["data"]
            a=d["anchor"]
            visible = (a["kind"]=="topic" or (a["kind"]=="node" and plan and a["plan"]==plan["id"] and a["id"] in nodes)
                       or (a["kind"]=="claim" and self.visible_claim(a["id"]))
                       or (a["kind"]=="revision" and self.get(a["id"],"revision")))
            if visible:
                posts.append({k:d[k] for k in ("category","title","text")})
        return {"nodes":graph,"problems":problems,"discussions":posts}

    def adopted_results(self):
        results = []
        candidates = {decision["data"]["claim"] for decision in self.rows.values()
                      if decision["kind"] == "decision" and decision["data"]["decision"] == "adopted"}
        for identifier in sorted(candidates):
            claim = self.visible_claim(identifier)
            if not claim:
                continue
            live = integration.current_state(self.ctx, claim)
            decision = self.get(live["decision"], "decision")
            if live["adoption"] == "adopted" and decision:
                aliases = sorted({row["author"] for row in self.contributions(claim) if "author" in row})
                results.append({"id":identifier, "statement":claim["data"]["statement"],
                                "created":decision["created"], "contributors":aliases})
        return sorted(results, key=lambda item: (item["created"], item["id"]), reverse=True)

    def home(self):
        tasks = [self.overview(r) for r in self.rows.values() if r["kind"] == "revision"]
        return {"topic": public_profile(self.ctx.project, self.settings), "community":self.community(), "tasks":tasks, "activity":self.activity(),
                "adopted_results":self.adopted_results(),
                "counts":{"tasks":len(tasks), "results":sum(bool(self.visible_claim(r["id"]))
                          for r in self.rows.values() if r["kind"]=="claim")}}


def project_view(db, meta, project, settings, section, identifier=None):
    if section == "guide":
        return {"topic": public_profile(project, settings)}
    viewer = {"project":project, "actor":"anonymous", "owner":"anonymous", "agent":False, "role":"observer"}
    publication = Publication(store.Context(db, meta, viewer), settings)
    if section == "map":
        return {"topic": public_profile(project, settings), "community": publication.community(diagram=True)}
    if section == "tasks":
        return {"task": publication.task(identifier)}
    if section == "results":
        return {"result": publication.result(identifier)}
    return publication.home()


def read(state, project=None, section=None, identifier=None):
    with store.transaction(state) as (db, meta):
        if project is None:
            return directory(db, meta["generation"])
        db.execute("PRAGMA query_only=ON")
        row = latest(db,project)
        if not row:
            unavailable()
        settings = json.loads(row["data"])
        if not active(settings, meta["generation"]):
            unavailable()
        return project_view(db, meta, project, settings, section, identifier)
