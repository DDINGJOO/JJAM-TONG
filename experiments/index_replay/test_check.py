"""Counterexamples for exact-run diagnostic replay using synthetic indexes."""
from dataclasses import replace
import unittest

from jjamtong.platform.evidence.contracts import GraphRequest, VersionMismatch
from jjamtong.platform.evidence.test_contracts import method, reference, rehash, sample
from jjamtong.tools.method_evidence.evidence import method_key

from .check import Replay


def selection(index, analyzer="wala"):
    return GraphRequest(reference(index, "synthetic"), analyzer, method_key(method("entry")))


class ReplayTests(unittest.TestCase):
    def test_same_build_different_reachability_and_diagnostic_owner(self):
        first, second = sample("east"), sample("west")
        self.assertEqual(first["buildIdentity"], second["buildIdentity"])
        old = first["staticEvidence"]["wala"]
        old["calls"] = old["calls"][:1]
        old["methods"][2].update(abstract=True, hasBody=False, native=False)
        old["unresolved"] = [{"method": method("query"), "reason": "no-body-declaration"}]
        new = second["staticEvidence"]["wala"]
        new["unresolved"] = [{"caller": method("query"), "reason": "call-resolution-failed"}]
        rehash(first)
        rehash(second)

        for indexes in ([first, second], [second, first]):
            replay = Replay(indexes)
            for index, status, names, normal, selected, kind, scope in (
                (first, "STATIC_CANDIDATES", {"entry", "validate"}, 1, 0,
                 "NORMAL_DECLARATION", "outside"),
                (second, "PARTIAL", {"entry", "validate", "query"}, 0, 1,
                 "CALL_RESOLUTION_FAILED", "selected"),
            ):
                with self.subTest(order=indexes[0]["analysisRunId"], run=index["analysisRunId"]):
                    request = selection(index)
                    result = replay.graph(request)
                    self.assertEqual(result.request, request)
                    self.assertEqual(result.status, status)
                    self.assertEqual({tuple(key) for key in result.methods},
                                     {method_key(method(name)) for name in names})
                    self.assertCountEqual(result.calls, index["staticEvidence"]["wala"]["calls"])
                    self.assertEqual(result.coverage["unresolved"], 1)
                    self.assertEqual(result.diagnostics["normalDeclarations"], normal)
                    self.assertEqual(result.diagnostics["selected"], selected)
                    self.assertEqual(result.diagnostics["items"], [
                        {"method": list(method_key(method("query"))), "target": None,
                         "kind": kind, "scope": scope}])
                    other = replay.graph(selection(index, "javaparser"))
                    self.assertEqual(other.status, "STATIC_CANDIDATES")
                    self.assertEqual(other.diagnostics["items"], [])
                    self.assertEqual(replay.graph(request), result)

    def test_run_id_cannot_borrow_another_digest(self):
        indexes = [sample("north"), sample("south"), sample("island", "build-b")]
        replay = Replay(indexes)
        for index in indexes:
            request = selection(index)
            for other in indexes:
                if other is not index:
                    mixed = replace(request.ref, index_sha256=other["indexSha256"])
                    with self.assertRaises(VersionMismatch):
                        replay.graph(replace(request, ref=mixed))

    def test_missing_history_and_missing_diagnostics_are_distinct(self):
        index = sample()
        del index["staticEvidence"]["wala"]["excluded"]
        replay = Replay([rehash(index)])
        request = selection(index)
        result = replay.graph(request)
        self.assertEqual(result.status, "PARTIAL")
        self.assertIn("DIAGNOSTICS_NOT_COLLECTED", result.reasons)
        for ref in (replace(request.ref, run_id="missing"), replace(request.ref, tenant="other")):
            missing = replay.graph(replace(request, ref=ref))
            self.assertEqual(missing.status, "UNRESOLVED")
            self.assertEqual(missing.reasons, ["HISTORY_NOT_COLLECTED"])
            self.assertFalse(missing.methods or missing.calls or missing.diagnostics)

    def test_reject_duplicate_run_and_tampered_document(self):
        original = sample()
        changed = sample()
        changed["staticEvidence"]["wala"]["calls"] = []
        with self.assertRaises(ValueError):
            Replay([changed])
        for duplicate in (original, rehash(changed)):
            with self.assertRaises(ValueError):
                Replay([original, duplicate])


class MatrixTests(unittest.TestCase):
    def test_build_coverage_and_all_roots(self):
        from .check import check

        indexes = [sample(f"revision-{n}", f"release-{n // 2}") for n in range(4)]
        with self.assertRaises(ValueError):
            list(check(indexes[:3]))
        rows = list(check(reversed(indexes)))
        self.assertEqual(len(rows), 8)
        for row in rows:
            self.assertEqual(row["statuses"], {"STATIC_CANDIDATES": 3})
            self.assertEqual(row["rejected"], 3)

    def test_incomplete_projection_cannot_pass_source_comparison(self):
        from .check import verify_path

        index = sample()
        result = Replay([index]).graph(replace(selection(index), max_nodes=1))
        self.assertEqual(result.status, "PARTIAL")
        with self.assertRaises(ValueError):
            verify_path(index["staticEvidence"]["wala"], result)

    def test_digest_case_does_not_create_a_second_build(self):
        from .check import check

        indexes = [sample(f"analysis-{n}") for n in range(4)]
        for index in indexes[2:]:
            index["buildIdentity"]["artifactSha256"] = "A" * 64
            rehash(index)
        with self.assertRaisesRegex(ValueError, "two builds"):
            list(check(indexes))

    def test_missing_owner_is_an_unknown_scope(self):
        from .check import verify_path

        index = sample()
        tool = index["staticEvidence"]["wala"]
        tool["unresolved"] = [{"reason": "unsupported"}]
        result = Replay([rehash(index)]).graph(selection(index))
        self.assertEqual(result.diagnostics["unknown"], 1)
        with self.assertRaisesRegex(ValueError, "Unknown diagnostic scope"):
            verify_path(tool, result)
