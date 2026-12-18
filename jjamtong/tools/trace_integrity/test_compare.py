import json
import os
import tempfile
import unittest
import importlib
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from jjamtong.tools.trace_integrity.compare import compare
from jjamtong.tools.trace_integrity.__main__ import main


def descriptor(generation="first", **changes):
    value = {"tenant": "tenant-a", "sourceId": "source-a",
             "snapshot": {"runId": "run-a", "indexSha256": "a" * 64},
             "generation": generation, "window": {"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T01:00:00Z"},
             "authority": "operator-a"}
    value.update(changes)
    return value


def line(*, trace="a" * 32, span="b" * 16, resource=None, scope=None, **span_changes):
    message = {"resource": resource or {"attributes": [{"key": "service.name", "value": {"stringValue": "orders"}}]},
               "scopeSpans": [{"scope": scope or {"name": "io.opentelemetry"}, "spans": [{"traceId": trace, "spanId": span,
                  "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000000000000010", **span_changes}]}]}
    return json.dumps(message).encode() + b"\n"


def batch(resource, scopes):
    """Make one ResourceSpans line from explicit scope/span batches."""
    return json.dumps({"resource": resource, "scopeSpans": scopes}).encode() + b"\n"


class TraceIntegrityTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, contents):
        path = self.root / name
        path.write_bytes(contents)
        return path

    def compare_files(self, left, right, **kwargs):
        return compare(left, right, descriptor(), descriptor("second"), **kwargs)

    def test_parse_failure_is_partial_not_semantic_change(self):
        good = self.write("good.jsonl", line())
        bad = self.write("bad.jsonl", b"not json\n")
        report = self.compare_files(good, bad)
        self.assertEqual("PARTIAL_INPUTS", report["result"])
        self.assertIn("INVALID_RESOURCE_SPANS_JSON", report["reasons"])
        self.assertEqual(1, report["differences"]["counts"]["missing"])

    def test_parseable_resource_scope_and_timestamp_mutations_are_changes(self):
        original = self.write("original.jsonl", line())
        changed_resource = self.write("resource.jsonl", line(resource={"attributes": [{"key": "service.name", "value": {"stringValue": "billing"}}]}))
        changed_scope = self.write("scope.jsonl", line(scope={"name": "different.module"}))
        changed_time = self.write("time.jsonl", line(startTimeUnixNano="1999999999999999999"))
        for candidate in (changed_resource, changed_scope, changed_time):
            self.assertEqual("MISMATCH", self.compare_files(original, candidate)["result"])

    def test_regrouping_and_timestamp_attributes_remain_data(self):
        first = line(trace="a" * 32, span="b" * 16) + line(trace="c" * 32, span="d" * 16)
        grouped = json.dumps({"resource": {"attributes": [{"key": "event.time", "value": {"stringValue": "2026-01-01T00:00:00Z"}}]},
                              "scopeSpans": [{"scope": {"name": "io.opentelemetry", "code.namespace": "orders.api"}, "spans": [
                                  {"traceId": "a" * 32, "spanId": "b" * 16, "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000000000000010"},
                                  {"traceId": "c" * 32, "spanId": "d" * 16, "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000000000000010"}]}]}).encode() + b"\n"
        split = line(trace="a" * 32, span="b" * 16,
                     resource={"attributes": [{"key": "event.time", "value": {"stringValue": "2026-01-01T00:00:00Z"}}]},
                     scope={"name": "io.opentelemetry", "code.namespace": "orders.api"}) + line(trace="c" * 32, span="d" * 16,
                     resource={"attributes": [{"key": "event.time", "value": {"stringValue": "2026-01-01T00:00:00Z"}}]},
                     scope={"name": "io.opentelemetry", "code.namespace": "orders.api"})
        changed_time_attribute = split.replace(b"2026-01-01T00:00:00Z", b"2026-01-01T00:00:01Z")
        original, candidate = self.write("grouped.jsonl", grouped), self.write("split.jsonl", split)
        self.assertEqual("MATCHED_INPUTS", self.compare_files(original, candidate)["result"])
        self.assertEqual("MISMATCH", self.compare_files(original, self.write("changed-attribute.jsonl", changed_time_attribute))["result"])

    def test_missing_added_exact_and_conflicting_duplicates(self):
        one = self.write("one.jsonl", line())
        added = self.write("added.jsonl", line() + line(trace="c" * 32, span="d" * 16))
        duplicated = self.write("duplicated.jsonl", line() + line())
        conflict = self.write("conflict.jsonl", line() + line(name="changed"))
        self.assertEqual(1, self.compare_files(one, added)["differences"]["counts"]["added"])
        duplicate_report = self.compare_files(one, duplicated)
        self.assertEqual("MISMATCH", duplicate_report["result"])
        self.assertEqual(1, duplicate_report["inputs"]["candidate"]["exactDuplicates"])
        self.assertEqual("PARTIAL_INPUTS", self.compare_files(one, conflict)["result"])

    def test_provenance_budget_missing_and_symlink_cannot_succeed(self):
        input_file = self.write("input.jsonl", line())
        report = compare(input_file, input_file, descriptor(), descriptor("second", tenant="other"))
        self.assertEqual("INVALID_COMPARISON", report["result"])
        self.assertEqual("PROVENANCE_SCOPE_MISMATCH", report["reasons"][0])
        self.assertEqual("PARTIAL_INPUTS", self.compare_files(input_file, input_file, max_bytes=5)["result"])
        self.assertEqual("UNAVAILABLE_INPUTS", self.compare_files(input_file, self.root / "missing.jsonl")["result"])
        link = self.root / "link.jsonl"
        os.symlink(input_file, link)
        self.assertEqual("UNAVAILABLE_INPUTS", self.compare_files(input_file, link)["result"])

    def test_changed_file_is_not_successful(self):
        input_file = self.write("input.jsonl", line())
        module = importlib.import_module("jjamtong.tools.trace_integrity.compare")
        real_lstat = module.os.lstat
        calls = 0
        def altered(path):
            nonlocal calls
            calls += 1
            value = real_lstat(path)
            if calls >= 3 and Path(path) == input_file:
                return os.stat_result((value.st_mode, value.st_ino, value.st_dev, value.st_nlink,
                    value.st_uid, value.st_gid, value.st_size + 1, value.st_atime, value.st_mtime + 1, value.st_ctime))
            return value
        with patch.object(module.os, "lstat", side_effect=altered):
            report = self.compare_files(input_file, input_file)
        self.assertEqual("PARTIAL_INPUTS", report["result"])
        self.assertIn("CHANGED_DURING_READ", report["reasons"])

    def test_empty_and_zero_span_inputs_cannot_match(self):
        empty = self.write("empty.jsonl", b"")
        zero_spans = self.write("zero-spans.jsonl", b'{"resource":{},"scopeSpans":[]}\n')
        for input_file, reason in ((empty, "EMPTY_INPUT"), (zero_spans, "NO_VALID_SPANS")):
            report = self.compare_files(input_file, input_file)
            self.assertEqual("PARTIAL_INPUTS", report["result"])
            self.assertIn(reason, report["reasons"])

    def test_descriptor_windows_are_strict_normalized_and_nonempty(self):
        input_file = self.write("input.jsonl", line())
        left = descriptor(window={"from": "2026-01-01T09:00:00+09:00", "to": "2026-01-01T10:00:00+09:00"})
        right = descriptor("second", window={"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T01:00:00Z"})
        report = compare(input_file, input_file, left, right)
        self.assertEqual("MATCHED_INPUTS", report["result"])
        self.assertEqual("2026-01-01T00:00:00.000000Z", report["provenance"]["original"]["window"]["from"])
        for window in ({"from": "yesterday", "to": "tomorrow"},
                       {"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
                       {"from": "2026-01-01T01:00:00Z", "to": "2026-01-01T00:00:00Z"}):
            invalid = compare(input_file, input_file, descriptor(window=window), descriptor("second", window=window))
            self.assertEqual("INVALID_COMPARISON", invalid["result"])

    def test_bad_typed_ids_hashes_and_budgets_are_safe_reports(self):
        input_file = self.write("input.jsonl", line())
        typed_hash = descriptor(snapshot={"runId": "run-a", "indexSha256": 7})
        self.assertEqual("INVALID_COMPARISON", compare(input_file, input_file, typed_hash, descriptor("second"))["result"])
        uppercase_hash = descriptor(snapshot={"runId": "run-a", "indexSha256": "A" * 64})
        self.assertEqual("INVALID_COMPARISON", compare(input_file, input_file, uppercase_hash, descriptor("second"))["result"])
        typed_message = json.loads(line())
        typed_message["scopeSpans"][0]["spans"][0]["traceId"] = 7
        typed_id = self.write("typed-id.jsonl", json.dumps(typed_message).encode() + b"\n")
        typed_report = self.compare_files(typed_id, typed_id)
        self.assertEqual("PARTIAL_INPUTS", typed_report["result"])
        self.assertIn("INVALID_SPAN_ID", typed_report["reasons"])
        for budget in (float("nan"), float("inf"), -1):
            report = self.compare_files(input_file, input_file, timeout_seconds=budget)
            self.assertEqual("INVALID_COMPARISON", report["result"])
            self.assertEqual(["INVALID_BUDGET"], report["reasons"])
            self.assertNotIn("NaN", json.dumps(report, allow_nan=False))

    def test_duplicate_json_members_and_timed_reads_are_partial(self):
        duplicate = self.write("duplicate.jsonl", b'{"resource":{"attributes":[],"attributes":[]},"scopeSpans":[]}\n')
        report = self.compare_files(duplicate, duplicate)
        self.assertEqual("PARTIAL_INPUTS", report["result"])
        self.assertIn("INVALID_RESOURCE_SPANS_JSON", report["reasons"])
        input_file = self.write("input.jsonl", line())
        module = importlib.import_module("jjamtong.tools.trace_integrity.compare")
        with patch.object(module.time, "monotonic", side_effect=[0, 2, 3]):
            timed = self.compare_files(input_file, input_file, timeout_seconds=1)
        self.assertEqual("PARTIAL_INPUTS", timed["result"])
        self.assertIn("TIMEOUT", timed["reasons"])

    def test_cli_writes_once_and_refuses_overwrite(self):
        original = self.write("original.jsonl", line())
        candidate = self.write("candidate.jsonl", line())
        first, second = self.write("first.json", json.dumps(descriptor()).encode()), self.write("second.json", json.dumps(descriptor("second")).encode())
        output = self.root / "report.json"
        args = ["--original", str(original), "--candidate", str(candidate), "--original-descriptor", str(first),
                "--candidate-descriptor", str(second), "--output", str(output)]
        self.assertEqual(0, main(args))
        self.assertEqual("MATCHED_INPUTS", json.loads(output.read_text())["result"])
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            main(args)

    def test_cli_descriptor_fifo_and_symlink_are_safe_non_successes(self):
        original = self.write("original.jsonl", line())
        candidate = self.write("candidate.jsonl", line())
        valid = self.write("valid.json", json.dumps(descriptor("second")).encode())
        fifo = self.root / "descriptor.fifo"
        os.mkfifo(fifo)
        link = self.root / "descriptor-link.json"
        os.symlink(valid, link)
        for name, unsafe in (("fifo-report.json", fifo), ("link-report.json", link)):
            output = self.root / name
            result = main(["--original", str(original), "--candidate", str(candidate),
                           "--original-descriptor", str(unsafe), "--candidate-descriptor", str(valid),
                           "--output", str(output)])
            self.assertEqual(1, result)
            self.assertEqual("INVALID_COMPARISON", json.loads(output.read_text())["result"])

    def test_cli_invalid_nonfinite_budget_writes_strict_json(self):
        original = self.write("original.jsonl", line())
        candidate = self.write("candidate.jsonl", line())
        first = self.write("first.json", json.dumps(descriptor()).encode())
        second = self.write("second.json", json.dumps(descriptor("second")).encode())
        output = self.root / "invalid-budget.json"
        result = main(["--original", str(original), "--candidate", str(candidate),
                       "--original-descriptor", str(first), "--candidate-descriptor", str(second),
                       "--timeout-seconds", "nan", "--output", str(output)])
        payload = output.read_text()
        self.assertEqual(1, result)
        self.assertNotIn("NaN", payload)
        self.assertEqual("INVALID_COMPARISON", json.loads(payload)["result"])

    def test_v2_selects_exact_trace_across_rearranged_batches(self):
        selected, unrelated = "1" * 32, "2" * 32
        resource_a = {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]}
        resource_b = {"attributes": [{"key": "service.name", "value": {"stringValue": "catalog"}}]}
        selected_spans = [
            {"traceId": selected, "spanId": "a" * 16, "name": "pay", "startTimeUnixNano": "10", "endTimeUnixNano": "11"},
            {"traceId": selected, "spanId": "b" * 16, "name": "confirm", "startTimeUnixNano": "12", "endTimeUnixNano": "13"},
        ]
        unrelated_original = {"traceId": unrelated, "spanId": "c" * 16, "name": "lookup", "startTimeUnixNano": "20", "endTimeUnixNano": "21"}
        unrelated_changed = {**unrelated_original, "name": "lookup-retried"}
        original = self.write("multi-original.jsonl", batch(resource_a, [{"scope": {"name": "checkout.payment"}, "spans": selected_spans}]) + batch(resource_b, [{"scope": {"name": "catalog.read"}, "spans": [unrelated_original]}]))
        candidate = self.write("multi-candidate.jsonl", batch(resource_b, [{"scope": {"name": "catalog.read"}, "spans": [unrelated_changed]}]) + batch(resource_a, [{"scope": {"name": "checkout.payment"}, "spans": list(reversed(selected_spans))}]))

        report = self.compare_files(original, candidate, trace_id=selected)

        self.assertEqual("trace-integrity-v2", report["version"])
        self.assertEqual({"kind": "TRACE_ID", "traceId": selected}, report["selection"])
        self.assertEqual({"original": 2, "candidate": 2}, report["selectedSpanCounts"])
        self.assertEqual("MATCHED_INPUTS", report["result"])
        self.assertEqual({"missing": 0, "added": 0, "changed": 0, "duplicateCountChanged": 0}, report["differences"]["counts"])

        selected_changed = self.write("selected-changed.jsonl", candidate.read_bytes().replace(b'"name": "pay"', b'"name": "pay-retried"'))
        changed = self.compare_files(original, selected_changed, trace_id=selected)
        self.assertEqual("MISMATCH", changed["result"])
        self.assertEqual(1, changed["differences"]["counts"]["changed"])
        self.assertEqual(selected, changed["differences"]["changed"][0]["traceId"])

    def test_v2_absent_selected_trace_and_unrelated_invalid_data_are_non_successes(self):
        selected, unrelated = "3" * 32, "4" * 32
        original = self.write("selected.jsonl", line(trace=selected, span="d" * 16) + line(trace=unrelated, span="e" * 16))
        absent = self.write("absent.jsonl", line(trace=unrelated, span="e" * 16))
        missing = self.compare_files(original, absent, trace_id=selected)
        self.assertEqual("PARTIAL_INPUTS", missing["result"])
        self.assertEqual({"original": 1, "candidate": 0}, missing["selectedSpanCounts"])
        self.assertIn("SELECTED_TRACE_MISSING_CANDIDATE", missing["reasons"])

        malformed = self.write("malformed-unrelated.jsonl", line(trace=selected, span="d" * 16) + b"not json\n")
        partial = self.compare_files(original, malformed, trace_id=selected)
        self.assertEqual("PARTIAL_INPUTS", partial["result"])
        self.assertIn("INVALID_RESOURCE_SPANS_JSON", partial["reasons"])

    def test_v2_rejects_invalid_ids_and_charges_unrelated_spans_to_budgets(self):
        selected, unrelated = "5" * 32, "6" * 32
        input_file = self.write("budget.jsonl", line(trace=selected, span="a" * 16) + line(trace=unrelated, span="b" * 16))
        for invalid, reason in (("A" * 32, "INVALID_TRACE_ID"), ("0" * 32, "ZERO_TRACE_ID"), ("short", "INVALID_TRACE_ID")):
            report = self.compare_files(input_file, input_file, trace_id=invalid)
            self.assertEqual("trace-integrity-v2", report["version"])
            self.assertEqual("INVALID_COMPARISON", report["result"])
            self.assertEqual([reason], report["reasons"])
        limited = self.compare_files(input_file, input_file, trace_id=selected, max_spans=1)
        self.assertEqual("PARTIAL_INPUTS", limited["result"])
        self.assertIn("SPAN_LIMIT", limited["reasons"])

    def test_v1_shape_and_v2_cli_output_are_distinct(self):
        selected, unrelated = "7" * 32, "8" * 32
        original = self.write("original.jsonl", line(trace=selected, span="a" * 16) + line(trace=unrelated, span="b" * 16))
        candidate = self.write("candidate.jsonl", original.read_bytes())
        v1 = self.compare_files(original, candidate)
        self.assertEqual("trace-integrity-v1", v1["version"])
        self.assertNotIn("selection", v1)
        self.assertNotIn("selectedSpanCounts", v1)

        first = self.write("first.json", json.dumps(descriptor()).encode())
        second = self.write("second.json", json.dumps(descriptor("second")).encode())
        output = self.root / "v2-report.json"
        result = main(["--original", str(original), "--candidate", str(candidate), "--original-descriptor", str(first),
                       "--candidate-descriptor", str(second), "--trace-id", selected, "--output", str(output)])
        payload = json.loads(output.read_text())
        self.assertEqual(0, result)
        self.assertEqual("trace-integrity-v2", payload["version"])
        self.assertEqual({"kind": "TRACE_ID", "traceId": selected}, payload["selection"])
        self.assertEqual({"original": 1, "candidate": 1}, payload["selectedSpanCounts"])


if __name__ == "__main__":
    unittest.main()
