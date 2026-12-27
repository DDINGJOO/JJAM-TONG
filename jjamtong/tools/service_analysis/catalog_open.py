"""Read a pinned catalog and Java source publication. Supply the current approval JSON on stdin.

The trusted caller supplies catalogSha256, sourceSha256, snapshotId, tenantId,
serviceId, linkId, sourceRef, repositoryFingerprintSha256, revision, module and
sourceRoots plus revisionManifestSha256 for each invocation. Calculate the latter
with collect.SourceManifest.fingerprint() over sorted repository-relative Java paths,
sizes and blob digests from the approved Git tree for the full selected layout.
Never derive approval from the working tree or the files being opened.
displayRouteSha256 lists SHA-256 digests of exact UTF-8 route literals independently
approved for display in this scope. Missing entries stay private and yield PARTIAL.
privatePathSha256 is the nonempty deny list from the trusted caller. Supply hashes
of the committed file paths plus other protected locations, using UTF-8 POSIX
paths without leading slash, NFKC then casefold. Include all potential collisions
in the current approval. Its completeness is a caller trust boundary. The grant
including both lists is limited to 65536 bytes.
The reader never derives display permission from source declarations.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import sys

from . import catalog
from .collect import provenance_sha256
from .presentation_workspace import DeclarationWorkspace, declaration_page

FIELDS = {"privatePathSha256", "revisionManifestSha256", "catalogSha256", "sourceSha256", "snapshotId", "tenantId", "serviceId", "linkId",
          "sourceRef", "repositoryFingerprintSha256", "revision", "module", "sourceRoots"}
DENIED = {"status": "AUTHORIZATION_RESTRICTED", "reason": "CURRENT_SCOPE_REQUIRED"}
MISMATCH = {"status": "MISMATCH", "reason": "APPROVAL_MISMATCH"}
UNKNOWN = {"status": "UNKNOWN", "reason": "EVIDENCE_UNAVAILABLE"}
UNSUPPORTED = {"status": "UNSUPPORTED", "reason": "UNSUPPORTED_PUBLICATION"}


def _relative(root):
    return (isinstance(root, str) and "\x00" not in root and "\\" not in root
            and not any(part in ("", ".", "..", ".git") for part in root.split("/")))


def _approved(grant, service):
    if (not isinstance(grant, dict) or grant.keys() - {"displayRouteSha256"} != FIELDS or grant["serviceId"] != service
            or not all(isinstance(grant[k], str) and grant[k] for k in FIELDS - {"sourceRoots", "privatePathSha256"})):
        return False
    private = grant["privatePathSha256"]
    visible = grant.get("displayRouteSha256", [])
    if not isinstance(private, list) or not private or not isinstance(visible, list):
        return False
    if not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{64}", v) for v in private + visible):
        return False
    roots = grant["sourceRoots"]
    return (all(re.fullmatch("[a-f0-9]{64}", grant[k]) for k in FIELDS - {"privatePathSha256"} if k.endswith("Sha256"))
            and re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", grant["revision"])
            and re.fullmatch(r"[A-Za-z0-9_.-]{1,120}", grant["module"]) and grant["module"] not in (".", "..")
            and isinstance(roots, list) and roots and all(_relative(root) for root in roots)
            and len(set(roots)) == len(roots))


def _read(path, maximum):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Expected regular file")
        raw = stream.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError("Input limit")
        return raw


def _link(snapshot, service, grant):
    selection = catalog.ServiceRepositoryReader(snapshot).repositories_for_service(service, limit=100)
    if selection["status"]["state"] == "AUTHORIZATION_RESTRICTED":
        return DENIED
    state = selection["sourceStatus"]["state"]
    if not selection["items"]:
        return UNKNOWN
    link = next((item for item in selection["items"]
                 if item["serviceRepositoryLinkId"] == grant["linkId"]), None)
    if link is not None:
        repo = link["repository"]
    elif selection["truncated"]:
        # Only an explicit page limit permits looking beyond the returned items.
        # The reader checks access across all links before applying that limit.
        link = snapshot.links.get(grant["linkId"])
        if not link or link["serviceId"] != service:
            return UNKNOWN
        repo = snapshot.repositories[link["repositoryId"]]
    else:
        return UNKNOWN
    if any(row["status"]["state"] not in ("AVAILABLE", "PARTIAL") for row in (link, repo)):
        return UNKNOWN
    if link["trust"] not in ("DECLARED", "VERIFIED") or repo["sourceKind"] != "git":
        return UNKNOWN
    scope = link["pathScope"]
    if repo["sourceRef"] != grant["sourceRef"]:
        return MISMATCH
    if scope not in (".", "**"):
        prefix = scope.removesuffix("/**")
        if any(root != prefix and not root.startswith(prefix + "/") for root in grant["sourceRoots"]):
            return MISMATCH
    return "PARTIAL" if selection["truncated"] or state != "AVAILABLE" else state


def _source(raw, grant, catalog_status, limit):
    data = json.loads(raw.decode(), object_pairs_hook=catalog._pairs, parse_constant=catalog._constant)
    if data["schema"] != "jjamtong.service-source.v1":
        return UNSUPPORTED
    service, provenance = data["service"], data["provenance"]
    if service["revision"] in (None, "", "unknown") or not provenance["repositoryFingerprintSha256"]:
        return UNKNOWN
    if (service["revision"] != grant["revision"] or service["dirty"] is not False
            or provenance["repositoryFingerprintSha256"] != grant["repositoryFingerprintSha256"]):
        return MISMATCH
    layout = provenance["sourceLayout"]
    if layout["schema"] != "jjamtong.source-layout.v1" or service["scope"] != "SOURCE_DECLARATIONS":
        return UNSUPPORTED
    if provenance_sha256(layout) != provenance["sourceLayoutFingerprintSha256"]:
        return MISMATCH
    roots = grant["sourceRoots"]
    module = grant["module"]
    ids = [row["id"] for row in layout["modules"]]
    if len(ids) != len(set(ids)) or not all(isinstance(row["sourceRoots"], list) and row["sourceRoots"]
                                           for row in layout["modules"]):
        return UNKNOWN
    selected = [row["sourceRoots"] for row in layout["modules"] if row["id"] == module]
    if selected != [sorted(roots)]:
        return MISMATCH
    all_roots = [root for row in layout["modules"] for root in row["sourceRoots"]]
    if not all(_relative(root) for root in all_roots):
        return UNKNOWN
    ordered = sorted(root + "/" for root in all_roots)
    if any(b.startswith(a) for a, b in zip(ordered, ordered[1:])):
        return UNKNOWN
    modules = [row for row in data["modules"] if row["id"] == module]
    metrics = data["metrics"]
    if (any(type(metrics[k]) is not int or metrics[k] < 0
            for k in ("sourceFiles", "parsedFiles", "failedFiles", "methodCount", "routeCount"))
            or not all(isinstance(data[k], list) for k in ("endpoints", "methods", "fileDiagnostics", "limitations"))
            or metrics["methodCount"] != len(data["methods"])
            or len(modules) != 1 or type(modules[0]["routes"]) is not int
            or modules[0]["routes"] != sum(r["module"] == module for r in data["endpoints"])
            or data["metrics"]["routeCount"] != len(data["endpoints"])):
        return UNKNOWN
    capture = provenance["inputCapture"]
    if (capture["mode"] != "PRIVATE_STAGED_SELECTED_JAVA_V1"
            or capture["digestAlgorithm"] != "SHA-256"):
        return UNSUPPORTED
    if (type(capture["entryCount"]) is not int or capture["entryCount"] != metrics["sourceFiles"]
            or not capture["manifestSha256"]):
        return UNKNOWN
    if capture["manifestSha256"] != grant["revisionManifestSha256"]:
        return MISMATCH
    workspace = DeclarationWorkspace(data, set(grant.get("displayRouteSha256", [])),
                                     set(grant["privatePathSha256"]))
    items, gaps = declaration_page(workspace, module, roots, limit)
    if (metrics["failedFiles"] or metrics["parsedFiles"] != metrics["sourceFiles"]
            or not modules[0]["sourceFiles"] or data["limitations"] or data["fileDiagnostics"]):
        gaps.add("SOURCE_COLLECTION_GAP")
    if catalog_status == "PARTIAL":
        gaps.add("CATALOG_PARTIAL")
    return {"status": "PARTIAL" if gaps else "AVAILABLE", "items": items, "reasons": sorted(gaps),
            "provenance": {k: grant[k] for k in ("snapshotId", "catalogSha256", "sourceSha256",
                                                "serviceId", "linkId", "revision", "revisionManifestSha256", "module")}}


def open_service(catalog_path, source_path, service, approval, limit=100):
    try:
        if not _approved(approval, service):
            return DENIED
        if type(limit) is not int or not 1 <= limit <= 100:
            return UNSUPPORTED
        raw = _read(catalog_path, catalog._MAX_BYTES)
        snapshot = catalog.CatalogSnapshot(raw, approval["snapshotId"], approval["catalogSha256"],
                                           approval["tenantId"])
        state = _link(snapshot, service, approval)
        if isinstance(state, dict):
            return state
        raw = _read(source_path, 256 * 1024 * 1024)
        if hashlib.sha256(raw).hexdigest() != approval["sourceSha256"]:
            return MISMATCH
        return _source(raw, approval, state, limit)
    except ValueError as error:
        if str(error) in ("CATALOG_SCOPE_MISMATCH", "CATALOG_DIGEST_MISMATCH"):
            return MISMATCH
        if str(error) == "UNSUPPORTED_CATALOG_SCHEMA":
            return UNSUPPORTED
        return UNKNOWN
    except (OSError, TypeError, AttributeError, KeyError, IndexError, RecursionError, OverflowError):
        return UNKNOWN


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--service-id", required=True)
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    raw = sys.stdin.buffer.read(65537)
    if len(raw) > 65536:
        print(json.dumps({"status": "UNSUPPORTED", "reason": "APPROVAL_SIZE_LIMIT"}))
        return 2
    try:
        grant = json.loads(raw, object_pairs_hook=catalog._pairs)
    except (ValueError, RecursionError):
        grant = None
    result = open_service(args.catalog, args.source, args.service_id, grant, args.limit)
    print(json.dumps(result, ensure_ascii=True))
    return 0 if result["status"] in ("AVAILABLE", "PARTIAL") else 2


if __name__ == "__main__":
    sys.exit(main())
