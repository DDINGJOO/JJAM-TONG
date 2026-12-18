"""Fail-closed join of a verified artifact index and allowlisted OTLP span evidence.

Resource metadata is a caller assertion, not remote build provenance attestation.
The selected OTel agent supplies names but no JVM descriptors. Unique resolution
is therefore explicitly derived from this exact index, never reported as emitted.
"""
from collections import Counter
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

BUILD_FIELDS = ("repository", "revision", "build", "module", "artifactSha256")
RESOURCE_KEYS = {key: "jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key)
                 for key in BUILD_FIELDS}
RESOURCE_KEYS["configSha256"] = "jjamtong.config.sha256"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
IDENTIFIER = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
MAX_BYTES = 10 * 1024 * 1024
TRACE_RECORD_LIMIT = 100
DIAGNOSTIC_PAGE_SIZE = 20
TRACE_CANDIDATE_LIMIT = 10000


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def file_digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def build_identity(value):
    result = {}
    for key in BUILD_FIELDS:
        item = value.get(key)
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            raise ValueError("Missing or invalid build field: " + key)
        result[key] = item
    result["artifactSha256"] = result["artifactSha256"].lower()
    if not HEX64.fullmatch(result["artifactSha256"]):
        raise ValueError("Invalid artifact digest")
    return result


def method_key(method):
    return tuple(method[key] for key in ("module", "class", "name", "descriptor"))


def _source_files(root):
    root = Path(root)
    files = {}
    for path in root.rglob("*.java"):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected regular Java source files")
        files[path.relative_to(root).as_posix()] = file_digest(path)
    return files


def _tree_digest(files):
    # Match the Java adapter's full POSIX path order, not pathlib component order.
    entries = (path + "\0" + files[path] + "\n" for path in sorted(files))
    return hashlib.sha256("".join(entries).encode()).hexdigest()


def source_digest(root):
    return _tree_digest(_source_files(root))


def create_index(analysis, manifest, artifact, sources, run_id):
    """Verify local input bytes before publishing an immutable analysis snapshot."""
    if not IDENTIFIER.fullmatch(run_id):
        raise ValueError("Invalid analysis run ID")
    identity = build_identity(manifest)
    if manifest.get("sourceState") != "clean":
        raise ValueError("Final evidence requires a clean-source manifest")
    if analysis.get("schema") != "jjamtong.methods.v1" or analysis.get("module") != identity["module"]:
        raise ValueError("Unsupported schema or module")
    if build_identity(analysis.get("metadata", {})) != identity:
        raise ValueError("Analysis/manifest build mismatch")
    if file_digest(artifact) != identity["artifactSha256"] or analysis["input"]["artifactSha256"] != identity["artifactSha256"]:
        raise ValueError("Artifact bytes mismatch")
    actual_sources = _source_files(sources)
    if analysis["input"]["sourceTreeSha256"] != _tree_digest(actual_sources):
        raise ValueError("Analysis source bytes mismatch")
    listed = manifest.get("sourceFiles")
    if not actual_sources or not isinstance(listed, list):
        raise ValueError("Build manifest source set mismatch")
    seen = set()
    for entry in listed:
        path = entry.get("path") if isinstance(entry, dict) else None
        if (not isinstance(path, str) or path in seen or path not in actual_sources
                or entry.get("sha256") != actual_sources[path]):
            raise ValueError("Build manifest source entry mismatch or duplicate")
        seen.add(path)
    if seen != actual_sources.keys():
        raise ValueError("Build manifest source set mismatch")
    tools = analysis["tools"]
    if set(tools) != {"javaparser", "wala"}:
        raise ValueError("Expected the two experimental static adapters")
    methods = {}
    for tool in tools.values():
        for item in tool["methods"]:
            key = method_key(item)
            if key[0] != identity["module"] or not all(isinstance(v, str) and v for v in key):
                raise ValueError("Invalid method identity")
            methods[key] = dict(zip(("module", "class", "name", "descriptor"), key))
    if not methods:
        raise ValueError("Empty method inventory is not successful analysis")
    config = {"scope": analysis["scope"], "schema": analysis["schema"],
              "adapter": analysis["provenance"]["adapterVersion"],
              "tools": {key: {field: value.get(field) for field in
                               ("version", "algorithm", "entrypoints", "reflectionPolicy")}
                        for key, value in tools.items()}}
    result = {"schema": "jjamtong.method-index.v1", "analysisRunId": run_id,
              "buildIdentity": identity, "configSha256": digest(config), "config": config,
              "input": analysis["input"], "provenance": analysis["provenance"],
              "methods": [methods[key] for key in sorted(methods)],
              "staticEvidence": tools, "limitations": analysis["limitations"],
              "identityAssurance": "local bytes checked against caller-supplied manifest; not build attestation"}
    result["indexSha256"] = digest(result)
    return result


def validate_index(index):
    body = {key: value for key, value in index.items() if key != "indexSha256"}
    if index.get("schema") != "jjamtong.method-index.v1" or digest(body) != index.get("indexSha256"):
        raise ValueError("Index digest or schema mismatch")
    build_identity(index["buildIdentity"])
    if not index.get("methods") or digest(index["config"]) != index["configSha256"]:
        raise ValueError("Missing inventory or altered configuration")
    return index


def save_index(index, store):
    validate_index(index)
    run_id = index["analysisRunId"]
    if not IDENTIFIER.fullmatch(run_id):
        raise ValueError("Invalid analysis run ID")
    destination = Path(store) / (run_id + ".json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive create: no implicit overwrite or latest-pointer mutation.
    data = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode()) > MAX_BYTES:
        raise ValueError("Index exceeds 10 MiB")
    descriptor, temporary = tempfile.mkstemp(prefix=".index-", dir=destination.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, destination)  # atomic publish; fails if this run already exists
    finally:
        Path(temporary).unlink()
    return destination


def load_index(store, run_id):
    if not IDENTIFIER.fullmatch(run_id):
        raise ValueError("Invalid analysis run ID")
    destination = Path(store) / (run_id + ".json")
    if not destination.is_file():
        return None
    if destination.stat().st_size > MAX_BYTES:
        raise ValueError("Index exceeds 10 MiB")
    index = validate_index(json.loads(destination.read_text()))
    if index["analysisRunId"] != run_id:
        raise ValueError("Analysis run mismatch")
    return index


def _valid_key(key):
    return (isinstance(key, (tuple, list)) and len(key) == 4
            and all(isinstance(v, str) and v.strip() for v in key))


def _record_key(record):
    if isinstance(record, dict):
        key = tuple(record.get(field) for field in ("module", "class", "name", "descriptor"))
        if _valid_key(key):
            return key
    return None


def _declaration(tool, key):
    if not isinstance(tool, dict) or not isinstance(tool.get("methods"), list):
        return "NOT_COLLECTED"
    matches = []
    for method in tool["methods"]:
        candidate = _record_key(method)
        if candidate is None:
            return "UNKNOWN"
        if candidate == key:
            matches.append(method)
    if not matches:
        return "NOT_INDEXED"
    if len(matches) > 1:
        return "AMBIGUOUS"
    flags = tuple(matches[0].get(field) for field in ("hasBody", "abstract", "native"))
    if not all(type(v) is bool for v in flags):
        return "UNKNOWN"
    return {(True, False, False): "WITH_BODY", (False, True, False): "ABSTRACT",
            (False, False, True): "NATIVE"}.get(flags, "UNKNOWN")


def _diagnostic_pages(records, key, offset, *, inventory=None):
    """Page missing and ambiguous endpoints independently in one pass over calls."""
    if not isinstance(records, list):
        return None
    pages = {name: {"count": 0, "sites": [], "offset": offset}
             for name in (("danglingCalls", "ambiguousCalls") if inventory is not None else ("reported",))}

    def add(group, reason, **counts):
        page = pages[group]
        if offset <= page["count"] < offset + DIAGNOSTIC_PAGE_SIZE:
            site = {"reason": reason, **counts}
            for name in ("line", "bytecodeIndex"):
                if name in record:
                    site[name] = record[name]
            if target:
                site["target"] = list(target)
            page["sites"].append(site)
        page["count"] += 1

    for record in records:
        if not isinstance(record, dict):
            return None
        caller = _record_key(record.get("caller"))
        target = _record_key(record.get("target"))
        if ("caller" in record and caller is None) or ("target" in record and target is None):
            return None
        # Match the index contract. Producers use -1 for an unknown location.
        for name in ("line", "bytecodeIndex"):
            if name in record and (type(record[name]) is not int or record[name] < -1):
                return None
        if inventory is None:
            reason = record.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                return None
            if caller == key:
                add("reported", reason)
            continue
        if caller is None or target is None:
            return None
        if caller != key:
            continue
        callers, targets = inventory[caller], inventory[target]
        if not callers:
            add("danglingCalls", "CALLER_NOT_INDEXED" if targets else "CALLER_AND_TARGET_NOT_INDEXED")
        elif not targets:
            add("danglingCalls", "TARGET_NOT_INDEXED")
        if callers > 1 or targets > 1:
            add("ambiguousCalls", "AMBIGUOUS_DECLARATION", callerCount=callers, targetCount=targets)

    for page in pages.values():
        end = offset + len(page["sites"])
        page["truncated"] = page["count"] > len(page["sites"])
        page["nextOffset"] = end if end < page["count"] else None
    return pages


def _call_diagnostics(tool, key, offset):
    if not isinstance(tool, dict):
        tool = {}
    result = {"danglingCalls": None, "ambiguousCalls": None}
    for field in ("unresolved", "excluded"):
        pages = _diagnostic_pages(tool.get(field), key, offset)
        result[field] = pages["reported"] if pages else None
    if isinstance(tool.get("methods"), list):
        inventory = Counter(_record_key(m) for m in tool["methods"])
        if None not in inventory and all(item[0] == key[0] for item in inventory):
            pages = _diagnostic_pages(tool.get("calls"), key, offset, inventory=inventory)
            if pages:
                result.update(pages)
    return result


def declaration_evidence(index, key, *, diagnostic_offset=0):
    """Compare exact declarations without inferring execution from static calls."""
    if type(diagnostic_offset) is not int or diagnostic_offset < 0:
        raise ValueError("Expected a nonnegative diagnostic offset")
    if index is None:
        return {"status": "UNRESOLVED", "reason": "HISTORY_NOT_COLLECTED"}
    validate_index(index)
    if not _valid_key(key):
        raise ValueError("Expected a full method key")
    key = tuple(key)
    result = {"analysisRunId": index["analysisRunId"], "indexSha256": index["indexSha256"],
              "buildIdentity": index["buildIdentity"], "method": list(key)}
    if key[0] != index["buildIdentity"]["module"]:
        return dict(result, status="MISMATCH", reason="MODULE_MISMATCH")
    tools = index.get("staticEvidence")
    if not isinstance(tools, dict):
        tools = {}
    source = _declaration(tools.get("javaparser"), key)
    bytecode = _declaration(tools.get("wala"), key)
    known = {"WITH_BODY", "ABSTRACT", "NATIVE"}
    status = "UNRESOLVED"
    if source in known or bytecode in known:
        status = "MATCHED" if source == bytecode else "PARTIAL"
    if status == "MATCHED" and sum(_record_key(m) == key for m in index["methods"]) != 1:
        status = "PARTIAL"
    diagnostics = {name: _call_diagnostics(tools.get(name), key, diagnostic_offset)
                   for name in ("javaparser", "wala")}
    return dict(result, status=status, javaparser=source, wala=bytecode, callDiagnostics=diagnostics)


def attributes(values):
    result = {}
    for item in values:
        key, value = item.get("key"), item.get("value", {})
        if key in result:
            raise ValueError("Duplicate OTLP attribute")
        if "stringValue" in value:
            result[key] = value["stringValue"]
    return result


def valid_id(value, size):
    return (isinstance(value, str) and re.fullmatch("[0-9a-f]{" + str(size) + "}", value)
            is not None and int(value, 16) != 0)


def read_otlp(path):
    """Read logging-otlp ResourceSpans messages, discarding all payload fields.

    A byte limit is a persistence boundary, not a claim that the application or
    SDK has stopped generating spans. Raw test logs remain private/ignored.
    """
    spans, reasons, consumed = [], [], 0
    # A caller may already have verified the digest of these exact bytes.
    with (BytesIO(path) if isinstance(path, bytes) else Path(path).open("rb")) as stream:
        while True:
            raw = stream.readline(MAX_BYTES + 1)
            if not raw:
                break
            consumed += len(raw)
            if consumed > MAX_BYTES:
                reasons.append("OUTPUT_BYTE_LIMIT")
                break
            line = raw.decode("utf-8", errors="replace")
            start = line.find("{")
            if start < 0:
                continue
            try:
                message = json.loads(line[start:])
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict) or "resource" not in message or "scopeSpans" not in message:
                continue
            try:
                raw_resource = attributes(message["resource"].get("attributes", []))
            except ValueError:
                reasons.append("DUPLICATE_RESOURCE_ATTRIBUTE")
                continue
            resource = {key: raw_resource[value] for key, value in RESOURCE_KEYS.items() if value in raw_resource}
            for scope in message["scopeSpans"]:
                for span in scope.get("spans", []):
                    try:
                        attrs = attributes(span.get("attributes", []))
                    except ValueError:
                        reasons.append("DUPLICATE_SPAN_ATTRIBUTE")
                        continue
                    trace, span_id = span.get("traceId"), span.get("spanId")
                    parent = span.get("parentSpanId") or None
                    if not valid_id(trace, 32) or not valid_id(span_id, 16) or (parent and not valid_id(parent, 16)):
                        reasons.append("INVALID_SPAN_ID")
                        continue
                    links = [{"traceId": link["traceId"], "spanId": link["spanId"]}
                             for link in span.get("links", [])
                             if valid_id(link.get("traceId"), 32) and valid_id(link.get("spanId"), 16)]
                    spans.append({"traceId": trace, "spanId": span_id, "parentSpanId": parent,
                                  "resource": resource, "class": attrs.get("code.namespace"),
                                  "method": attrs.get("code.function"), "links": links,
                                  "startTimeUnixNano": span.get("startTimeUnixNano"),
                                  "endTimeUnixNano": span.get("endTimeUnixNano"),
                                  "error": span.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")})
    return {"spans": spans, "collectionReasons": sorted(set(reasons)), "consumedBytes": consumed,
            "policy": "allowlist-v1; arguments, return bodies, SQL, URL, events and exception messages discarded"}


def _scope_rejection(resource, identity, telemetry_config):
    try:
        observed = build_identity(resource)
    except ValueError:
        return "MISSING_BUILD_IDENTITY"
    if observed != identity:
        return "BUILD_IDENTITY_MISMATCH"
    config = resource.get("configSha256")
    if not isinstance(config, str) or not HEX64.fullmatch(config):
        return "MISSING_CAPTURE_TELEMETRY_CONFIG"
    if config != telemetry_config:
        return "TELEMETRY_CONFIG_MISMATCH"
    return None


def _trace_symbol_issue(methods, key):
    """A descriptor-free span needs one complete, matching declaration."""
    if not isinstance(methods, list):
        return "METHOD_NOT_INDEXED"
    name = key[1:3]
    found = False
    possible = 0
    for method in methods:
        candidate = _record_key(method)
        if candidate is None:
            return "METHOD_NOT_INDEXED"
        if candidate[1:3] == name:
            possible += 1
            found = found or candidate == key
    if not found:
        return "METHOD_NOT_INDEXED"
    if possible > 1:
        return "AMBIGUOUS_CODE_SYMBOL"
    return None


def method_trace_candidates(index, collection, analyzer, key, telemetry_config, limit, offset):
    """Find Trace IDs whose scoped, deduplicated detail can show this method."""
    def response(status, reasons, counts=None):
        counts = counts or {}
        ids = sorted(counts)[:TRACE_CANDIDATE_LIMIT]
        return {"status": status, "reasons": sorted(reasons),
                "traces": [{"traceId": trace_id, "matchingSpanRecords": counts[trace_id]}
                           for trace_id in ids[offset:offset + limit]],
                "hasMore": len(ids) > offset + limit, "offset": offset, "limit": limit}

    tools = index.get("staticEvidence")
    tool = tools.get(analyzer) if isinstance(tools, dict) else None
    methods = tool.get("methods") if isinstance(tool, dict) else None
    issue = _trace_symbol_issue(methods, key)
    if issue:
        return response("UNRESOLVED", {issue})
    if collection is None:
        return response("UNRESOLVED", {"TRACE_CAPTURE_NOT_CONFIGURED"})
    if not isinstance(telemetry_config, str) or not HEX64.fullmatch(telemetry_config):
        return response("UNRESOLVED", {"MISSING_TELEMETRY_CONFIG"})
    issue = _trace_symbol_issue(index.get("methods"), key)
    if issue:
        return response("UNRESOLVED", {issue})

    name = key[1:3]
    collection_reasons = set(collection["collectionReasons"])
    scope_reasons, seen, conflicts = set(), {}, set()
    counts = {}
    for item in collection["spans"]:
        matches_name = (item["class"], item["method"]) == name
        rejection = _scope_rejection(item["resource"], index["buildIdentity"], telemetry_config)
        if rejection:
            if matches_name:
                scope_reasons.add(rejection)
            continue
        trace_id, span_id = item["traceId"], item["spanId"]
        trace_spans = seen.setdefault(trace_id, {})
        previous = trace_spans.get(span_id)
        if previous is not None:
            if previous != item:
                conflicts.add(trace_id)
                if matches_name or (previous["class"], previous["method"]) == name:
                    collection_reasons.add("CONFLICTING_SPAN_REPLAY")
            continue
        trace_spans[span_id] = item
        if matches_name:
            if len(trace_spans) <= TRACE_RECORD_LIMIT:
                counts[trace_id] = counts.get(trace_id, 0) + 1
            else:
                collection_reasons.add("PER_TRACE_RECORD_LIMIT")

    for trace_id in conflicts & counts.keys():
        del counts[trace_id]
        collection_reasons.add("CONFLICTING_SPAN_REPLAY")

    if len(counts) > TRACE_CANDIDATE_LIMIT:
        collection_reasons.add("TRACE_CANDIDATE_LIMIT")
    reasons = collection_reasons | scope_reasons
    if counts:
        return response("PARTIAL" if reasons else "MATCHED", reasons, counts)
    unknown_scope = {"MISSING_BUILD_IDENTITY", "MISSING_CAPTURE_TELEMETRY_CONFIG"}
    if collection_reasons or scope_reasons & unknown_scope:
        return response("UNRESOLVED", reasons)
    if scope_reasons:
        return response("MISMATCH", scope_reasons)
    return response("EMPTY", {"NO_MATCHING_SPANS"})


def query(index, collection, trace_id, telemetry_config=None, per_trace_limit=TRACE_RECORD_LIMIT):
    if not valid_id(trace_id, 32) or not isinstance(per_trace_limit, int) or per_trace_limit < 1:
        raise ValueError("Invalid trace ID or collection limit")
    if index is None:
        return {"status": "UNRESOLVED", "reason": "HISTORY_NOT_COLLECTED", "traceId": trace_id}
    validate_index(index)
    if not isinstance(telemetry_config, str) or not HEX64.fullmatch(telemetry_config):
        return {"status": "UNRESOLVED", "reason": "MISSING_TELEMETRY_CONFIG",
                "traceId": trace_id, "analysisRunId": index["analysisRunId"]}
    reasons = set(collection["collectionReasons"])
    candidates = {}
    for item in index["methods"]:
        candidates.setdefault((item["class"], item["name"]), []).append(item)
    selected, seen, rejected = [], {}, []
    for item in collection["spans"]:
        if item["traceId"] != trace_id:
            continue
        rejection = _scope_rejection(item["resource"], index["buildIdentity"], telemetry_config)
        if rejection:
            # Preserve the existing detail response's reason codes.
            if rejection == "MISSING_CAPTURE_TELEMETRY_CONFIG":
                rejection = "TELEMETRY_CONFIG_MISMATCH"
            rejected.append({"spanId": item["spanId"], "reason": rejection})
            continue
        span_id = item["spanId"]
        if span_id in seen:
            if seen[span_id] != item:
                raise ValueError("Conflicting span replay")
            continue
        seen[span_id] = item
        if len(selected) >= per_trace_limit:
            reasons.add("PER_TRACE_RECORD_LIMIT")
            continue
        possible = candidates.get((item["class"], item["method"]), [])
        record = dict(item)
        record["symbolCandidates"] = possible
        record["symbolStatus"] = ("unique-name-resolved" if len(possible) == 1
                                  else "UNRESOLVED_CODE_SYMBOL")
        record["symbolReason"] = ("sole class/name candidate in this exact index; descriptor derived"
                                  if len(possible) == 1 else "OTel method span supplies no JVM descriptor")
        selected.append(record)
    present = {item["spanId"] for item in selected}
    edges = [{"parentSpanId": item["parentSpanId"], "childSpanId": item["spanId"],
              "relation": "observed-span-parent", "parentState": "collected" if item["parentSpanId"] in present
              else "external-or-not-collected"}
             for item in selected if item["parentSpanId"]]
    if any(edge["parentState"] == "external-or-not-collected" for edge in edges):
        reasons.add("PARENT_EXTERNAL_OR_NOT_COLLECTED")
    reasons.update(item["reason"] for item in rejected)
    if not selected:
        reasons.add("NO_MATCHING_SPANS")
    # Missing spans alone cannot distinguish sampling, out-of-scope, native,
    # exporter loss or an unexecuted path. Independent controls supply that cause.
    return {"status": "OBSERVED" if selected and not reasons else "PARTIAL" if selected else
            "MISMATCH" if "BUILD_IDENTITY_MISMATCH" in reasons else "UNRESOLVED",
            "traceId": trace_id, "analysisRunId": index["analysisRunId"],
            "indexSha256": index["indexSha256"], "analysisConfigSha256": index["configSha256"],
            "buildIdentity": index["buildIdentity"], "spans": selected, "edges": edges,
            "rejected": rejected, "collectionReasons": sorted(reasons),
            "limitations": ["Span parentage is observed context, not proof of a synchronous source call.",
                            "No spans does not prove non-execution; collection completeness needs an independent oracle."]}
