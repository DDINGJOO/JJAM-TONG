#!/usr/bin/env python3
"""Verify local Community MSA OTLP evidence without starting or changing services.

This is fixture glue for ``enterprise/run.py`` in the separate local sandbox, not
a reusable platform collector.  It only reads explicit state files and writes a
sanitized verdict.  Missing evidence is a failure, never an inferred success.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path


MODULES = ("community-command", "community-projection", "community-query")
HEX = re.compile(r"^[0-9a-fA-F]+$")


def collector_files(directory):
    """Include the Collector's timestamp-before-extension rotation filenames."""
    return sorted(path for path in directory.glob("traces*.jsonl*")
                  if path.is_file() and not path.is_symlink())
SPAN_KINDS = {1: "INTERNAL", 2: "SERVER", 3: "CLIENT", 4: "PRODUCER", 5: "CONSUMER"}
MAX_CAUSAL_HOPS = 128


def attribute_value(value):
    """Return a scalar OTLP AnyValue without exposing arbitrary structured data."""
    if not isinstance(value, dict):
        return value if isinstance(value, (str, int, float, bool)) else None
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in value and isinstance(value[key], (str, int, float, bool)):
            return value[key]
    return None


def attributes(items):
    result = {}
    for item in items or []:
        if isinstance(item, dict) and isinstance(item.get("key"), str):
            value = attribute_value(item.get("value"))
            if value is not None:
                result[item["key"]] = str(value)
    return result


def normalize_id(value, width):
    """Accept only the exporter’s exact full-width hexadecimal ID representation."""
    if isinstance(value, str) and len(value) == width and HEX.fullmatch(value):
        return value.lower()
    return None


def normalize_span_kind(value):
    """Normalize OTLP numeric enums and their JSON-name forms."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return SPAN_KINDS.get(value)
    if isinstance(value, str):
        text = value.strip().upper()
        if text.isdigit():
            return SPAN_KINDS.get(int(text))
        name = text.removeprefix("SPAN_KIND_")
        return name if name in SPAN_KINDS.values() else None
    return None


def load_spans(paths):
    """Read standard OTLP JSON ResourceSpans from current and rotated JSONL files."""
    spans, errors = [], []
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            errors.append(f"cannot read {path.name}: {error.__class__.__name__}")
            continue
        for number, line in enumerate(lines, 1):
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                errors.append(f"invalid JSON at {path.name}:{number}")
                continue
            resources = item.get("resourceSpans", []) if isinstance(item, dict) and "resourceSpans" in item else [item]
            if not isinstance(resources, list):
                errors.append(f"invalid ResourceSpans at {path.name}:{number}")
                continue
            for resource_span in resources:
                if not isinstance(resource_span, dict):
                    continue
                resource = attributes((resource_span.get("resource") or {}).get("attributes"))
                for scope in resource_span.get("scopeSpans", []) or []:
                    if not isinstance(scope, dict):
                        continue
                    for raw in scope.get("spans", []) or []:
                        if not isinstance(raw, dict):
                            continue
                        trace_id, span_id = normalize_id(raw.get("traceId"), 32), normalize_id(raw.get("spanId"), 16)
                        if not trace_id or not span_id:
                            errors.append(f"unsupported or missing hex span ID at {path.name}:{number}")
                            continue
                        start, end = raw.get("startTimeUnixNano"), raw.get("endTimeUnixNano")
                        try:
                            start, end = int(start), int(end)
                        except (TypeError, ValueError):
                            start = end = None
                        links = []
                        for link in raw.get("links", []) or []:
                            if not isinstance(link, dict):
                                continue
                            linked_trace = normalize_id(link.get("traceId"), 32)
                            linked_span = normalize_id(link.get("spanId"), 16)
                            if linked_trace and linked_span:
                                links.append((linked_trace, linked_span))
                        spans.append({
                            "trace_id": trace_id, "span_id": span_id,
                            "parent_id": normalize_id(raw.get("parentSpanId"), 16),
                            "links": links,
                            "name": str(raw.get("name", "")), "kind": normalize_span_kind(raw.get("kind")),
                            "start": start, "end": end, "attributes": attributes(raw.get("attributes")),
                            "resource": resource, "source": path.name,
                        })
    return spans, errors


def expected_bundles(build, telemetry):
    expected = {}
    for module in MODULES:
        artifact, config = build.get("artifacts", {}).get(module), telemetry.get(module)
        if not isinstance(artifact, dict) or not isinstance(config, dict) or not isinstance(config.get("sha256"), str):
            raise ValueError(f"missing build or telemetry identity for {module}")
        expected[module] = {
            "service.name": module, "jjamtong.repository": str(artifact.get("repository", "")),
            "jjamtong.revision": str(artifact.get("revision", "")), "jjamtong.build": str(artifact.get("build", "")),
            "jjamtong.module": module, "jjamtong.artifact.sha256": str(artifact.get("artifactSha256", "")),
            "jjamtong.config.sha256": config["sha256"],
        }
        if any(not value for value in expected[module].values()):
            raise ValueError(f"empty expected identity value for {module}")
    return expected


def overlaps(first, second):
    return all(value is not None for value in (first["start"], first["end"], second["start"], second["end"])) and max(first["start"], second["start"]) < min(first["end"], second["end"])


def descendant(span, ancestor_key, by_key):
    """Follow only bounded same-trace parent edges."""
    seen = set()
    while span.get("parent_id") and len(seen) < MAX_CAUSAL_HOPS:
        key = (span["trace_id"], span["parent_id"])
        if key == ancestor_key:
            return True
        if key in seen:
            return False
        seen.add(key)
        span = by_key.get(key, {})
    return False


def causally_related(later, earlier, by_key):
    """Follow bounded parent/link evidence backwards; never infer from trace IDs."""
    earlier_key = (earlier["trace_id"], earlier["span_id"])
    pending = [(later["trace_id"], later["span_id"])]
    seen = set()
    while pending and len(seen) < MAX_CAUSAL_HOPS:
        key = pending.pop()
        if key in seen:
            continue
        seen.add(key)
        span = by_key.get(key)
        if not span:
            continue
        candidates = list(span["links"])
        if span.get("parent_id"):
            candidates.append((span["trace_id"], span["parent_id"]))
        for candidate in candidates:
            if candidate == earlier_key:
                return True
            if candidate not in seen:
                pending.append(candidate)
    return False


def is_http(span):
    attrs = span["attributes"]
    return any(key in attrs for key in ("http.request.method", "http.method", "url.full", "http.url"))


def consumer_group(span):
    """Return only an exporter-provided consumer-group identity, never a name guess."""
    for key in ("messaging.consumer.group.name", "messaging.kafka.consumer.group"):
        value = span["attributes"].get(key)
        if value:
            return value
    return None


def http_target(span, service):
    text = " ".join(str(span["attributes"].get(key, "")) for key in ("server.address", "net.peer.name", "http.url", "url.full", "peer.service")).lower()
    return service.removeprefix("community-") in text or service in text


def kafka_role(span, role):
    attrs = span["attributes"]
    text = " ".join([span["name"], *[str(attrs.get(key, "")) for key in ("messaging.system", "messaging.operation", "messaging.operation.name", "messaging.destination.name")]]).lower()
    return "kafka" in text and role in text


def compact_span(span):
    return {key: span[key] for key in ("trace_id", "span_id", "parent_id", "name", "start", "end", "source")}


def verify(state):
    build = json.loads((state / "build.json").read_text(encoding="utf-8"))
    telemetry = json.loads((state / "telemetry.json").read_text(encoding="utf-8"))
    verification_path = state / "verification.json"
    if not verification_path.is_file():
        return {"status": "UNPROVEN", "reasons": ["verification.json is absent; actual HTTP verification has not completed"]}
    verification = json.loads(verification_path.read_text(encoding="utf-8"))
    trace_paths = collector_files(state / "collector")
    if not trace_paths:
        return {"status": "UNPROVEN", "reasons": ["Collector traces.jsonl and rotated siblings are absent"]}
    spans, parse_errors = load_spans(trace_paths)
    expected = expected_bundles(build, telemetry)
    reasons = list(dict.fromkeys(parse_errors))
    by_module, matching_by_module = defaultdict(list), defaultdict(list)
    historical_by_module, invalid_current_by_module = defaultdict(list), defaultdict(list)
    identity_mismatches = defaultdict(set)
    for span in spans:
        service = span["resource"].get("service.name")
        if service in expected:
            by_module[service].append(span)
            observed_build = span["resource"].get("jjamtong.build")
            if observed_build and observed_build != expected[service]["jjamtong.build"]:
                historical_by_module[service].append(span)
                continue
            mismatch = [key for key, value in expected[service].items() if span["resource"].get(key) != value]
            if mismatch:
                identity_mismatches[service].update(mismatch)
                invalid_current_by_module[service].append(span)
            else:
                matching_by_module[service].append(span)
    identities = {module: {"allForService": len(by_module[module]), "exact": len(matching_by_module[module]),
                           "sameBuildInvalidOrUnknown": len(invalid_current_by_module[module])} for module in MODULES}
    historical = {module: len(historical_by_module[module]) for module in MODULES}
    for module, counts in identities.items():
        if identity_mismatches[module]:
            reasons.append(f"{module} resource identity mismatch or absence: {','.join(sorted(identity_mismatches[module]))}")
        if not counts["exact"]:
            reasons.append(f"no spans with complete resource identity for {module}")

    # Only spans with the exact selected build/configuration identity may prove a graph.
    current_spans = [span for module in MODULES for span in matching_by_module[module]]
    by_trace, by_key = defaultdict(list), {}
    for span in current_spans:
        by_trace[span["trace_id"]].append(span)
        by_key[(span["trace_id"], span["span_id"])] = span

    fanout = None
    for trace_id, trace_spans in by_trace.items():
        roots = [span for span in trace_spans if span["resource"].get("service.name") == "community-query" and is_http(span) and span["kind"] == "SERVER"]
        for root in roots:
            root_key = (root["trace_id"], root["span_id"])
            command = [span for span in trace_spans if span["resource"].get("service.name") == "community-command" and is_http(span) and span["kind"] == "SERVER" and descendant(span, root_key, by_key)]
            projection = [span for span in trace_spans if span["resource"].get("service.name") == "community-projection" and is_http(span) and span["kind"] == "SERVER" and descendant(span, root_key, by_key)]
            pair = next(((left, right) for left in command for right in projection if overlaps(left, right)), None)
            if pair:
                fanout = {"trace_id": trace_id, "query": compact_span(root), "command": compact_span(pair[0]), "projection": compact_span(pair[1])}
                break
        if fanout:
            break
    if not fanout:
        reasons.append("no same-trace query request with parent-connected command and projection HTTP server spans whose intervals overlap")

    post_trace_ids = {normalize_id(post.get("traceId"), 32) for post in verification.get("posts", []) if isinstance(post, dict)} - {None}
    if not post_trace_ids:
        reasons.append("verification.posts contains no valid creation traceId")
    causality = []
    for trace_id in post_trace_ids:
        origin = by_trace.get(trace_id, [])
        publishers = [span for span in current_spans if span["resource"].get("service.name") == "community-command" and "outboxpublisher" in span["name"].lower()]
        producers = [span for span in current_spans if span["resource"].get("service.name") == "community-command" and (kafka_role(span, "send") or kafka_role(span, "publish"))]
        consumers = [span for span in current_spans if span["resource"].get("service.name") == "community-projection" and (kafka_role(span, "receive") or kafka_role(span, "process"))]
        for publisher in publishers:
            if not any(causally_related(publisher, source, by_key) for source in origin):
                continue
            for producer in producers:
                if not causally_related(producer, publisher, by_key):
                    continue
                related = [consumer for consumer in consumers if consumer_group(consumer) and causally_related(consumer, producer, by_key)]
                groups = {}
                for consumer in related:
                    groups.setdefault(consumer_group(consumer), consumer)
                if len(groups) >= 2:
                    selected = [groups[group] for group in sorted(groups)[:2]]
                    causality.append({"trace_id": trace_id, "publisher": compact_span(publisher), "producer": compact_span(producer), "consumers": [compact_span(item) for item in selected], "consumerGroups": sorted(groups)[:2], "relation": "parent-or-link"})
                    break
            if causality:
                break
    if not causality:
        reasons.append("no creation trace proves publisher -> Kafka producer -> consumer processing in two distinct configured groups by parent edges or explicit span links")

    result = {"status": "PASS" if not reasons else "FAIL", "resourceIdentitySpanCounts": identities,
              "historicalOtherBuildSpanCounts": historical,
              "collectorFiles": [path.name for path in trace_paths], "spanCount": len(spans),
              "fanout": fanout, "postCausality": causality, "reasons": reasons}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True, help="explicit local fixture state directory")
    parser.add_argument("--output", type=Path, required=True, help="sanitized JSON verdict path")
    args = parser.parse_args()
    try:
        result = verify(args.state.resolve())
    except (OSError, ValueError, json.JSONDecodeError) as error:
        result = {"status": "FAIL", "reasons": [f"cannot evaluate local evidence: {error.__class__.__name__}: {error}"]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "output": str(args.output), "reasons": result.get("reasons", [])}, ensure_ascii=False))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
