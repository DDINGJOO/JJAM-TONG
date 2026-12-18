import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jjamtong.tools.log_evidence.normalize import MAX_RECORDS, correlate, normalize_export, read_export


BUILD = {"repository": "local:synthetic", "revision": "revision-a", "build": "build-a",
         "module": "orders", "artifactSha256": "a" * 64}
CONFIG = "c" * 64
TRACE = "A1" * 16
SPAN = "B2" * 8


def attributes(build=BUILD, config=CONFIG, service="orders-api"):
    result = [{"key": "jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key),
               "value": {"stringValue": value}} for key, value in build.items()]
    result += [{"key": "jjamtong.config.sha256", "value": {"stringValue": config}},
               {"key": "service.name", "value": {"stringValue": service}}]
    return result


def record(**changes):
    value = {"timeUnixNano": "10", "observedTimeUnixNano": "11", "severityNumber": 17,
             "severityText": "ERROR", "traceId": TRACE, "spanId": SPAN,
             "body": {"stringValue": "secret request SQL body"},
             "attributes": [{"key": "exception.stacktrace", "value": {"stringValue": "secret"}},
                            {"key": "http.request.header.authorization", "value": {"stringValue": "token"}}]}
    value.update(changes)
    return value


def document(*records, build=BUILD, config=CONFIG):
    return {"resourceLogs": [{"resource": {"attributes": attributes(build, config)},
                               "scopeLogs": [{"scope": {"name": "app"}, "logRecords": list(records)}]}]}


def selection(**changes):
    value = {"tenant": "tenant-a", "source": "source-a",
             "buildIdentity": BUILD, "telemetryConfigSha256": CONFIG, "traceId": TRACE.lower(),
             "spanId": SPAN.lower()}
    value.update(changes)
    return value


class NormalizeTests(unittest.TestCase):
    def test_multiple_resource_and_scope_logs_preserve_multiplicity_without_payloads(self):
        other = dict(BUILD, module="payments", artifactSha256="d" * 64)
        data = document(record(), record())
        data["resourceLogs"].append({"resource": {"attributes": attributes(other)}, "scopeLogs": [
            {"logRecords": [record(traceId=None, spanId=None)]}, {"logRecords": [record()]}]})
        result = normalize_export(data)
        self.assertEqual("NORMALIZED", result["status"])
        self.assertEqual(4, len(result["records"]))
        self.assertEqual("missing", result["records"][2]["context"]["state"])
        serialized = json.dumps(result)
        self.assertNotIn("secret request SQL body", serialized)
        self.assertNotIn("exception.stacktrace", serialized)
        self.assertTrue(all("body" not in item and "attributes" not in item for item in result["records"]))
        self.assertEqual("orders-api", result["records"][0]["resource"]["serviceName"])

    def test_context_timestamp_and_severity_boundaries(self):
        untraced = normalize_export(document(record(traceId=None, spanId=None,
                                                    timeUnixNano="0", observedTimeUnixNano=12,
                                                    severityNumber=0, severityText=None)))["records"][0]
        self.assertEqual("missing", untraced["context"]["state"])
        self.assertEqual(("12", "observed"), (untraced["timestampUnixNano"], untraced["timestampSource"]))
        self.assertEqual("unspecified", untraced["severity"]["class"])
        invalid = normalize_export(document(record(traceId="0" * 32, spanId="0" * 16)))["records"][0]
        self.assertEqual("invalid", invalid["context"]["state"])
        oversized = normalize_export(document(record(traceId="1" * 33, spanId=SPAN)))["records"][0]
        self.assertEqual("invalid", oversized["context"]["state"])
        mixed = normalize_export(document(record(traceId=TRACE.lower(), spanId=SPAN.lower())))["records"][0]
        self.assertEqual(TRACE.lower(), mixed["context"]["traceId"])
        self.assertEqual("error", mixed["severity"]["class"])
        for value in ("18446744073709551616", -1, True):
            with self.subTest(value=value):
                result = normalize_export(document(record(timeUnixNano=value)))
                self.assertIn("INVALID_TIMESTAMP", result["reasons"])
                self.assertEqual([], result["records"])

    def test_trace_only_context_is_partial_and_severity_text_is_never_retained(self):
        normalized = normalize_export(document(record(spanId=None, severityText="Bearer api-token@example.test")))
        context = normalized["records"][0]["context"]
        self.assertEqual(("trace_only", TRACE.lower()), (context["state"], context["traceId"]))
        self.assertNotIn("spanId", context)
        self.assertNotIn("text", normalized["records"][0]["severity"])
        self.assertNotIn("api-token@example.test", json.dumps(normalized))
        span_only = normalize_export(document(record(traceId=None)))
        self.assertEqual("span_unresolved", span_only["records"][0]["context"]["state"])

    def test_known_resource_values_fail_closed_in_both_duplicate_orders(self):
        for value in ({"intValue": 7}, {"stringValue": "x" * 513}):
            with self.subTest(value=value):
                data = document(record())
                data["resourceLogs"][0]["resource"]["attributes"][0]["value"] = value
                result = normalize_export(data)
                self.assertEqual("PARTIAL", result["status"])
                self.assertEqual([], result["records"])
                self.assertIn("INVALID_RESOURCE_ATTRIBUTE", result["reasons"])
        for first, second in (({"intValue": 7}, {"stringValue": "repo"}),
                              ({"stringValue": "repo"}, {"intValue": 7})):
            with self.subTest(first=first, second=second):
                data = document(record())
                attributes_list = data["resourceLogs"][0]["resource"]["attributes"]
                attributes_list[0]["value"] = first
                attributes_list.append({"key": "jjamtong.repository", "value": second})
                self.assertIn("DUPLICATE_RESOURCE_ATTRIBUTE", normalize_export(data)["reasons"])

    def test_malformed_shapes_and_caps_do_not_emit_raw_input(self):
        self.assertEqual("ERROR", normalize_export({"resourceLogs": {}})["status"])
        malformed = document(record())
        malformed["resourceLogs"][0]["scopeLogs"] = {"logRecords": []}
        self.assertIn("INVALID_SCOPE_LOGS", normalize_export(malformed)["reasons"])
        capped = normalize_export(document(record(), record(), record()), max_records=2)
        self.assertEqual(("PARTIAL", 2), (capped["status"], len(capped["records"])))
        self.assertIn("RECORD_LIMIT", capped["reasons"])
        self.assertEqual(["DOCUMENT_BYTE_LIMIT"], normalize_export({"resourceLogs": []}, max_document_bytes=1)["reasons"])
        no_resource = normalize_export({"resourceLogs": [{"scopeLogs": [{"logRecords": [record()]}]}]})
        self.assertEqual(("NORMALIZED", {}), (no_resource["status"], no_resource["records"][0]["resource"]))


class CorrelationTests(unittest.TestCase):
    def test_exact_correlation_rejects_same_trace_from_other_build_and_config(self):
        other = dict(BUILD, module="other", artifactSha256="b" * 64)
        normalized = normalize_export(document(record(), build=BUILD) | {"resourceLogs": [
            {"resource": {"attributes": attributes(BUILD, CONFIG)}, "scopeLogs": [{"logRecords": [record()]}]},
            {"resource": {"attributes": attributes(other, CONFIG)}, "scopeLogs": [{"logRecords": [record()]}]},
            {"resource": {"attributes": attributes(BUILD, "d" * 64)}, "scopeLogs": [{"logRecords": [record()]}]},
        ]}, collection_scope={"tenant": "tenant-a", "source": "source-a"})
        result = correlate(normalized["records"], selection())
        self.assertEqual(("MATCHED", 1), (result["status"], len(result["matches"])))
        self.assertIn("BUILD_IDENTITY_MISMATCH", result["reasons"])
        self.assertIn("TELEMETRY_CONFIG_MISMATCH", result["reasons"])
        self.assertEqual(["INVALID_EXPECTED_TRACE_CONTEXT"], correlate(normalized["records"], selection(traceId="0" * 32))["reasons"])

    def test_trace_only_selection_matches_trace_only_and_span_context_but_span_is_exact(self):
        normalized = normalize_export(document(record(spanId=None), record()),
                                      collection_scope={"tenant": "tenant-a", "source": "source-a"})
        trace_only = correlate(normalized["records"], selection(spanId=None))
        self.assertEqual(("MATCHED", 2), (trace_only["status"], len(trace_only["matches"])))
        exact_span = correlate(normalized["records"], selection())
        self.assertEqual(("MATCHED", 1), (exact_span["status"], len(exact_span["matches"])))

    def test_correlation_requires_matching_external_collection_scope(self):
        scoped = normalize_export(document(record()), collection_scope={"tenant": "tenant-a", "source": "source-a"})
        foreign = correlate(scoped["records"], selection(tenant="tenant-b", source="source-b"))
        self.assertEqual("UNRESOLVED", foreign["status"])
        self.assertIn("COLLECTION_SCOPE_MISMATCH", foreign["reasons"])
        unscoped = normalize_export(document(record()))
        missing = correlate(unscoped["records"], selection())
        self.assertEqual("UNRESOLVED", missing["status"])
        self.assertIn("MISSING_COLLECTION_SCOPE", missing["reasons"])
        raw_scope = document(record())
        raw_scope["resourceLogs"][0]["scopeLogs"][0]["scope"] = {
            "name": "app", "attributes": [{"key": "tenant", "value": {"stringValue": "tenant-a"}}]}
        raw_scope_result = correlate(normalize_export(raw_scope)["records"], selection(trustedCallerScope=True))
        self.assertEqual("UNRESOLVED", raw_scope_result["status"])
        self.assertIn("MISSING_COLLECTION_SCOPE", raw_scope_result["reasons"])

    def test_correlation_never_promotes_missing_or_invalid_context(self):
        normalized = normalize_export(document(record(traceId=None, spanId=None), record(traceId="x" * 32, spanId=SPAN)),
                                      collection_scope={"tenant": "tenant-a", "source": "source-a"})
        result = correlate(normalized["records"], selection())
        self.assertEqual("UNRESOLVED", result["status"])
        self.assertIn("TRACE_CONTEXT_MISMATCH", result["reasons"])
        without_context_request = correlate(normalized["records"], selection(traceId=None, spanId=None))
        self.assertEqual("MATCHED", without_context_request["status"])
        self.assertEqual(2, len(without_context_request["matches"]))


class CliSmokeTests(unittest.TestCase):
    def test_cli_reads_temporary_synthetic_export(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            path.write_text(json.dumps(document(record())))
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                  "--tenant", "tenant-a", "--source", "source-a"], cwd=Path(__file__).parents[1],
                                 text=True, capture_output=True, check=True)
        result = json.loads(run.stdout)
        self.assertEqual(("NORMALIZED", 1), (result["status"], len(result["records"])))
        self.assertEqual({"tenant": "tenant-a", "source": "source-a"}, result["records"][0]["collectionScope"])
        self.assertNotIn("secret", run.stdout)

    def test_cli_correlates_only_exact_scope_build_config_and_requested_span(self):
        other_build = dict(BUILD, module="other", artifactSha256="d" * 64)
        data = {"resourceLogs": [
            {"resource": {"attributes": attributes(BUILD, CONFIG)}, "scopeLogs": [{"logRecords": [record()]}]},
            {"resource": {"attributes": attributes(other_build, CONFIG)}, "scopeLogs": [{"logRecords": [record()]}]},
            {"resource": {"attributes": attributes(BUILD, "e" * 64)}, "scopeLogs": [{"logRecords": [record()]}]},
            {"resource": {"attributes": attributes(BUILD, CONFIG)}, "scopeLogs": [{"logRecords": [record(spanId="C3" * 8)]}]},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            selector = Path(directory) / "selector.json"
            path.write_text(json.dumps(data))
            selector.write_text(json.dumps(selection()))
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                  "--tenant", "tenant-a", "--source", "source-a",
                                  "--selection", str(selector)], cwd=Path(__file__).parents[1],
                                 text=True, capture_output=True, check=True)
            foreign_scope = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                            "--tenant", "tenant-b", "--source", "source-b",
                                            "--selection", str(selector)], cwd=Path(__file__).parents[1],
                                           text=True, capture_output=True, check=True)
        result = json.loads(run.stdout)
        self.assertEqual(("NORMALIZED", 4), (result["normalization"]["status"],
                                               len(result["normalization"]["records"])))
        self.assertEqual(("MATCHED", 1), (result["correlation"]["status"],
                                            len(result["correlation"]["matches"])))
        self.assertIn("BUILD_IDENTITY_MISMATCH", result["correlation"]["reasons"])
        self.assertIn("TELEMETRY_CONFIG_MISMATCH", result["correlation"]["reasons"])
        self.assertIn("TRACE_CONTEXT_MISMATCH", result["correlation"]["reasons"])
        self.assertEqual(("UNRESOLVED", ["COLLECTION_SCOPE_MISMATCH"]),
                         (json.loads(foreign_scope.stdout)["correlation"]["status"],
                          json.loads(foreign_scope.stdout)["correlation"]["reasons"]))
        self.assertNotIn("secret request SQL body", run.stdout + run.stderr)
        self.assertNotIn("token", run.stdout + run.stderr)

    def test_cli_keeps_unresolved_selector_and_normalization_statuses_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            selector = Path(directory) / "selector.json"
            path.write_text(json.dumps(document(record(), record(), record())))
            selector.write_text("{\"secret\":\"do-not-print\"")
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                  "--max-records", "2", "--selection", str(selector)],
                                 cwd=Path(__file__).parents[1], text=True, capture_output=True, check=True)
        result = json.loads(run.stdout)
        self.assertEqual("PARTIAL", result["normalization"]["status"])
        self.assertIn("RECORD_LIMIT", result["normalization"]["reasons"])
        self.assertEqual(("UNRESOLVED", ["INVALID_SELECTION_JSON"]),
                         (result["correlation"]["status"], result["correlation"]["reasons"]))
        self.assertNotIn("do-not-print", run.stdout + run.stderr)

    def test_cli_rejects_ambiguous_selector_keys_without_printing_them(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            selector = Path(directory) / "selector.json"
            path.write_text(json.dumps(document(record())))
            selector.write_text('{"tenant":"tenant-a","tenant":"secret-tenant"}')
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                  "--selection", str(selector)], cwd=Path(__file__).parents[1],
                                 text=True, capture_output=True, check=True)
        result = json.loads(run.stdout)
        self.assertEqual(["INVALID_SELECTION_JSON"], result["correlation"]["reasons"])
        self.assertNotIn("secret-tenant", run.stdout + run.stderr)

    def test_cli_bounds_selector_file_without_disclosing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            selector = Path(directory) / "selector.json"
            path.write_text(json.dumps(document(record())))
            selector.write_bytes(b'{"secret":"' + b"x" * (16 * 1024) + b'"}')
            run = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                  "--selection", str(selector)], cwd=Path(__file__).parents[1],
                                 text=True, capture_output=True, check=True)
        result = json.loads(run.stdout)
        self.assertEqual(["SELECTION_BYTE_LIMIT"], result["correlation"]["reasons"])
        self.assertNotIn("secret", run.stdout + run.stderr)

    def test_cli_invalid_record_limits_are_clean_and_do_not_echo_values(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            path.write_text(json.dumps(document(record())))
            for limit in ("0", "-1", str(MAX_RECORDS + 1), "secret-limit-marker"):
                with self.subTest(limit=limit):
                    run = subprocess.run([sys.executable, "-m", "jjamtong.tools.log_evidence", str(path),
                                          "--max-records", limit], cwd=Path(__file__).parents[1],
                                         text=True, capture_output=True)
                    self.assertEqual(2, run.returncode)
                    self.assertEqual("", run.stdout)
                    self.assertNotIn("Traceback", run.stderr)
                    self.assertNotIn("secret-limit-marker", run.stderr)

    def test_file_read_is_bounded_even_if_stat_size_is_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "logs.json"
            path.write_bytes(b"{}")
            stale_stat = path.stat()
            path.write_bytes(b"{" + b"x" * 128)
            with patch.object(Path, "stat", return_value=stale_stat):
                result = read_export(path, max_document_bytes=16)
        self.assertEqual(("ERROR", ["DOCUMENT_BYTE_LIMIT"]), (result["status"], result["reasons"]))


if __name__ == "__main__":
    unittest.main()
