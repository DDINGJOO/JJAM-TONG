"""Loopback-only, same-origin HTTP consumer; deliberately not a production server."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import ssl
import threading
from urllib.parse import parse_qs, urlsplit

from jjamtong.platform.evidence.contracts import EvidenceTimeout, VersionMismatch
from .service import MissingHistory

# Non-SQL consumers share this server. The PostgreSQL adapter still requires
# the driver, and errors inside an installed driver must remain visible.
try:
    import psycopg
except ModuleNotFoundError as exc:
    if exc.name != "psycopg":
        raise
    TIMEOUT_ERRORS = (EvidenceTimeout,)
    ACCESS_ERRORS = ()
    DATABASE_ERRORS = ()
    REPLICA_ERRORS = ()
else:
    from jjamtong.platform.evidence.streaming import ReplicaNotReady
    REPLICA_ERRORS = (ReplicaNotReady,)
    TIMEOUT_ERRORS = (EvidenceTimeout, psycopg.errors.QueryCanceled)
    ACCESS_ERRORS = (psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidAuthorizationSpecification,
                     psycopg.errors.InvalidPassword)
    DATABASE_ERRORS = (psycopg.Error,)

STATIC = Path(__file__).with_name("static")
TRACE_GRAPH_ASSETS = {
    "/trace-call-graph": ("trace-call-graph.html", "text/html; charset=utf-8"),
    "/trace-call-graph.js": ("trace-call-graph.js", "text/javascript; charset=utf-8"),
    "/trace-call-graph.css": ("trace-call-graph.css", "text/css; charset=utf-8"),
    "/graph-view.js": ("graph-view.js", "text/javascript; charset=utf-8"),
}
ASSETS = {**TRACE_GRAPH_ASSETS, "/": ("index.html", "text/html; charset=utf-8"),
          "/demo": ("demo.html", "text/html; charset=utf-8"),
          "/prototype.css": ("prototype.css", "text/css; charset=utf-8"),
          "/prototype.js": ("prototype.js", "text/javascript; charset=utf-8"),
          "/flow-evidence.js": ("flow-evidence.js", "text/javascript; charset=utf-8"),
          "/platform.js": ("platform.js", "text/javascript; charset=utf-8"),
          "/demo-entry.js": ("demo-entry.js", "text/javascript; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
ROUTES = {"/api/context": "context", "/api/snapshots": "snapshots", "/api/snapshot": "snapshot",
          "/api/methods": "methods", "/api/graph": "graph", "/api/method-traces": "method_traces",
          "/api/traces": "traces", "/api/trace": "trace"}
QUERY_CONTRACT_HEADER = "X-JJAM-TONG-Query-Contract"
ACCESS_SCOPE_HEADER = "X-JJAM-TONG-Access-Scope"
ACCESS_REVISION_HEADER = "X-JJAM-TONG-Access-Revision"
QUERY_CONTRACT_ERROR = "QUERY_CONTRACT_MISMATCH"
QUERY_CONTRACT_MESSAGE = "화면과 조회 서버의 계약 버전이 호환되지 않습니다. 같은 버전의 화면과 서버를 사용하세요."
ACCESS_DENIED_MESSAGE = "근거를 조회할 권한이 없어요. 조회 계정의 권한을 확인해 주세요."


MAX_CONCURRENT_REQUESTS = 16
BUSY_BODY = json.dumps({"error": "WORKSPACE_BUSY",
                        "message": "동시 요청이 많아요. 잠시 후 다시 시도해 주세요."},
                       ensure_ascii=False).encode("utf-8")


def _evidence_mode(workspace):
    mode = getattr(workspace, "mode", None)
    return mode if mode in ("synthetic-preview", "local-read-only") else None


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    # Let a burst reach the explicit busy response even at a lower worker limit.
    request_queue_size = 2 * MAX_CONCURRENT_REQUESTS

    def __init__(self, workspace, port=28740, *, assets=None, routes=None, inline_styles=(), query_contract=None,
                 max_concurrent_requests=MAX_CONCURRENT_REQUESTS, accounts=None, tls_context=None,
                 history_hook=None, query_for=None, scoped_query=None):
        if (accounts is None) != (tls_context is None):
            raise ValueError("Local user authentication and TLS must be enabled together")
        if accounts is not None and (accounts.tenant != workspace.tenant
                                     or not isinstance(tls_context, ssl.SSLContext)):
            raise ValueError("Expected the workspace tenant and a server TLS context")
        if ((query_for is not None and scoped_query is not None)
                or ((query_for is not None or scoped_query is not None) and (accounts is None or history_hook is not None))):
            raise ValueError("Scoped queries require authenticated route dispatch")
        self.query_for, self.scoped_query = query_for, scoped_query
        self.accounts, self.tls_context = accounts, tls_context
        self.scheme = "https" if tls_context is not None else "http"
        if type(max_concurrent_requests) is not int or not 1 <= max_concurrent_requests <= MAX_CONCURRENT_REQUESTS:
            raise ValueError(f"Concurrent request limit must be an integer in 1..{MAX_CONCURRENT_REQUESTS}")
        self.workspace = workspace
        self.assets = ASSETS if assets is None else assets
        self.routes = ROUTES if routes is None else routes
        self.inline_styles = frozenset(inline_styles)
        self.query_contract = query_contract
        self.history_hook = history_hook
        self.max_concurrent_requests = max_concurrent_requests
        self.slots = threading.BoundedSemaphore(max_concurrent_requests)
        super().__init__(("127.0.0.1", port), Handler)
        self.authorities = {"127.0.0.1:" + str(self.server_port), "localhost:" + str(self.server_port)}

    def get_request(self):
        sock, address = super().get_request()
        if self.tls_context is None:
            return sock, address
        # The bounded worker performs the handshake on first I/O, not the accept loop.
        try:
            return self.tls_context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), address
        except BaseException:
            sock.close()
            raise

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.settimeout(1)
                contract = (f"{QUERY_CONTRACT_HEADER}: {self.query_contract}\r\n" if self.query_contract else "")
                mode = _evidence_mode(self.workspace)
                mode_header = f"X-JJAM-TONG-Evidence-Mode: {mode}\r\n" if mode else ""
                headers = ("HTTP/1.0 503 Service Unavailable\r\nConnection: close\r\n"
                           "Cache-Control: no-store\r\nContent-Type: application/json; charset=utf-8\r\n"
                           f"Content-Length: {len(BUSY_BODY)}\r\n{contract}{mode_header}\r\n")
                request.sendall(headers.encode("ascii") + BUSY_BODY)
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
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = "JJAM-TONG-local"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def handle(self):
        # Browser navigation can close a speculative TLS connection before a GET.
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, ssl.SSLEOFError):
            self.close_connection = True

    def log_message(self, *_args):
        # Request URLs can contain identifiers; do not log input or local paths.
        pass

    def _send(self, code, body, content_type="application/json; charset=utf-8", demo=False, inline_style=False):
        scope = None
        scoped_request = getattr(self, "_scoped_request", None)
        if scoped_request is not None:
            username, operation, initial_grant = scoped_request
            # Recheck after the work and JSON encoding, including budget errors.
            scope, revision, grant, _ = self.server.scoped_query(username, operation)
            if scope == "unconfirmed":
                code, error = 403, ("ACCESS_SCOPE_UNCONFIRMED", "현재 조회 권한을 확인할 수 없어요.")
            elif grant is None:
                code, error = 403, ("ACCESS_DENIED", ACCESS_DENIED_MESSAGE)
            elif grant != initial_grant:
                code, error = 409, ("ACCESS_SCOPE_CHANGED", "조회 권한이 바뀌었어요. 현재 범위에서 다시 조회해 주세요.")
            else:
                error = None
            if error is not None:
                kind, message = error
                body = json.dumps({"error": kind, "message": message}, ensure_ascii=False).encode()
        self.send_response(code)
        if code == 401 and self.server.accounts is not None:
            self.send_header("WWW-Authenticate", 'Basic realm="JJAM-TONG", charset="UTF-8"')
        if self.server.query_contract:
            self.send_header(QUERY_CONTRACT_HEADER, self.server.query_contract)
        if scope is not None:
            self.send_header(ACCESS_SCOPE_HEADER, scope)
            self.send_header(ACCESS_REVISION_HEADER, str(revision))
        mode = _evidence_mode(self.server.workspace)
        if mode:
            self.send_header("X-JJAM-TONG-Evidence-Mode", mode)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        # The preserved synthetic tour positions its cards with style attributes.
        # It has no network connection permission. Keep the live consumer strict.
        style_policy = "'self' 'unsafe-inline'" if demo or inline_style else "'self'"
        connect_policy = "'none'" if demo else "'self'"
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src "
                         + style_policy + "; connect-src " + connect_policy +
                         "; img-src 'self' data:; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code, data):
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        if len(body) > 4 * 1024 * 1024:
            return self._error(413, "RESPONSE_BUDGET", "조회 결과가 화면 응답 상한을 넘었어요. 범위를 줄여주세요.")
        self._send(code, body)

    def _error(self, code, kind, message):
        self._json(code, {"error": kind, "message": message})

    def do_GET(self):
        self._scoped_request = None
        authority = self.headers.get("Host", "").lower()
        origin = self.server.scheme + "://" + authority
        if (authority not in self.server.authorities or len(self.headers.get_all("Host", [])) != 1
                or self.headers.get_all("Origin", [origin]) != [origin]
                or self.headers.get("Sec-Fetch-Site") == "cross-site"):
            return self._error(403, "LOCAL_ORIGIN_REQUIRED", "이 화면의 로컬 주소에서 직접 조회해주세요.")
        username = None
        if self.server.accounts is not None:
            headers = self.headers.get_all("Authorization", [])
            if len(headers) == 1:
                username = self.server.accounts.authenticate(headers[0])
            if not username:
                return self._error(401, "AUTHENTICATION_REQUIRED", "로그인이 필요해요. 계정 상태를 확인해 주세요.")
        try:
            if len(self.path) > 8192:
                raise ValueError("URL too long")
            # A history listener needs the undecoded origin-form target.  Keep
            # this optional so the longstanding workspace parser is unchanged.
            if self.server.history_hook is not None:
                handled = self.server.history_hook(self.path)
                if handled is not None:
                    code, data = handled
                    return self._json(code, data)
            url = urlsplit(self.path)
            if url.scheme or url.netloc or url.fragment:
                raise ValueError("Origin-form request required")
            contract = self.server.query_contract
            if contract and url.path.startswith("/api/"):
                requested = self.headers.get_all(QUERY_CONTRACT_HEADER, [])
                if (requested or self.headers.get("Sec-Fetch-Dest") == "empty") and requested != [contract]:
                    return self._json(409, {"error": QUERY_CONTRACT_ERROR, "message": QUERY_CONTRACT_MESSAGE,
                                            "serverContract": contract,
                                            "reason": "unsupported" if requested else "missing"})
            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=20)
            if any(len(values) != 1 for values in params.values()):
                raise ValueError("Duplicate query field")
            params = {key: values[0] for key, values in params.items()}
            if url.path in self.server.assets and not params:
                filename, content_type = self.server.assets[url.path]
                return self._send(200, (STATIC / filename).read_bytes(), content_type,
                                  demo=url.path == "/demo", inline_style=url.path in self.server.inline_styles)
            if url.path not in self.server.routes:
                return self._error(404, "NOT_FOUND", "조회 경로를 찾을 수 없어요.")
            operation = self.server.routes[url.path]
            scoped_query = getattr(self.server, "scoped_query", None)
            if scoped_query is not None:
                _, _, grant, query = scoped_query(username, operation)
                self._scoped_request = (username, operation, grant)
            else:
                query = (self.server.query_for(username, operation) if self.server.query_for is not None
                         else getattr(self.server.workspace, operation))
            if query is None:
                return self._error(403, "ACCESS_DENIED", ACCESS_DENIED_MESSAGE)
            result = query(params)
            if url.path == "/api/context" and username:
                result = dict(result, authenticatedUser=username)
            self._json(200, result)
        except VersionMismatch:
            self._error(409, "VERSION_MISMATCH", "선택한 분석 해시와 저장된 근거가 달라요. 다른 버전으로 대체하지 않았어요.")
        except MissingHistory:
            self._error(404, "HISTORY_NOT_COLLECTED", "이 분석 이력이 없어요. 다른 빌드로 대체하지 않았어요.")
        except TIMEOUT_ERRORS:
            self._error(504, "TIME_BUDGET", "DB 조회 시간 상한에 도달했어요. 범위를 줄이거나 다시 조회해주세요.")
        except ACCESS_ERRORS:
            self._error(403, "ACCESS_DENIED", ACCESS_DENIED_MESSAGE)
        except REPLICA_ERRORS:
            self._error(503, "REPLICA_NOT_READY", "복제본의 출처나 갱신 상태를 확인하지 못했어요. 잠시 후 다시 조회해 주세요.")
        except DATABASE_ERRORS:
            self._error(503, "DATABASE_UNAVAILABLE", "DB에 연결하지 못했어요. 로컬 DB 상태를 확인해주세요.")
        except (ValueError, KeyError, TypeError, AttributeError):
            self._error(400, "INVALID_QUERY", "조회 조건을 확인해주세요. 정확한 분석·메서드 식별자가 필요해요.")
        except OSError:
            self._error(503, "LOCAL_RESOURCE_UNAVAILABLE", "로컬 화면 파일을 읽을 수 없어요.")

    def _read_only(self):
        self.close_connection = True
        self._error(405, "READ_ONLY", "이 로컬 화면은 GET 조회만 지원해요.")

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _read_only
