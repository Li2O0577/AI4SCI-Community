"""Transfer reviewed configuration through the public project API."""
import argparse
import getpass
import json
import os
import sys
from pathlib import Path
from . import client

COLLECTION = "research.community-collection/v1"
PROJECT = "research.community-configuration/v1"


def read(path):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("Duplicate key in JSON.")
        return obj
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("File exceeds the 16 MiB collection limit.")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8741")
    parser.add_argument("--project")
    parser.add_argument("--token-file", type=Path)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("inventory")
    export = subs.add_parser("export")
    export.add_argument("output", type=Path)
    selection = export.add_mutually_exclusive_group(required=True)
    selection.add_argument("--selection", type=Path)
    selection.add_argument("--all", action="store_true", help="Select every listed object after reviewing the project inventory")
    for op in ("preview", "import"):
        cmd = subs.add_parser(op)
        cmd.add_argument("package", type=Path)
        cmd.add_argument("--bindings", type=Path)
        if op == "import":
            cmd.add_argument("--digest", required=True, help="Target-bound digest returned by preview")
    pack = subs.add_parser("pack")
    pack.add_argument("output", type=Path)
    pack.add_argument("--topic", metavar="ALIAS=FILE", action="append", required=True)
    unpack = subs.add_parser("unpack")
    unpack.add_argument("collection", type=Path)
    unpack.add_argument("topic")
    unpack.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "pack":
            projects = {}
            for entry in args.topic:
                alias, sep, filename = entry.partition("=")
                if not sep or not alias or alias in projects:
                    raise ValueError("Supply a distinct non-empty alias for each project.")
                item = read(Path(filename))
                if item.get("format") != PROJECT:
                    raise ValueError("Expected a project configuration package.")
                projects[alias] = item
            doc = {"format": COLLECTION, "projects": projects}
            if len(json.dumps(doc, ensure_ascii=False, indent=2).encode()) >= 16 * 1024 * 1024:
                raise ValueError("Collection exceeds 16 MiB.")
            save(args.output, doc)
            return 0
        if args.action == "unpack":
            doc = read(args.collection)
            if doc.get("format") != COLLECTION or args.topic not in doc.get("projects", {}):
                raise ValueError("Unknown collection version or topic.")
            save(args.output, doc["projects"][args.topic])
            return 0
        if not args.project:
            parser.error("Specify --project for API operations.")
        token = args.token_file.read_text().strip() if args.token_file else os.environ.get("RESEARCH_TOKEN") or getpass.getpass()
        def call(op, body=None):
            return client.call(args.url, token, args.project, "config-" + op, body)
        if args.action == "inventory":
            result = call("inventory")
        elif args.action == "export":
            selected = call("inventory")["selection"] if args.all else read(args.selection)
            package = call("export", {"selection": selected})["package"]
            save(args.output, package)
            return 0
        else:
            body = {"package": read(args.package), "bindings": read(args.bindings) if args.bindings else {}}
            if args.action == "import":
                body["digest"] = args.digest
            result = call(args.action, body)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result.get("ready") is False else 0
    except (ValueError, OSError, KeyError, AttributeError, client.ApiError) as exc:
        print(f"{getattr(exc, 'code', 'configuration_error')}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
