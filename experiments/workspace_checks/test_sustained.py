"""Exercise the sustained-read verdict with deterministic request start times."""
from itertools import count
import json
from threading import local
import unittest
from unittest.mock import patch

from . import load, sustained
from .test_load import LocalLab


class SustainedTests(unittest.TestCase):
    def setUp(self):
        self.lab = LocalLab()
        self.lab.capacity = 1

    def run_check(self, clients=1, seconds=10):
        # Barrier release at zero, then 39 reads at 250 ms intervals before 10 s.
        ticks = count(0, .25)
        self.clock = local()

        def now():
            self.clock.time = next(ticks)
            return self.clock.time

        with patch.object(sustained, "perf_counter", now):
            return sustained.run(self.lab, seconds=seconds, clients=clients)

    def test_window_counts_and_recovery_do_not_include_setup_or_drain(self):
        result = self.run_check()
        self.assertEqual([19, 20], [w["success"] for w in result["windows"]])
        self.assertEqual([(0, 5), (5, 5)],
                         [(w["startSeconds"], w["seconds"]) for w in result["windows"]])
        self.assertEqual(39, result["requests"])
        self.assertEqual(51, self.lab.count)
        self.assertEqual(6, result["successfulCases"])
        self.assertEqual(6, result["postLoadMatches"])
        self.assertLessEqual(result["p50Ms"], result["p95Ms"])
        self.assertNotIn(self.lab.tenant, json.dumps(result))

    def test_wrong_build_during_load_and_failed_recovery_are_both_reported(self):
        original = self.lab.get

        def disrupted(route, params):
            if self.lab.count == 6:
                other = self.lab.indices[1]
                params = dict(params, run_id=other["analysisRunId"], index_sha256=other["indexSha256"])
            if self.lab.count == 45:
                self.lab.count += 1
                raise TimeoutError
            return original(route, params)

        self.lab.get = disrupted
        with self.assertRaises(load.LoadFailure) as failure:
            self.run_check()
        result = failure.exception.summary
        self.assertEqual(1, result["windows"][0]["mismatches"])
        self.assertEqual(5, result["postLoadMatches"])

    def test_recovery_failure_alone_fails(self):
        original = self.lab.get

        def disrupted(route, params):
            return (503, None) if self.lab.count >= 45 else original(route, params)

        self.lab.get = disrupted
        with self.assertRaises(load.LoadFailure) as failure:
            self.run_check()
        self.assertEqual(39, failure.exception.summary["success"])
        self.assertEqual(0, failure.exception.summary["postLoadMatches"])

    def test_error_breakdown_rolls_up_by_minute_and_excludes_recovery(self):
        original = self.lab.get

        def read(route, params):
            response = original(route, params)
            if self.lab.count in (7, 8, 246):
                return 503, {"error": "DATABASE_UNAVAILABLE", "message": "private"}
            if self.lab.count == 247:
                return 403, {"error": "private"}
            if self.lab.count == 250:
                return 401, {}
            return response

        self.lab.get = read
        with self.assertRaises(load.LoadFailure) as failure:
            self.run_check(seconds=61)
        summary = failure.exception.summary
        self.assertEqual({"DATABASE_UNAVAILABLE": 3, "HTTP_403": 1}, summary["errorBreakdown"])
        self.assertEqual({"DATABASE_UNAVAILABLE": 2}, summary["minutes"][0]["errorBreakdown"])
        self.assertEqual({"DATABASE_UNAVAILABLE": 1, "HTTP_403": 1}, summary["windows"][-1]["errorBreakdown"])
        self.assertEqual(4, summary["errors"])
        self.assertEqual(243, summary["requests"])
        self.assertEqual(5, summary["postLoadMatches"])
        self.assertNotIn("private", str(failure.exception))

    def test_only_explicit_busy_above_capacity_is_allowed(self):
        for clients, outcome in ((1, "overload503"), (2, "errors"), (2, "timeouts"),
                                 (2, "mismatches"), (2, "overload503")):
            with self.subTest(clients=clients, outcome=outcome):
                replies = [(outcome, None)] + [("success", 1.5)] * 44
                with patch.object(load, "_read", side_effect=replies):
                    if clients == 2 and outcome == "overload503":
                        self.assertEqual(1, self.run_check(clients)["overload503"])
                    else:
                        with self.assertRaises(load.LoadFailure) as failure:
                            self.run_check(clients)
                        self.assertEqual(1, failure.exception.summary[outcome])

    def test_full_window_without_progress_fails_even_above_capacity(self):
        def disrupted(lab, case, **kwargs):
            return ("overload503", None) if 5 <= self.clock.time < 10 else ("success", 1)

        with patch.object(load, "_read", disrupted):
            with self.assertRaises(load.LoadFailure) as failure:
                self.run_check(clients=2)
        self.assertEqual(0, failure.exception.summary["windows"][1]["success"])

    def test_complete_and_partial_minutes_use_start_time_and_weighted_latency(self):
        def read(lab, case, **kwargs):
            second = self.clock.time
            if second < 60:
                return "success", 3.21
            if second < 120:
                return "success", 12.86
            return "success", 57.04

        with patch.object(load, "_read", read):
            report = self.run_check(seconds=121)
        self.assertEqual([0, 60, 120], [m["startSeconds"] for m in report["minutes"]])
        self.assertEqual([60, 60, 1], [m["seconds"] for m in report["minutes"]])
        self.assertEqual(120, report["windows"][-1]["startSeconds"])
        self.assertEqual(1, report["windows"][-1]["seconds"])
        self.assertEqual([239, 240, 4], [m["requests"] for m in report["minutes"]])
        self.assertEqual([3, 13, 57], [m["p95Ms"] for m in report["minutes"]])
        self.assertEqual(13, report["p95Ms"])
        self.assertEqual(1, report["latencyResolutionMs"])
        self.assertEqual(483, report["success"])

    def test_hour_reports_all_intervals_without_including_recovery(self):
        with patch.object(load, "_read", lambda *_, **kwargs: ("success", 2.981)):
            report = self.run_check(seconds=3600)
        self.assertEqual(60, len(report["minutes"]))
        self.assertEqual(720, len(report["windows"]))
        self.assertEqual(14399, report["success"])
        self.assertEqual(6, report["postLoadMatches"])
        self.assertEqual(3, report["p50Ms"])

    def test_stalled_minute_has_no_success_latency_and_fails_even_after_recovery(self):
        def read(lab, case, **kwargs):
            if 60 <= self.clock.time < 120:
                return "timeouts", None
            return "success", 1.25

        with patch.object(load, "_read", read), self.assertRaises(load.LoadFailure) as failure:
            self.run_check(seconds=125)
        report = failure.exception.summary
        self.assertEqual([0, 240, 0], [m["timeouts"] for m in report["minutes"]])
        self.assertIsNone(report["minutes"][1]["p95Ms"])
        self.assertEqual(6, report["postLoadMatches"])

    def test_short_checks_keep_sub_millisecond_precision(self):
        with patch.object(load, "_read", lambda *_, **kwargs: ("success", 2.9806)):
            report = self.run_check(seconds=60)
        self.assertEqual(.001, report["latencyResolutionMs"])
        self.assertEqual(2.981, report["p95Ms"])
        self.assertEqual(2.981, report["minutes"][0]["p95Ms"])

    def test_out_of_bounds_and_nonlocal_checks_do_not_issue_requests(self):
        for seconds, clients in ((0, 1), (3601, 1), (1.5, 1), (1, 0), (1, 25), (1, True)):
            with self.assertRaises(ValueError):
                sustained.run(self.lab, seconds, clients)
        self.lab.url = "https://example.invalid"
        with self.assertRaises(ValueError):
            sustained.run(self.lab)
        self.assertEqual(0, self.lab.count)
