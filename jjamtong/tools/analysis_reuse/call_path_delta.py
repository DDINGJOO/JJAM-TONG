"""Compare ordered static Java paths across two separately approved publications."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from unicodedata import category

from jjamtong.tools.method_evidence.evidence import digest, method_key

from . import call_paths as paths

COMPLETE_PATH_STATUSES = {"FOUND", "NO_PATH"}
RESULT_STATUSES = {"CHANGED", "UNCHANGED", "PARTIAL"}
JAVA_IDENTIFIER_START = frozenset({"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Sc", "Pc"})
JAVA_IDENTIFIER_PART = JAVA_IDENTIFIER_START | {"Mn", "Mc", "Nd"}
JVM_REFERENCE = re.compile(r"L([^;]+);")


def _read_approved_publication(path, approval):
    if not path:
        return None, paths._outcome("UNKNOWN", "PUBLICATION_MISSING")
    nonblocking = getattr(os, "O_NONBLOCK", None)
    if nonblocking is None:
        return None, paths._outcome("UNSUPPORTED", "NONBLOCKING_LOCAL_FILE_OPEN_UNAVAILABLE")
    try:
        fd = os.open(path, os.O_RDONLY | nonblocking)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return None, paths._outcome("UNSUPPORTED", "EXPECTED_REGULAR_FILE")
            with open(fd, "rb", closefd=False) as stream:
                payload = stream.read(paths.MAX_BYTES + 1)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        return None, paths._outcome("UNKNOWN", "PUBLICATION_UNREADABLE")
    if len(payload) > paths.MAX_BYTES:
        return None, paths._outcome("UNSUPPORTED", "PUBLICATION_BYTE_LIMIT")
    if hashlib.sha256(payload).hexdigest() != approval["analysisSha256"]:
        return None, paths._outcome("MISMATCH", "PUBLICATION_DIGEST_MISMATCH")
    try:
        body = paths._decode(payload.decode("utf-8"))
    except (ValueError, RecursionError):
        return None, paths._outcome("UNSUPPORTED", "INVALID_PUBLICATION_JSON")

    # The single-publication reader validates provenance before handling an absent query.
    preflight = paths._compare(body, approval, None, None, paths.MAX_DEPTH, paths.MAX_PATHS)
    if preflight["reason"] not in {"PATH_UNAVAILABLE", "GRAPH_EVIDENCE_UNAVAILABLE"}:
        return None, preflight
    return body, None


def _flag_wala_coverage_gap(body, result):
    wala = result["analyzers"]["wala"]
    # A missing flag is a coverage gap even when the affected edges are also absent.
    if any(isinstance(row, dict) and type(row.get("reachable")) is not bool
           for row in body["tools"]["wala"]["methods"]):
        if wala["status"] in COMPLETE_PATH_STATUSES:
            wala["status"] = "PARTIAL"
        wala["reasons"] = sorted({*wala["reasons"], "WALA_METHOD_REACHABILITY_UNAVAILABLE"})


def _paths_by_route(result, module_reference):
    # Cross-analyzer corroboration can change even when the route is retained.
    routes = {}
    for path in result.get("paths", ()):
        methods = path["methods"]
        key = tuple(map(method_key, methods))
        routes[key] = dict(path, methods=[dict(method, module=module_reference) for method in methods])
    return routes


def _delta(before, after, module_reference):
    prior = _paths_by_route(before, module_reference)
    current = _paths_by_route(after, module_reference)
    retained = [{"before": path, "after": current[key]} for key, path in prior.items() if key in current]
    if {before["status"], after["status"]} <= COMPLETE_PATH_STATUSES:
        added = [path for key, path in current.items() if key not in prior]
        removed = [path for key, path in prior.items() if key not in current]
        status = "CHANGED" if added or removed else "UNCHANGED"
        counts = {"added": len(added), "removed": len(removed), "retained": len(retained)}
    else:
        status = "PARTIAL"
        added = removed = None
        counts = {"added": None, "removed": None, "retained": len(retained)}
    return {
        "status": status, "counts": counts, "added": added, "removed": removed, "retained": retained,
        "before": {key: before[key] for key in ("status", "source", "reasons")},
        "after": {key: after[key] for key in ("status", "source", "reasons")},
    }


def _java_identifier(value):
    # The reader already restricts method keys to printable text.
    return (value != "" and category(value[0]) in JAVA_IDENTIFIER_START
            and all(category(char) in JAVA_IDENTIFIER_PART for char in value[1:]))


def _safe_method_display(method):
    # The reader validates descriptor syntax. Check the class name segments
    # inside reference types before displaying their slash-separated names.
    return (all(_java_identifier(part) for part in method["class"].split("."))
            and (method["name"] in ("<init>", "<clinit>") or _java_identifier(method["name"]))
            and all(_java_identifier(part) for name in JVM_REFERENCE.findall(method["descriptor"])
                    for part in name.split("/")))


def _safe_route_display(delta):
    routes = [*(delta["added"] or ()), *(delta["removed"] or ())]
    for pair in delta["retained"]:
        routes.extend((pair["before"], pair["after"]))
    return all(_safe_method_display(method) for route in routes for method in route["methods"])


def compare_call_paths(before_analysis, before_approval, after_analysis, after_approval,
                       start, end, max_depth=paths.MAX_DEPTH, max_paths=paths.MAX_PATHS):
    """Compare within one repository, module, approved scope and analyzer configuration."""
    publications = {"before": (before_analysis, before_approval), "after": (after_analysis, after_approval)}
    for side, (_, approval) in publications.items():
        if (failure := paths.validate_approval(approval)) is not None:
            return dict(failure, side=side)
    if not all(type(budget) is int and 1 <= budget <= limit for budget, limit in
               ((max_depth, paths.MAX_DEPTH), (max_paths, paths.MAX_PATHS))):
        return dict(paths._outcome("UNSUPPORTED", "INVALID_SEARCH_BUDGET"), side="before")

    approved = {}
    for side, (path, approval) in publications.items():
        approval = dict(approval, buildIdentity=paths._identity(approval["buildIdentity"]))
        body, failure = _read_approved_publication(path, approval)
        if failure is not None:
            return dict(failure, side=side)
        approved[side] = body, approval

    before_approval, after_approval = (approved[side][1] for side in ("before", "after"))
    before_build, after_build = before_approval["buildIdentity"], after_approval["buildIdentity"]
    if any(before_build[key] != after_build[key] for key in ("repository", "module")):
        return paths._outcome("MISMATCH", "COMPARISON_BUILD_SCOPE_MISMATCH")
    if before_approval["scope"] != after_approval["scope"]:
        return paths._outcome("MISMATCH", "APPROVED_SCOPE_MISMATCH")
    if before_approval["configSha256"] != after_approval["configSha256"]:
        return paths._outcome("MISMATCH", "ANALYSIS_CONFIGURATION_MISMATCH")

    if any(key is None or isinstance(key, (tuple, list)) and (len(key) < 4 or "" in key or None in key)
           for key in (start, end)):
        return dict(paths._outcome("UNKNOWN", "ENDPOINT_MISSING"), side="before")
    if not all(isinstance(key, (tuple, list)) and len(key) == 4 for key in (start, end)):
        return dict(paths._outcome("UNSUPPORTED", "INVALID_METHOD_IDENTITY"), side="before")
    start_key, end_key = paths._key(start), paths._key(end)
    if start_key is None or end_key is None:
        return dict(paths._outcome("UNSUPPORTED", "INVALID_METHOD_IDENTITY"), side="before")

    evidence = {}
    for side, (body, approval) in approved.items():
        result = paths._compare(body, approval, start_key, end_key, max_depth, max_paths)
        if result["status"] not in COMPLETE_PATH_STATUSES | {"PARTIAL"}:
            # Both endpoints may exist across the two analyzer inventories,
            # yet neither analyzer can resolve the pair on its own.
            return dict(paths._outcome(result["status"], result.get("reason", "ENDPOINT_NOT_UNIQUELY_INDEXED")),
                        side=side)
        _flag_wala_coverage_gap(body, result)
        result["provenance"]["buildIdentitySha256"] = digest(approval["buildIdentity"])
        evidence[side] = result

    before, after = evidence["before"], evidence["after"]
    # The reader restricts every method in both graphs to the same approved module.
    module_bytes = before_build["module"].encode("utf-8")
    module_reference = "module:sha256:" + hashlib.sha256(b"jjamtong.call-path-delta.module.v1\0" + module_bytes).hexdigest()
    analyzers = {name: _delta(outcome, after["analyzers"][name], module_reference)
                 for name, outcome in before["analyzers"].items()}
    if not all(_safe_route_display(delta) for delta in analyzers.values()):
        return paths._outcome("UNSUPPORTED", "UNSAFE_METHOD_DISPLAY")
    statuses = {outcome["status"] for outcome in analyzers.values()}
    status = "PARTIAL" if "PARTIAL" in statuses else "CHANGED" if "CHANGED" in statuses else "UNCHANGED"
    return {
        "status": status, "observation": "NOT_COLLECTED", "analyzers": analyzers, "limits": before["limits"],
        "provenance": {side: result["provenance"] for side, result in evidence.items()},
    }


def main(argv=None):
    parser = paths._Arguments(prog="python3 -B -m jjamtong.tools.analysis_reuse.call_path_delta", allow_abbrev=False,
                              description="Compare JavaParser and WALA paths across two approved local publications.")
    for side in ("before", "after"):
        parser.add_argument(f"--{side}-analysis", action="append", help="local jjamtong.methods.v1 publication")
        parser.add_argument(f"--{side}-approval", action="append", help="separately supplied call-paths approval JSON")
    for flag, endpoint in (("from", "start"), ("to", "end")):
        parser.add_argument(f"--{flag}", dest=endpoint, nargs="*", action="append", metavar="METHOD",
                            help=f"module class name JVM-descriptor (omit module with --{flag}-module)")
        parser.add_argument(f"--{flag}-module", dest=f"{endpoint}_module", action="append", metavar="MODULE",
                            help=f"module supplied separately, e.g. --{flag}-module=-relay")
    parser.add_argument("--max-depth", type=int, default=paths.MAX_DEPTH)
    parser.add_argument("--max-paths", type=int, default=paths.MAX_PATHS)
    args = parser.parse_args(argv)
    single = {}
    for name in ("before_analysis", "before_approval", "after_analysis", "after_approval", "start", "end"):
        values = getattr(args, name) or [None]
        if len(values) != 1:
            parser.error("expected one value per input")
        single[name] = values[0]
    for endpoint in ("start", "end"):
        modules = getattr(args, f"{endpoint}_module")
        if modules is not None:
            parts = single[endpoint] or []
            if len(modules) != 1 or len(parts) >= 4:
                parser.error("expected one module per endpoint")
            single[endpoint] = [modules[0], *parts]
    for side in ("before", "after"):
        name = f"{side}_approval"
        try:
            if single[name] is not None:
                single[name] = paths._decode(single[name])
        except (ValueError, RecursionError):
            result = dict(paths._outcome("UNSUPPORTED", "INVALID_READ_APPROVAL"), side=side)
            break
    else:
        result = compare_call_paths(**single, max_depth=args.max_depth, max_paths=args.max_paths)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in RESULT_STATUSES else 2


if __name__ == "__main__":
    raise SystemExit(main())
