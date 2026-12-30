"""Read directed static service candidates using owner pins and current scope on stdin."""

import argparse
from collections import Counter
import hashlib
import json
import os
import re
import stat
import sys

from .catalog import _constant, _pairs
from .collect import CollectionBudgets, DEFAULT_MAX_OUTPUT_BYTES, provenance_sha256
from .workspace import SourceWorkspace, UnsupportedSourceSchema, _captured_source_policy

APPROVAL_LIMIT = 65_536
DISPLAY_LIMIT = 200
APPROVAL_SCHEMA = "jjamtong.service-dependency-approval.v1"
APPROVAL_FIELDS = {"schema", "tenantId", "sourceRef", "revision",
                   "revisionManifestSha256", "moduleServices", "readScope"}
FAILURE_SCHEMA = "jjamtong.service-source-collection-failure.v1"
FAILURE_FIELDS = {"schema", "code", "revision", "revisionManifestSha256", "repositoryFingerprintSha256",
                  "sourceLayout", "sourceLayoutFingerprintSha256", "launcherImplementationSha256",
                  "collectionBudgets"}
BUDGET_FAILURES = {"SOURCE_FILE_COUNT_LIMIT", "SOURCE_FILE_BYTES_LIMIT", "SOURCE_TOTAL_BYTES_LIMIT",
                   "SERIALIZED_OUTPUT_BYTES_LIMIT"}
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
MODULE_ID = re.compile(r"[A-Za-z0-9_.-]{1,120}")
SHA256 = re.compile(r"[0-9a-f]{64}")
GIT_REVISION = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
PARSER_VERSION = re.compile(r"JavaParser [0-9]+\.[0-9]+\.[0-9]+")
JAVA_VERSION = re.compile(r"[0-9][0-9.+-]{0,31}")
CAPTURE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z", re.ASCII)
PROVENANCE_DIGESTS = ("repositoryFingerprintSha256", "collectionPolicyFingerprintSha256",
                      "comparisonProvenanceFingerprintSha256", "analyzerImplementationSha256",
                      "launcherImplementationSha256", "classpathContentFingerprintSha256",
                      "sourceLayoutFingerprintSha256")
SOURCE_LIMITATIONS = {"PARSE_FAILURE", "AMBIGUOUS_SOURCE_TYPE", "SOURCE_INHERITANCE_CYCLE_OR_DEPTH",
                      "UNSUPPORTED_SOURCE_TYPE", "GUARD_DEPTH_LIMIT", "SWITCH_FALLTHROUGH_UNSUPPORTED",
                      "ROUTE_HTTP_METHOD_UNKNOWN", "ROUTE_CONDITIONS_UNSUPPORTED",
                      "ROUTE_INHERITANCE_UNSUPPORTED", "ROUTE_MULTIPLE_MAPPINGS_UNSUPPORTED",
                      "ROUTE_MAPPING_UNSUPPORTED"}


class QueryError(ValueError):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def module_id(value):
    return matches(MODULE_ID, value) and value not in {".", ".."}


def relative_parts(value):
    return (isinstance(value, str) and "\\" not in value and "\x00" not in value
            and all(part not in {"", ".", "..", ".git"} for part in value.split("/")))


def local_publication_path(value):
    """Check the exact local POSIX path before opening it without symlinks."""
    return (value.startswith("/") and "\x00" not in value
            and all(part not in {"", ".", ".."} for part in value[1:].split("/")))


def approve(args, grant):
    denied = QueryError("AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
    if (not isinstance(grant, dict) or set(grant) not in (
            APPROVAL_FIELDS | {"snapshotSha256"}, APPROVAL_FIELDS | {"collectionFailure"})
            or grant["schema"] != APPROVAL_SCHEMA
            or not matches(IDENTIFIER, args.tenant_id) or grant["tenantId"] != args.tenant_id
            or not matches(IDENTIFIER, args.service_id) or not matches(GIT_REVISION, grant["revision"])
            or not matches(SHA256, grant["revisionManifestSha256"])
            or ("snapshotSha256" in grant and not matches(SHA256, grant["snapshotSha256"]))):
        raise denied
    ref, scope, bindings = grant["sourceRef"], grant["readScope"], grant["moduleServices"]
    if not isinstance(ref, str) or not ref or "\x00" in ref:
        raise denied
    try:
        ref_size = len(ref.encode("utf-8"))
    except UnicodeEncodeError:
        raise denied from None
    if (ref_size > 2048
            or not isinstance(bindings, dict)
            or not all(module_id(key) and matches(IDENTIFIER, value) for key, value in bindings.items())
            or not isinstance(scope, dict) or set(scope) != {"sourceFile", "modules"}
            or not local_publication_path(args.source)
            or scope["sourceFile"] != args.source):
        raise denied
    readable = scope["modules"]
    if (not isinstance(readable, list) or not all(module_id(item) for item in readable)
            or len(set(readable)) != len(readable) or not bindings.keys() <= set(readable)):
        raise denied
    return set(readable)


def _open_snapshot(path):
    file_flags = os.O_RDONLY | os.O_NONBLOCK
    if sys.platform == "darwin":
        # Darwin's <sys/fcntl.h> defines O_NOFOLLOW_ANY even when Python omits it.
        # It replaces O_NOFOLLOW and only requires search access to ancestors.
        return os.open(path, file_flags | getattr(os, "O_NOFOLLOW_ANY", 0x20000000))

    # O_DIRECTORY also rejects an O_PATH descriptor for a symlink on Linux.
    search = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))
    directory_flags = search | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open("/", directory_flags)
    try:
        *parts, name = path[1:].split("/")
        for part in parts:
            child = os.open(part, directory_flags, dir_fd=parent)
            os.close(parent)
            parent = child
        return os.open(name, file_flags | os.O_NOFOLLOW, dir_fd=parent)
    finally:
        os.close(parent)


def read_snapshot(path):
    """Read one approved regular file without following links in its path."""
    with os.fdopen(_open_snapshot(path), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise QueryError("UNKNOWN", "SNAPSHOT_UNAVAILABLE")
        if info.st_size > DEFAULT_MAX_OUTPUT_BYTES:
            raise QueryError("UNSUPPORTED", "SNAPSHOT_SIZE_LIMIT")
        raw = stream.read(DEFAULT_MAX_OUTPUT_BYTES + 1)
        if len(raw) > DEFAULT_MAX_OUTPUT_BYTES:
            raise QueryError("UNSUPPORTED", "SNAPSHOT_SIZE_LIMIT")
        return raw


def source_layout(provenance):
    layout = provenance.get("sourceLayout")
    if not isinstance(layout, dict) or layout.get("schema") != "jjamtong.source-layout.v1":
        raise QueryError("UNSUPPORTED", "EXPLICIT_SOURCE_LAYOUT_REQUIRED")
    if (set(layout) != {"schema", "modules"} or not isinstance(layout["modules"], list)
            or not layout["modules"] or provenance_sha256(layout) != provenance.get("sourceLayoutFingerprintSha256")):
        raise ValueError("Invalid source layout")
    modules = {}
    for row in layout["modules"]:
        identifier, roots = row["id"], row["sourceRoots"]
        if (set(row) != {"id", "sourceRoots"} or not module_id(identifier) or identifier in modules
                or not isinstance(roots, list) or not roots or not all(relative_parts(root) for root in roots)):
            raise ValueError("Invalid source module")
        modules[identifier] = roots
    ordered = sorted(root + "/" for roots in modules.values() for root in roots)
    if any(right.startswith(left) for left, right in zip(ordered, ordered[1:])):
        raise ValueError("Source roots overlap")
    return modules


def valid_budgets(budgets):
    return (isinstance(budgets, dict) and budgets.keys() == CollectionBudgets.defaults().provenance().keys()
            and all(type(value) is int and 0 < value <= sys.maxsize for value in budgets.values()))


def source_identity_matches(record, grant):
    return (record["revision"] == grant["revision"]
            and record["revisionManifestSha256"] == grant["revisionManifestSha256"]
            and record["repositoryFingerprintSha256"] == hashlib.sha256(grant["sourceRef"].encode("utf-8")).hexdigest())


def analysis_provenance(data, grant, payload_size):
    service, provenance = data["service"], data["provenance"]
    if service["scope"] != "SOURCE_DECLARATIONS":
        raise QueryError("UNSUPPORTED", "SOURCE_DECLARATIONS_REQUIRED")
    if (service["revision"] in ("unknown", "", None)
            or not provenance.get("repositoryFingerprintSha256") or not provenance.get("inputCapture")):
        raise QueryError("UNKNOWN", "SOURCE_IDENTITY_UNAVAILABLE")
    identity = {"revision": service["revision"],
                "revisionManifestSha256": provenance["inputCapture"]["manifestSha256"],
                "repositoryFingerprintSha256": provenance["repositoryFingerprintSha256"]}
    if service["dirty"] is not False or not source_identity_matches(identity, grant):
        raise QueryError("MISMATCH", "SOURCE_IDENTITY_MISMATCH")
    budgets = provenance["collectionBudgets"]
    if (not all(matches(SHA256, provenance.get(key)) for key in PROVENANCE_DIGESTS)
            or not valid_budgets(budgets)
            or _captured_source_policy(provenance) is None
            or not matches(PARSER_VERSION, provenance.get("parser"))
            or not matches(JAVA_VERSION, provenance.get("javaVersion"))
            or not matches(CAPTURE_TIME, service.get("capturedAt"))):
        raise ValueError("Invalid collection provenance")
    capture = provenance["inputCapture"]
    if (payload_size > budgets["maxSerializedOutputBytes"]
            or capture["entryCount"] > budgets["maxSelectedSourceFiles"]
            or capture["totalBytes"] > budgets["maxSelectedSourceBytes"]):
        raise ValueError("Capture exceeds its recorded collection budget")
    return {
        **{key: grant[key] for key in ("tenantId", "revision", "snapshotSha256", "revisionManifestSha256")},
        **{key: provenance[key] for key in (*PROVENANCE_DIGESTS, "parser", "javaVersion", "collectionBudgets")},
        "capturedAt": service["capturedAt"],
        "schema": data["schema"],
        "moduleServicesSha256": provenance_sha256(grant["moduleServices"]),
    }


def collection_gaps(snapshot, layout):
    data = snapshot.data
    metrics, rows = data["metrics"], data["modules"]
    capture = data["provenance"]["inputCapture"]
    methods = Counter(method["module"] for method in snapshot.index.values())
    files = {}
    for row in rows:
        identifier, count = row["id"], row["sourceFiles"]
        declared_methods = row["methods"]
        if (identifier not in layout or identifier in files or type(count) is not int or count <= 0
                or type(declared_methods) is not int or declared_methods != methods[identifier]):
            raise ValueError("Invalid module coverage")
        files[identifier] = count
    if (any(type(metrics[key]) is not int or metrics[key] < 0
            for key in ("sourceFiles", "parsedFiles", "failedFiles", "methodCount"))
            or capture["entryCount"] != metrics["sourceFiles"] or sum(files.values()) != metrics["sourceFiles"]
            or metrics["parsedFiles"] + metrics["failedFiles"] != metrics["sourceFiles"]
            or len(snapshot.index) != metrics["methodCount"] or methods.keys() - files.keys()
            or not isinstance(data["fileDiagnostics"], list) or not isinstance(data["limitations"], list)):
        raise ValueError("Inconsistent collection coverage")
    codes = {row["code"] for row in data["limitations"]}
    gaps = codes & SOURCE_LIMITATIONS
    if codes - SOURCE_LIMITATIONS:
        gaps.add("SOURCE_COLLECTION_LIMITATION")
    if metrics["failedFiles"] or data["fileDiagnostics"]:
        gaps.add("PARSE_FAILURE")
    if layout.keys() - files.keys():
        gaps.add("MODULE_WITHOUT_SOURCE_FILES")
    return gaps


def check_read_scope(layout, readable):
    if not layout.keys() <= readable:
        raise QueryError("AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")


def check_bindings(layout, bindings, service):
    if bindings.keys() - layout.keys():
        raise QueryError("MISMATCH", "MODULE_LAYOUT_MISMATCH")
    if layout.keys() - bindings.keys() or service not in bindings.values():
        raise QueryError("UNKNOWN", "SERVICE_LINK_UNDECLARED")


def collection_failure(grant, readable, service):
    record = grant["collectionFailure"]
    invalid = QueryError("UNKNOWN", "INVALID_COLLECTION_FAILURE")
    if not isinstance(record, dict) or record.keys() != FAILURE_FIELDS:
        raise invalid
    if record["schema"] != FAILURE_SCHEMA:
        raise QueryError("UNSUPPORTED", "UNSUPPORTED_COLLECTION_FAILURE_SCHEMA")
    try:
        layout = source_layout(record)
    except (ValueError, KeyError, TypeError, AttributeError):
        raise invalid from None
    check_read_scope(layout, readable)
    if (not isinstance(record["code"], str) or record["code"] not in BUDGET_FAILURES
            or not matches(GIT_REVISION, record["revision"])
            or not all(matches(SHA256, record[key]) for key in (
                "launcherImplementationSha256", "revisionManifestSha256", "repositoryFingerprintSha256"))
            or not valid_budgets(record["collectionBudgets"])):
        raise invalid
    if not source_identity_matches(record, grant):
        raise QueryError("MISMATCH", "SOURCE_IDENTITY_MISMATCH")
    check_bindings(layout, grant["moduleServices"], service)
    provenance = {key: record[key] for key in FAILURE_FIELDS - {"code", "sourceLayout"}}
    provenance.update(tenantId=grant["tenantId"], moduleServicesSha256=provenance_sha256(grant["moduleServices"]),
                      collectionFailureSha256=provenance_sha256(record))
    return {"status": "PARTIAL", "selectedServiceId": service,
            "reasons": [{"source": "SOURCE_COLLECTION", "code": record["code"]}], "provenance": provenance}


def query(args, grant):
    readable = approve(args, grant)
    if not 1 <= args.limit <= DISPLAY_LIMIT:
        raise QueryError("UNSUPPORTED", "INVALID_DISPLAY_LIMIT")
    if os.name != "posix":
        raise QueryError("UNSUPPORTED", "LOCAL_READER_UNAVAILABLE")
    if "collectionFailure" in grant:
        return collection_failure(grant, readable, args.service_id)
    try:
        raw = read_snapshot(args.source)
    except OSError:
        raise QueryError("UNKNOWN", "SNAPSHOT_UNAVAILABLE") from None
    if hashlib.sha256(raw).hexdigest() != grant["snapshotSha256"]:
        raise QueryError("MISMATCH", "SNAPSHOT_DIGEST_MISMATCH")
    workspace = SourceWorkspace.from_bytes(raw, validate_routes=False)
    data = workspace.current.data
    layout = source_layout(data["provenance"])
    check_read_scope(layout, readable)
    provenance = analysis_provenance(data, grant, len(raw))
    bindings = grant["moduleServices"]
    check_bindings(layout, bindings, args.service_id)
    gaps = collection_gaps(workspace.current, layout)
    edges, link_gaps, limited = workspace.static_service_links(args.service_id, bindings, layout, args.limit)
    reasons = [{"source": "SOURCE_COLLECTION", "code": code} for code in sorted(gaps | link_gaps)]
    if limited:
        reasons.append({"source": "QUERY_DISPLAY", "code": "DISPLAY_LIMIT"})
    return {"status": "PARTIAL" if reasons else "AVAILABLE", "selectedServiceId": args.service_id,
            "edges": edges, "reasons": reasons, "provenance": provenance, "limit": args.limit}


class QueryParser(argparse.ArgumentParser):
    def error(self, _message):
        raise QueryError("UNSUPPORTED", "INVALID_QUERY")


def main():
    parser = QueryParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, help="absolute path of the approved snapshot or failed output")
    parser.add_argument("--tenant-id", required=True)
    parser.add_argument("--service-id", required=True)
    parser.add_argument("--limit", type=int, default=100, help="maximum displayed candidates (1–200)")
    try:
        args = parser.parse_args()
        try:
            raw = sys.stdin.buffer.read(APPROVAL_LIMIT + 1) if sys.stdin is not None else b""
        except OSError:
            raise QueryError("AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED") from None
        if len(raw) > APPROVAL_LIMIT:
            raise QueryError("UNSUPPORTED", "APPROVAL_SIZE_LIMIT")
        try:
            grant = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_constant)
        except (ValueError, RecursionError):
            raise QueryError("AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED") from None
        result = query(args, grant)
    except QueryError as error:
        result = {"status": error.status, "reason": error.reason}
    except UnsupportedSourceSchema:
        result = {"status": "UNSUPPORTED", "reason": "UNSUPPORTED_SOURCE_SCHEMA"}
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError, OverflowError):
        result = {"status": "UNKNOWN", "reason": "INVALID_SOURCE_EVIDENCE"}
    print(json.dumps(dict(result, observation="NOT_COLLECTED"), ensure_ascii=True))
    return 0 if result["status"] in {"AVAILABLE", "PARTIAL"} else 2


if __name__ == "__main__":
    sys.exit(main())
