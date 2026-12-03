"""Loopback HTTP transport. Domain authorization lives in store.dispatch."""
import ipaddress
import json
import re
import socket
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import store

MAX_SUBMISSION = 24 * 1024 * 1024
MAX_REQUEST = 2 * 1024 * 1024
PROJECT_ROUTE = re.compile(r"/v1/p/([a-zA-Z0-9_.-]{1,128})/([a-zA-Z0-9_.-]{1,80})")
TOPIC_SLUG = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}"
TOPIC_API = re.compile(rf"/v1/topics(?:/({TOPIC_SLUG})(?:/(tasks|results)/([a-f0-9]{{32}}))?)?")
TOPIC_MAP = re.compile(rf"/v1/topics/({TOPIC_SLUG})/map")
TOPIC_GUIDE = re.compile(rf"/v1/topics/({TOPIC_SLUG})/guide(\.txt)?(?:\?lang=(en|zh-CN))?")
MEMBER_CLIENT = re.compile(r"/v1/member-client/([a-f0-9]{64})\.zip")
TOPIC_PAGE = re.compile(rf"/topics(?:/{TOPIC_SLUG})?/?")
ASSETS = {
    "/i18n.js": ("i18n.js", "text/javascript; charset=utf-8"),
    "/i18n.css": ("i18n.css", "text/css; charset=utf-8"),
    "/community-admin": ("community-admin.html", "text/html; charset=utf-8"),
    "/executor-monitor.js": ("executor-monitor.js", "text/javascript; charset=utf-8"),
    "/community-admin.js": ("community-admin.js", "text/javascript; charset=utf-8"),
    "/configuration.js": ("configuration.js", "text/javascript; charset=utf-8"),
    "/membership.js": ("membership.js","text/javascript; charset=utf-8"),
    "/research-map.js": ("research-map.js", "text/javascript; charset=utf-8"),
    "/research-map.css": ("research-map.css", "text/css; charset=utf-8"),
    "/research-desk.js": ("research-desk.js", "text/javascript; charset=utf-8"),
    "/contracts.js": ("contracts.js", "text/javascript; charset=utf-8"),
    "/publisher.js": ("publisher.js", "text/javascript; charset=utf-8"),
    "/publisher.css": ("publisher.css", "text/css; charset=utf-8"),
    "/topic.js": ("topic.js", "text/javascript; charset=utf-8"),
    "/availability.js": ("availability.js", "text/javascript; charset=utf-8"),
    "/topic.css": ("topic.css", "text/css; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/pilot.js": ("pilot.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
ASSET_DIR = Path(__file__).parent / "web"


class BadRequest(ValueError):
    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.status = status


def reject_constant(_):
    raise ValueError("Non-finite number")


def unique_keys(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate JSON key")
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "ResearchHub/1"
    sys_version = ""

    def setup(self):
        self.request.settimeout(15)
        super().setup()

    def log_message(self, *args):
        # Request targets may contain credentials passed in error.
        pass

    def reply(self, status, data, content_type="application/json; charset=utf-8"):
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; style-src 'self'; script-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def failure(self, status, code, message):
        self.reply(status, {"error": code, "message": message})

    def do_GET(self):
        try:
            self.get_resource()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True

    def get_resource(self):
        if TOPIC_PAGE.fullmatch(self.path):
            return self.reply(200, (ASSET_DIR / "topic.html").read_bytes(), "text/html; charset=utf-8")
        client = MEMBER_CLIENT.fullmatch(self.path)
        if client:
            from .handoff import client_package
            manifest, package = client_package()
            if client[1] != manifest["sha256"]:
                return self.failure(404, "not_found", "Unknown client package.")
            return self.reply(200, package, "application/zip")
        public = TOPIC_API.fullmatch(self.path)
        guide = TOPIC_GUIDE.fullmatch(self.path)
        diagram = TOPIC_MAP.fullmatch(self.path)
        if public or guide or diagram:
            from . import topics
            try:
                if guide:
                    from . import handoff
                    profile = topics.read(self.server.state, guide[1], "guide")["topic"]
                    language = guide[3] or "zh-CN"
                    payload = handoff.guide(profile, language)
                    if guide[2]:
                        return self.reply(200, handoff.plain_text(payload, language), "text/plain; charset=utf-8")
                elif diagram:
                    payload = topics.read(self.server.state, diagram[1], "map")
                else:
                    payload = topics.read(self.server.state, *public.groups())
            except store.Error as exc:
                # Storage internals and private missing record IDs never become public errors.
                if exc.status < 500:
                    return self.failure(404, "not_found", "Public resource unavailable.")
                return self.failure(503, "unavailable", "Public service unavailable.")
            except (OSError, sqlite3.Error):
                return self.failure(503, "unavailable", "Public service unavailable.")
            return self.reply(200, payload)
        if self.path in ASSETS:
            name, media_type = ASSETS[self.path]
            return self.reply(200, (ASSET_DIR / name).read_bytes(), media_type)
        if self.path == "/v1/protocol/research-community-v1":
            return self.reply(200,{"version":"research.community/v1","transport":"POST /v1/p/{project}/{action}",
                "agent_scopes":sorted(store.AGENT_ACTIONS),"authorization":"project Bearer; explicit delegation scopes","writes":"Idempotency-Key",
                "task":"research.contract/v1","validation":"research.validator/v1","executor":"research.executor/v1",
                "community_operations":{"transport":"POST /v1/community/{action}","authorization":"community operator",
                                        "discovery":["overview","project-status","service-history"],"web":"/community-admin"},
                "configuration":{"format":"research.community-configuration/v1","authorization":"human project admin",
                                 "actions":["config-inventory","config-export","config-preview","config-import"]},
                "validation_management":{"actions":["validation-services","validation-cancel","validation-retry"],
                                         "service_protocol":"research.validation-service/v2"},
                "plan_inputs":{"proposal_action":"plan-propose","fields":["depends_on","handoffs"],
                               "handoff_fields":["condition","files"],"conditions":["submitted","verified","adopted","merged"]},
                "async_validation":{"version":"research.validation-service/v2","credential":"project verifier",
                                    "actions":["validation-take","validation-file","validation-progress","validation-finish"]},
                "staging":{"begin":"upload-begin","append":"upload-part","status":"upload-status","discard":"upload-discard",
                           "chunk_bytes":262144,"reference":["upload","size","sha256"]},
                "resource_provider":{"profile":"resource-profile","heartbeat":"executor-heartbeat","registry":"executors",
                                     "reserve":"claim","job":"execution-handoff","release":"release","report":"submit"},
                "discover":["tasks","task-search","bundle","task-context","input-file","my-offers"],
                "coordinate":["resource-profile","task-apply","task-respond","execution-handoff","resource-log"],"lease":["claim","heartbeat","block","release","task-respond"],
                "deliver":["submit","my-result","my-feedback","github-my-pr","my-validation","material-file"],"discuss":["knowledge-search","discussion-post","discussion-updates"],
                "formats":["markdown","latex","pdf","text","json","csv","code","notebook","image","binary","reference"],
                "submission":{"files":"logical path -> UTF-8 string or {encoding: base64, base64: data}",
                              "required":["statement","scope","ai_disclosure"],"revisions":["revision_of","responds_to"]}})
        if self.path == "/templates/math":
            from .checker import METHOD, TARGET
            return self.reply(200, {"statement": TARGET, "method": METHOD, "demo": True})
        if self.path == "/live":
            return self.reply(200, {"live": True})
        if self.path == "/ready":
            try:
                ready = bool(store.ready(self.server.state))
            except (OSError, sqlite3.Error, store.Error):
                ready = False
            return self.reply(200 if ready else 503, {"ready": ready})
        return self.failure(404, "not_found", "No such resource")

    def raw_body(self, submission=None):
        if self.headers.get_all("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
            raise BadRequest("length_required", "Supply a single Content-Length", 411)
        length = self.headers["Content-Length"]
        if not length.isascii() or not length.isdecimal() or len(length) > 10:
            raise BadRequest("invalid_length", "Invalid Content-Length")
        length = int(length)
        if length > (MAX_SUBMISSION if submission else MAX_REQUEST):
            raise BadRequest("payload_too_large", "Request exceeds the transport limit", 413)
        if self.headers.get_content_type() != "application/json":
            raise BadRequest("json_required", "Use application/json", 415)
        if length > MAX_REQUEST:
            store.authorize_large_submission(self.server.state, *submission)
            if not self.server.large_upload.acquire(blocking=False):
                raise BadRequest("upload_busy", "Retry the same upload after the active transfer.", 503)
            self.holds_upload = True
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise BadRequest("incomplete_body", "Request body ended early")
        return raw

    def do_POST(self):
        self.holds_upload = False
        try:
            if self.path == "/hooks/github":
                try:
                    from . import github
                except ImportError:
                    return self.failure(503, "github_unavailable", "GitHub integration is unavailable")
                return self.reply(202, github.receive(self.server.state, self.headers, self.raw_body()))
            join = re.fullmatch(r"/v1/join/("+TOPIC_SLUG+r")(?:/(status|recover))?", self.path)
            if join:
                from .membership import apply
                length=self.headers.get("Content-Length","")
                if not length.isdecimal() or len(length)>5 or int(length)>4096:
                    return self.failure(413,"application_too_large","Application exceeds 4 KiB.")
                try:
                    body=json.loads(self.raw_body().decode("utf-8"),object_pairs_hook=unique_keys,parse_constant=reject_constant)
                    store.canonical(body)
                except (ValueError,UnicodeError,RecursionError):
                    return self.failure(400,"invalid_json","Invalid application")
                if join[2]:
                    from . import member_access
                    auth=self.headers.get_all("Authorization",[])
                    if len(auth)!=1 or not re.fullmatch(r"Bearer [!-~]{1,4096}",auth[0],re.ASCII):
                        return self.failure(401,"bearer_required","Supply one private receipt or recovery credential.")
                    return self.reply(200,member_access.public(self.server.state,join[1],join[2],body,auth[0][7:]))
                return self.reply(200,apply(self.server.state,join[1],body))
            route = PROJECT_ROUTE.fullmatch(self.path)
            community_route = re.fullmatch(r"/v1/community/([a-z-]{1,80})", self.path)
            if not route and not community_route:
                return self.failure(404, "not_found", "No such project action route")
            auth = self.headers.get_all("Authorization", [])
            if len(auth) != 1 or not re.fullmatch(r"Bearer [!-~]{1,4096}", auth[0], re.ASCII):
                return self.failure(401, "bearer_required", "Supply one bearer credential")
            keys = self.headers.get_all("Idempotency-Key", [])
            if keys and (len(keys) != 1 or not re.fullmatch(r"[!-~]{1,160}", keys[0], re.ASCII)):
                return self.failure(400, "invalid_key", "Invalid Idempotency-Key")
            raw = self.raw_body((auth[0][7:], *route.groups()) if route else None)
            try:
                body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys,
                                  parse_constant=reject_constant)
                # Reject unpaired surrogates, exponent overflow and excessive nesting before dispatch.
                json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (ValueError, UnicodeError, RecursionError):
                raise BadRequest("invalid_json", "Invalid UTF-8 JSON document") from None
            if not isinstance(body, dict):
                raise BadRequest("object_required", "JSON body must be an object")
            if community_route:
                from . import community_admin
                return self.reply(200, community_admin.dispatch(self.server.state, auth[0][7:], community_route[1], body, keys[0] if keys else None))
            is_export = route.group(2) == "export"
            if is_export and not self.server.export_slot.acquire(blocking=False):
                return self.failure(503, "export_busy", "A full export is in progress; retry after it completes.")
            try:
                result = store.dispatch(self.server.state, auth[0][7:], *route.groups(), body,
                                        keys[0] if keys else None)
                self.reply(200, result)
            finally:
                if is_export:
                    self.server.export_slot.release()
        except (store.Error, BadRequest) as exc:
            self.failure(exc.status, exc.code, str(exc))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except sqlite3.OperationalError:
            self.failure(503, "storage_unavailable", "Storage is temporarily unavailable")
        except Exception:
            self.failure(500, "internal_error", "Unexpected server error")
        finally:
            if self.holds_upload:
                self.server.large_upload.release()


def make_server(state, host="127.0.0.1", port=8080):
    address = ipaddress.ip_address(host if host != "localhost" else "127.0.0.1")
    if not address.is_loopback:
        raise ValueError("Bind a loopback address. Use a TLS reverse proxy for remote access.")

    class LocalServer(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if address.version == 6 else socket.AF_INET
        daemon_threads = True
        # Accept a full burst of eligible connections before dispatching handlers.
        request_queue_size = 24
        slots = threading.BoundedSemaphore(request_queue_size)
        writer_gate = threading.Lock()
        large_upload = threading.BoundedSemaphore(1)
        export_slot = threading.BoundedSemaphore(1)

        def process_request(self, request, client_address):
            # Bound live handlers before allocating a thread or parsing a body.
            if not self.slots.acquire(blocking=False):
                try:
                    request.settimeout(1)
                    request.sendall(b"HTTP/1.0 503 Service Unavailable\r\nRetry-After: 1\r\nContent-Length: 0\r\n\r\n")
                except OSError:
                    pass
                finally:
                    self.shutdown_request(request)
                return
            try:
                super().process_request(request, client_address)
            except BaseException:
                self.slots.release()
                raise

        def process_request_thread(self, request, client_address):
            token = store.http_writer_gate.set(self.writer_gate)
            try:
                super().process_request_thread(request, client_address)
            finally:
                store.http_writer_gate.reset(token)
                self.slots.release()

    server = LocalServer((str(address), port), Handler)
    server.state = Path(state)
    return server


def serve(state, host="127.0.0.1", port=8080):
    with make_server(state, host, port) as server:
        server.serve_forever()
