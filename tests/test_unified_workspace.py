"""Check isolation between source versions, local handoffs and sample builds."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web import unified


class UnifiedTest(unittest.TestCase):
    def setUp(self):
        self.workspace = object.__new__(unified.UnifiedWorkspace)
        self.workspace.source_port = 23456
        self.pin = dict(generation="analysis-2", version="current")
        reader = patch.object(unified, "read_local")
        self.read = reader.start()
        self.addCleanup(reader.stop)

    def response(self, **values):
        self.read.return_value = dict(workspaceGeneration="analysis-2", snapshotVersion="current", **values)

    def test_summary_requires_a_generation_and_preserves_missing_measurements(self):
        self.read.return_value = dict(schema="jjamtong.service-source.v1",
                                      service=dict(name="ledger"), metrics=dict(methodCount=0))
        self.assertEqual({"problem": "unpinned"}, self.workspace.local_summary({}))
        self.read.return_value.update(workspaceGeneration="second",
                                      workspaceStatus=dict(status="STALE"))
        summary = self.workspace.local_summary({})
        self.assertEqual("STALE", summary["status"])
        self.assertEqual({"methodCount": 0}, summary["metrics"])

    def test_generation_or_snapshot_drift_never_returns_rows(self):
        self.response(items=[], hasMore=False, offset=0)
        for pin in [dict(generation="other", version="current"),
                    dict(generation="analysis-2", version="baseline")]:
            result = self.workspace.local_catalog(dict(pin, kind="methods"))
            self.assertEqual({"problem": "changed"}, result)

    def test_removed_route_uses_its_own_baseline(self):
        row = dict(id="a", snapshotVersion="baseline", changeStatus="REMOVED", source="not public")
        self.response(items=[row], offset=20, hasMore=False, total=21)
        params = dict(self.pin, kind="endpoints", q="pay", offset="20")
        result = self.workspace.local_catalog(params)
        self.assertEqual([dict(id="a", changeStatus="REMOVED", version="baseline")], result["items"])
        self.read.assert_called_once_with(23456, "endpoints", dict(
            workspace_generation="analysis-2", version="current", offset=20, limit=20, q="pay"))
        row.pop("snapshotVersion")
        self.assertEqual({"problem": "contract"}, self.workspace.local_catalog(params))
        row["snapshotVersion"] = "current"
        self.assertEqual({"problem": "contract"}, self.workspace.local_catalog(params))
        row["snapshotVersion"] = "baseline"
        row["changeStatus"] = "ADDED"
        self.assertEqual({"problem": "contract"}, self.workspace.local_catalog(params))

    def test_catalog_keeps_empty_and_restricted_separate(self):
        params = dict(self.pin, kind="methods")
        self.response(items=[], hasMore=False, offset=0, total=0)
        self.assertEqual([], self.workspace.local_catalog(params)["items"])
        self.read.return_value = {"problem": "restricted"}
        self.assertEqual({"problem": "restricted"}, self.workspace.local_catalog(params))
        with self.assertRaises(ValueError):
            self.workspace.local_catalog(dict(params, kind="anything"))

    def test_graph_requires_known_root_and_edge_ends(self):
        params = dict(self.pin, method_id="start")
        self.response(rootId="start", snapshotIdentity={}, methods=[dict(id="end")], edges=[])
        self.assertEqual({"problem": "contract"}, self.workspace.local_graph(params))
        self.read.return_value["methods"].append(dict(id="start"))
        self.read.return_value["edges"].append(dict(source="start", target="missing"))
        self.assertEqual({"problem": "contract"}, self.workspace.local_graph(params))
        self.read.return_value["edges"][0]["target"] = "end"
        self.assertEqual(1, len(self.workspace.local_graph(params)["edges"]))

    def test_runtime_rejects_other_selections_and_excludes_bodies(self):
        params = dict(self.pin, endpoint_id="event")
        self.response(selection=dict(endpointId="different"), availability="AVAILABLE",
                      traces=[dict(traceId="tr", payload="private")])
        self.assertEqual({"problem": "changed"}, self.workspace.local_runtime(params))
        self.read.return_value["selection"]["endpointId"] = "event"
        self.assertEqual([dict(traceId="tr")], self.workspace.local_runtime(params)["traces"])
        self.read.return_value["availability"] = "MISMATCH"
        self.assertEqual([], self.workspace.local_runtime(params)["traces"])
        with self.assertRaises(ValueError):
            self.workspace.local_runtime(dict(params, method_id="m"))

    def test_handoff_rejects_drift_and_excludes_private_fields(self):
        self.assertEqual({"state": "disabled"}, unified.activity(None))
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            plan = json.dumps([dict(issue=52)])
            digest = sha256(plan.encode()).hexdigest()
            event = dict(parent="c"*32, child="b"*32, notes_sha256="x", plan_sha256=digest,
                         updated_at=123, state="claimed", completed=[])
            (directory / "plan.json").write_text(plan)
            (directory / "relay.json").write_text(json.dumps(event))
            record = dict(status="recorded", notes_sha256="x", finished_at=111)
            with patch("tools.issue_cycle_status.inspect_cycle", return_value=record):
                self.assertEqual({"state": "unknown"}, unified.activity(directory))
                (directory / "active.json").write_text(json.dumps(dict(token="b"*32, plan_sha256=digest)))
                self.assertEqual(dict(state="claimed", paused=False, issue=52, updatedAt=123,
                                      lastFinishedAt=111), unified.activity(directory))
                (directory / "plan.json").write_text("[]")
                self.assertEqual({"state": "unknown"}, unified.activity(directory))


if __name__ == "__main__":
    unittest.main()
