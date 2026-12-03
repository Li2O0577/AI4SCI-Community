"""Python and shell client for the same v1 actions used by the browser."""
import argparse
import getpass
import ipaddress
import json
import os
import re
import sys
import uuid
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ApiError(RuntimeError):
    def __init__(self, code, status, message):
        super().__init__(message)
        self.code = code
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def call(base_url, token, project, action, body=None, key=None):
    parts = urlsplit(base_url)
    if not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("Expected a base URL without credentials, query or fragment")
    try:
        loopback = ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        loopback = parts.hostname == "localhost"
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise ValueError("Use HTTPS for non-loopback API connections")
    if not all(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", s)
               and s not in {".", ".."} for s in (project, action)):
        raise ValueError("Invalid project or action name")
    request = Request(f"{base_url.rstrip('/')}/v1/p/{project}/{action}",
                      data=json.dumps({} if body is None else body, allow_nan=False).encode(),
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                               "Idempotency-Key": key or uuid.uuid4().hex}, method="POST")
    try:
        with build_opener(NoRedirect()).open(request, timeout=45) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            error = json.load(exc)
        except (ValueError, UnicodeError):
            error = {}
        raise ApiError(error.get("error", "http_error"), exc.code,
                       error.get("message", f"HTTP {exc.code}")) from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("action")
    parser.add_argument("--url", default="http://127.0.0.1:8741")
    parser.add_argument("--key", help="Reuse this key to retry the identical write")
    parser.add_argument("--input", metavar="FILE", help="JSON object file, or '-' for stdin (default {})")
    args = parser.parse_args(argv)
    try:
        token = os.environ.get("RESEARCH_TOKEN") or getpass.getpass("Project token: ")
        body = {}
        if args.input == "-":
            body = json.load(sys.stdin)
        elif args.input:
            with open(args.input, encoding="utf-8") as stream:
                body = json.load(stream)
        result = call(args.url, token, args.project, args.action, body, args.key)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ApiError, OSError, ValueError) as exc:
        print(f"{getattr(exc, 'code', 'client_error')}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
