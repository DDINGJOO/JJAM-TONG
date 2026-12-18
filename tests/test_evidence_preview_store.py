"""Exercise the synthetic adapter through the same workspace and reader as SQL."""
from dataclasses import replace
import unittest

from jjamtong.platform.evidence.contracts import SnapshotConflict, VersionMismatch
from jjamtong.platform.evidence.test_contracts import method, reference, rehash, request, sample
from jjamtong.tools.evidence_web.preview_store import PreviewStore
from jjamtong.tools.evidence_web.service import EvidenceWorkspace, MissingHistory


class PreviewStoreTests(unittest.TestCase):
    def setUp(self):
        self.index = sample()
        self.other = sample("run-b", "build-b")
        self.store = PreviewStore("team-a", [self.index, self.other])
        self.workspace = EvidenceWorkspace(self.store, "team-a", catalog=self.store)

    def test_exact_selection_and_paged_catalog_and_search(self):
        first = self.workspace.snapshots({"limit": "1"})
        self.assertTrue(first["hasMore"])
        self.assertEqual(first["snapshots"][0]["buildIdentity"]["build"], "build-b")
        second = self.workspace.snapshots({"limit": "1", "offset": "1"})
        self.assertFalse(second["hasMore"])
        ref = second["snapshots"][0]["ref"].copy()
        self.assertEqual(ref.pop("tenant"), "team-a")
        self.assertEqual(self.workspace.snapshot(ref)["buildIdentity"]["build"], "build-a")
        methods = self.workspace.methods(dict(ref, analyzer="wala", q="BOARD", offset="1", limit="1"))
        self.assertEqual(methods["methods"], [("board", "fixture.Board", "query", "()V")])
        self.assertEqual(methods["total"], 3)
        self.assertTrue(methods["hasMore"])
        self.assertEqual(self.workspace.methods(dict(ref, analyzer="wala", q="unknown"))["total"], 0)
        with self.assertRaises(MissingHistory):
            self.workspace.snapshot(dict(ref, run_id="missing"))

    def test_unknown_scope_digest_and_root_do_not_fall_back(self):
        query = request(self.index)
        self.assertEqual(self.store.snapshots("team-b", 10, 0)["snapshots"], [])
        for ref in (reference(self.index, "team-b"), reference(sample("missing"))):
            self.assertIsNone(self.store.load(ref))
            self.assertEqual(self.store.walk(replace(query, ref=ref)).reasons, ["HISTORY_NOT_COLLECTED"])
        wrong = replace(query.ref, index_sha256=self.other["indexSha256"])
        with self.assertRaises(VersionMismatch):
            self.store.load(wrong)
        with self.assertRaises(VersionMismatch):
            self.store.walk(replace(query, ref=wrong))
        foreign = replace(query, root=("another-module", *query.root[1:]))
        self.assertEqual(self.workspace.reader.graph(foreign).reasons, ["ROOT_NOT_IN_ANALYZER"])

    def test_validated_input_and_immutable_reads(self):
        with self.assertRaises(SnapshotConflict):
            PreviewStore("team-a", [self.index, sample(build="different")])
        query = request(self.index)
        self.index["methods"].clear()
        with self.assertRaises(ValueError):
            PreviewStore("team-a", [self.index])
        self.store.load(query.ref)["methods"].clear()
        graph = self.store.walk(query)
        graph.calls[0]["kind"] = "modified"
        graph.coverage.clear()
        self.assertEqual(self.store.load(query.ref), sample())
        self.assertEqual(self.workspace.reader.graph(query).status, "STATIC_CANDIDATES")

    def test_cycle_and_exact_budget_boundaries(self):
        graph = self.workspace.reader.graph
        complete = graph(request(self.index, max_nodes=3, max_edges=3))
        self.assertEqual(complete.status, "STATIC_CANDIDATES")
        self.assertEqual(len(complete.methods), 3)
        self.assertEqual(len(complete.calls), 3)
        for limits, reason, nodes, edges in (({"max_depth": 1}, "DEPTH_LIMIT", 2, 1),
                                             ({"max_nodes": 1}, "NODE_LIMIT", 1, 0),
                                             ({"max_edges": 1}, "EDGE_LIMIT", 2, 1)):
            result = graph(request(self.index, **limits))
            self.assertEqual((result.status, result.reasons), ("PARTIAL", [reason]))
            self.assertEqual((len(result.methods), len(result.calls)), (nodes, edges))
        # Only a back edge remains beyond this depth, so no new node was cut off.
        self.assertEqual(graph(request(self.index, max_depth=2)).reasons, [])

    def test_branch_order_call_sites_and_dangling_diagnostics_stay_analyzer_scoped(self):
        calls = self.index["staticEvidence"]["wala"]["calls"]
        calls.extend([dict(calls[0], target=method("query"), line=line) for line in (8, 3)])
        calls.append(dict(calls[0], target=method("absent")))
        store = PreviewStore("team-a", [rehash(self.index)])
        graph = EvidenceWorkspace(store, "team-a", catalog=store).reader.graph
        result = graph(request(self.index))
        self.assertEqual([call.get("line") for call in result.calls[:3]], [8, 3, None])
        self.assertEqual(result.reasons, ["DANGLING_STATIC_CALLS"])
        self.assertEqual(result.diagnostics["selected"], 1)
        self.assertEqual(len(result.methods), 3)
        self.assertEqual(graph(request(self.index, "javaparser")).status, "STATIC_CANDIDATES")
