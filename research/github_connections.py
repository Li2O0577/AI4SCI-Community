"""Operator-provisioned GitHub identities and explicit project routes."""
import json
import time
from pathlib import Path

from . import store


def exists(db, table):
    return db.execute("SELECT 1 FROM auth.sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone()


def ensure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS auth.github_profiles(
        instance TEXT, name TEXT, repo TEXT, repo_id INTEGER, installation INTEGER, app_id INTEGER,
        key_file TEXT, secret_file TEXT, revision INTEGER NOT NULL,
        PRIMARY KEY(instance,name), UNIQUE(instance,repo_id,installation))""")
    db.execute("""CREATE TABLE IF NOT EXISTS auth.github_repo_owners(
        instance TEXT, repo_id INTEGER, project TEXT, PRIMARY KEY(instance,repo_id))""")


def legacy(db, meta, project=None):
    if not exists(db, "github_registry"):
        return []
    query = """SELECT project,instance,app AS app_id,repo AS repo_id,installation
               FROM auth.github_registry AS l WHERE instance=? AND EXISTS (SELECT 1 FROM projects WHERE id=l.project)"""
    args = [meta["instance"]]
    if project is not None:
        query += " AND project=?"
        args.append(project)
    if exists(db, "github_repo_owners"):
        query += """ AND NOT EXISTS (SELECT 1 FROM auth.github_repo_owners o
                    WHERE o.instance=l.instance AND o.repo_id=l.repo)"""
    return [dict(r) for r in db.execute(query,args)]


def profiles(db, meta):
    if not exists(db, "github_profiles"):
        return []
    return [dict(r) for r in db.execute(
        """SELECT name,repo,repo_id,installation,app_id,revision FROM auth.github_profiles
           WHERE instance=? ORDER BY name""", (meta["instance"],))]


def profile(state, name, repo, repo_id, installation, app_id, key_file, secret_file, rotate=False):
    from .github import AUTH_TABLE, identity, upgrade_inbox
    store.validate_name(name)
    fields = identity(repo,repo_id,installation,app_id,key_file,secret_file)
    with store.transaction(state) as (db,meta):
        ensure(db)
        db.execute(AUTH_TABLE)
        upgrade_inbox(db)
        args=(meta["instance"],name)
        old=db.execute("SELECT * FROM auth.github_profiles WHERE instance=? AND name=?",args).fetchone()
        if old:
            if any(old[k]!=fields[k] for k in ("repo_id","installation","app_id")):
                raise store.Error("github_profile_identity","Use a separate profile for a different repository or installation.",409)
            if not rotate:
                raise store.Error("github_profile_exists","Use profile --rotate to renew an existing profile.",409)
            db.execute("""UPDATE auth.github_profiles SET repo=?,key_file=?,secret_file=?,revision=revision+1
                       WHERE instance=? AND name=?""",(repo,fields["key_file"],fields["secret_file"],*args))
        else:
            if rotate:
                raise store.Error("github_unknown_profile","Provision the named profile before rotating it.",404)
            if db.execute("SELECT 1 FROM auth.github_profiles WHERE instance=? AND repo_id=? AND installation=?",
                          (meta["instance"],repo_id,installation)).fetchone():
                raise store.Error("github_profile_conflict","Repository installation already has a profile.",409)
            db.execute("INSERT INTO auth.github_profiles VALUES(?,?,?,?,?,?,?,?,1)",(
                *args,repo,repo_id,installation,app_id,fields["key_file"],fields["secret_file"]))
        db.execute("INSERT INTO auth.security_events(project,action,subject,created) VALUES(?,?,?,?)",
                   ("(community)","github-profile-rotate" if rotate else "github-profile-create",name,int(time.time())))
        return next(p for p in profiles(db,meta) if p["name"]==name)


def validate_service(db, meta, config_ref, credential_ref, protocol):
    if protocol!="github-app/v1" or config_ref!=credential_ref or not exists(db,"github_profiles"):
        raise store.Error("github_profile_required","Select the same provisioned GitHub profile for config and identity.",422)
    row=db.execute("SELECT * FROM auth.github_profiles WHERE instance=? AND name=?",
                   (meta["instance"],config_ref)).fetchone()
    if not row:
        raise store.Error("github_unknown_profile","Provision this GitHub profile on the deployment host first.",422)
    return row


def validate_grant(db, meta, project, service_id, config_ref):
    """Run within the grant commit. A repository retains its project even across revocation."""
    row=validate_service(db,meta,config_ref,config_ref,"github-app/v1")
    repo=row["repo_id"]
    prior=db.execute("SELECT project FROM auth.github_repo_owners WHERE instance=? AND repo_id=?",
                     (meta["instance"],repo)).fetchone()
    if ((prior and prior["project"]!=project) or
        any(r["repo_id"]==repo and r["project"]!=project for r in legacy(db,meta))):
        raise store.Error("github_route_conflict","This repository belongs to another project.",409)
    for other in managed(db,meta,project):
        if other["repo_id"]==repo and other["service"]!=service_id:
            raise store.Error("github_route_conflict","Revoke the existing repository service grant first.",409)
    db.execute("INSERT OR IGNORE INTO auth.github_repo_owners VALUES(?,?,?)",(meta["instance"],repo,project))


def managed(db, meta, project):
    if not exists(db,"github_profiles") or not exists(db,"community_service_grants"):
        return []
    from . import service_registry
    routes=[]
    for grant in service_registry.authorized(db, meta, project, kind="github"):
        row=validate_service(db,meta,grant["config_ref"],grant["credential_ref"],grant["protocol"])
        routes.append({**dict(row),"project":project,"service":grant["id"],"actor":grant["actor"],"generation":meta["generation"],
                       "service_revision":grant["service_revision"],"grant_revision":grant["grant_revision"]})
    return routes


def routes(db,meta,project=None):
    projects=[project] if project else [r[0] for r in db.execute("SELECT id FROM projects ORDER BY id")]
    return [row for p in projects for row in managed(db,meta,p)] + legacy(db,meta,project)


def select(state, *, project=None, repo_id=None, installation=None, service=None):
    from . import github
    with store.transaction(state) as (db, meta):
        if repo_id is not None and project is None:
            owner = None
            if exists(db,"github_repo_owners"):
                owner=db.execute("SELECT project FROM auth.github_repo_owners WHERE instance=? AND repo_id=?",
                                 (meta["instance"],repo_id)).fetchone()
            if owner is None and exists(db,"github_registry"):
                owner=db.execute("SELECT project FROM auth.github_registry WHERE instance=? AND repo=?",
                                 (meta["instance"],repo_id)).fetchone()
            if owner is None:
                raise store.Error("github_unconfigured","Unknown repository route.",503)
            project=owner["project"]
        candidates=[r for r in routes(db,meta,project) if (repo_id is None or r["repo_id"]==repo_id)
                    and (installation is None or r["installation"]==installation)
                    and (service is None or r.get("service")==service)]
    if not candidates:
        raise store.Error("github_unconfigured","No active repository route matches the selection.",503)
    if len(candidates)!=1:
        raise store.Error("github_route_required","Select the project and service or repository ID.",409)
    row=candidates[0]
    if row.get("service"):
        return row
    cfg=github.legacy_config(state)
    if any(cfg.get(k)!=v for k,v in row.items()):
        raise store.Error("github_scope","Legacy file differs from its registered identity.",403)
    return cfg


def active(db, meta, cfg):
    rows=routes(db,meta,cfg["project"])
    keys=["project","instance","app_id","repo_id","installation","service"]
    if cfg.get("service"):
        keys.extend(("revision","service_revision","grant_revision","generation"))
    if not any(all(row.get(k)==cfg.get(k) for k in keys) for row in rows):
        raise store.Error("github_scope","Inactive, changed or mismatched GitHub project binding.",403)
    if not db.execute("SELECT 1 FROM projects WHERE id=?",(cfg["project"],)).fetchone():
        raise store.Error("github_scope","Project is inactive.",403)


def admitted(ctx, repo_id=None, installation=None):
    meta={"instance":ctx.instance,"generation":ctx.generation}
    return [r for r in routes(ctx.db,meta,ctx.project) if (repo_id is None or repo_id==r["repo_id"])
            and (installation is None or installation==r["installation"])]


def repository_choices(ctx):
    """Give administrators verified slugs without returning deployment credentials."""
    from . import github
    choices=[]
    for route in admitted(ctx):
        name=route.get("repo")
        if not name:
            filename=next(r[2] for r in ctx.db.execute("PRAGMA database_list") if r[1]=="main")
            try:
                cfg=github.legacy_config(Path(filename).parent)
            except (store.Error,OSError,json.JSONDecodeError):
                cfg={}
            keys=("project","repo_id","installation","app_id","instance")
            if (isinstance(cfg,dict) and isinstance(cfg.get("repo"),str) and github.SLUG.fullmatch(cfg["repo"])
                    and all(cfg.get(k)==route[k] for k in keys)):
                name=cfg["repo"]
        choices.append({"id":route["repo_id"],"name":name,"installation":route["installation"]})
    return choices


def witness(route):
    return {k:route[k] for k in ("service","actor","revision","service_revision","grant_revision","generation")}


def fresh(ctx, repo_id, snapshot):
    matches=admitted(ctx,repo_id,snapshot.get("installation"))
    return any((witness(r) if r.get("service") else None)==snapshot.get("repository_route") for r in matches)
