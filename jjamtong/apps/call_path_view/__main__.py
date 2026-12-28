"""Explore one approved Java publication on an authenticated loopback origin."""
import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
import ssl
import stat
import sys

from jjamtong.tools.analysis_reuse import call_paths as reader
from jjamtong.tools.evidence_web.accounts import Accounts, _read_registry
from jjamtong.tools.evidence_web.server import Handler, WorkspaceServer

ASSETS = {"/": ("call-path-view.html", "text/html; charset=utf-8"),
          "/call-path-view.js": ("call-path-view.js", "text/javascript; charset=utf-8"),
          "/call-path-view.css": ("call-path-view.css", "text/css; charset=utf-8")}
ROUTES = {"/api/methods": "methods", "/api/paths": "paths"}
MAX_GRANT = 64 * 1024
# Split the server's 4 MiB budget equally and reserve space for provenance and diagnostics.
PATH_BYTES_PER_ANALYZER = (4 * 1024 * 1024 - 64 * 1024) // 2


class ViewHandler(Handler):
    def _error(self, code, kind, message):
        # A Basic challenge on a fetch can block the UI behind a password dialog.
        if code == 401 and self.path.startswith("/api/"):
            code = 403
        return super()._error(code, kind, message)


def private_mode(fd):
    # Linux POSIX ACLs are constrained by the group mask in st_mode.
    # Darwin extended ACLs are independent of those bits.
    if sys.platform != "darwin":
        return sys.platform.startswith("linux")
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    get_acl = libc.acl_get_fd_np
    get_acl.restype = ctypes.c_void_p
    ctypes.set_errno(0)
    acl = get_acl(fd, 0x100)  # ACL_TYPE_EXTENDED in sys/acl.h
    if acl:
        libc.acl_free(ctypes.c_void_p(acl))
        return False
    return ctypes.get_errno() == errno.ENOENT


@contextmanager
def host_file(path):
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parent = os.fstat(directory)
        if parent.st_uid != os.geteuid() or stat.S_IMODE(parent.st_mode) != 0o700 or not private_mode(directory):
            raise ValueError("Untrusted parent")
        fd = os.open(path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    finally:
        os.close(directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or info.st_mode & 0o022 or not private_mode(fd)):
            raise ValueError("Untrusted file")
        yield fd
    finally:
        os.close(fd)


class ViewAccounts(Accounts):
    def _snapshot(self):
        with host_file(self.path) as fd, open(fd, "rb", closefd=False) as stream:
            return _read_registry(stream, self.tenant)


def grant(path):
    try:
        with host_file(path) as fd, open(fd, "rb", closefd=False) as stream:
            raw = stream.read(MAX_GRANT + 1)
        if len(raw) <= MAX_GRANT:
            value = reader._decode(raw.decode("utf-8"))
            if isinstance(value, dict) and value.keys() == reader.APPROVAL_FIELDS:
                return value
    except (OSError, ValueError, RecursionError):
        pass
    return None


class View:
    def __init__(self, tenant, username, approval, analysis):
        self.tenant, self.username = tenant, username
        self.approval, self.analysis = approval, analysis
        self.pinned = grant(approval)
        if self.pinned is None:
            raise ValueError("Missing approval")

    def query_for(self, username, operation):
        if username != self.username or grant(self.approval) != self.pinned:
            return None
        return {"methods": self.methods, "paths": self.paths}[operation]

    def methods(self, params):
        if params.keys() - {"search", "offset"}:
            raise ValueError("Unexpected field")
        return reader.method_page(self.analysis, self.pinned, params.get("search", ""),
                                  int(params.get("offset", "0")), nofollow=True)

    def paths(self, params):
        if params.keys() != {"from", "to", "publication"}:
            raise ValueError("Expected two publication references")
        start, end = (reader.MethodRef(params["publication"], int(params[side])) for side in ("from", "to"))
        result = reader.call_paths(self.analysis, self.pinned, start, end, nofollow=True)
        for graph in result.get("analyzers", {}).values():
            remaining = PATH_BYTES_PER_ANALYZER
            for i, path in enumerate(graph.get("paths", [])):
                remaining -= len(json.dumps(path, ensure_ascii=False, separators=(",", ":")).encode()) + 1
                if remaining < 0:
                    del graph["paths"][i:]
                    graph["reasons"].append("DISPLAY_BYTE_LIMIT")
                    graph["status"] = result["status"] = "PARTIAL"
                    break
        return result


def make_server(view, accounts, tls, port):
    if not isinstance(accounts, ViewAccounts) or tls is None:
        raise ValueError("Authentication and HTTPS are required")
    server = WorkspaceServer(view, port, accounts=accounts, tls_context=tls, assets=ASSETS,
                             routes=ROUTES, query_for=view.query_for, max_concurrent_requests=2)
    server.RequestHandlerClass = ViewHandler
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("accounts", "tls-cert", "tls-key", "approval", "analysis"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--reader", required=True)
    parser.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    try:
        accounts = ViewAccounts(args.accounts, args.tenant)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(args.tls_cert, args.tls_key)
        view = View(args.tenant, args.reader, args.approval, args.analysis)
        server = make_server(view, accounts, tls, args.port)
    except (ValueError, OSError, OverflowError):
        parser.error("Check local accounts, HTTPS, approval and port settings")
    with server:
        print(f"https://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
