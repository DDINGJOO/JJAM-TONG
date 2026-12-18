"""Ensure SQL visibility checks cannot silently accept the wrong HTTP outcome."""
import unittest

from .readers import _unpublished


class AbsentRunTests(unittest.TestCase):
    def test_not_collected_graph_must_be_empty_and_explicit(self):
        empty = dict(status="UNRESOLVED", reasons=["HISTORY_NOT_COLLECTED"],
                     methods=[], calls=[], coverage={}, diagnostics=None)
        _unpublished("/api/graph", 200, empty)
        for change in (dict(status="PARTIAL"), dict(reasons=["TIME_BUDGET"]),
                       dict(methods=["one"]), dict(calls=[{}]), dict(coverage={"total": 1}),
                       dict(diagnostics={"count": 1})):
            with self.subTest(change=change), self.assertRaises(AssertionError):
                _unpublished("/api/graph", 200, dict(empty, **change))

    def test_absence_is_distinct_from_denial_and_outage(self):
        for route in ("/api/snapshot", "/api/methods"):
            _unpublished(route, 404, {"error": "HISTORY_NOT_COLLECTED"})
            for code, error in ((403, "ACCESS_DENIED"), (503, "DATABASE_UNAVAILABLE"), (404, "NOT_FOUND")):
                with self.assertRaises(AssertionError):
                    _unpublished(route, code, {"error": error})
