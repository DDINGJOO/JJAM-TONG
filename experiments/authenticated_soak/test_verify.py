"""Counterexamples for a single authenticated hour, independent of the load driver."""
import unittest

from .verify import verify


def counts(n):
    return dict(requests=n, success=n, errors=0, timeouts=0, mismatches=0,
                overload503=0, errorBreakdown={})


def hour(hashes):
    # Repeated counts are legitimate. The time labels distinguish equal windows.
    windows = [dict(counts(1 + i % 5), startSeconds=i * 5, seconds=5) for i in range(720)]
    minutes = [dict(counts(sum(w["requests"] for w in windows[i:i + 12])),
                    startSeconds=i * 5, seconds=60, p95Ms=240.0)
               for i in range(0, 720, 12)]
    load = dict(counts(2160), seconds=3600, clients=4, capacity=16, elapsedMs=3600123.4,
                windowSeconds=5, windows=windows, minutes=minutes, latencyResolutionMs=1,
                p50Ms=200.0, p95Ms=240.0, referenceCases=6, successfulCases=6, postLoadMatches=6)
    observed = dict(load=load, primaryMatchesPerPhase=6, anonymous=401, disabled=401,
                    previousPassword=401, pendingRevocation=503, revoked=403)
    return dict(database="postgres:17.11", indexSha256=hashes.copy(),
                scenarios={"authenticated": dict(elapsedMs=3605000.0, observed=observed)})


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.hashes = ["1a" * 32, "f0" * 32]
        self.report = hour(self.hashes)
        self.scenario = self.report["scenarios"]["authenticated"]
        self.observed = self.scenario["observed"]
        self.load = self.observed["load"]
        self.windows = self.load["windows"]
        self.minutes = self.load["minutes"]

    def reject(self):
        with self.assertRaises(ValueError):
            verify(self.report, self.hashes)

    def reject_changes(self, row, **changes):
        for key, value in changes.items():
            with self.subTest(key=key, value=value):
                original = row[key]
                try:
                    row[key] = value
                    self.reject()
                    del row[key]
                    self.reject()
                finally:
                    row[key] = original

    def test_full_hour_returns_request_count(self):
        self.assertEqual(2160, verify(self.report, self.hashes))
        other = hour(self.hashes[::-1])
        load = other["scenarios"]["authenticated"]["observed"]["load"]
        for row in (load, load["minutes"][-1], load["windows"][-1]):
            row.update(counts(row["success"] + 13))
        self.assertEqual(2173, verify(other, self.hashes[::-1]))

    def test_ordered_inputs_are_bound_to_two_distinct_hashes(self):
        self.report["indexSha256"].reverse()
        self.reject()
        for invalid in ([self.hashes[0]] * 2, ["z" * 64, self.hashes[1]], self.hashes[:1]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                verify(hour(invalid), invalid)

    def test_single_complete_scenario_only(self):
        self.report["scenarios"]["sustained"] = {}
        self.reject()
        del self.report["scenarios"]["sustained"]
        self.scenario["failed"] = "LoadFailure"
        self.reject()

    def test_setup_and_teardown_cannot_count_towards_the_hour(self):
        self.reject_changes(self.load, seconds=3599, clients=3, windowSeconds=10,
                            elapsedMs=3599999.9)
        self.reject_changes(self.scenario, elapsedMs=3600000.0)
        for elapsed in (float("inf"), float("nan")):
            with self.subTest(elapsed=elapsed):
                self.scenario["elapsedMs"] = self.load["elapsedMs"] = elapsed
                self.reject()

    def test_expected_distinct_authorization_outcomes_and_reference_counts(self):
        self.reject_changes(self.observed, primaryMatchesPerPhase=5, anonymous=200,
                            disabled=403, previousPassword=200, pendingRevocation=403, revoked=503)
        self.reject_changes(self.load, referenceCases=5, successfulCases=5, postLoadMatches=5)

    def test_missing_or_duplicate_slots_even_with_unchanged_totals(self):
        for rows in (self.windows, self.minutes):
            with self.subTest(slots=len(rows)):
                self.reject_changes(rows[-1], startSeconds=rows[-2]["startSeconds"], seconds=1)
                last = rows.pop()
                self.reject()
                rows.extend([last, last])
                self.reject()
                rows.pop()

    def test_minute_boundaries_cannot_move_successes_between_minutes(self):
        for row, delta in zip(self.minutes[20:22], (1, -1)):
            row["success"] += delta
            row["requests"] += delta
        self.reject()

    def test_total_cannot_exceed_the_sum_of_successful_minutes(self):
        self.load.update(counts(2161))
        self.reject()

    def test_incomplete_payload_is_rejected_as_invalid_input(self):
        for invalid in (None, {}, {"scenarios": []}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                verify(invalid, self.hashes)
        self.windows[120] = None
        self.reject()

    def test_empty_window_even_when_minute_and_total_counts_match(self):
        self.windows[0].update(counts(0))
        self.windows[1].update(counts(3))
        self.reject()

    def test_counts_and_error_categories_at_each_resolution(self):
        for row in (self.load, self.minutes[30], self.windows[-1]):
            with self.subTest(seconds=row["seconds"]):
                self.reject_changes(row, requests=row["requests"] + 1, success=row["success"] - 1,
                                    errors=1, timeouts=1, overload503=1, mismatches=1,
                                    errorBreakdown={"DATABASE_UNAVAILABLE": 1})

    def test_boolean_values_are_not_zeros_or_ones(self):
        self.reject_changes(self.windows[0], success=True, requests=True, startSeconds=False)
        self.reject_changes(self.minutes[0], startSeconds=False, errors=False)
        self.reject_changes(self.load, timeouts=False)
