"""Transactional, bounded ingestion of complete synthetic logging-otlp lines."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
from jjamtong.tools.method_evidence.evidence import (HEX64, IDENTIFIER, RESOURCE_KEYS, attributes,
                                            build_identity, read_otlp, valid_id)

MAX_LINE_BYTES = 1024 * 1024
MAX_BATCH_BYTES = 10 * 1024 * 1024
MAX_BATCH_SPANS = 1000
MAX_HTTP_METHOD_BYTES = 16
MAX_HTTP_ROUTE_BYTES = 2048


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def _source_identity(stat):
    return str(stat.st_dev), str(stat.st_ino)


def _http_metadata(span_kind, attrs):
    """Keep only direct, bounded SERVER route observations.

    This intentionally never reads span names, URL/path attributes, query
    strings, or bodies.  Invalid/incomplete HTTP metadata remains absent while
    the otherwise allowlisted span is still retained.
    """
    if span_kind not in (2, "SERVER", "SPAN_KIND_SERVER"):
        return None, None, None
    method = attrs.get("http.request.method")
    if method is None:
        method = attrs.get("http.method")
    route = attrs.get("http.route")
    if (not isinstance(method, str) or not 0 < len(method) <= MAX_HTTP_METHOD_BYTES
            or not method.isascii() or not method.isupper() or not method.isalpha()):
        return None, None, None
    if (not isinstance(route, str) or not 0 < len(route) <= MAX_HTTP_ROUTE_BYTES
            or not route.startswith("/") or "://" in route or "?" in route or "#" in route
            or any(ord(char) < 32 or ord(char) == 127 for char in route)):
        return None, None, None
    return "SERVER", method, route


def _validate_route(http_method, http_route):
    """Validate a caller's exact route selection with the ingest bounds."""
    span_kind, method, route = _http_metadata(2, {
        "http.request.method": http_method, "http.route": http_route,
    })
    if span_kind is None:
        raise ValueError("Invalid exact HTTP route")
    return method, route


def _parse_attributes(values, malformed_reason, duplicate_reason):
    """Read the narrow string attribute subset without trusting JSON shape."""
    if not isinstance(values, list):
        return None, malformed_reason
    for item in values:
        if not isinstance(item, dict):
            return None, malformed_reason
        key, value = item.get("key"), item.get("value")
        if not isinstance(key, str) or not isinstance(value, dict):
            return None, malformed_reason
        if "stringValue" in value and not isinstance(value["stringValue"], str):
            return None, malformed_reason
    try:
        return attributes(values), None
    except ValueError:
        return None, duplicate_reason


def _normalize_line(raw):
    """Return the same allowlisted span shape as method_evidence.read_otlp.

    This local adapter deliberately parses a single complete message instead of
    turning the file reader into a shared streaming API.
    """
    try:
        line = raw.decode("utf-8")
    except UnicodeDecodeError:
        return [], ["INVALID_UTF8"]
    start = line.find("{")
    if start < 0:
        return [], ["NOT_RESOURCE_SPANS"]
    try:
        message = json.loads(line[start:])
    except json.JSONDecodeError:
        return [], ["INVALID_RESOURCE_SPANS_JSON"]
    if not isinstance(message, dict) or "resource" not in message or "scopeSpans" not in message:
        return [], ["NOT_RESOURCE_SPANS"]
    if not isinstance(message["resource"], dict):
        return [], ["INVALID_RESOURCE"]
    resource_attrs, resource_reason = _parse_attributes(
        message["resource"].get("attributes", []), "INVALID_RESOURCE_ATTRIBUTES", "DUPLICATE_RESOURCE_ATTRIBUTE")
    if resource_reason:
        return [], [resource_reason]
    if not isinstance(message["scopeSpans"], list):
        return [], ["INVALID_SCOPE_SPANS"]
    resource = {key: resource_attrs[value] for key, value in RESOURCE_KEYS.items() if value in resource_attrs}
    spans, reasons = [], []
    for scope in message["scopeSpans"]:
        if not isinstance(scope, dict):
            reasons.append("INVALID_SCOPE")
            continue
        scope_spans = scope.get("spans", [])
        if not isinstance(scope_spans, list):
            reasons.append("INVALID_SPANS")
            continue
        for span in scope_spans:
            if not isinstance(span, dict):
                reasons.append("INVALID_SPAN")
                continue
            attrs, attrs_reason = _parse_attributes(
                span.get("attributes", []), "INVALID_SPAN_ATTRIBUTES", "DUPLICATE_SPAN_ATTRIBUTE")
            if attrs_reason:
                reasons.append(attrs_reason)
                continue
            trace_id, span_id = span.get("traceId"), span.get("spanId")
            parent = span.get("parentSpanId") or None
            if not valid_id(trace_id, 32) or not valid_id(span_id, 16) or (parent and not valid_id(parent, 16)):
                reasons.append("INVALID_SPAN_ID")
                continue
            raw_links = span.get("links", [])
            if not isinstance(raw_links, list) or not all(isinstance(link, dict) for link in raw_links):
                reasons.append("INVALID_SPAN_LINKS")
                continue
            status = span.get("status", {})
            if (not isinstance(status, dict) or ("code" in status
                                                  and (isinstance(status["code"], bool)
                                                       or not isinstance(status["code"], (int, str))))):
                reasons.append("INVALID_SPAN_STATUS")
                continue
            links = [{"traceId": link["traceId"], "spanId": link["spanId"]}
                     for link in raw_links
                     if valid_id(link.get("traceId"), 32) and valid_id(link.get("spanId"), 16)]
            span_kind, http_method, http_route = _http_metadata(span.get("kind"), attrs)
            spans.append({"traceId": trace_id, "spanId": span_id, "parentSpanId": parent,
                          "resource": resource, "class": attrs.get("code.namespace"),
                          "method": attrs.get("code.function"), "links": links,
                          "spanKind": span_kind, "httpMethod": http_method, "httpRoute": http_route,
                          "startTimeUnixNano": span.get("startTimeUnixNano"),
                          "endTimeUnixNano": span.get("endTimeUnixNano"),
                          "error": status.get("code") in (2, "STATUS_CODE_ERROR")})
    return spans, sorted(set(reasons))


class TraceIngest:
    """One source and one explicit immutable analysis selection per call."""
    def __init__(self, dsn):
        self.dsn = dsn
        self.evidence = PostgresEvidenceStore(dsn)

    def _connect(self):
        return psycopg.connect(self.dsn, connect_timeout=3,
                               options="-c statement_timeout=5000 -c lock_timeout=3000")

    def initialize(self):
        with self._connect() as conn:
            conn.execute(Path(__file__).with_name("schema.sql").read_text())

    @staticmethod
    def _validate(tenant, source_id, ref, telemetry_config):
        if not isinstance(tenant, str) or not IDENTIFIER.fullmatch(tenant):
            raise ValueError("Invalid tenant")
        if not isinstance(source_id, str) or not IDENTIFIER.fullmatch(source_id):
            raise ValueError("Invalid source ID")
        if not isinstance(telemetry_config, str) or not HEX64.fullmatch(telemetry_config):
            raise ValueError("Invalid expected telemetry config")
        if not isinstance(ref, SnapshotRef):
            raise ValueError("Exact analysis SnapshotRef required")
        if ref.tenant != tenant:
            raise ValueError("Analysis tenant differs from ingest tenant")

    def _selected_index(self, ref):
        index = self.evidence.load(ref)
        if index is None:
            return None
        return index

    @staticmethod
    def _candidate_map(index):
        result = {}
        for item in index["methods"]:
            result.setdefault((item["class"], item["name"]), []).append(item)
        return result

    def _cursor(self, conn, tenant, source_id, ref):
        return conn.execute(
            "SELECT device_id,inode_id,byte_offset,observed_size,recovery_reasons FROM "
            "jjamtong_trace_v1.source_cursor WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s",
            (tenant, source_id, ref.run_id, ref.index_sha256)).fetchone()

    @staticmethod
    def _complete_lines(path, offset):
        """Return bounded complete lines and an offset that never passes a partial line."""
        lines, bytes_read, reasons, next_offset = [], 0, [], offset
        with path.open("rb") as stream:
            stream.seek(offset)
            while bytes_read < MAX_BATCH_BYTES:
                budget = MAX_BATCH_BYTES - bytes_read
                remaining = min(MAX_LINE_BYTES + 1, budget + 1)
                raw = stream.readline(remaining)
                if not raw:
                    break
                if len(raw) > budget:
                    reasons.append('BATCH_BYTE_LIMIT' if bytes_read else 'RECORD_BYTE_LIMIT')
                    break
                if not raw.endswith(b"\n"):
                    reasons.append("PARTIAL_FINAL_LINE" if len(raw) <= MAX_LINE_BYTES else "PARTIAL_LINE_BYTE_LIMIT")
                    break
                if len(raw) > MAX_LINE_BYTES:
                    reasons.append("LINE_BYTE_LIMIT")
                    break
                lines.append(raw)
                next_offset += len(raw)
                bytes_read += len(raw)
            if bytes_read >= MAX_BATCH_BYTES:
                reasons.append("BATCH_BYTE_LIMIT")
        return lines, next_offset, bytes_read, sorted(set(reasons))

    def _before_commit(self):
        """A narrow test seam; production code performs no work here."""

    def ingest(self, tenant, source_id, path, ref, telemetry_config, max_batch_spans=None):
        self._validate(tenant, source_id, ref, telemetry_config)
        if max_batch_spans is None:
            max_batch_spans = MAX_BATCH_SPANS
        if type(max_batch_spans) is not int or not 1 <= max_batch_spans <= MAX_BATCH_SPANS:
            raise ValueError("Invalid ingest span limit")
        index = self._selected_index(ref)
        if index is None:
            return {"status": "REJECTED", "reasons": ["MISSING_ANALYSIS"], "accepted": 0, "rejected": 0}
        path = Path(path)
        stat = path.stat()
        device_id, inode_id = _source_identity(stat)
        candidates = self._candidate_map(index)
        with self._connect() as conn:
            cursor = self._cursor(conn, tenant, source_id, ref)
            offset, recovery = 0, []
            if cursor:
                old_device, old_inode, offset, old_size, prior_reasons = cursor
                # Waiting for unread bytes is recoverable. A consumed or lost
                # input boundary is not repaired by the next quiet poll.
                pending = {"PARTIAL_FINAL_LINE", "PARTIAL_LINE_BYTE_LIMIT", "BATCH_BYTE_LIMIT", "BATCH_SPAN_LIMIT"}
                recovery = [reason for reason in prior_reasons if reason not in pending]
                if (old_device, old_inode) != (device_id, inode_id):
                    offset = 0
                    recovery.append("SOURCE_ROTATED")
                elif stat.st_size < offset:
                    offset = 0
                    recovery.append("SOURCE_TRUNCATED")
                elif stat.st_size < old_size:
                    recovery.append("SOURCE_SIZE_CHANGED")
            lines, scanned_offset, scanned_bytes, scan_reasons = self._complete_lines(path, offset)
            reasons = list(recovery)
            outcomes, accepted, rejected, replayed, conflicts = [], 0, 0, 0, 0
            parsed, consumed_lines, next_offset, bytes_read = [], 0, offset, 0
            for raw in lines:
                spans, line_reasons = _normalize_line(raw)
                if len(spans) > max_batch_spans:
                    reasons.append("RECORD_SPAN_LIMIT")
                    break
                if len(parsed) + len(spans) > max_batch_spans:
                    reasons.append("BATCH_SPAN_LIMIT")
                    break
                consumed_lines += 1
                next_offset += len(raw)
                bytes_read += len(raw)
                if line_reasons and not spans:
                    outcomes.append((None, None, "REJECTED", line_reasons[0]))
                    rejected += 1
                for reason in line_reasons:
                    reasons.append(reason)
                parsed.extend(spans)
            if consumed_lines == len(lines):
                reasons.extend(scan_reasons)
            batch = conn.execute(
                "INSERT INTO jjamtong_trace_v1.ingest_batch "
                "(tenant_id,source_id,run_id,index_sha256,bytes_read,complete_lines,accepted,rejected,replayed,conflicts,reasons) "
                "VALUES (%s,%s,%s,%s,%s,%s,0,0,0,0,%s) RETURNING batch_id",
                (tenant, source_id, ref.run_id, ref.index_sha256, bytes_read, consumed_lines, Jsonb(sorted(set(reasons))))).fetchone()[0]
            for span in parsed:
                outcome, reason = self._write_span(conn, batch, tenant, source_id, ref, telemetry_config, index,
                                                   candidates, span)
                outcomes.append((span["traceId"], span["spanId"], outcome, reason))
                accepted += outcome == "ACCEPTED"
                rejected += outcome == "REJECTED"
                replayed += outcome == "REPLAYED"
                conflicts += outcome == "CONFLICT"
            for ordinal, (trace_id, span_id, outcome, reason) in enumerate(outcomes):
                conn.execute("INSERT INTO jjamtong_trace_v1.outcome VALUES (%s,%s,%s,%s,%s,%s)",
                             (batch, ordinal, trace_id, span_id, outcome, reason))
            conn.execute("UPDATE jjamtong_trace_v1.ingest_batch SET accepted=%s,rejected=%s,replayed=%s,conflicts=%s,reasons=%s "
                         "WHERE batch_id=%s", (accepted, rejected, replayed, conflicts, Jsonb(sorted(set(reasons))), batch))
            conn.execute("INSERT INTO jjamtong_trace_v1.source_cursor VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,clock_timestamp()) "
                         "ON CONFLICT (tenant_id,source_id,run_id,index_sha256) DO UPDATE SET "
                         "device_id=EXCLUDED.device_id,inode_id=EXCLUDED.inode_id,byte_offset=EXCLUDED.byte_offset,"
                         "observed_size=EXCLUDED.observed_size,recovery_reasons=EXCLUDED.recovery_reasons,updated_at=clock_timestamp()",
                         (tenant, source_id, ref.run_id, ref.index_sha256, device_id, inode_id, next_offset,
                          stat.st_size, Jsonb(sorted(set(reasons)))))
            self._before_commit()
        source = {"sourceId": source_id, "offset": next_offset, "observedSize": stat.st_size,
                  "freshness": "PARTIAL" if reasons else "CURRENT", "reasons": sorted(set(reasons))}
        return {"status": "PARTIAL" if reasons or conflicts else "INGESTED", "accepted": accepted,
                "rejected": rejected, "replayed": replayed, "conflicts": conflicts,
                "completeLines": consumed_lines, "bytesRead": bytes_read, "nextOffset": next_offset,
                "reasons": sorted(set(reasons)), "source": source,
                "budgets": {"lineBytes": MAX_LINE_BYTES, "batchBytes": MAX_BATCH_BYTES,
                "batchSpans": max_batch_spans},
                "analysisRunId": ref.run_id, "indexSha256": ref.index_sha256}

    def _write_span(self, conn, batch, tenant, source_id, ref, expected_config, index, candidates, span):
        try:
            identity = build_identity(span["resource"])
        except ValueError:
            return "REJECTED", "MISSING_BUILD_IDENTITY"
        if identity != index["buildIdentity"]:
            return "REJECTED", "BUILD_IDENTITY_MISMATCH"
        if span["resource"].get("configSha256") != expected_config:
            return "REJECTED", "TELEMETRY_CONFIG_MISMATCH"
        candidate_rows = candidates.get((span["class"], span["method"]), [])
        status = "unique-name-resolved" if len(candidate_rows) == 1 else "UNRESOLVED_CODE_SYMBOL"
        stored = {key: span[key] for key in ("traceId", "spanId", "parentSpanId", "links", "class", "method",
                                             "spanKind", "httpMethod", "httpRoute", "startTimeUnixNano",
                                             "endTimeUnixNano", "error")}
        fingerprint = _digest(stored)
        params = (tenant, source_id, ref.run_id, ref.index_sha256, span["traceId"], span["spanId"])
        prior = conn.execute("SELECT fingerprint FROM jjamtong_trace_v1.observation WHERE tenant_id=%s AND source_id=%s "
                             "AND run_id=%s AND index_sha256=%s AND trace_id=%s AND span_id=%s", params).fetchone()
        if prior:
            if prior[0] == fingerprint:
                return "REPLAYED", None
            conn.execute("INSERT INTO jjamtong_trace_v1.trace_state "
                         "(tenant_id,source_id,run_id,index_sha256,trace_id,partial_reasons,conflicting_span_ids,updated_at) "
                         "VALUES (%s,%s,%s,%s,%s,%s,%s,clock_timestamp()) "
                         "ON CONFLICT (tenant_id,source_id,run_id,index_sha256,trace_id) DO UPDATE SET "
                         "partial_reasons='[\"CONFLICTING_SPAN_REPLAY\"]'::jsonb,"
                         "conflicting_span_ids=(SELECT to_jsonb(array_agg(DISTINCT value)) FROM "
                         "jsonb_array_elements_text(jjamtong_trace_v1.trace_state.conflicting_span_ids || EXCLUDED.conflicting_span_ids) value),"
                         "updated_at=clock_timestamp()",
                         (tenant, source_id, ref.run_id, ref.index_sha256, span["traceId"], Jsonb(["CONFLICTING_SPAN_REPLAY"]),
                          Jsonb([span["spanId"]])))
            return "CONFLICT", "CONFLICTING_SPAN_REPLAY"
        conn.execute("INSERT INTO jjamtong_trace_v1.observation "
                     "(tenant_id,source_id,run_id,index_sha256,trace_id,span_id,fingerprint,parent_span_id,links,"
                     "class_name,method_name,span_kind,http_method,http_route,symbol_candidates,symbol_status,"
                     "start_time_unix_nano,end_time_unix_nano,error,batch_id) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                     (tenant, source_id, ref.run_id, ref.index_sha256, span["traceId"], span["spanId"], fingerprint,
                      span["parentSpanId"], Jsonb(span["links"]), span["class"], span["method"], span["spanKind"],
                      span["httpMethod"], span["httpRoute"],
                      Jsonb(candidate_rows), status, str(span["startTimeUnixNano"]) if span["startTimeUnixNano"] is not None else None,
                      str(span["endTimeUnixNano"]) if span["endTimeUnixNano"] is not None else None, span["error"], batch))
        return "ACCEPTED", None

    def query_trace(self, tenant, source_id, ref, trace_id, max_spans=None):
        """Return one exact trace, optionally materializing only a bounded prefix.

        ``max_spans`` is deliberately applied in SQL (with one sentinel row), so
        a federated reader cannot turn a single trace into an unbounded database
        materialization.  Existing callers retain the previous unbounded result.
        """
        self._validate(tenant, source_id, ref, "0" * 64)
        if not valid_id(trace_id, 32):
            raise ValueError("Invalid trace ID")
        if max_spans is not None and (type(max_spans) is not int or not 1 <= max_spans <= 1000):
            raise ValueError("Invalid trace span limit")
        if self._selected_index(ref) is None:
            return {"status": "UNRESOLVED", "traceId": trace_id, "reasons": ["MISSING_ANALYSIS"]}
        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT device_id,inode_id,byte_offset,observed_size,recovery_reasons,updated_at FROM "
                "jjamtong_trace_v1.source_cursor WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s",
                (tenant, source_id, ref.run_id, ref.index_sha256)).fetchone()
            query = ("SELECT span_id,parent_span_id,links,class_name,method_name,span_kind,http_method,http_route,"
                                "symbol_candidates,symbol_status,start_time_unix_nano,end_time_unix_nano,error "
                                "FROM jjamtong_trace_v1.observation "
                                "WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s AND trace_id=%s "
                                "ORDER BY span_id")
            values = (tenant, source_id, ref.run_id, ref.index_sha256, trace_id)
            if max_spans is not None:
                query += " LIMIT %s"
                values += (max_spans + 1,)
            rows = conn.execute(query, values).fetchall()
            state = conn.execute("SELECT partial_reasons,conflicting_span_ids FROM jjamtong_trace_v1.trace_state "
                                 "WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s AND trace_id=%s",
                                 (tenant, source_id, ref.run_id, ref.index_sha256, trace_id)).fetchone()
        source = {"sourceId": source_id, "offset": cursor[2], "observedSize": cursor[3],
                  "updatedAt": cursor[5].isoformat(),
                  "freshness": "PARTIAL" if cursor[4] else "CURRENT", "reasons": cursor[4]} if cursor else {
                      "sourceId": source_id, "freshness": "NOT_INGESTED", "reasons": ["SOURCE_NOT_INGESTED"]}
        reasons = set(state[0] if state else [])
        source_reasons = set(cursor[4] if cursor else ["SOURCE_NOT_INGESTED"])
        if not rows:
            return {"status": "EMPTY", "traceId": trace_id, "analysisRunId": ref.run_id,
                    "indexSha256": ref.index_sha256, "source": source, "reasons": sorted(reasons | {"NO_MATCHING_SPANS"})}
        truncated = max_spans is not None and len(rows) > max_spans
        if truncated:
            rows = rows[:max_spans]
            reasons.add("TRACE_SPAN_LIMIT")
        present = {row[0] for row in rows}
        spans, parents, span_links = [], [], []
        for row in rows:
            span = {"spanId": row[0], "parentSpanId": row[1], "links": row[2], "class": row[3], "method": row[4],
                    "spanKind": row[5], "httpMethod": row[6], "httpRoute": row[7], "symbolCandidates": row[8],
                    "symbolStatus": row[9], "startTimeUnixNano": row[10], "endTimeUnixNano": row[11], "error": row[12]}
            spans.append(span)
            if row[1]:
                state_name = "collected" if row[1] in present else "external-or-not-collected"
                parents.append({"relation": "observed-span-parent", "parentSpanId": row[1], "childSpanId": row[0],
                                "parentState": state_name})
                if state_name != "collected": reasons.add("PARENT_EXTERNAL_OR_NOT_COLLECTED")
            for link in row[2] or []:
                span_links.append({"relation": "observed-span-link", "sourceSpanId": row[0], "link": link})
        return {"status": "PARTIAL" if reasons or source_reasons else "OBSERVED", "traceId": trace_id,
                "analysisRunId": ref.run_id, "indexSha256": ref.index_sha256, "source": source,
                "spans": spans, "observedParents": parents, "observedSpanLinks": span_links,
                "conflictingSpanIds": state[1] if state else [],
                "reasons": sorted(reasons | source_reasons), "budgets": {"lineBytes": MAX_LINE_BYTES,
                "batchBytes": MAX_BATCH_BYTES, "batchSpans": MAX_BATCH_SPANS},
                "limitations": ["Observed context is not a method-execution proof.",
                                "No result does not prove non-execution or complete collection."]}

    def query_traces(self, tenant, source_id, ref, limit=50, offset=0):
        """List stored trace IDs for one exact analysis and one input source.

        This is intentionally a discovery helper for the local read-only view;
        callers must still provide the immutable analysis reference before a
        trace can be opened.
        """
        self._validate(tenant, source_id, ref, "0" * 64)
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("Invalid trace page")
        if self._selected_index(ref) is None:
            return {"traces": [], "hasMore": False, "offset": offset, "limit": limit,
                    "source": {"sourceId": source_id, "freshness": "NOT_INGESTED",
                               "reasons": ["MISSING_ANALYSIS"]}, "reasons": ["MISSING_ANALYSIS"]}
        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT device_id,inode_id,byte_offset,observed_size,recovery_reasons,updated_at FROM "
                "jjamtong_trace_v1.source_cursor WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s",
                (tenant, source_id, ref.run_id, ref.index_sha256)).fetchone()
            rows = conn.execute(
                "SELECT trace_id,count(*) FROM jjamtong_trace_v1.observation "
                "WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s "
                "GROUP BY trace_id ORDER BY trace_id LIMIT %s OFFSET %s",
                (tenant, source_id, ref.run_id, ref.index_sha256, limit + 1, offset)).fetchall()
        source = {"sourceId": source_id, "offset": cursor[2], "observedSize": cursor[3],
                  "updatedAt": cursor[5].isoformat(), "freshness": "PARTIAL" if cursor[4] else "CURRENT",
                  "reasons": cursor[4]} if cursor else {"sourceId": source_id, "freshness": "NOT_INGESTED",
                                                            "reasons": ["SOURCE_NOT_INGESTED"]}
        return {"traces": [{"traceId": row[0], "spanRecords": row[1]} for row in rows[:limit]],
                "hasMore": len(rows) > limit, "offset": offset, "limit": limit, "source": source,
                "reasons": source["reasons"]}

    def query_traces_for_symbol(self, tenant, source_id, ref, symbol, limit=50, offset=0):
        """List only traces with a stored candidate for one exact method symbol.

        The OTLP namespace/function pair narrows the SQL scan; the JSONB candidate
        check keeps overloads fail-closed.  This is deliberately not a route query.
        """
        self._validate(tenant, source_id, ref, "0" * 64)
        if (not isinstance(symbol, dict) or set(symbol) != {"module", "class", "name", "descriptor"}
                or any(not isinstance(value, str) or not value for value in symbol.values())):
            raise ValueError("Invalid exact method symbol")
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("Invalid trace page")
        if self._selected_index(ref) is None:
            return {"traces": [], "hasMore": False, "offset": offset, "limit": limit,
                    "source": {"sourceId": source_id, "freshness": "NOT_INGESTED", "reasons": ["MISSING_ANALYSIS"]},
                    "reasons": ["MISSING_ANALYSIS"]}
        candidate = Jsonb([symbol])
        with self._connect() as conn:
            cursor = conn.execute(
                "SELECT device_id,inode_id,byte_offset,observed_size,recovery_reasons,updated_at FROM "
                "jjamtong_trace_v1.source_cursor WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s",
                (tenant, source_id, ref.run_id, ref.index_sha256)).fetchone()
            rows = conn.execute(
                "SELECT trace_id,count(*) FROM jjamtong_trace_v1.observation "
                "WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s "
                "AND class_name=%s AND method_name=%s AND symbol_candidates @> %s "
                "GROUP BY trace_id ORDER BY trace_id LIMIT %s OFFSET %s",
                (tenant, source_id, ref.run_id, ref.index_sha256, symbol["class"], symbol["name"],
                 candidate, limit + 1, offset)).fetchall()
        source = {"sourceId": source_id, "offset": cursor[2], "observedSize": cursor[3],
                  "updatedAt": cursor[5].isoformat(), "freshness": "PARTIAL" if cursor[4] else "CURRENT",
                  "reasons": cursor[4]} if cursor else {"sourceId": source_id, "freshness": "NOT_INGESTED",
                                                            "reasons": ["SOURCE_NOT_INGESTED"]}
        return {"traces": [{"traceId": row[0], "spanRecords": row[1]} for row in rows[:limit]],
                "hasMore": len(rows) > limit, "offset": offset, "limit": limit,
                "source": source, "reasons": source["reasons"], "selection": symbol}

    def trace_matches_symbol(self, tenant, source_id, ref, symbol, trace_id):
        """Return whether this exact trace contains the exact selected candidate."""
        self._validate(tenant, source_id, ref, "0" * 64)
        if not valid_id(trace_id, 32):
            raise ValueError("Invalid trace ID")
        if not isinstance(symbol, dict) or set(symbol) != {"module", "class", "name", "descriptor"}:
            raise ValueError("Invalid exact method symbol")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM jjamtong_trace_v1.observation WHERE tenant_id=%s AND source_id=%s "
                "AND run_id=%s AND index_sha256=%s AND trace_id=%s AND class_name=%s AND method_name=%s "
                "AND symbol_candidates @> %s LIMIT 1",
                (tenant, source_id, ref.run_id, ref.index_sha256, trace_id, symbol["class"], symbol["name"],
                 Jsonb([symbol]))).fetchone()
        return bool(row)

    def query_traces_for_route(self, tenant, source_id, ref, http_method, http_route, limit=50, offset=0):
        """List traces with a direct stored SERVER method/template observation."""
        self._validate(tenant, source_id, ref, "0" * 64)
        http_method, http_route = _validate_route(http_method, http_route)
        if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 10000:
            raise ValueError("Invalid trace page")
        selection = {"httpMethod": http_method, "httpRoute": http_route}
        if self._selected_index(ref) is None:
            return {"traces": [], "hasMore": False, "offset": offset, "limit": limit,
                    "source": {"sourceId": source_id, "freshness": "NOT_INGESTED", "reasons": ["MISSING_ANALYSIS"]},
                    "reasons": ["MISSING_ANALYSIS"], "selection": selection, "basis": "HTTP_ROUTE_OBSERVED"}
        with self._connect() as conn:
            cursor = conn.execute("SELECT byte_offset,observed_size,recovery_reasons,updated_at FROM "
                                  "jjamtong_trace_v1.source_cursor WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s",
                                  (tenant, source_id, ref.run_id, ref.index_sha256)).fetchone()
            rows = conn.execute("SELECT trace_id,count(*) FROM jjamtong_trace_v1.observation "
                                "WHERE tenant_id=%s AND source_id=%s AND run_id=%s AND index_sha256=%s "
                                "AND span_kind='SERVER' AND http_method=%s AND http_route=%s "
                                "GROUP BY trace_id ORDER BY trace_id LIMIT %s OFFSET %s",
                                (tenant, source_id, ref.run_id, ref.index_sha256, http_method, http_route,
                                 limit + 1, offset)).fetchall()
        source = ({"sourceId": source_id, "offset": cursor[0], "observedSize": cursor[1],
                   "updatedAt": cursor[3].isoformat(), "freshness": "PARTIAL" if cursor[2] else "CURRENT",
                   "reasons": cursor[2]} if cursor else {"sourceId": source_id, "freshness": "NOT_INGESTED",
                                                             "reasons": ["SOURCE_NOT_INGESTED"]})
        return {"traces": [{"traceId": row[0], "spanRecords": row[1]} for row in rows[:limit]],
                "hasMore": len(rows) > limit, "offset": offset, "limit": limit, "source": source,
                "reasons": source["reasons"], "selection": selection, "basis": "HTTP_ROUTE_OBSERVED"}

    def trace_matches_route(self, tenant, source_id, ref, http_method, http_route, trace_id):
        """Return whether a scoped trace has the exact direct route observation."""
        self._validate(tenant, source_id, ref, "0" * 64)
        http_method, http_route = _validate_route(http_method, http_route)
        if not valid_id(trace_id, 32):
            raise ValueError("Invalid trace ID")
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM jjamtong_trace_v1.observation WHERE tenant_id=%s AND source_id=%s "
                               "AND run_id=%s AND index_sha256=%s AND trace_id=%s AND span_kind='SERVER' "
                               "AND http_method=%s AND http_route=%s LIMIT 1",
                               (tenant, source_id, ref.run_id, ref.index_sha256, trace_id, http_method, http_route)).fetchone()
        return bool(row)


def main(argv=None):
    parser = argparse.ArgumentParser(description="bounded local logging-otlp ingest")
    parser.add_argument("command", choices=("init", "ingest", "query"))
    parser.add_argument("--tenant")
    parser.add_argument("--source-id")
    parser.add_argument("--log")
    parser.add_argument("--run-id")
    parser.add_argument("--index-sha256")
    parser.add_argument("--telemetry-config")
    parser.add_argument("--trace-id")
    args = parser.parse_args(argv)
    dsn = os.environ.get("JJAMTONG_EVIDENCE_DSN")
    if not dsn:
        parser.error("JJAMTONG_EVIDENCE_DSN is required")
    tool = TraceIngest(dsn)
    if args.command == "init":
        tool.initialize(); return 0
    required = (args.tenant, args.source_id, args.run_id, args.index_sha256)
    if not all(required):
        parser.error("tenant, source-id, run-id and index-sha256 are required")
    ref = SnapshotRef(args.tenant, args.run_id, args.index_sha256)
    if args.command == "ingest":
        if not args.log or not args.telemetry_config: parser.error("log and telemetry-config are required")
        result = tool.ingest(args.tenant, args.source_id, args.log, ref, args.telemetry_config)
    else:
        if not args.trace_id: parser.error("trace-id is required")
        result = tool.query_trace(args.tenant, args.source_id, ref, args.trace_id)
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    main()
