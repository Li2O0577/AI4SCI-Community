"""Local operations are restricted to the deployment's OS service owner."""
import argparse
import json
import os
import sys
from pathlib import Path
from . import store


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="python3 -m research")
    parser.add_argument("--state", type=Path, default=Path(".state"))
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--community", default="Research community")
    init.add_argument("--authority", type=Path)
    init.add_argument("--witness", type=Path)
    sub.add_parser("project").add_argument("project")
    operator = sub.add_parser("community-operator", help="Issue or rotate one deployment-wide operator credential")
    operator.add_argument("actor")
    operator.add_argument("--token-file", type=Path, required=True)
    operator.add_argument("--ttl", type=int, default=86400)
    alias = sub.add_parser("service-alias",help="Allow a deployment-side alias in service configuration")
    alias.add_argument("kind",choices=("config_ref","credential_ref"))
    alias.add_argument("alias")
    sub.add_parser("revoke-operator").add_argument("actor")
    add = sub.add_parser("member")
    for name in ("project", "actor", "role"):
        add.add_argument(name)
    add.add_argument("--token-file", type=Path, required=True)
    add.add_argument("--ttl", type=int, default=86400)
    add.add_argument("--owner")
    add.add_argument("--scope", action="append", default=[])
    rev = sub.add_parser("revoke")
    rev.add_argument("project")
    rev.add_argument("actor")
    issue = sub.add_parser("worker-token")
    health = sub.add_parser("worker-status")
    for command in (issue, health):
        command.add_argument("project")
        command.add_argument("actor")
    issue.add_argument("--token-file", type=Path, required=True)
    issue.add_argument("--ttl", type=int, default=86400)
    issue.add_argument("--authorize", action="store_true",
                       help="Explicitly reauthorize after revocation or a generation switch")
    health.add_argument("--warn-before", type=int, default=3600, metavar="SECONDS")
    health.add_argument("--require", choices=["worker", "queue", "credential"])
    server = sub.add_parser("serve")
    server.add_argument("--host", default="127.0.0.1")
    server.add_argument("--port", type=int, default=8741)
    args = parser.parse_args()
    if args.command == "init":
        store.initialize(args.state, args.community, args.authority, args.witness)
    elif args.command == "community-operator":
        from .community_admin import issue_operator
        issue_operator(args.state, args.actor, args.token_file, args.ttl)
    elif args.command == "service-alias":
        from .service_registry import register_alias
        register_alias(args.state,args.kind,args.alias)
    elif args.command == "revoke-operator":
        from .community_admin import revoke_operator
        revoke_operator(args.state, args.actor)
    elif args.command == "project":
        store.project_add(args.state, args.project)
    elif args.command == "member":
        store.grant(args.state, args.project, args.actor, args.role, args.token_file, args.ttl, args.owner, args.scope)
    elif args.command == "worker-token":
        from .worker_service import issue
        print(json.dumps(issue(args.state, args.project, args.actor, args.token_file, args.ttl, args.authorize)))
    elif args.command == "worker-status":
        from .worker_service import status
        result = status(args.state, args.project, args.actor, args.warn_before)
        print(json.dumps(result))
        checks = {"worker": result["worker"]["available"], "queue": result["queue"]["activity"] != "stalled",
                  "credential": result["credential"]["status"] == "valid" and not result["credential"]["renew_soon"]}
        if args.require and not checks[args.require]:
            sys.exit(1)
    elif args.command == "revoke":
        store.revoke(args.state, args.project, args.actor)
    else:
        from .server import serve
        if not store.ready(args.state):
            parser.exit(1, "State not ready. Check the schema, generation and authority.\n")
        serve(args.state, args.host, args.port)


def cli():
    try:
        main()
    except (OSError, store.Error) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    cli()
