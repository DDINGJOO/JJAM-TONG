"""Consumer trust-boundary regressions independent of the implementation fixtures."""
import unittest
from pathlib import Path
from unittest.mock import patch

from jjamtong.platform.evidence.contracts import VersionMismatch
from . import test_trace_integrity as fixtures
from . import test_runtime
from .live import LiveSourceWorkspace, publish_workspace
from .trace_integrity import TraceIntegrityWorkspace


class TraceIntegrityBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.TraceIntegrityWorkspaceTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def status(self, report):
        return self.fixture.query(self.fixture.configured(report))["status"]

    def test_actual_v1_shape_is_unsupported(self):
        report = self.fixture.report(version="trace-integrity-v1")
        del report["selection"]
        del report["selectedSpanCounts"]
        self.assertEqual("UNSUPPORTED", self.status(report))

    def test_unhashable_json_values_fail_closed(self):
        for location in ("top", "input"):
            for bad in ({}, []):
                with self.subTest(location=location, bad=bad):
                    report = self.fixture.report()
                    target = report if location == "top" else report["inputs"]["original"]
                    target["reasons"] = [bad]
                    self.assertEqual("UNAVAILABLE", self.status(report))
        report = self.fixture.report(result={})
        self.assertEqual("UNAVAILABLE", self.status(report))

    def test_input_failure_cannot_be_a_success(self):
        for change in ({"reasons": ["INVALID_RESOURCE_SPANS_JSON"]}, {"conflictingDuplicates": 1}):
            report = self.fixture.report()
            report["inputs"]["original"].update(change)
            self.assertEqual("UNAVAILABLE", self.status(report))

    def test_impossible_count_and_budget_cannot_be_a_success(self):
        for change in ({"selectedSpanCounts": {"original": 1000, "candidate": 1}},
                       {"selectedSpanCounts": {"original": 1, "candidate": 2}}):
            report = self.fixture.report(**change)
            self.assertEqual("UNAVAILABLE", self.status(report))
        report = self.fixture.report()
        report["inputs"]["original"]["observedBytes"] = 2
        self.assertEqual("UNAVAILABLE", self.status(report))

    def test_count_conservation_is_independent_of_budget(self):
        report = self.fixture.report(selectedSpanCounts={"original": 2, "candidate": 1})
        report["limits"]["maxSpans"] = 10
        self.assertEqual("UNAVAILABLE", self.status(report))
        report = self.fixture.report(result="MISMATCH", selectedSpanCounts={"original": 2, "candidate": 2})
        report["limits"]["maxSpans"] = 10
        report["differences"]["counts"].update(missing=2, added=2, changed=1)
        self.assertEqual("UNAVAILABLE", self.status(report))

    def test_unverified_runtime_does_not_grant_report_scope(self):
        report = self.fixture.report()
        workspace = self.fixture.configured(report)
        with patch.object(self.fixture.runtime, "runtime_trace_bounded", return_value={
            "availability": "MISMATCH", "trace": {},
            "runtimeScope": {"tenant": "tenant", "sourceId": "source"},
            "ref": {"runId": "run", "indexSha256": "a" * 64}}):
            result = self.fixture.query(workspace)
        self.assertEqual("UNRESOLVED", result["status"])
        self.assertEqual([], result["reports"])
        self.assertNotIn("scope", result)

    def test_live_generation_check_preserves_one_span_read_budget(self):
        fixture = test_runtime.RuntimeWorkspaceTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        pointer = Path(fixture.tmp.name) / "live-workspace.json"
        publish_workspace(pointer, generation="first", current=fixture.tmp.name + "/snapshot.json", runtime=fixture.config)
        live = LiveSourceWorkspace(pointer, fixture.store)
        caps = []
        def query(*args, **kwargs):
            caps.append(kwargs.get("max_spans"))
            return {"status": "OBSERVED", "spans": [], "source": {"freshness": "CURRENT"}}
        fixture.store.query_trace = query
        result = TraceIntegrityWorkspace(live).trace_integrity({
            "method_id": "handler", "trace_id": "b" * 32, "workspace_generation": "first"})
        self.assertEqual("NOT_CONFIGURED", result["status"])
        self.assertEqual([1], caps)

    def test_live_trace_query_rejects_stale_generation_before_store_read(self):
        fixture = test_runtime.RuntimeWorkspaceTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        pointer = Path(fixture.tmp.name) / "live-workspace.json"
        publish_workspace(pointer, generation="first", current=fixture.tmp.name + "/snapshot.json", runtime=fixture.config)
        live = LiveSourceWorkspace(pointer, fixture.store)
        publish_workspace(pointer, generation="second", current=fixture.tmp.name + "/snapshot.json", runtime=fixture.config)
        with self.assertRaises(VersionMismatch):
            TraceIntegrityWorkspace(live).trace_integrity({
                "method_id": "handler", "trace_id": "b" * 32, "workspace_generation": "first"})


if __name__ == "__main__":
    unittest.main()
