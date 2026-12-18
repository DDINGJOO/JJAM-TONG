"""Validate synthetic candidate rows before linking service traces."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web import unified


class ServiceTraceIdentity(unittest.TestCase):
    def setUp(self):
        self.workspace = object.__new__(unified.UnifiedWorkspace)
        self.workspace.source_port = 12345
        self.params = dict(generation="v2", version="current", method_id="lookup")
        self.row = dict(traceId="first", spanCount=1)
        self.response = dict(workspaceGeneration="v2", snapshotVersion="current",
                             selection=dict(methodId="lookup"), availability="AVAILABLE",
                             traces=[self.row])
        reader = patch.object(unified, "read_local", return_value=self.response)
        reader.start()
        self.addCleanup(reader.stop)

    def test_rejects_entire_list_for_invalid_or_duplicate_identity(self):
        for value in ("first", "", " \t", None, True, 3, ["x"], {"id": "x"}):
            with self.subTest(trace_id=value):
                self.response["traces"] = [self.row, dict(traceId=value, spanCount=2)]
                self.assertEqual({"problem": "contract"}, self.workspace.local_runtime(self.params))

    def test_duplicate_beyond_visible_rows_is_not_unique(self):
        self.response["traces"] = [dict(traceId=str(i), spanCount=1) for i in range(5)]
        self.response["traces"].append(dict(traceId="0", spanCount=2))
        self.assertEqual({"problem": "contract"}, self.workspace.local_runtime(self.params))

    def test_unlinked_count_may_be_absent_but_must_be_positive_when_present(self):
        self.row.pop("spanCount")
        self.assertEqual([dict(traceId="first")], self.workspace.local_runtime(self.params)["traces"])
        for value in (None, True, False, 0, -1, 1.0, "1"):
            with self.subTest(count=value):
                self.row["spanCount"] = value
                self.assertEqual({"problem": "contract"}, self.workspace.local_runtime(self.params))

    def test_preserves_candidates_only_for_matching_versions(self):
        self.response["traces"].append(dict(traceId="second", spanCount=3))
        for version in ("current", "baseline"):
            self.response["snapshotVersion"] = version
            params = dict(self.params, version=version)
            self.assertEqual(self.response["traces"], self.workspace.local_runtime(params)["traces"])
        self.assertEqual({"problem": "changed"}, self.workspace.local_runtime(self.params))
        self.response.update(snapshotVersion="current", workspaceGeneration="v1")
        self.assertEqual({"problem": "changed"}, self.workspace.local_runtime(self.params))

    def test_bound_partial_result_is_checked_before_counting_errors(self):
        self.response.update(availability="PARTIAL")
        self.workspace.link = SimpleNamespace(generation="bound-v2", query=lambda *_: self.response)
        params = dict(self.params, generation="bound-v2")
        for row in (dict(traceId=["bad"], spanCount=1), dict(traceId="missing"),
                    dict(traceId="invalid", spanCount=True), self.row.copy()):
            with self.subTest(row=row):
                self.response["traces"] = [self.row, row]
                self.assertEqual({"problem": "contract"}, self.workspace.local_runtime(params))
        self.assertEqual({"problem": "changed"},
                         self.workspace.local_runtime(dict(params, version="baseline")))
