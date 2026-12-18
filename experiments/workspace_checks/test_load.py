"""Exercise the load oracle with in-process evidence and controlled failures."""
from errno import EADDRNOTAVAIL, ECONNREFUSED
from http.client import IncompleteRead, RemoteDisconnected
import json
from threading import Lock
import unittest

from jjamtong.platform.evidence.test_contracts import rehash, sample
from jjamtong.tools.evidence_web.preview_store import PreviewStore
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import load


class LocalLab:
    capacity = 16
    tenant = "parallel-check"
    url = "http://127.0.0.1:41001"

    def __init__(self):
        self.indices = [sample("first", "build-1"), sample("second", "build-2")]
        # Include a valid partial graph and a dangling call before indexed calls.
        index = self.indices[1]
        tool = index["staticEvidence"]["wala"]
        tool["calls"].insert(0, dict(tool["calls"][0], target=dict(tool["methods"][0], name="outside")))
        rehash(index)
        store = PreviewStore(self.tenant, self.indices)
        self.workspace = EvidenceWorkspace(store, self.tenant, catalog=store)
        self.count = 0
        self.lock = Lock()

    def get(self, route, params):
        with self.lock:
            self.count += 1
        result = getattr(self.workspace, route.split("/")[-1])(params)
        return 200, json.loads(json.dumps(result))


class LoadTests(unittest.TestCase):
    def test_reference_bursts_and_recovery_preserve_partial_graphs(self):
        lab = LocalLab()
        report = load.run(lab)
        self.assertEqual([6, 24, 72], [level["success"] for level in report["levels"]])
        self.assertEqual(114, lab.count)
        self.assertEqual(6, report["postLoadMatches"])
        self.assertIn("PARTIAL", report["graphStatuses"])
        self.assertIn("STATIC_CANDIDATES", report["graphStatuses"])
        for level in report["levels"]:
            self.assertLessEqual(level["p50Ms"], level["p95Ms"])

    def test_wrong_reference_fails_before_burst(self):
        lab = LocalLab()
        read = lab.get

        def crossed(route, params):
            status, data = read(route, params)
            if route == "/api/graph":
                data["request"]["ref"]["run_id"] = "another-run"
            return status, data

        lab.get = crossed
        with self.assertRaisesRegex(AssertionError, "sequential graph"):
            load.run(lab)
        self.assertEqual(2, lab.count)

    def test_explicit_slot_rejections_are_distinct_from_errors(self):
        lab = LocalLab()
        case = ("/api/graph", {}, {"reasons": ["DEPTH_LIMIT"]})
        for status, result, verdict in (
            (503, {"error": "WORKSPACE_BUSY"}, "overload503"), (503, None, "errors"), (503, {"error": "DATABASE_UNAVAILABLE"}, "errors"),
            (504, {}, "timeouts"), (200, {"reasons": ["TIME_BUDGET"]}, "timeouts"),
            (200, {"reasons": []}, "mismatches"),
        ):
            with self.subTest(status=status, result=result):
                lab.get = lambda *_: (status, result)
                self.assertEqual((verdict, None), load._read(lab, case))

    def test_error_in_burst_or_missing_recovery_fails(self):
        for failed_request in (7, 114):
            lab = LocalLab()
            read = lab.get

            def disrupted(route, params):
                value = read(route, params)
                if lab.count == failed_request:
                    raise TimeoutError
                return value

            lab.get = disrupted
            with self.assertRaisesRegex(AssertionError, "Load check failed"):
                load.run(lab)
            self.assertEqual(114, lab.count)

    def test_error_breakdown_counts_fixed_categories_without_exposing_messages(self):
        lab = LocalLab()
        outcomes = iter([
            (503, {"error": "DATABASE_UNAVAILABLE", "message": "private"}),
            (503, {"error": "REPLICA_NOT_READY"}), (401, {}), (403, {}),
            OSError(EADDRNOTAVAIL, "private"), OSError(ECONNREFUSED, "private"),
            RemoteDisconnected("private"), IncompleteRead(b"private"),
            ValueError("private"), (503, None), (503, {"error": "private"}),
            (500, {"error": "REPLICA_NOT_READY"}), (503, {"error": "WORKSPACE_BUSY"}),
            TimeoutError("private"), (200, {"private": True}),
        ])

        def read(route, params):
            value = next(outcomes)
            if isinstance(value, Exception):
                raise value
            return value

        lab.get = read
        level = load._burst(lab, [("/api/graph", {}, {})] * 15, 1)
        self.assertEqual({"DATABASE_UNAVAILABLE": 1, "REPLICA_NOT_READY": 1,
                          "HTTP_401": 1, "HTTP_403": 1, "EADDRNOTAVAIL": 1, "DISCONNECT": 2,
                          "MALFORMED_RESPONSE": 2, "OTHER": 3}, level["errorBreakdown"])
        self.assertEqual((15, 12, 1, 1, 1), (level["requests"], level["errors"], level["timeouts"],
                                            level["overload503"], level["mismatches"]))
        self.assertNotIn("private", json.dumps(level))

    def test_below_capacity_rejection_fails_even_when_all_queries_succeed_later(self):
        lab = LocalLab()
        read = lab.get
        counter = iter(range(1, 115))

        def overloaded(route, params):
            number = next(counter)
            result = read(route, params)
            return (503, {"error": "WORKSPACE_BUSY"}) if number == 13 else result

        lab.get = overloaded
        with self.assertRaises(load.LoadFailure) as failure:
            load.run(lab)
        level = failure.exception.summary["levels"][1]
        self.assertEqual((4, 6, 1), (level["clients"], level["successfulCases"], level["overload503"]))

    def test_recovery_does_not_mask_fully_rejected_bursts(self):
        lab = LocalLab()
        read = lab.get

        def overloaded(route, params):
            value = read(route, params)
            return (503, {"error": "WORKSPACE_BUSY"}) if 6 < lab.count <= 108 else value

        lab.get = overloaded
        with self.assertRaisesRegex(AssertionError, '"successfulCases": 0'):
            load.run(lab)

    def test_never_accepts_an_external_target_or_duplicate_build(self):
        lab = LocalLab()
        lab.url = "https://example.invalid"
        with self.assertRaises(ValueError):
            load.run(lab)
        lab.url = LocalLab.url
        lab.indices[1] = lab.indices[0]
        with self.assertRaises(ValueError):
            load.run(lab)
        self.assertEqual(0, lab.count)
