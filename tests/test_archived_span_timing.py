import copy
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_collect import collect
from jjamtong.tools.evidence_web.flow_store import _canonical
from jjamtong.tools.method_evidence.evidence import (
    MAX_BYTES, RESOURCE_KEYS, TRACE_RECORD_LIMIT, digest, query, read_otlp, save_index,
)


ROOT = Path(__file__).resolve().parents[1]
COMMAND = [sys.executable, "-B", "-m", "jjamtong.tools.service_analysis.child_span_coverage"]
REPORT = ROOT / "docs/experiments/boot-method-evidence-results.json"
BOOT_APPROVAL = {
    "read": True,
    "traceSha256": "e0927ab21d0a2d7d2daaee1fc10b617b1d837a0b89d998507695f49d9302778b",
    "analysisRunId": "boot-local-b1-r2",
    "indexSha256": "55d7f9b9061b445fbc0e85d819636fdb24daa8f43fac3b5e33a207737c05b112",
    "analysisConfigSha256": "d649581e494e551a4aefa2497242d28ffb127b8ac6a6d3655a796ff9f2bf07c0",
    "telemetryConfigSha256": "068ce783eea084c3a6810487ee77218e9d485060a3d01ba9794832aec092094f",
    "traceId": "f70a5997b3214b4f9317ad52daddcad8",
    "spanId": "a7228d5eda062f6e",
    "buildIdentity": {
        "repository": "https://github.com/DDINGJOO/JJAM-TONG-playground",
        "revision": "0ea6a6845550a86114c28bcbf660723ac3575561",
        "build": "boot-evidence-b1",
        "module": "board-api",
        "artifactSha256": "1689e0349f44095f206e90b48a50173ee00a0a8ef5bb7c17f6e07055c3332187",
    },
}
TRACE_ID = "f1" * 16
ROOT_SPAN, PARENT, CHILD_A, CHILD_B, GRANDCHILD = ("{:016x}".format(i) for i in range(1, 6))
BUILD = {"repository": "https://example.invalid/warehouse", "revision": "release-5",
         "build": "nightly", "module": "inventory/worker", "artifactSha256": "d" * 64}
SCOPE = {"traceId": TRACE_ID, "analysisRunId": "inventory-analysis.5", "indexSha256": "1" * 64,
         "analysisConfigSha256": "2" * 64, "buildIdentity": BUILD}
TELEMETRY = "3" * 64
SECRET = "/private/trace/body"
BASE_NS = 18_000_000_000_000_000_000

def temporary_workspace():
    configured = os.environ.get("TMPDIR")
    if not configured:
        raise ValueError("Set TMPDIR to a writable directory outside the checkout")
    directory = Path(configured).resolve()
    if directory == ROOT or ROOT in directory.parents or not directory.is_dir():
        raise ValueError("TMPDIR must resolve to an existing directory outside the checkout")
    return tempfile.TemporaryDirectory(prefix="archived-span-timing-", dir=directory)


def archive_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def example():
    def row(span_id, parent, start, end):
        return {"spanId": span_id, "parentSpanId": parent, "traceId": TRACE_ID,
                "resource": {**BUILD, "configSha256": TELEMETRY},
                "startTimeUnixNano": str(BASE_NS + start), "endTimeUnixNano": BASE_NS + end,
                "method": SECRET}

    spans = [
        row(CHILD_B, PARENT, 40, 100),
        row(GRANDCHILD, CHILD_A, 15, 35),
        row(PARENT, ROOT_SPAN, 0, 120),
        row(ROOT_SPAN, None, -10, 130),
        row(CHILD_A, PARENT, 10, 60),
    ]
    edges = [{"childSpanId": span["spanId"], "parentSpanId": span["parentSpanId"],
              "parentState": "collected", "relation": "observed-span-parent"}
             for span in reversed(spans) if span["parentSpanId"] is not None]
    return {**copy.deepcopy(SCOPE), "status": "OBSERVED", "spans": spans, "edges": edges,
            "collectionReasons": [], "rejected": []}


def synthetic_approval(raw, **changes):
    return {**SCOPE, "read": True, "spanId": PARENT, "telemetryConfigSha256": TELEMETRY,
            "traceSha256": sha256(raw).hexdigest(), **changes}


def arguments(approval, selection=None):
    return ["--approval", json.dumps(approval), "--span-id", selection or approval["spanId"]]


def producer_index(build):
    config = {"scope": "inventory"}
    index = {
        "schema": "jjamtong.method-index.v1", "analysisRunId": SCOPE["analysisRunId"],
        "buildIdentity": build, "config": config, "configSha256": digest(config),
        "methods": [{"module": build["module"], "class": "warehouse.Inventory",
                     "name": "reserve", "descriptor": "()V"}],
    }
    index["indexSha256"] = digest(index)
    return index


def producer_span(span_id, start=100, end=200, parent=None):
    return {"traceId": TRACE_ID, "spanId": span_id, "parentSpanId": parent,
            "startTimeUnixNano": str(start), "endTimeUnixNano": str(end)}


def producer_log(build, spans, telemetry=TELEMETRY):
    resource = {**build, "configSha256": telemetry}
    return archive_bytes({
        "resource": {"attributes": [
            {"key": RESOURCE_KEYS[key], "value": {"stringValue": value}} for key, value in resource.items()
        ]},
        "scopeSpans": [{"spans": spans}],
    }) + b"\n"


class ArchivedSpanTimingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = json.loads(REPORT.read_bytes())
        cls.recorded_trace = archive_bytes(cls.record["trace"])

    def run_command(self, raw, args, code):
        process = subprocess.run(COMMAND + args, input=raw, capture_output=True, cwd=ROOT, timeout=10)
        self.assertEqual(process.stderr, b"")
        self.assertEqual(process.returncode, code, process.stdout)
        self.assertNotIn(SECRET.encode(), process.stdout)
        return json.loads(process.stdout)

    def inspect(self, raw, approval, code=0, selection=None):
        return self.run_command(raw, arguments(approval, selection), code)

    def synthetic(self, doc, code=0, **changes):
        raw = archive_bytes(doc)
        return self.inspect(raw, synthetic_approval(raw, **changes), code)

    def query_archive(self, index, log):
        with temporary_workspace() as directory:
            store = Path(directory) / "index"
            save_index(index, store)
            capture = Path(directory) / "capture.log"
            capture.write_bytes(log)
            process = subprocess.run(
                [sys.executable, "-B", "-m", "jjamtong.tools.method_evidence", "query",
                 "--store", store, "--run-id", index["analysisRunId"], "--log", capture,
                 "--trace-id", TRACE_ID, "--telemetry-config", TELEMETRY],
                cwd=ROOT, capture_output=True, timeout=10,
            )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, b"")
        raw = process.stdout
        approval = synthetic_approval(raw, analysisRunId=index["analysisRunId"],
                                      indexSha256=index["indexSha256"], analysisConfigSha256=index["configSha256"],
                                      buildIdentity=index["buildIdentity"])
        return json.loads(raw), raw, approval

    def assert_restricted(self, result, status, *reasons):
        self.assertEqual(result, {"status": status, "reasons": sorted(reasons)})

    def assert_query_records_restricted(self, report, index, status, *reasons):
        raw = archive_bytes(report)
        approval = synthetic_approval(raw, indexSha256=index["indexSha256"],
                                      analysisConfigSha256=index["configSha256"])
        self.assert_restricted(self.inspect(raw, approval, 2), status, *reasons)

    def test_replays_approved_public_report_in_terminal(self):
        result = self.inspect(self.recorded_trace, BOOT_APPROVAL)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["source"]["traceStatus"], "PARTIAL")
        self.assertEqual(result["source"]["kind"], "method_evidence query")
        self.assertEqual(result["source"]["traceSha256"], BOOT_APPROVAL["traceSha256"])
        for key in ("analysisRunId", "indexSha256", "analysisConfigSha256", "telemetryConfigSha256",
                    "traceId", "buildIdentity"):
            self.assertEqual(result["source"][key], BOOT_APPROVAL[key])
        self.assertEqual(result["spanId"], BOOT_APPROVAL["spanId"])
        self.assertEqual(result["reasons"], ["PARENT_EXTERNAL_OR_NOT_COLLECTED"])
        self.assertEqual(result["elapsed_ns"], 73_197_458)
        self.assertEqual(result["observed_ns"], 2_956_793)
        self.assertEqual(result["overlap_ns"], 0)
        self.assertEqual(result["unobserved_ns"], 70_240_665)
        self.assertListEqual(result["children"], [
            {"spanId": "a0a5837812be4d5f", "elapsed_ns": 1_595_084},
            {"spanId": "d6b23a82077391ef", "elapsed_ns": 351_542},
            {"spanId": "e213db4fac691496", "elapsed_ns": 1_004_083},
            {"spanId": "e3c408c22636b877", "elapsed_ns": 6_084},
        ])

    def test_recorded_parent_gap_stays_partial_without_a_collection_summary(self):
        report = json.loads(self.recorded_trace)
        parent_gap = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(report["collectionReasons"], [parent_gap])
        report["collectionReasons"] = []
        raw = archive_bytes(report)
        approval = {**BOOT_APPROVAL, "traceSha256": sha256(raw).hexdigest()}
        self.assert_restricted(self.inspect(raw, BOOT_APPROVAL, 2), "MISMATCH", "TRACE_DIGEST_MISMATCH")
        self.assert_restricted(self.inspect(raw, approval, 2), "PARTIAL", parent_gap,
                               "COLLECTION_REASONS_UNVERIFIED")

        without_timing = json.loads(raw)
        del without_timing["spans"][0]["startTimeUnixNano"]
        damaged = archive_bytes(without_timing)
        approval["traceSha256"] = sha256(damaged).hexdigest()
        self.assert_restricted(self.inspect(damaged, approval, 2), "UNKNOWN", parent_gap,
                               "TIMING_MISSING_OR_INVALID", "COLLECTION_REASONS_UNVERIFIED")

        edge = next(edge for edge in report["edges"] if edge["parentState"] == "external-or-not-collected")
        edge["parentState"] = "collected"
        damaged = archive_bytes(report)
        approval["traceSha256"] = sha256(damaged).hexdigest()
        self.assert_restricted(self.inspect(damaged, approval, 2), "UNKNOWN",
                               "PARENT_RELATION_MISSING_OR_INVALID", "COLLECTION_REASONS_UNVERIFIED")

    def test_public_report_with_no_data_denial_and_another_recorded_build(self):
        cases = [
            ("no selected span", self.recorded_trace, {**BOOT_APPROVAL, "spanId": "0b7b9aa6ad664445"},
             "UNKNOWN", ("PARENT_EXTERNAL_OR_NOT_COLLECTED", "SELECTED_SPAN_NOT_COLLECTED")),
            ("no stream data", b"", BOOT_APPROVAL, "UNKNOWN", ("TRACE_INPUT_MISSING",)),
            ("denied", self.recorded_trace, {**BOOT_APPROVAL, "read": False}, "DENIED", ("READ_NOT_APPROVED",)),
            ("other actual build", self.recorded_trace,
             {**BOOT_APPROVAL, "buildIdentity": self.record["otherSnapshot"]["buildIdentity"]},
             "MISMATCH", ("TRACE_SCOPE_MISMATCH",)),
            ("different bytes", self.recorded_trace + b"\n", BOOT_APPROVAL,
             "MISMATCH", ("TRACE_DIGEST_MISMATCH",)),
        ]
        for name, raw, approval, status, reasons in cases:
            with self.subTest(name=name):
                self.assert_restricted(self.inspect(raw, approval, 2), status, *reasons)

    def test_rejects_a_trace_list_even_with_valid_boot_detail_fields(self):
        detail = json.loads(self.recorded_trace)
        other = json.loads(self.recorded_trace)
        other["traceId"] = "a" * 32
        for span in other["spans"]:
            span["traceId"] = other["traceId"]
        for report in ({"traces": [detail, other]}, {**detail, "traces": [other]}):
            with self.subTest(has_detail="spans" in report):
                raw = archive_bytes(report)
                approval = {**BOOT_APPROVAL, "traceSha256": sha256(raw).hexdigest()}
                self.assert_restricted(self.inspect(raw, approval, 2),
                                       "UNSUPPORTED", "EXPECTED_SINGLE_TRACE")

    def test_contradictory_status_preserves_recorded_trace_diagnostics(self):
        for status, limits in (("MISMATCH", ["OUTPUT_BYTE_LIMIT"]), ("UNRESOLVED", [])):
            for missing_field, reason in (
                ("startTimeUnixNano", "TIMING_MISSING_OR_INVALID"),
                ("parentSpanId", "PARENT_RELATION_MISSING_OR_INVALID"),
                (None, "TRACE_EVIDENCE_MISSING_OR_INVALID"),
            ):
                with self.subTest(status=status, missing_field=missing_field):
                    report = json.loads(self.recorded_trace)
                    if missing_field:
                        selected = next(row for row in report["spans"] if row["spanId"] == BOOT_APPROVAL["spanId"])
                        del selected[missing_field]
                    report["status"] = status
                    report["collectionReasons"].extend(limits)
                    raw = archive_bytes(report)
                    approval = {**BOOT_APPROVAL, "traceSha256": sha256(raw).hexdigest()}
                    self.assert_restricted(self.inspect(raw, approval, 2), "UNKNOWN", reason,
                                           "PARENT_EXTERNAL_OR_NOT_COLLECTED", *limits)

    def test_rejects_recorded_trace_claiming_no_matching_spans(self):
        for limits in ([], ["OUTPUT_BYTE_LIMIT"]):
            with self.subTest(limits=limits):
                report = json.loads(self.recorded_trace)
                report["collectionReasons"].extend(["NO_MATCHING_SPANS", *limits])
                raw = archive_bytes(report)
                approval = {**BOOT_APPROVAL, "traceSha256": sha256(raw).hexdigest()}
                self.assert_restricted(self.inspect(raw, approval, 2), "UNKNOWN",
                                       "TRACE_EVIDENCE_MISSING_OR_INVALID", "NO_MATCHING_SPANS",
                                       "PARENT_EXTERNAL_OR_NOT_COLLECTED", *limits)

    def test_recorded_trace_preserves_collection_reason_when_span_scope_is_missing(self):
        report = json.loads(self.recorded_trace)
        selected = next(row for row in report["spans"] if row["spanId"] == BOOT_APPROVAL["spanId"])
        del selected["resource"]["configSha256"]
        raw = archive_bytes(report)
        approval = {**BOOT_APPROVAL, "traceSha256": sha256(raw).hexdigest()}
        self.assert_restricted(self.inspect(raw, approval, 2), "UNKNOWN",
                               "SPAN_SCOPE_MISSING_OR_INVALID", "PARENT_EXTERNAL_OR_NOT_COLLECTED")

    def test_requires_approval_and_matching_selection_before_reading(self):
        missing_pin = {key: value for key, value in BOOT_APPROVAL.items() if key != "traceSha256"}
        cases = [
            (["--span-id", PARENT], "UNKNOWN", "APPROVAL_MISSING_OR_INVALID"),
            (arguments(missing_pin), "UNKNOWN", "APPROVAL_MISSING_OR_INVALID"),
            (arguments({"read": "false", "spanId": PARENT}), "UNKNOWN", "APPROVAL_MISSING_OR_INVALID"),
            (arguments({"read": False, "spanId": PARENT}), "DENIED", "READ_NOT_APPROVED"),
            (arguments(BOOT_APPROVAL, PARENT), "MISMATCH", "SPAN_SELECTION_MISMATCH"),
            (arguments(BOOT_APPROVAL) + ["--span-id", PARENT], "UNKNOWN", "INVALID_ARGUMENTS"),
            (arguments(BOOT_APPROVAL) + [SECRET], "UNKNOWN", "INVALID_ARGUMENTS"),
        ]
        for args, status, reason in cases:
            with self.subTest(reason=reason), subprocess.Popen(
                    COMMAND + args, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE) as process:
                try:
                    # Leave stdin open and idle until the process has rejected the request.
                    self.assertEqual(process.wait(timeout=10), 2)
                finally:
                    if process.poll() is None:
                        process.kill()
                    stdout, stderr = process.communicate()
                self.assertEqual(stderr, b"")
                self.assert_restricted(json.loads(stdout), status, reason)

    def test_closed_stdin_still_checks_read_approval_first(self):
        cases = [
            (BOOT_APPROVAL, "UNKNOWN", "TRACE_INPUT_MISSING"),
            ({**BOOT_APPROVAL, "read": False}, "DENIED", "READ_NOT_APPROVED"),
        ]
        for approval, status, reason in cases:
            with self.subTest(status=status):
                process = subprocess.run(
                    ["/bin/sh", "-c", 'exec "$@" 0<&-', "closed-stdin", *COMMAND, *arguments(approval)],
                    capture_output=True, cwd=ROOT, timeout=10,
                )
                self.assertEqual(process.stderr, b"")
                self.assertEqual(process.returncode, 2)
                self.assert_restricted(json.loads(process.stdout), status, reason)

    def test_approved_prefix_is_not_a_complete_nonblocking_stream(self):
        raw = archive_bytes(example())
        reader, writer = os.pipe()
        with os.fdopen(reader, "rb") as stdin, os.fdopen(writer, "wb") as producer:
            os.set_blocking(reader, False)
            producer.write(raw)
            producer.flush()
            # Leave the writer open until the command has responded.
            process = subprocess.run(COMMAND + arguments(synthetic_approval(raw)), stdin=stdin,
                                     capture_output=True, cwd=ROOT, timeout=10)
        self.assertEqual(process.returncode, 2, process.stdout)
        self.assertEqual(process.stderr, b"")
        self.assert_restricted(json.loads(process.stdout), "UNKNOWN", "TRACE_READ_FAILED")

    def test_blocking_stream_checks_bytes_after_the_approved_prefix(self):
        raw = archive_bytes(example())
        with subprocess.Popen(COMMAND + arguments(synthetic_approval(raw)), cwd=ROOT,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                process.stdin.write(raw)
                process.stdin.flush()
                with self.assertRaises(subprocess.TimeoutExpired):
                    process.wait(timeout=0.2)
                stdout, stderr = process.communicate(input=b"\n", timeout=10)
            finally:
                if process.poll() is None:
                    process.kill()
        self.assertEqual(process.returncode, 2, stdout)
        self.assertEqual(stderr, b"")
        self.assert_restricted(json.loads(stdout), "MISMATCH", "TRACE_DIGEST_MISMATCH")

    def test_query_build_mismatch_preserves_output_byte_limit(self):
        approved_build = {**BUILD, "build": "weekly", "artifactSha256": "a" * 64}
        log = producer_log(BUILD, [producer_span(PARENT)]) + b" " * MAX_BYTES
        report, raw, approval = self.query_archive(producer_index(approved_build), log)
        self.assertEqual(report["status"], "MISMATCH")
        self.assertIn("BUILD_IDENTITY_MISMATCH", report["collectionReasons"])
        self.assertIn("OUTPUT_BYTE_LIMIT", report["collectionReasons"])
        self.assert_restricted(self.inspect(raw, approval, 2), "MISMATCH", "OUTPUT_BYTE_LIMIT",
                               "BUILD_IDENTITY_MISMATCH", "NO_MATCHING_SPANS")

    def test_capped_query_still_validates_available_timing_and_parents(self):
        child = producer_span(CHILD_A, 110, 120, PARENT)
        del child["endTimeUnixNano"]
        grandchild = producer_span(GRANDCHILD, 112, 118, CHILD_A)
        del grandchild["endTimeUnixNano"]
        for reason, spans in (
            ("TIMING_MISSING_OR_INVALID", [producer_span(PARENT), child]),
            ("TIMING_MISSING_OR_INVALID",
             [producer_span(PARENT), producer_span(CHILD_A, 110, 120, PARENT), grandchild]),
            ("PARENT_RELATION_MISSING_OR_INVALID",
             [producer_span(CHILD_A, parent=PARENT), producer_span(PARENT, parent=CHILD_A)]),
        ):
            with self.subTest(reason=reason, span_count=len(spans)):
                report, raw, approval = self.query_archive(
                    producer_index(BUILD), producer_log(BUILD, spans) + b" " * MAX_BYTES)
                self.assertEqual(report["status"], "PARTIAL")
                self.assertEqual(report["collectionReasons"], ["OUTPUT_BYTE_LIMIT"])
                if reason == "TIMING_MISSING_OR_INVALID":
                    reported = next(row for row in report["spans"] if row["spanId"] == spans[-1]["spanId"])
                    self.assertIsNone(reported["endTimeUnixNano"])
                self.assert_restricted(self.inspect(raw, approval, 2),
                                       "UNKNOWN", reason, "OUTPUT_BYTE_LIMIT")
                self.assert_restricted(self.inspect(raw, {**approval, "telemetryConfigSha256": "a" * 64}, 2),
                                       "MISMATCH", "SPAN_SCOPE_MISMATCH", "OUTPUT_BYTE_LIMIT")

    def test_uncapped_query_requires_timing_even_for_a_grandchild(self):
        index = producer_index(BUILD)
        grandchild = producer_span(GRANDCHILD, 112, 118, CHILD_A)
        spans = [producer_span(PARENT), producer_span(CHILD_A, 110, 120, PARENT), grandchild]
        report, raw, approval = self.query_archive(index, producer_log(BUILD, spans))
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual(report["collectionReasons"], [])
        result = self.inspect(raw, approval)
        self.assertEqual(result["status"], "AVAILABLE")
        self.assertEqual(result["source"], {
            "kind": "method_evidence query", "traceStatus": "OBSERVED",
            **{key: value for key, value in approval.items() if key not in ("read", "spanId")},
        })
        self.assertEqual(result["children"], [{"spanId": CHILD_A, "elapsed_ns": 10}])
        self.assertEqual([result[key] for key in ("elapsed_ns", "observed_ns", "overlap_ns", "unobserved_ns")],
                         [100, 10, 0, 90])

        del grandchild["endTimeUnixNano"]
        report, raw, approval = self.query_archive(index, producer_log(BUILD, spans))
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual(report["collectionReasons"], [])
        self.assertIsNone(next(row for row in report["spans"] if row["spanId"] == GRANDCHILD)["endTimeUnixNano"])
        self.assert_restricted(self.inspect(raw, approval, 2), "UNKNOWN", "TIMING_MISSING_OR_INVALID")

    def test_query_checks_timing_only_within_the_archive_span_limit(self):
        index = producer_index(BUILD)
        spans = [producer_span(PARENT)]
        spans.extend(producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT))
        del spans[-1]["endTimeUnixNano"]
        report = query(index, read_otlp(producer_log(BUILD, spans)), TRACE_ID, TELEMETRY,
                       per_trace_limit=len(spans))
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual(len(report["spans"]), TRACE_RECORD_LIMIT + 1)
        self.assertIsNone(report["spans"][-1]["endTimeUnixNano"])
        self.assert_query_records_restricted(report, index, "PARTIAL", "TRACE_LIMIT")

        report["spans"][-2], report["spans"][-1] = report["spans"][-1], report["spans"][-2]
        self.assert_query_records_restricted(report, index, "UNKNOWN", "TIMING_MISSING_OR_INVALID", "TRACE_LIMIT")

    def test_query_keeps_archive_limit_when_parent_moves_past_span_boundary(self):
        index = producer_index(BUILD)
        spans = [producer_span(ROOT_SPAN), producer_span(PARENT, 110, 190, ROOT_SPAN),
                 producer_span(CHILD_A, 120, 130, PARENT)]
        spans.extend(producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT + 1 - len(spans)))
        report = query(index, read_otlp(producer_log(BUILD, spans)), TRACE_ID, TELEMETRY,
                       per_trace_limit=len(spans))
        self.assertEqual(report["status"], "OBSERVED")
        self.assertEqual(len(report["spans"]), TRACE_RECORD_LIMIT + 1)
        self.assertEqual(report["collectionReasons"], [])
        self.assertEqual(report["spans"][0]["spanId"], ROOT_SPAN)
        self.assert_query_records_restricted(report, index, "PARTIAL", "TRACE_LIMIT")
        report["spans"].append(report["spans"].pop(0))
        self.assertEqual(report["spans"][TRACE_RECORD_LIMIT]["spanId"], ROOT_SPAN)
        self.assert_query_records_restricted(report, index, "PARTIAL", "TRACE_LIMIT")

        # The parent's position is unknown, but the edge must still agree with the selected span.
        report["edges"][0]["parentSpanId"] = GRANDCHILD
        self.assert_query_records_restricted(report, index, "UNKNOWN",
                                             "PARENT_RELATION_MISSING_OR_INVALID", "TRACE_LIMIT")

    def test_query_validates_edges_with_independent_span_and_edge_boundaries(self):
        index = producer_index(BUILD)
        spans = [producer_span(PARENT, parent=ROOT_SPAN)]
        spans.extend(producer_span(f"{i + 16:016x}", 120, 130, PARENT) for i in range(TRACE_RECORD_LIMIT))
        report = query(index, read_otlp(producer_log(BUILD, spans)), TRACE_ID, TELEMETRY,
                       per_trace_limit=len(spans))
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(len(report["edges"]), TRACE_RECORD_LIMIT + 1)
        collection_reason = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        self.assertEqual(report["collectionReasons"], [collection_reason])
        # Move the selected span's own parent edge out and the last child's edge in.
        report["edges"].append(report["edges"].pop(0))
        self.assertEqual(report["edges"][-1]["childSpanId"], PARENT)
        self.assertEqual(report["edges"][-2]["childSpanId"], report["spans"][-1]["spanId"])
        self.assert_query_records_restricted(report, index, "PARTIAL", collection_reason, "TRACE_LIMIT")

        # The edge refers to a child outside the span window and a parent inside it.
        report["edges"][-2]["parentState"] = "external-or-not-collected"
        self.assert_query_records_restricted(report, index, "UNKNOWN", "PARENT_RELATION_MISSING_OR_INVALID",
                                             collection_reason, "TRACE_LIMIT")

    def test_query_scope_refusals_preserve_collection_limits(self):
        index = producer_index(BUILD)
        spans = [producer_span(f"{i + 1:016x}") for i in range(TRACE_RECORD_LIMIT + 1)]
        for reason, log in (
            ("PER_TRACE_RECORD_LIMIT", producer_log(BUILD, spans)),
            ("OUTPUT_BYTE_LIMIT", producer_log(BUILD, [producer_span(PARENT)]) + b" " * MAX_BYTES),
        ):
            with self.subTest(reason=reason):
                report, raw, approval = self.query_archive(index, log)
                self.assertEqual(report["status"], "PARTIAL")
                self.assertTrue(report["spans"])
                self.assertEqual(report["collectionReasons"], [reason])
                self.assert_restricted(self.inspect(raw, approval, 2), "PARTIAL", reason)
                different_config = {**approval, "telemetryConfigSha256": "a" * 64}
                self.assert_restricted(self.inspect(raw, different_config, 2),
                                       "MISMATCH", "SPAN_SCOPE_MISMATCH", reason)
                missing_scope = archive_bytes({key: value for key, value in report.items() if key != "indexSha256"})
                missing_scope_approval = {**approval, "traceSha256": sha256(missing_scope).hexdigest()}
                self.assert_restricted(self.inspect(missing_scope, missing_scope_approval, 2),
                                       "UNKNOWN", "TRACE_SCOPE_MISSING_OR_INVALID", reason)
                selected = next(row for row in report["spans"] if row["spanId"] == approval["spanId"])
                del selected["resource"]["configSha256"]
                damaged = archive_bytes(report)
                damaged_approval = {**approval, "traceSha256": sha256(damaged).hexdigest()}
                self.assert_restricted(self.inspect(damaged, damaged_approval, 2),
                                       "UNKNOWN", "SPAN_SCOPE_MISSING_OR_INVALID", reason)

    def test_partial_query_at_and_around_producer_span_limit(self):
        index = producer_index(BUILD)
        external = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        limit = "PER_TRACE_RECORD_LIMIT"
        spans = [producer_span(PARENT, parent=ROOT_SPAN), producer_span(CHILD_A, 110, 120, PARENT)]
        spans.extend(producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT - 1))
        for count in (TRACE_RECORD_LIMIT - 1, TRACE_RECORD_LIMIT, TRACE_RECORD_LIMIT + 1):
            with self.subTest(count=count):
                report, raw, approval = self.query_archive(index, producer_log(BUILD, spans[:count]))
                self.assertEqual(report["status"], "PARTIAL")
                self.assertEqual(len(report["spans"]), min(count, TRACE_RECORD_LIMIT))
                if count > TRACE_RECORD_LIMIT:
                    self.assertEqual(report["collectionReasons"], [external, limit])
                    self.assert_restricted(self.inspect(raw, approval, 2), "PARTIAL", external, limit)
                else:
                    self.assertEqual(report["collectionReasons"], [external])
                    result = self.inspect(raw, approval)
                    self.assertEqual(result, {
                        "status": "PARTIAL", "reasons": [external], "spanId": PARENT,
                        "source": {"kind": "method_evidence query", "traceStatus": "PARTIAL",
                                   **{key: value for key, value in approval.items() if key not in ("read", "spanId")}},
                        "elapsed_ns": 100, "observed_ns": 10, "overlap_ns": 0, "unobserved_ns": 90,
                        "children": [{"spanId": CHILD_A, "elapsed_ns": 10}],
                    })

    def test_capped_query_with_unverified_collection_reasons_omits_details(self):
        index = producer_index(BUILD)
        limit = "PER_TRACE_RECORD_LIMIT"
        external = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        for parent_id, remaining in ((None, []), (ROOT_SPAN, [external])):
            spans = [producer_span(PARENT, parent=parent_id), producer_span(CHILD_A, 110, 120, PARENT)]
            spans.extend(producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT - 1))
            report, raw, approval = self.query_archive(index, producer_log(BUILD, spans))
            self.assertEqual(report["status"], "PARTIAL")
            self.assertEqual(len(report["spans"]), TRACE_RECORD_LIMIT)
            self.assertEqual(report["collectionReasons"], sorted([limit, *remaining]))
            self.assert_restricted(self.inspect(raw, approval, 2), "PARTIAL", limit, *remaining)

            without_limit = {**report, "collectionReasons": remaining}
            self.assert_restricted(self.inspect(archive_bytes(without_limit), approval, 2),
                                   "MISMATCH", "TRACE_DIGEST_MISMATCH")
            for name, fields in (
                    ("limit replaced with null", {"collectionReasons": [*remaining, None]}),
                    ("array set to null", {"collectionReasons": None}),
                    ("array missing", {}),
                    ("array empty", {"collectionReasons": []}),
            ):
                with self.subTest(parent_id=parent_id, change=name):
                    damaged = {key: value for key, value in report.items() if key != "collectionReasons"}
                    damaged.update(fields)
                    self.assert_query_records_restricted(damaged, index, "PARTIAL" if remaining else "UNKNOWN",
                                                         "COLLECTION_REASONS_UNVERIFIED", *remaining)

    def test_confirmed_caps_take_precedence_over_unverified_collection_reasons(self):
        index = producer_index(BUILD)
        spans = [producer_span(ROOT_SPAN), producer_span(PARENT, 110, 190, ROOT_SPAN),
                 producer_span(CHILD_A, 120, 130, PARENT)]
        spans.extend(producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT - 2))
        log = producer_log(BUILD, spans)
        producer_report, _, _ = self.query_archive(index, log)
        cli_report = query(index, read_otlp(log), TRACE_ID, TELEMETRY, per_trace_limit=len(spans))
        self.assertEqual(len(cli_report["spans"]), TRACE_RECORD_LIMIT + 1)
        self.assertEqual(cli_report["status"], "OBSERVED")
        self.assertEqual(cli_report["collectionReasons"], [])
        self.assertEqual(len(producer_report["spans"]), TRACE_RECORD_LIMIT)
        self.assertEqual(producer_report["status"], "PARTIAL")
        self.assertEqual(producer_report["collectionReasons"], ["PER_TRACE_RECORD_LIMIT"])

        unverified = "COLLECTION_REASONS_UNVERIFIED"
        missing_summary = dict(cli_report)
        del missing_summary["collectionReasons"]
        self.assert_query_records_restricted(missing_summary, index, "PARTIAL", "TRACE_LIMIT", unverified)
        self.assert_query_records_restricted({**cli_report, "status": "PARTIAL"}, index,
                                             "PARTIAL", "TRACE_LIMIT", unverified)

        cases = (
            (None, "PARTIAL", (unverified,)),
            ("timing", "UNKNOWN", ("TIMING_MISSING_OR_INVALID", unverified)),
            ("parent", "UNKNOWN", ("PARENT_RELATION_MISSING_OR_INVALID", unverified)),
            ("missing scope", "UNKNOWN", ("SPAN_SCOPE_MISSING_OR_INVALID", unverified)),
            ("scope mismatch", "MISMATCH", ("SPAN_SCOPE_MISMATCH",)),
            ("contradictory producer status", "UNKNOWN", ("TRACE_EVIDENCE_MISSING_OR_INVALID", unverified)),
        )
        for report, cap in ((cli_report, "TRACE_LIMIT"), (producer_report, "PER_TRACE_RECORD_LIMIT")):
            for fault, status, reasons in cases:
                for reverse in (False, True):
                    with self.subTest(cap=cap, fault=fault, reverse=reverse):
                        damaged = json.loads(archive_bytes(report))
                        selected = next(row for row in damaged["spans"] if row["spanId"] == PARENT)
                        if fault == "timing":
                            del selected["endTimeUnixNano"]
                        elif fault == "parent":
                            del selected["parentSpanId"]
                        elif fault == "missing scope":
                            del selected["resource"]["configSha256"]
                        elif fault == "scope mismatch":
                            selected["resource"]["configSha256"] = "a" * 64
                        elif fault == "contradictory producer status":
                            damaged["status"] = "MISMATCH"
                        damaged["collectionReasons"].append(None)
                        if reverse:
                            # Reverse only the inspected records so the two runs see the same evidence.
                            rows = damaged["spans"]
                            rows[:TRACE_RECORD_LIMIT] = rows[:TRACE_RECORD_LIMIT][::-1]
                            damaged["edges"].reverse()
                            damaged["collectionReasons"].reverse()
                        self.assert_query_records_restricted(damaged, index, status, cap, *reasons)

    def test_empty_capped_query_validates_in_budget_rejections(self):
        index = producer_index(BUILD)
        config_reason = "TELEMETRY_CONFIG_MISMATCH"
        limit = "OUTPUT_BYTE_LIMIT"
        log = producer_log(BUILD, [producer_span(PARENT)], telemetry="a" * 64) + b" " * MAX_BYTES
        report, raw, approval = self.query_archive(index, log)
        self.assertEqual(report["status"], "UNRESOLVED")
        self.assertEqual(report["spans"], [])
        self.assertEqual(report["rejected"], [{"spanId": PARENT, "reason": config_reason}])
        self.assert_restricted(self.inspect(raw, approval, 2), "PARTIAL", limit, "NO_MATCHING_SPANS", config_reason)
        damaged = {**report, "collectionReasons": [limit, "NO_MATCHING_SPANS", None]}
        self.assert_query_records_restricted(damaged, index, "PARTIAL", "COLLECTION_REASONS_UNVERIFIED",
                                             limit, "NO_MATCHING_SPANS", config_reason)

        for rejection in ({"reason": config_reason}, None):
            with self.subTest(rejection=rejection):
                damaged = {**report, "rejected": [rejection]}
                self.assert_query_records_restricted(damaged, index, "UNKNOWN",
                                                     "TRACE_EVIDENCE_MISSING_OR_INVALID", limit)

    def test_detailed_unresolved_query_with_compact_reason_preserves_byte_limit(self):
        index = producer_index(BUILD)
        report, _, _ = self.query_archive(index, b" " * (MAX_BYTES + 1))
        limit = "OUTPUT_BYTE_LIMIT"
        self.assertEqual(report["status"], "UNRESOLVED")
        self.assertEqual(report["collectionReasons"], ["NO_MATCHING_SPANS", limit])
        for compact_reason in ("HISTORY_NOT_COLLECTED", "MISSING_TELEMETRY_CONFIG", SECRET):
            with self.subTest(compact_reason=compact_reason):
                mixed = {**report, "reason": compact_reason}
                self.assert_query_records_restricted(mixed, index, "PARTIAL", "NO_MATCHING_SPANS", limit)
                del mixed["indexSha256"]
                self.assert_query_records_restricted(mixed, index, "UNKNOWN", "TRACE_SCOPE_MISSING_OR_INVALID", limit)

    def test_query_span_scope_mismatch_takes_precedence_in_either_order(self):
        index = producer_index(BUILD)
        log = producer_log(BUILD, [producer_span(PARENT), producer_span(CHILD_A, 110, 120, PARENT)])
        for suffix, limits in ((b"", ()), (b" " * MAX_BYTES, ("OUTPUT_BYTE_LIMIT",))):
            report, _, _ = self.query_archive(index, log + suffix)
            self.assertEqual(report["collectionReasons"], list(limits))
            spans = {row["spanId"]: row for row in report["spans"]}
            missing, mismatched = spans[PARENT], spans[CHILD_A]
            del missing["resource"]["configSha256"]
            mismatched["resource"]["configSha256"] = "a" * 64

            for first, second in ((missing, mismatched), (mismatched, missing)):
                with self.subTest(limits=limits, first=first["spanId"]):
                    report["spans"] = [first, second]
                    self.assert_query_records_restricted(report, index, "MISMATCH",
                                                         "SPAN_SCOPE_MISMATCH", *limits)

    def test_query_checks_each_scope_field_when_the_same_span_is_incomplete(self):
        index = producer_index(BUILD)
        log = producer_log(BUILD, [producer_span(PARENT)])
        for suffix, limits in ((b"", ()), (b" " * MAX_BYTES, ("OUTPUT_BYTE_LIMIT",))):
            report, _, _ = self.query_archive(index, log + suffix)
            self.assertEqual(report["collectionReasons"], list(limits))
            for missing_field, mismatched_field, other_value in (
                ("configSha256", "module", "finance/ledger"),
                ("spanId", "module", "finance/ledger"),
                ("module", "configSha256", "a" * 64),
                ("resource", "traceId", "a" * 32),
            ):
                with self.subTest(limits=limits, missing=missing_field, mismatch=mismatched_field):
                    damaged = copy.deepcopy(report)
                    row = damaged["spans"][0]
                    missing_from = row if missing_field in row else row["resource"]
                    del missing_from[missing_field]
                    unknown_reason = ("SPAN_IDENTITY_MISSING_OR_INVALID" if missing_field == "spanId"
                                      else "SPAN_SCOPE_MISSING_OR_INVALID")
                    self.assert_query_records_restricted(damaged, index, "UNKNOWN", unknown_reason, *limits)

                    mismatch_at = row if mismatched_field == "traceId" else row["resource"]
                    mismatch_at[mismatched_field] = other_value
                    self.assert_query_records_restricted(damaged, index, "MISMATCH", "SPAN_SCOPE_MISMATCH", *limits)

    def test_query_checks_span_scope_only_within_archive_record_limit(self):
        index = producer_index(BUILD)
        spans = [producer_span(PARENT)]
        spans.extend(producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT))
        report = query(index, read_otlp(producer_log(BUILD, spans)), TRACE_ID, TELEMETRY,
                       per_trace_limit=len(spans))
        self.assertEqual(len(report["spans"]), TRACE_RECORD_LIMIT + 1)
        self.assertEqual(report["collectionReasons"], [])
        # Edit the archived rows after serialization, so each resource is independent.
        archived = json.loads(archive_bytes(report))
        del archived["spans"][0]["resource"]["configSha256"]
        archived["spans"][-1]["resource"]["configSha256"] = "a" * 64
        self.assert_query_records_restricted(archived, index, "UNKNOWN",
                                             "SPAN_SCOPE_MISSING_OR_INVALID", "TRACE_LIMIT")

        rows = archived["spans"]
        rows[-2], rows[-1] = rows[-1], rows[-2]
        self.assert_query_records_restricted(archived, index, "MISMATCH", "SPAN_SCOPE_MISMATCH", "TRACE_LIMIT")

    def test_malformed_query_record_arrays_preserve_known_output_byte_limit(self):
        index = producer_index(BUILD)
        log = producer_log(BUILD, [producer_span(PARENT), producer_span(CHILD_A, 110, 120, PARENT)])
        for suffix, limits in ((b"", ()), (b" " * MAX_BYTES, ("OUTPUT_BYTE_LIMIT",))):
            report, _, _ = self.query_archive(index, log + suffix)
            self.assertEqual(report["collectionReasons"], list(limits))
            for field in ("spans", "edges", "rejected"):
                for missing in (True, False):
                    with self.subTest(limits=limits, field=field, missing=missing):
                        damaged = dict(report)
                        if missing:
                            del damaged[field]
                        else:
                            damaged[field] = None
                        self.assert_query_records_restricted(damaged, index, "UNKNOWN",
                                                             "TRACE_EVIDENCE_MISSING_OR_INVALID", *limits)

    def test_query_build_mismatch_checks_approval_scope_first(self):
        other_build = {**BUILD, "module": "distribution/packager", "artifactSha256": "b" * 64}
        log = producer_log(other_build, [producer_span(PARENT)]) + b" " * MAX_BYTES
        report, raw, approval = self.query_archive(producer_index(BUILD), log)
        self.assertEqual(report["status"], "MISMATCH")
        self.assertEqual(report["collectionReasons"],
                         ["BUILD_IDENTITY_MISMATCH", "NO_MATCHING_SPANS", "OUTPUT_BYTE_LIMIT"])
        self.assert_restricted(self.inspect(raw, {**approval, "analysisRunId": "not-approved"}, 2),
                               "MISMATCH", "TRACE_SCOPE_MISMATCH", "OUTPUT_BYTE_LIMIT")

    def test_query_build_mismatch_preserves_archive_record_limit(self):
        other_build = {**BUILD, "module": "distribution/packager", "artifactSha256": "b" * 64}
        index = producer_index(BUILD)
        for size in (TRACE_RECORD_LIMIT, TRACE_RECORD_LIMIT + 1):
            with self.subTest(size=size):
                log = producer_log(other_build, [producer_span(f"{i + 1:016x}") for i in range(size)])
                report, raw, approval = self.query_archive(index, log)
                self.assertEqual(report["status"], "MISMATCH")
                self.assertEqual(len(report["rejected"]), size)
                self.assertNotIn("PER_TRACE_RECORD_LIMIT", report["collectionReasons"])
                reasons = ["BUILD_IDENTITY_MISMATCH", "NO_MATCHING_SPANS"]
                if size > TRACE_RECORD_LIMIT:
                    reasons.append("TRACE_LIMIT")
                self.assert_restricted(self.inspect(raw, approval, 2), "MISMATCH", *reasons)

    def test_query_checks_for_build_rejection_only_within_archive_record_limit(self):
        index = producer_index(BUILD)
        other_build = {**BUILD, "module": "shipping/dispatch", "artifactSha256": "b" * 64}
        build_rejection = producer_log(other_build, [producer_span(PARENT)])
        config_rejections = producer_log(
            BUILD, [producer_span(f"{i + 16:016x}") for i in range(TRACE_RECORD_LIMIT)], telemetry="a" * 64,
        )
        reasons = ("BUILD_IDENTITY_MISMATCH", "NO_MATCHING_SPANS", "TELEMETRY_CONFIG_MISMATCH")
        for log, position, status in (
                (build_rejection + config_rejections, 0, "MISMATCH"),
                (config_rejections + build_rejection, TRACE_RECORD_LIMIT, "PARTIAL"),
        ):
            with self.subTest(position=position):
                report, raw, approval = self.query_archive(index, log)
                self.assertEqual(report["status"], "MISMATCH")
                self.assertEqual(len(report["rejected"]), TRACE_RECORD_LIMIT + 1)
                self.assertEqual(report["rejected"][position], {"spanId": PARENT, "reason": reasons[0]})
                self.assertEqual(report["collectionReasons"], list(reasons))
                self.assert_restricted(self.inspect(raw, approval, 2), status, *reasons, "TRACE_LIMIT")
                self.assert_restricted(self.inspect(raw, {**approval, "traceId": "a" * 32}, 2),
                                       "MISMATCH", "TRACE_SCOPE_MISMATCH", "TRACE_LIMIT")

                report["collectionReasons"].remove("BUILD_IDENTITY_MISMATCH")
                damaged = archive_bytes(report)
                damaged_approval = {**approval, "traceSha256": sha256(damaged).hexdigest()}
                expected = reasons if position == 0 else reasons[1:]
                self.assert_restricted(self.inspect(damaged, damaged_approval, 2), status,
                                       *expected, "TRACE_LIMIT")

                del report["collectionReasons"]
                corroborated = (reasons[0], reasons[2]) if position == 0 else (reasons[2],)
                self.assert_query_records_restricted(report, index, status, *corroborated,
                                                     "COLLECTION_REASONS_UNVERIFIED", "TRACE_LIMIT")

    def test_query_reconciles_rejection_causes_with_collection_summary(self):
        index = producer_index(BUILD)
        parent = producer_span(PARENT, parent=ROOT_SPAN)
        disputed = producer_span(CHILD_A, 110, 120, PARENT)
        sibling = producer_span(CHILD_B, 130, 160, PARENT)
        log = (producer_log(BUILD, [parent, disputed, sibling])
               + producer_log(BUILD, [disputed], telemetry="a" * 64))
        report, _, approval = self.query_archive(index, log)
        config_reason = "TELEMETRY_CONFIG_MISMATCH"
        parent_reason = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        unverified = "REJECTION_REASON_UNVERIFIED"
        self.assertEqual(report["rejected"], [{"spanId": CHILD_A, "reason": config_reason}])
        self.assertEqual(report["collectionReasons"], [parent_reason, config_reason])

        self.assert_query_records_restricted({**report, "collectionReasons": []}, index,
                                             "PARTIAL", "COLLECTION_REASONS_UNVERIFIED", "DUPLICATE_SPAN_ID",
                                             parent_reason, config_reason)
        cases = (
            ("row only", {"reason": config_reason}, [parent_reason], [config_reason]),
            ("missing in both", {}, [parent_reason], [unverified]),
            ("summary only", {}, report["collectionReasons"], [config_reason, unverified]),
            ("unrecognized text", {"reason": SECRET}, [parent_reason], [unverified]),
            ("non-string reason", {"reason": {"path": SECRET}}, [parent_reason], [unverified]),
            ("summary-only code in row", {"reason": "OUTPUT_BYTE_LIMIT"}, [parent_reason], [unverified]),
        )
        for name, cause, summary, expected in cases:
            with self.subTest(name=name):
                damaged = archive_bytes({**report, "collectionReasons": summary,
                                         "rejected": [{"spanId": CHILD_A, **cause}]})
                damaged_approval = {**approval, "traceSha256": sha256(damaged).hexdigest()}
                result = self.inspect(damaged, damaged_approval)
                self.assertEqual(result["status"], "PARTIAL")
                self.assertEqual(result["spanId"], PARENT)
                self.assertEqual(result["reasons"], sorted(["DUPLICATE_SPAN_ID", parent_reason, *expected]))
                self.assertEqual(result["children"], [{"spanId": CHILD_B, "elapsed_ns": 30}])
                self.assertEqual([result[key] for key in ("elapsed_ns", "observed_ns", "overlap_ns", "unobserved_ns")],
                                 [100, 30, 0, 70])
                self.assertEqual(result["source"], {
                    "kind": "method_evidence query", "traceStatus": "PARTIAL",
                    **{key: value for key, value in damaged_approval.items() if key not in {"read", "spanId"}},
                })
                self.assert_restricted(self.inspect(damaged, {**damaged_approval, "read": False}, 2),
                                       "DENIED", "READ_NOT_APPROVED")

    def test_query_excludes_a_direct_child_with_a_rejected_duplicate(self):
        parent = producer_span(PARENT)
        disputed = producer_span(CHILD_A, 110, 120, PARENT)
        sibling = producer_span(CHILD_B, 130, 160, PARENT)
        accepted = producer_log(BUILD, [sibling, parent, disputed])
        cases = (
            ({**BUILD, "artifactSha256": "a" * 64}, TELEMETRY, "BUILD_IDENTITY_MISMATCH"),
            (BUILD, "a" * 64, "TELEMETRY_CONFIG_MISMATCH"),
        )
        for build, telemetry, reason in cases:
            with self.subTest(reason=reason):
                rejected = producer_log(build, [disputed], telemetry)
                report, raw, approval = self.query_archive(producer_index(BUILD), rejected + accepted)
                self.assertEqual(report["rejected"], [{"spanId": CHILD_A, "reason": reason}])
                self.assertEqual({row["spanId"] for row in report["spans"]}, {PARENT, CHILD_A, CHILD_B})
                result = self.inspect(raw, approval)
                self.assertEqual(result["status"], "PARTIAL")
                self.assertEqual(result["source"]["traceStatus"], "PARTIAL")
                self.assertEqual(result["source"]["traceSha256"], approval["traceSha256"])
                self.assertEqual(result["source"]["indexSha256"], approval["indexSha256"])
                self.assertEqual(result["children"], [{"spanId": CHILD_B, "elapsed_ns": 30}])
                self.assertEqual(result["reasons"], sorted([reason, "DUPLICATE_SPAN_ID"]))
                self.assertEqual([result[key] for key in ("elapsed_ns", "observed_ns", "overlap_ns", "unobserved_ns")],
                                 [100, 30, 0, 70])

    def test_query_cannot_time_a_selected_span_with_a_rejected_duplicate(self):
        parent = producer_span(PARENT)
        log = producer_log(BUILD, [parent]) + producer_log(BUILD, [parent], telemetry="a" * 64)
        report, raw, approval = self.query_archive(producer_index(BUILD), log)
        self.assertEqual(report["rejected"], [{"spanId": PARENT, "reason": "TELEMETRY_CONFIG_MISMATCH"}])
        self.assert_restricted(self.inspect(raw, approval, 2), "UNKNOWN",
                               "DUPLICATE_SPAN_ID", "TELEMETRY_CONFIG_MISMATCH")

    def test_query_unresolved_preserves_safe_source_reasons(self):
        collection = read_otlp(producer_log(BUILD, [producer_span(PARENT)]))
        index = producer_index(BUILD)
        for report, reason in (
            (query(None, collection, TRACE_ID, TELEMETRY), "HISTORY_NOT_COLLECTED"),
            (query(index, collection, TRACE_ID), "MISSING_TELEMETRY_CONFIG"),
        ):
            with self.subTest(reason=reason):
                self.assertEqual(report["reason"], reason)
                self.assert_restricted(self.synthetic(report, 2), "UNKNOWN", reason)
                self.assert_restricted(self.synthetic(report, 2, traceId="a" * 32),
                                       "MISMATCH", "TRACE_SCOPE_MISMATCH", reason)
                damaged = {**report, "traceId": SECRET}
                self.assert_restricted(self.synthetic(damaged, 2), "UNKNOWN", "TRACE_SCOPE_MISSING_OR_INVALID")

    def test_unverified_producer_mismatch_is_unknown(self):
        self.assert_restricted(self.synthetic({"status": "MISMATCH"}, 2),
                               "UNKNOWN", "TRACE_SCOPE_MISSING_OR_INVALID")
        no_rejection = {**example(), "status": "MISMATCH", "spans": [], "edges": [],
                        "collectionReasons": ["BUILD_IDENTITY_MISMATCH", "NO_MATCHING_SPANS"]}
        self.assert_restricted(self.synthetic(no_rejection, 2),
                               "UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID")
        forged = {**no_rejection, "rejected": [{"spanId": SECRET, "reason": "BUILD_IDENTITY_MISMATCH"}]}
        self.assert_restricted(self.synthetic(forged, 2), "UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID")
        capped = {**forged, "collectionReasons": [*forged["collectionReasons"], "OUTPUT_BYTE_LIMIT"]}
        self.assert_restricted(self.synthetic(capped, 2),
                               "UNKNOWN", "TRACE_EVIDENCE_MISSING_OR_INVALID", "OUTPUT_BYTE_LIMIT")

    def test_uses_direct_children_and_preserves_integer_timing(self):
        doc = example()
        doc["spans"][1]["links"] = [{"traceId": TRACE_ID, "spanId": PARENT}]
        first = self.synthetic(doc)
        doc["edges"].reverse()
        doc["spans"].reverse()
        second = self.synthetic(doc)
        for result in (first, second):
            self.assertEqual(result["status"], "AVAILABLE")
            self.assertEqual([result[key] for key in ("elapsed_ns", "observed_ns", "overlap_ns", "unobserved_ns")],
                             [120, 90, 20, 30])
            self.assertEqual(result["children"], [{"spanId": CHILD_A, "elapsed_ns": 50},
                                                  {"spanId": CHILD_B, "elapsed_ns": 60}])
        leaf = self.synthetic(doc, spanId=CHILD_B)
        self.assertEqual([leaf[key] for key in ("observed_ns", "overlap_ns", "unobserved_ns")], [0, 0, 60])
        self.assertEqual(leaf["children"], [])

    def test_distinct_child_ids_can_have_the_same_interval(self):
        doc = example()
        doc["spans"][0].update(startTimeUnixNano=str(BASE_NS + 10), endTimeUnixNano=BASE_NS + 60)
        result = self.synthetic(doc)
        self.assertEqual(result["children"], [{"spanId": CHILD_A, "elapsed_ns": 50},
                                              {"spanId": CHILD_B, "elapsed_ns": 50}])
        self.assertEqual([result[key] for key in ("observed_ns", "overlap_ns", "unobserved_ns")], [50, 50, 70])

    def test_excludes_outside_child_and_validates_collection_reasons(self):
        doc = example()
        doc["spans"][0]["endTimeUnixNano"] = BASE_NS + 121
        doc["collectionReasons"] = ["INVALID_SPAN_ID"]
        doc["rejected"] = [{"reason": SECRET, "spanId": "e" * 16}]
        result = self.synthetic(doc)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["reasons"], ["CHILD_OUTSIDE_PARENT_INTERVAL", "INVALID_SPAN_ID",
                                             "REJECTION_REASON_UNVERIFIED"])
        self.assertEqual([result[key] for key in ("observed_ns", "overlap_ns", "unobserved_ns")], [50, 0, 70])
        self.assertEqual(result["children"], [{"spanId": CHILD_A, "elapsed_ns": 50}])
        for invalid in (SECRET, {"path": SECRET}):
            with self.subTest(invalid=invalid):
                damaged = {**doc, "collectionReasons": [*doc["collectionReasons"], invalid]}
                self.assert_restricted(self.synthetic(damaged, 2), "UNKNOWN", "COLLECTION_REASONS_UNVERIFIED",
                                       "INVALID_SPAN_ID", "REJECTION_REASON_UNVERIFIED")

    def test_unknown_for_missing_ambiguous_or_invalid_parent_and_timing_evidence(self):
        def make_cycle(doc):
            doc["spans"][3]["parentSpanId"] = CHILD_A
            doc["edges"].append({"childSpanId": ROOT_SPAN, "parentSpanId": CHILD_A,
                                 "parentState": "collected", "relation": "observed-span-parent"})

        cases = [
            (lambda doc: doc["spans"][2].pop("startTimeUnixNano"), "TIMING_MISSING_OR_INVALID"),
            (lambda doc: doc["spans"][0].update(startTimeUnixNano=True), "TIMING_MISSING_OR_INVALID"),
            (lambda doc: doc["spans"][0].update(endTimeUnixNano=BASE_NS + 39), "TIMING_MISSING_OR_INVALID"),
            (lambda doc: doc["spans"][0].update(endTimeUnixNano="18446744073709551616"), "TIMING_MISSING_OR_INVALID"),
            (lambda doc: doc["spans"][0].pop("parentSpanId"), "PARENT_RELATION_MISSING_OR_INVALID"),
            (lambda doc: doc.pop("edges"), "TRACE_EVIDENCE_MISSING_OR_INVALID"),
            (lambda doc: doc["edges"].pop(), "PARENT_RELATION_MISSING_OR_INVALID"),
            (lambda doc: doc["edges"][0].update(parentState="external-or-not-collected"),
             "PARENT_RELATION_MISSING_OR_INVALID"),
            (lambda doc: doc["edges"].append(doc["edges"][0]), "PARENT_RELATION_MISSING_OR_INVALID"),
            (lambda doc: doc["spans"].append(doc["spans"][0]), "DUPLICATE_SPAN_ID"),
            (lambda doc: doc["rejected"].append({"reason": "BUILD_IDENTITY_MISMATCH"}),
             "TRACE_EVIDENCE_MISSING_OR_INVALID"),
            (make_cycle, "PARENT_RELATION_MISSING_OR_INVALID"),
            (lambda doc: doc["spans"][0]["resource"].pop("configSha256"), "SPAN_SCOPE_MISSING_OR_INVALID"),
        ]
        for change, reason in cases:
            doc = example()
            change(doc)
            with self.subTest(reason=reason):
                self.assert_restricted(self.synthetic(doc, 2), "UNKNOWN", reason)

    def test_query_preserves_collection_reason_when_span_timing_is_missing(self):
        parent = producer_span(PARENT, parent=ROOT_SPAN)
        child = producer_span(CHILD_A, 110, 120, PARENT)
        del child["endTimeUnixNano"]
        report, raw, approval = self.query_archive(producer_index(BUILD), producer_log(BUILD, [parent, child]))
        reason = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(report["collectionReasons"], [reason])
        self.assertIsNone(next(row for row in report["spans"] if row["spanId"] == CHILD_A)["endTimeUnixNano"])
        for selection in (PARENT, CHILD_A):
            with self.subTest(selection=selection):
                self.assert_restricted(self.inspect(raw, {**approval, "spanId": selection}, 2),
                                       "UNKNOWN", reason, "TIMING_MISSING_OR_INVALID")
        self.assert_restricted(self.inspect(raw, {**approval, "traceId": "a" * 32}, 2),
                               "MISMATCH", "TRACE_SCOPE_MISMATCH")
        self.assert_restricted(self.inspect(raw, {**approval, "read": False}, 2),
                               "DENIED", "READ_NOT_APPROVED")

    def test_query_preserves_collection_reason_when_parent_relationship_is_invalid(self):
        spans = [producer_span(CHILD_A, parent=PARENT), producer_span(PARENT, parent=CHILD_A),
                 producer_span(CHILD_B, parent=ROOT_SPAN)]
        report, raw, approval = self.query_archive(producer_index(BUILD), producer_log(BUILD, spans))
        reason = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        self.assertEqual(report["status"], "PARTIAL")
        self.assertEqual(report["collectionReasons"], [reason])
        self.assertEqual({edge["childSpanId"]: (edge["parentSpanId"], edge["parentState"]) for edge in report["edges"]},
                         {CHILD_A: (PARENT, "collected"), PARENT: (CHILD_A, "collected"),
                          CHILD_B: (ROOT_SPAN, "external-or-not-collected")})
        self.assert_restricted(self.inspect(raw, approval, 2),
                               "UNKNOWN", "PARENT_RELATION_MISSING_OR_INVALID", reason)
        self.assert_restricted(self.inspect(raw, {**approval, "traceId": "a" * 32}, 2),
                               "MISMATCH", "TRACE_SCOPE_MISMATCH")

    def test_query_treats_oversized_integer_and_decimal_string_as_invalid_timing(self):
        index = producer_index(BUILD)
        parent = producer_span(PARENT, parent=ROOT_SPAN)
        child = producer_span(CHILD_A, 110, 120, PARENT)
        reason = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        oversized = 10**20
        for timestamp in (oversized, str(oversized)):
            with self.subTest(representation=type(timestamp).__name__):
                child["endTimeUnixNano"] = timestamp
                report, raw, approval = self.query_archive(index, producer_log(BUILD, [parent, child]))
                self.assertEqual(report["status"], "PARTIAL")
                self.assertEqual(report["collectionReasons"], [reason])
                reported = next(row["endTimeUnixNano"] for row in report["spans"] if row["spanId"] == CHILD_A)
                self.assertIs(type(reported), type(timestamp))
                self.assertEqual(reported, timestamp)
                self.assert_restricted(self.inspect(raw, approval, 2), "UNKNOWN", reason, "TIMING_MISSING_OR_INVALID")

    def test_checks_all_scope_pins_and_rejects_cross_scope_spans(self):
        for key, value in {"traceId": "a" * 32, "analysisRunId": "other",
                           "indexSha256": "a" * 64, "analysisConfigSha256": "b" * 64}.items():
            with self.subTest(key=key):
                self.assert_restricted(self.synthetic(example(), 2, **{key: value}),
                                       "MISMATCH", "TRACE_SCOPE_MISMATCH")
        self.assert_restricted(self.synthetic(example(), 2, telemetryConfigSha256="a" * 64),
                               "MISMATCH", "SPAN_SCOPE_MISMATCH")
        for key, value in (("configSha256", "a" * 64), ("artifactSha256", "a" * 64), ("module", "other")):
            with self.subTest(resource_key=key):
                doc = example()
                doc["spans"][0]["resource"][key] = value
                self.assert_restricted(self.synthetic(doc, 2), "MISMATCH", "SPAN_SCOPE_MISMATCH")
        doc = example()
        doc["spans"][0]["traceId"] = "a" * 32
        self.assert_restricted(self.synthetic(doc, 2), "MISMATCH", "SPAN_SCOPE_MISMATCH")

    def test_fixture_workspace_requires_a_directory_outside_checkout(self):
        for location in ("", str(ROOT), str(ROOT / "tests")):
            with self.subTest(location=location), patch.dict(os.environ, {"TMPDIR": location}):
                with self.assertRaisesRegex(ValueError, "outside the checkout"):
                    temporary_workspace()

    def test_rejects_flow_summary_produced_from_recorded_java_spans(self):
        manifest = archive_bytes({"buildIdentity": BOOT_APPROVAL["buildIdentity"]})
        spans = self.record["trace"]["spans"]
        log = producer_log(BOOT_APPROVAL["buildIdentity"], spans, BOOT_APPROVAL["telemetryConfigSha256"])
        with temporary_workspace() as directory:
            source = Path(directory) / "metadata.json"
            requests = Path(directory) / "capture.log"
            source.write_bytes(manifest)
            requests.write_bytes(log)
            collection = collect(source, requests)
            requests.write_bytes(b"")
            empty_collection = collect(source, requests)
        self.assertEqual(collection["status"], "matched")
        self.assertEqual(len(collection["traces"]), 1)
        summary = collection["traces"][0]
        self.assertEqual(summary["spanCount"], len(spans))
        self.assertEqual(empty_collection["status"], "unresolved")
        self.assertEqual(empty_collection["traces"], [])
        for name, raw in (
                ("collection", archive_bytes(collection)),
                ("empty collection", archive_bytes(empty_collection)),
                ("stored envelope", _canonical("collect", None, collection)),
                ("summary row", archive_bytes(summary)),
        ):
            with self.subTest(form=name):
                approval = {**BOOT_APPROVAL, "traceSha256": sha256(raw).hexdigest()}
                self.assert_restricted(self.inspect(raw, approval, 2), "UNSUPPORTED", "FLOW_SUMMARY")

    def test_single_trace_only_and_fail_closed_decoding(self):
        for container in ([example()], {"trace": example()}):
            self.assert_restricted(self.synthetic(container, 2), "UNSUPPORTED", "EXPECTED_SINGLE_TRACE")
        detail = example()
        del detail["indexSha256"]
        self.assert_restricted(self.synthetic(detail, 2), "UNKNOWN", "TRACE_SCOPE_MISSING_OR_INVALID")
        raw = archive_bytes(example())
        for invalid in (raw + raw, b"\xff", b'{"status":"OBSERVED","statu\\u0073":"PARTIAL"}',
                        b'{"x":NaN}', b'{"x":001}'):
            with self.subTest(input_length=len(invalid)):
                self.assert_restricted(self.inspect(invalid, synthetic_approval(invalid), 2),
                                       "UNKNOWN", "TRACE_JSON_INVALID")
        no_spans = {**example(), "status": "UNRESOLVED", "spans": [], "edges": [],
                    "collectionReasons": ["NO_MATCHING_SPANS"]}
        self.assert_restricted(self.synthetic(no_spans, 2), "UNKNOWN", "NO_MATCHING_SPANS")

    def test_oversized_json_integer_cannot_substitute_for_a_null_parent(self):
        raw = archive_bytes(example()).replace(b'"parentSpanId":null', b'"parentSpanId":' + b"1" * 5000)
        self.assert_restricted(self.inspect(raw, synthetic_approval(raw), 2),
                               "UNKNOWN", "PARENT_RELATION_MISSING_OR_INVALID")

    def test_input_and_collection_limits_omit_timing_and_identifiers(self):
        raw = archive_bytes(example())
        at_limit = raw + b" " * (MAX_BYTES - len(raw))
        self.assertEqual(self.inspect(at_limit, synthetic_approval(at_limit))["observed_ns"], 90)
        over_limit = at_limit + b" "
        self.assert_restricted(self.inspect(over_limit, synthetic_approval(over_limit), 2),
                               "PARTIAL", "TRACE_BYTES")
        doc = example()
        doc["spans"].extend({**doc["spans"][3], "spanId": f"{i + 16:016x}"}
                            for i in range(TRACE_RECORD_LIMIT - len(doc["spans"])))
        self.assertEqual(self.synthetic(doc)["observed_ns"], 90)
        doc["spans"].append({**doc["spans"][3], "spanId": "a" * 16})
        self.assert_restricted(self.synthetic(doc, 2), "PARTIAL", "TRACE_LIMIT")
        # Missing scope inside the limit is still unknown. The mismatch outside it is unverified.
        doc["spans"][0]["resource"] = {}
        doc["spans"][-1]["resource"] = {**BUILD, "configSha256": "a" * 64}
        self.assert_restricted(self.synthetic(doc, 2), "UNKNOWN", "SPAN_SCOPE_MISSING_OR_INVALID", "TRACE_LIMIT")
        doc["spans"][-2], doc["spans"][-1] = doc["spans"][-1], doc["spans"][-2]
        self.assert_restricted(self.synthetic(doc, 2), "MISMATCH", "SPAN_SCOPE_MISMATCH", "TRACE_LIMIT")
        other_build = {**BUILD, "build": "monthly"}
        for reason in ("PER_TRACE_RECORD_LIMIT", "OUTPUT_BYTE_LIMIT"):
            with self.subTest(reason=reason):
                capped = {**example(), "status": "PARTIAL", "collectionReasons": [reason]}
                self.assert_restricted(self.synthetic(capped, 2), "PARTIAL", reason)
                self.assert_restricted(self.synthetic(capped, 2, buildIdentity=other_build),
                                       "MISMATCH", "TRACE_SCOPE_MISMATCH", reason)


if __name__ == "__main__":
    unittest.main()
