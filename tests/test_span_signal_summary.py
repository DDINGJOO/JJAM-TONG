import hashlib
import json
import os
import unittest
from collections import UserString
from pathlib import Path
from typing import Mapping, Optional
from unittest.mock import MagicMock, Mock

from jjamtong.tools.log_evidence import correlate, normalize_export
from jjamtong.tools.log_evidence.span_signal_summary import summarize_span_signals
from jjamtong.tools.method_evidence.evidence import HEX64, RESOURCE_KEYS, build_identity, read_otlp


TRACE = "a1" * 16
SPAN = "b2" * 8
OTHER_TRACE = "a3" * 16
OTHER_SPAN = "b4" * 8
BUILD = {"repository": "example.org/warehouse/stock", "revision": "snapshot-2",
         "build": "release-15", "module": "adapters/warehouse", "artifactSha256": "c" * 64}
CONFIG = "d" * 64
SCOPE = {"tenant": "west", "source": "warehouse-collector"}
LOG_SELECTION = dict(SCOPE, buildIdentity=BUILD, telemetryConfigSha256=CONFIG)


class _StringSubclass(str):
    pass


def span_metadata(error: object = False, **changes: object):
    return dict({"traceId": TRACE, "spanId": SPAN, "error": error}, **changes)


def log_metadata(number: object = 17, *, trace: object = TRACE, span: object = SPAN):
    return {"context": {"state": "valid", "traceId": trace, "spanId": span},
            "severity": {"number": number}}


def resource(build=BUILD, config: Optional[str] = CONFIG):
    fields = dict(build)
    if config is not None:
        fields["configSha256"] = config
    return {"attributes": [{"key": RESOURCE_KEYS[key], "value": {"stringValue": value}}
                           for key, value in fields.items()]}


def application_logs(*numbers: Optional[int], build=BUILD, config: Optional[str] = CONFIG,
                     scope: Optional[dict[str, str]] = SCOPE,
                     trace: Optional[str] = TRACE, span: Optional[str] = SPAN):
    records = [{"traceId": trace.upper() if trace is not None else None,
                "spanId": span.upper() if span is not None else None,
                **({"severityNumber": number} if number is not None else {}),
                "body": {"stringValue": "synthetic body"},
                "attributes": [{"key": "synthetic.attribute", "value": {"stringValue": "sample"}}]}
               for number in numbers]
    export = {"resourceLogs": [{"resource": resource(build, config),
                                "scopeLogs": [{"logRecords": records}]}]}
    return normalize_export(export, collection_scope=scope)


def summarize_collected_logs(batch, *other_batches, span=None):
    # These batches stand for caller-authorized in-memory collections. Keep
    # selection gaps visible while passing only verified rows to the summary.
    coverage = "complete"
    matches = []
    for collection in (batch, *other_batches):
        if collection["status"] != "NORMALIZED":
            coverage = "partial"
        for record in collection["records"]:
            selected = correlate([record], LOG_SELECTION)
            if selected["matches"]:
                matches.extend(selected["matches"])
                continue
            reasons = selected["reasons"]
            if reasons in (["COLLECTION_SCOPE_MISMATCH"], ["BUILD_IDENTITY_MISMATCH"]):
                continue
            if reasons == ["TELEMETRY_CONFIG_MISMATCH"]:
                fingerprint = record["resource"].get("configSha256")
                if isinstance(fingerprint, str) and HEX64.fullmatch(fingerprint):
                    continue
            coverage = "partial"
    return summarize_span_signals(TRACE, SPAN, span=span, log_records=matches, log_coverage=coverage)


def normalized_consumer_sample(status: Optional[Mapping[str, object]]):
    # Real repository normalizers, with in-memory synthetic source records.
    raw_span = {
        "traceId": TRACE, "spanId": SPAN,
        "attributes": [{"key": "code.function", "value": {"stringValue": "loadStock"}}],
        **({"status": dict(status)} if status is not None else {}),
    }
    export = {"resource": resource(), "scopeSpans": [{"spans": [raw_span]}]}
    parsed = read_otlp(json.dumps(export).encode("utf-8"))
    selected_span, = parsed["spans"]
    provenance = selected_span["resource"]
    if build_identity(provenance) != BUILD or provenance.get("configSha256") != CONFIG:
        raise ValueError("span is outside the approved synthetic binding")

    # read_otlp folds unavailable status into False. Preserve the indication
    # from the original status of this single, selected span.
    code = status.get("code") if status is not None else None
    if not ((type(code) is int and code in (1, 2)) or
            (type(code) is str and code in ("STATUS_CODE_OK", "STATUS_CODE_ERROR"))):
        selected_span = dict(selected_span, error=None)
    return summarize_collected_logs(application_logs(16, 17, 24), span=selected_span)


class SpanSignalSummaryTest(unittest.TestCase):
    def test_requires_both_ids_and_counts_severity_boundaries(self):
        for trace, span in ((TRACE, SPAN), ("deaf" * 8, "cafe" * 4)):
            with self.subTest(trace=trace, span=span):
                selected = {"traceId": trace, "spanId": span, "error": False,
                            "attributes": {"private": "synthetic span attribute"},
                            UserString("unused"): "synthetic extra"}
                records = [dict(log_metadata(number, trace=trace, span=span), body="synthetic body")
                           for number in (16, 17, 24)]
                foreign = [
                    log_metadata(17, trace=OTHER_TRACE, span=span),
                    log_metadata(24, trace=trace, span=OTHER_SPAN),
                    {**log_metadata(24, trace=trace, span=OTHER_SPAN), "severity": {UserString("number"): 24}},
                ]
                self.assertEqual({"spanStatus": "observed", "spanError": False, "logCoverage": "complete",
                                  "errorLogCount": 2, "reasons": []},
                                 summarize_span_signals(trace, span, span=selected,
                                                        log_records=foreign + records[::-1], log_coverage="complete"))
                self.assertEqual(0, summarize_span_signals(trace, span, log_records=foreign,
                                                          log_coverage="complete")["errorLogCount"])

    def test_complete_empty_and_unavailable_logs_preserve_the_span_flag(self):
        for records, coverage, expected in (([], "complete", ("complete", 0)),
                                            (None, "complete", ("missing", None)),
                                            ([], "missing", ("missing", None)),
                                            ([], "partial", ("partial", None)),
                                            ([], "unknown", ("unknown", None)),
                                            ([log_metadata()], "partial", ("partial", 1))):
            with self.subTest(coverage=coverage, expected=expected):
                result = summarize_span_signals(TRACE, SPAN, span=span_metadata(True),
                                                log_records=records, log_coverage=coverage)
                self.assertEqual(("observed", True), (result["spanStatus"], result["spanError"]))
                self.assertEqual(expected, (result["logCoverage"], result["errorLogCount"]))

    def test_missing_mismatched_and_unknown_span_leave_logs_available(self):
        for span, expected in ((None, "missing"), (span_metadata(None), "unknown"),
                               (span_metadata(True, spanId=OTHER_SPAN), "unmatched"),
                               (span_metadata(True, traceId=OTHER_TRACE), "unmatched"),
                               (span_metadata(0), "unsupported")):
            with self.subTest(status=expected):
                record = log_metadata()
                result = summarize_span_signals(TRACE, SPAN, span=span, log_records=[record, record],
                                                log_coverage="complete")
                self.assertEqual((expected, None), (result["spanStatus"], result["spanError"]))
                self.assertEqual(("complete", 2), (result["logCoverage"], result["errorLogCount"]))

    def test_incomplete_error_context_never_proves_an_empty_match(self):
        for context in ({"state": "trace_only", "traceId": TRACE},
                        {"state": "span_unresolved", "spanId": SPAN}, {"state": "missing"}):
            with self.subTest(context=context["state"]):
                unknown = dict(log_metadata(24), context=context)
                result = summarize_span_signals(TRACE, SPAN, log_records=[unknown], log_coverage="complete")
                self.assertEqual(("partial", None), (result["logCoverage"], result["errorLogCount"]))
                self.assertIn("LOG_CONTEXT_UNRESOLVED", result["reasons"])
        unrelated = dict(log_metadata(24), context={"state": "trace_only", "traceId": OTHER_TRACE})
        result = summarize_span_signals(TRACE, SPAN, log_records=[unrelated], log_coverage="complete")
        self.assertEqual(("complete", 0), (result["logCoverage"], result["errorLogCount"]))

    def test_malformed_input_fails_closed_with_fixed_diagnostics(self):
        broken = [None, dict(log_metadata(), context=[]), log_metadata(True), log_metadata("17"),
                  log_metadata(25), log_metadata(-1), log_metadata(17.0),
                  dict(log_metadata(), context={"state": "valid", "traceId": TRACE})]
        result = summarize_span_signals(TRACE, SPAN, log_records=[log_metadata(), *broken],
                                        log_coverage="complete")
        self.assertEqual(("partial", 1), (result["logCoverage"], result["errorLogCount"]))
        self.assertEqual(["INVALID_LOG_CONTEXT", "INVALID_LOG_RECORD", "INVALID_LOG_SEVERITY", "SPAN_MISSING"],
                         result["reasons"])
        for trace, span in ((None, SPAN), (TRACE, "0" * 16), ("private", SPAN)):
            self.assertEqual({"spanStatus": "unsupported", "spanError": None, "logCoverage": "unsupported",
                              "errorLogCount": None, "reasons": ["INVALID_TARGET_CONTEXT"]},
                             summarize_span_signals(trace, span, log_records=[], log_coverage="complete"))
        for records, coverage, reason in (
            ({"resourceLogs": []}, "complete", "INVALID_LOG_RECORDS"),
            ([], {}, "INVALID_LOG_COVERAGE"),
            ([], UserString("complete"), "INVALID_LOG_COVERAGE"),
            ([], "unreported", "INVALID_LOG_COVERAGE"),
            ([log_metadata()], "missing", "LOG_COVERAGE_CONFLICT"),
        ):
            result = summarize_span_signals(TRACE, SPAN, span=span_metadata(),
                                            log_records=records, log_coverage=coverage)
            self.assertEqual((False, "unsupported", None, [reason]),
                             (result["spanError"], result["logCoverage"], result["errorLogCount"], result["reasons"]))
            self.assertEqual(result, json.loads(json.dumps(result)))

    def test_span_error_and_log_list_require_builtin_types_independently(self):
        span_cases = (
            (False, "observed", False, []),
            (True, "observed", True, []),
            (None, "unknown", None, ["SPAN_ERROR_UNKNOWN"]),
            (Mock(spec=bool), "unsupported", None, ["INVALID_SPAN_ERROR"]),
        )
        log_cases = (
            ([], "complete", 0, []),
            ([log_metadata(17), log_metadata(24)], "complete", 2, []),
            (MagicMock(spec=list), "unsupported", None, ["INVALID_LOG_RECORDS"]),
        )
        for error, status, flag, span_reasons in span_cases:
            for records, coverage, count, log_reasons in log_cases:
                with self.subTest(status=status, flag=flag, logs=coverage, count=count):
                    result = summarize_span_signals(TRACE, SPAN, span=span_metadata(error),
                                                    log_records=records, log_coverage="complete")
                    self.assertEqual({"spanStatus": status, "spanError": flag, "logCoverage": coverage,
                                      "errorLogCount": count, "reasons": sorted(span_reasons + log_reasons)}, result)
                    self.assertEqual(result, json.loads(json.dumps(result)))

    def test_context_ids_require_builtin_strings_at_every_boundary(self):
        observed = {"spanStatus": "observed", "spanError": True, "logCoverage": "complete",
                    "errorLogCount": 1, "reasons": []}
        invalid_target = dict(observed, spanStatus="unsupported", spanError=None, logCoverage="unsupported",
                              errorLogCount=None, reasons=["INVALID_TARGET_CONTEXT"])
        invalid_span = dict(observed, spanStatus="unsupported", spanError=None, reasons=["INVALID_SPAN_CONTEXT"])
        invalid_log = dict(observed, logCoverage="partial", errorLogCount=None, reasons=["INVALID_LOG_CONTEXT"])
        for field, trace, segment in (("builtin", TRACE, SPAN), ("traceId", Mock(spec=str), SPAN),
                                      ("spanId", TRACE, Mock(spec=str))):
            cases = (
                ("target", (trace, segment), span_metadata(True), log_metadata(24), invalid_target),
                ("span", (TRACE, SPAN), span_metadata(True, traceId=trace, spanId=segment),
                 log_metadata(24), invalid_span),
                ("log", (TRACE, SPAN), span_metadata(True), log_metadata(24, trace=trace, span=segment), invalid_log),
            )
            for boundary, (target_trace, target_span), span, record, malformed in cases:
                with self.subTest(field=field, boundary=boundary):
                    result = summarize_span_signals(target_trace, target_span, span=span,
                                                    log_records=[record], log_coverage="complete")
                    self.assertEqual(observed if field == "builtin" else malformed, result)
                    self.assertEqual(result, json.loads(json.dumps(result)))

    def test_metadata_dict_types_are_checked_before_field_access(self):
        proxy = Mock(spec=dict)
        proxy.get.side_effect = AssertionError("unexpected metadata access")
        known = span_metadata()
        candidate = log_metadata(24)
        for span, row, expected in (
            (known, candidate, ("observed", False, "complete", 2, [])),
            (proxy, candidate, ("unsupported", None, "complete", 2, ["INVALID_SPAN_CONTEXT"])),
            (known, proxy, ("observed", False, "partial", 1, ["INVALID_LOG_RECORD"])),
            (known, dict(candidate, context=proxy), ("observed", False, "partial", 1, ["INVALID_LOG_CONTEXT"])),
            (known, dict(candidate, severity=proxy), ("observed", False, "partial", 1, ["INVALID_LOG_SEVERITY"])),
        ):
            with self.subTest(expected=expected):
                result = summarize_span_signals(TRACE, SPAN, span=span,
                                                log_records=[log_metadata(17), row], log_coverage="complete")
                self.assertEqual(expected, (result["spanStatus"], result["spanError"], result["logCoverage"],
                                            result["errorLogCount"], result["reasons"]))
                self.assertEqual(result, json.loads(json.dumps(result)))

    def test_span_field_keys_require_builtin_strings_and_preserve_log_counts(self):
        baseline = span_metadata()
        for field, status, reason in (("error", "unknown", "SPAN_ERROR_UNKNOWN"),
                                      ("traceId", "unsupported", "INVALID_SPAN_CONTEXT"),
                                      ("spanId", "unsupported", "INVALID_SPAN_CONTEXT")):
            for key_type in (str, UserString, _StringSubclass):
                span = {key_type(key) if key == field else key: value for key, value in baseline.items()}
                for records, count in (([], 0), ([log_metadata(17), log_metadata(24)], 2)):
                    with self.subTest(field=field, key_type=key_type.__name__, count=count):
                        result = summarize_span_signals(TRACE, SPAN, span=span, log_records=records,
                                                        log_coverage="complete")
                        expected = ("observed", False, []) if key_type is str else (status, None, [reason])
                        self.assertEqual(expected, (result["spanStatus"], result["spanError"], result["reasons"]))
                        self.assertEqual(("complete", count), (result["logCoverage"], result["errorLogCount"]))
                        self.assertEqual(result, json.loads(json.dumps(result)))

    def test_log_field_keys_require_builtin_strings_and_preserve_observed_counts(self):
        cases = (
            (None, "context", "INVALID_LOG_CONTEXT"),
            (None, "severity", "INVALID_LOG_SEVERITY"),
            ("context", "state", "INVALID_LOG_CONTEXT"),
            ("context", "traceId", "INVALID_LOG_CONTEXT"),
            ("context", "spanId", "INVALID_LOG_CONTEXT"),
            ("severity", "number", "INVALID_LOG_SEVERITY"),
        )
        baseline = log_metadata(24)
        for parent, field, reason in cases:
            fields = baseline if parent is None else baseline[parent]
            for key_type in (str, UserString, _StringSubclass):
                keyed = {key_type(key) if key == field else key: value for key, value in fields.items()}
                row = keyed if parent is None else {**baseline, parent: keyed}
                for records, count in (([], 0), ([log_metadata(17)], 1)):
                    with self.subTest(parent=parent, field=field, key_type=key_type.__name__, count=count):
                        result = summarize_span_signals(TRACE, SPAN, span=span_metadata(),
                                                        log_records=[*records, row], log_coverage="complete")
                        if key_type is str:
                            expected = ("complete", count + 1, [])
                        else:
                            expected = ("partial", count or None, [reason])
                        self.assertEqual(expected, (result["logCoverage"], result["errorLogCount"], result["reasons"]))
                        self.assertEqual(("observed", False), (result["spanStatus"], result["spanError"]))
                        self.assertEqual(result, json.loads(json.dumps(result)))

    def test_context_state_requires_a_builtin_string_before_counting(self):
        invalid = ("partial", None, ["INVALID_LOG_CONTEXT"])
        for state, number, expected in (("valid", 16, ("complete", 0, [])),
                                        ("valid", 24, ("complete", 1, [])),
                                        (UserString("valid"), 16, invalid),
                                        (UserString("valid"), 24, invalid)):
            with self.subTest(state_type=type(state).__name__, severity=number):
                record = dict(log_metadata(number), context={"state": state, "traceId": TRACE, "spanId": SPAN})
                result = summarize_span_signals(TRACE, SPAN, span=span_metadata(),
                                                log_records=[record], log_coverage="complete")
                self.assertEqual(expected, (result["logCoverage"], result["errorLogCount"], result["reasons"]))

    def test_normalizers_feed_the_public_consumer(self):
        for status, span_status, span_error, reasons in (
            (None, "unknown", None, ["SPAN_ERROR_UNKNOWN"]),
            ({}, "unknown", None, ["SPAN_ERROR_UNKNOWN"]),
            ({"code": 0}, "unknown", None, ["SPAN_ERROR_UNKNOWN"]),
            ({"code": 1}, "observed", False, []),
            ({"code": 2}, "observed", True, []),
            ({"code": "STATUS_CODE_OK"}, "observed", False, []),
            ({"code": "STATUS_CODE_ERROR"}, "observed", True, []),
        ):
            with self.subTest(status=status):
                self.assertEqual({"spanStatus": span_status, "spanError": span_error, "logCoverage": "complete",
                                  "errorLogCount": 2, "reasons": reasons}, normalized_consumer_sample(status))
        partial = application_logs(17, 25)
        self.assertEqual(("PARTIAL", ["INVALID_SEVERITY"]), (partial["status"], partial["reasons"]))
        result = summarize_collected_logs(partial)
        self.assertEqual(("partial", 1), (result["logCoverage"], result["errorLogCount"]))

    def test_caller_selection_preserves_unresolved_rows_in_approved_scope(self):
        baseline = application_logs(16)
        unapproved = dict(SCOPE, source="unapproved")
        cases = (
            (None, TRACE, SPAN, ("partial", None, ["LOG_SEVERITY_UNKNOWN"])),
            (0, TRACE, SPAN, ("partial", None, ["LOG_SEVERITY_UNKNOWN"])),
            (16, TRACE, SPAN, ("complete", 0, [])),
            (24, TRACE, SPAN, ("complete", 1, [])),
            (24, None, SPAN, ("partial", None, ["LOG_CONTEXT_UNRESOLVED"])),
            (24, TRACE, None, ("partial", None, ["LOG_CONTEXT_UNRESOLVED"])),
            (16, None, SPAN, ("complete", 0, [])),
            (24, None, OTHER_SPAN, ("complete", 0, [])),
            (None, OTHER_TRACE, SPAN, ("complete", 0, [])),
        )
        for number, trace, span, approved_result in cases:
            for scope, expected in ((SCOPE, approved_result), (unapproved, ("complete", 0, []))):
                with self.subTest(number=number, trace=trace, span=span, source=scope["source"]):
                    normalized = application_logs(number, trace=trace, span=span, scope=scope)
                    self.assertEqual("NORMALIZED", normalized["status"])
                    result = summarize_collected_logs(baseline, normalized, span=span_metadata())
                    self.assertEqual(expected, (result["logCoverage"], result["errorLogCount"], result["reasons"]))

    def test_caller_distinguishes_unverified_configuration_from_excluded_configuration(self):
        unapproved = dict(SCOPE, source="unapproved")
        for config, accepted, gap in ((CONFIG, True, False), ("e" * 64, False, False),
                                      (None, False, True), ("invalid-fingerprint", False, True)):
            for scope in (SCOPE, unapproved):
                for severity, observed in ((16, 0), (17, 1)):
                    with self.subTest(config=config, source=scope["source"], baseline=severity):
                        baseline = application_logs(severity)
                        candidate = application_logs(24, config=config, scope=scope)
                        self.assertEqual("NORMALIZED", candidate["status"])
                        result = summarize_collected_logs(baseline, candidate, span=span_metadata())
                        if scope == SCOPE and gap:
                            expected = ("partial", observed or None)
                        else:
                            expected = ("complete", observed + int(scope == SCOPE and accepted))
                        self.assertEqual(expected, (result["logCoverage"], result["errorLogCount"]))

    def test_caller_selection_excludes_same_ids_from_other_bindings(self):
        approved = application_logs(17)
        variants = (
            (application_logs(24, scope=dict(SCOPE, tenant="east")), "complete"),
            (application_logs(24, scope=dict(SCOPE, source="unapproved")), "complete"),
            (application_logs(24, scope=None), "partial"),
            (application_logs(24, build=dict(BUILD, artifactSha256="e" * 64)), "complete"),
            (application_logs(24, build=dict(BUILD, module="dispatch")), "complete"),
            (application_logs(24, config="e" * 64), "complete"),
        )
        for variant, coverage in variants:
            result = summarize_collected_logs(approved, variant)
            self.assertEqual((coverage, 1), (result["logCoverage"], result["errorLogCount"]))
        excluded = [record for variant, _ in variants for record in variant["records"]]
        filtered = correlate(excluded + approved["records"], LOG_SELECTION)
        self.assertEqual(["BUILD_IDENTITY_MISMATCH", "COLLECTION_SCOPE_MISMATCH", "MISSING_COLLECTION_SCOPE",
                          "TELEMETRY_CONFIG_MISMATCH"], filtered["reasons"])
        result = summarize_collected_logs(approved, *(variant for variant, _ in variants))
        self.assertEqual(("partial", 1), (result["logCoverage"], result["errorLogCount"]))
        denied = correlate(approved["records"], dict(LOG_SELECTION, tenant="east"))
        self.assertEqual(("UNRESOLVED", []), (denied["status"], denied["matches"]))
        result = summarize_span_signals(TRACE, SPAN, log_records=denied["matches"], log_coverage="missing")
        self.assertEqual(("missing", None), (result["logCoverage"], result["errorLogCount"]))


class SuppliedEvidenceTest(unittest.TestCase):
    @unittest.skipUnless("FLOW_PROOF_INPUT" in os.environ, "recorded evidence is opt-in")
    def test_prior_and_nested_join_are_aggregate_evidence(self):
        try:
            with Path(os.environ["FLOW_PROOF_INPUT"]).open("rb") as stream:
                payload = stream.read(1024 * 1024 + 1)
        except (OSError, ValueError):
            raise self.failureException("cannot read optional evidence") from None
        self.assertLessEqual(len(payload), 1024 * 1024)
        expected_digest = os.environ.get("FLOW_PROOF_INPUT_SHA256")
        if expected_digest:
            self.assertTrue(hashlib.sha256(payload).hexdigest() == expected_digest, "evidence digest mismatch")
        try:
            prior = json.loads(payload)
            join = prior["evidence"]["join"]["evidence"]["stored"]
            trace_summary = join["traces"][0]
        except (ValueError, KeyError, TypeError, IndexError):
            raise self.failureException("expected recorded join with a trace summary") from None

        # A trace summary and its log digest cannot stand in for normalized rows.
        prior_result = summarize_span_signals(TRACE, SPAN, span=prior, log_records=prior)
        join_result = summarize_span_signals(TRACE, SPAN, span=trace_summary, log_records=join)
        expected = {"spanStatus": "unsupported", "spanError": None, "logCoverage": "unsupported",
                    "errorLogCount": None, "reasons": ["INVALID_LOG_RECORDS", "INVALID_SPAN_CONTEXT"]}
        self.assertEqual(expected, prior_result)
        self.assertEqual(expected, join_result)
        sample = normalized_consumer_sample({"code": 1})
        self.assertEqual((False, 2), (sample["spanError"], sample["errorLogCount"]))
        proof = {"recordedContainer": prior_result, "recordedJoin": join_result,
                 "syntheticNormalizedInputs": sample}
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
