"""Select a direct call site from an independently approved Java publication."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import select
import stat
import sys
import time

from . import call_paths as paths

MAX_LOCATIONS = 100
MAX_REPORT = paths.MAX_BYTES
MAX_APPROVAL = 128 * 1024
MAX_PATH = 512
_COMPONENT = re.compile(r"[\w$][\w$. -]*")
# An approval to display a file name is not an approval to display program text.
_JAVA_WORDS = frozenset("""
    abstract assert boolean break byte case catch char class const continue default do double else enum
    extends final finally float for goto if implements import instanceof int interface long native new
    package private protected public return short static strictfp super switch synchronized this throw
    throws transient try void volatile while true false null module open requires transitive exports
    opens to uses provides with var yield record sealed permits when
""".split())


def _safe_component(part):
    if not _COMPONENT.fullmatch(part) or part.endswith((" ", ".")):
        return False
    if " " not in part:
        return True
    # Keep generated names such as "generated code-1.0", but not adjacent Java
    # identifiers (including a qualified type and a variable name) or statements.
    words = part.split()
    if any(word in _JAVA_WORDS for word in re.findall(r"[\w$]+", part)):
        return False
    return not any(re.fullmatch(r"[\w$.]+", left) and re.fullmatch(r"[^\d][\w$.]*", right)
                   for left, right in zip(words, words[1:]))


def _displayable(name):
    return (len(name) <= MAX_PATH and name.endswith(".java")
            and all(_safe_component(part) for part in name.split("/")))


class SourceMismatch(ValueError):
    pass


def _sources(files, expected):
    if not isinstance(files, list) or not files:
        return None
    entries = {}
    for row in files:
        if not isinstance(row, dict) or row.keys() != {"path", "sha256"}:
            return None
        name = row["path"]
        if (not isinstance(name, str) or "\0" in name or name in entries or not name.endswith(".java")
                or not paths._matches(paths.HEX64, row["sha256"])):
            return None
        entries[name] = row["sha256"]
    # Same sorted, UTF-8, NUL-delimited records as the Java producer's sourceDigest.
    data = "".join(f"{name}\0{entries[name]}\n" for name in sorted(entries))
    if hashlib.sha256(data.encode()).hexdigest() != expected:
        raise SourceMismatch
    return {name for name in entries if _displayable(name)}


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _parents(path):
    result = []
    for parent in reversed(path.parents):
        # Pin both the directory entry and its target (system temporary roots can be aliases).
        entry = parent.lstat()
        info = parent.stat()
        if not stat.S_ISDIR(info.st_mode) or not os.access(parent, os.X_OK):
            raise PermissionError
        result.append((entry.st_dev, entry.st_ino, info.st_dev, info.st_ino, info.st_mode))
    return result


class Snapshot:
    """Keep path and descriptor identity bound across output waits and short writes."""

    def __init__(self, name, limit):
        self.path = Path(name).absolute()
        if ".." in self.path.parts:
            raise PermissionError
        self.parents = _parents(self.path)
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError
        self.stamp = _stamp(info)
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if _stamp(os.fstat(fd)) != self.stamp:
                raise PermissionError
            self.data = stream.read(limit + 1)
        self.check()
        if len(self.data) > limit:
            raise OverflowError

    def check(self):
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if (_stamp(os.fstat(fd)) != self.stamp or _parents(self.path) != self.parents
                    or not os.access(self.path, os.R_OK) or _stamp(self.path.lstat()) != self.stamp):
                raise PermissionError
        finally:
            os.close(fd)


def _locations(body, approved, report, analyzer, path_index, edge_index):
    routes = report["analyzers"][analyzer].get("paths")
    if "paths" in report["analyzers"][analyzer] and not isinstance(routes, list):
        return paths._outcome("UNSUPPORTED", "INVALID_PATH_SELECTION")
    if not routes:
        return paths._compare(body, approved[0], None, None, paths.MAX_DEPTH, paths.MAX_PATHS)
    route = routes[path_index]
    start, end = (paths._record_key(route["methods"][i]) for i in (0, -1))
    limits = report["limits"]
    depth, count = limits["maxDepth"], limits["maxPathsPerAnalyzer"]
    if (not start or not end or type(depth) is not int or not 1 <= depth <= paths.MAX_DEPTH
            or type(count) is not int or not 1 <= count <= paths.MAX_PATHS):
        return paths._outcome("UNSUPPORTED", "INVALID_PATH_SELECTION")
    approval, names = approved
    verified = paths._compare(body, approval, start, end, depth, count)
    if "analyzers" not in verified:
        return verified
    # Recompute the complete #371 report. JSON comparison distinguishes true from 1.
    if json.dumps(verified, sort_keys=True) != json.dumps(report, sort_keys=True):
        return paths._outcome("MISMATCH", "PATH_REPORT_MISMATCH")
    selection = verified["analyzers"][analyzer]
    route = selection["paths"][path_index]
    caller = paths._record_key(route["methods"][edge_index])
    target = paths._record_key(route["methods"][edge_index + 1])
    if caller is None or target is None:
        return paths._outcome("UNKNOWN", "INVALID_ENDPOINT")
    edge = route["edges"][edge_index]
    result = dict(analyzer=analyzer, version=selection["source"]["version"],
                  analysisSha256=approval["analysisSha256"], observation="NOT_COLLECTED", locations=[])
    if analyzer == "wala" and "commonEvidence" not in edge:
        return dict(result, status="UNKNOWN", reason="NO_SOURCE_LOCATION")
    java = body["tools"]["javaparser"]
    result.update(locationAnalyzer="javaparser", locationVersion=java["version"])
    kind = "declared-constructor-call" if target[2] == "<init>" else "declared-call"
    # A gap without an identifiable caller cannot be ruled out for this edge.
    gaps = java.get("unresolved")
    missing = not isinstance(gaps, list) or any(
        not isinstance(row, dict) or paths._record_key(row.get("caller")) in (None, caller)
        for row in gaps
    )
    found = set()
    for call in java["calls"]:
        if (not isinstance(call, dict) or call.get("kind") != kind
                or paths._record_key(call.get("caller")) != caller
                or paths._record_key(call.get("target")) != target):
            continue
        name, line = call.get("source"), call.get("line")
        if (not isinstance(name, str) or name not in names or type(line) is not int
                or not 1 <= line <= 2**31 - 1):
            missing = True
            continue
        found.add((name, line))
        if len(found) > MAX_LOCATIONS:
            break
    if not found:
        return paths._outcome("UNKNOWN", "NO_SOURCE_LOCATION")
    result["locations"] = [dict(source=name, line=line) for name, line in sorted(found)[:MAX_LOCATIONS]]
    if len(found) > MAX_LOCATIONS or missing:
        return dict(result, status="PARTIAL", reason="LOCATION_LIMIT" if len(found) > MAX_LOCATIONS
                    else "INCOMPLETE_SOURCE_EVIDENCE")
    return dict(result, status="FOUND")


def query(args, snapshots):
    if not args.approval or not args.analysis or not args.report:
        return paths._outcome("UNKNOWN", "APPROVAL_OR_INPUT_MISSING")
    if len(args.approval.encode()) > MAX_APPROVAL:
        return paths._outcome("UNSUPPORTED", "APPROVAL_LIMIT")
    approval = paths._decode(args.approval)
    files = approval.pop("sourceFiles", None)
    failure = paths.validate_approval(approval)
    if failure:
        return failure
    approval["buildIdentity"] = paths._identity(approval["buildIdentity"])
    try:
        names = _sources(files, approval["sourceTreeSha256"])
    except SourceMismatch:
        return paths._outcome("MISMATCH", "SOURCE_TREE_MISMATCH")
    if names is None:
        return paths._outcome("UNKNOWN", "SOURCE_APPROVAL_UNAVAILABLE")
    if args.analyzer not in paths.TOOL_FIELDS or any(
            index is None or index < 0 for index in (args.path_index, args.edge_index)):
        return paths._outcome("UNSUPPORTED", "INVALID_PATH_SELECTION")
    publication = Snapshot(args.analysis, paths.MAX_BYTES)
    if hashlib.sha256(publication.data).hexdigest() != approval["analysisSha256"]:
        return paths._outcome("MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
    report = Snapshot(args.report, MAX_REPORT)
    snapshots.extend((publication, report))
    return _locations(paths._decode(publication.data.decode()), (approval, names),
                      paths._decode(report.data.decode()), args.analyzer, args.path_index, args.edge_index)


def _emit(result, snapshots, fd):
    payload = (json.dumps(result, ensure_ascii=False) + "\n").encode()
    blocking = os.get_blocking(fd)
    deadline = time.monotonic() + 5
    offset = 0
    try:
        os.set_blocking(fd, False)
        while offset < len(payload):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
                return 2
            for source in snapshots:
                source.check()
            if os.get_blocking(fd):
                return 2
            try:
                size = os.write(fd, payload[offset:])
            except BlockingIOError:
                continue
            if not size:
                return 2
            offset += size
    except OSError:
        if offset or not snapshots:
            return 2
        return _emit(paths._outcome("UNKNOWN", "READ_UNAVAILABLE"), [], fd)
    finally:
        os.set_blocking(fd, blocking)
    return 0 if "locations" in result else 2


def main(argv):
    parser = paths._Arguments(prog="python3 -B -m jjamtong.tools.analysis_reuse call-sites",
                              allow_abbrev=False, description="Select one zero-based path and adjacent edge.")
    for name in ("analysis", "approval", "report", "analyzer", "path-index", "edge-index"):
        parser.add_argument("--" + name, action="append", type=int if name.endswith("index") else str)
    args = parser.parse_args(argv)
    for name, values in vars(args).items():
        if values and len(values) != 1:
            parser.error("duplicate option")
        setattr(args, name, values[0] if values else None)
    snapshots = []
    try:
        result = query(args, snapshots)
    except OSError:
        result = paths._outcome("UNKNOWN", "READ_UNAVAILABLE")
    except OverflowError:
        result = paths._outcome("UNSUPPORTED", "BYTE_LIMIT")
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
        result = paths._outcome("UNSUPPORTED", "INVALID_INPUT_OR_SELECTION")
    try:
        return _emit(result, snapshots, sys.stdout.fileno())
    except (OSError, ValueError):
        return 2
