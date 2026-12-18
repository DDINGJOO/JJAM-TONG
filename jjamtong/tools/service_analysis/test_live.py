import json
from pathlib import Path
import unittest

from jjamtong.platform.evidence.contracts import VersionMismatch
from . import test_runtime
from .live import LiveSourceWorkspace, publish_workspace


class LiveWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.fixture = test_runtime.RuntimeWorkspaceTest()
        self.fixture.setUp()
        self.base = Path(self.fixture.tmp.name)
        self.snapshot = self.base / "snapshot.json"
        self.pointer = self.base / "workspace.json"
        self.publish("one", self.snapshot)
        self.live = LiveSourceWorkspace(self.pointer, self.fixture.store)

    def tearDown(self):
        self.fixture.tearDown()

    def publish(self, generation, current, baseline=None):
        return publish_workspace(self.pointer, generation=generation, current=current, baseline=baseline,
                                 runtime=self.fixture.config)

    def next_snapshot(self):
        data = json.loads(self.snapshot.read_text())
        data["service"]["revision"] = "next-revision"
        data["service"]["sourceSha256"] = "b" * 64
        data["endpoints"][0]["path"] = "/new-posts"
        path = self.base / "second.json"
        path.write_text(json.dumps(data))
        return path

    def test_publication_switches_both_versions_without_server_restart(self):
        before = self.live.endpoints({})
        self.assertEqual("/posts", before["items"][0]["path"])
        self.publish("two", self.next_snapshot(), self.snapshot)
        after = self.live.endpoints({})
        self.assertEqual("two", after["workspaceGeneration"])
        self.assertEqual("/new-posts", after["items"][0]["path"])
        baseline = self.live.endpoints({"version": "baseline", "workspace_generation": "two"})
        self.assertEqual("/posts", baseline["items"][0]["path"])
        self.assertEqual("one", before["workspaceGeneration"])
        with self.assertRaises(VersionMismatch):
            self.live.graph({"root": "handler", "workspace_generation": "one"})

    def test_failed_update_keeps_old_snapshot_and_reports_stale(self):
        self.pointer.write_text('{"incomplete":')
        value = self.live.endpoints({})
        self.assertEqual("/posts", value["items"][0]["path"])
        self.assertEqual("STALE", value["workspaceStatus"]["status"])
        self.assertEqual(["WORKSPACE_UPDATE_REJECTED"], value["workspaceStatus"]["reasons"])
        self.publish("two", self.next_snapshot())
        self.assertEqual("CURRENT", self.live.pipeline_status({})["status"])

    def test_digest_mismatch_and_generation_reuse_are_rejected(self):
        original = json.loads(self.pointer.read_text())
        corrupted = dict(original, generation="two", current=dict(original["current"], sha256="0" * 64))
        self.pointer.write_text(json.dumps(corrupted))
        self.assertEqual("STALE", self.live.pipeline_status({})["status"])
        with self.assertRaisesRegex(ValueError, "cannot be reused"):
            self.publish("two", self.snapshot)
        self.pointer.write_text(json.dumps(original))
        self.assertEqual("CURRENT", self.live.pipeline_status({})["status"])
        with self.assertRaisesRegex(ValueError, "cannot be reused"):
            self.publish("one", self.next_snapshot())

    def test_path_escape_symlink_and_malformed_entry_preserve_previous_generation(self):
        original = json.loads(self.pointer.read_text())
        for entry in ({"path": "../snapshot.json", "sha256": "0" * 64}, {}):
            self.pointer.write_text(json.dumps(dict(original, generation="bad", current=entry)))
            self.assertEqual("STALE", self.live.pipeline_status({})["status"])
        link = self.base / "link.json"
        link.symlink_to(self.snapshot)
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.publish("link", link)

    def test_missing_initial_generation_fails_without_empty_success(self):
        with self.assertRaisesRegex(ValueError, "No valid"):
            LiveSourceWorkspace(self.base / "missing.json")

    def test_source_only_v2_is_strict_and_keeps_v1_compatible(self):
        v1 = json.loads(self.pointer.read_text())
        self.assertEqual("jjamtong.service-workspace.v1", v1["schema"])
        v2 = publish_workspace(self.pointer, generation="two", current=self.snapshot,
                               runtime=self.fixture.config, schema="jjamtong.service-workspace.v2")
        self.assertEqual({"schema", "generation", "current", "baseline", "runtime", "evidenceInputs"}, set(v2))
        self.assertIsNone(v2["evidenceInputs"])
        self.assertEqual("two", self.live.pipeline_status({})["generation"])
        for evidence_inputs in ({}, [], "unexpected"):
            invalid = dict(v2, evidenceInputs=evidence_inputs, generation="bad-" + str(type(evidence_inputs).__name__))
            self.pointer.write_text(json.dumps(invalid))
            self.assertEqual("STALE", self.live.pipeline_status({})["status"])

    def test_v2_rejects_external_evidence_inputs_override(self):
        publish_workspace(self.pointer, generation="two", current=self.snapshot, runtime=self.fixture.config,
                          schema="jjamtong.service-workspace.v2")
        config = self.base / "evidence-inputs.json"
        config.write_text(json.dumps({"schema": "jjamtong.service-evidence-inputs.v1", "bindings": []}))
        with self.assertRaisesRegex(ValueError, "No valid workspace generation"):
            LiveSourceWorkspace(self.pointer, self.fixture.store, config)
        with self.assertRaisesRegex(ValueError, "configuration must be a path"):
            publish_workspace(self.pointer, generation="three", current=self.snapshot, runtime=self.fixture.config,
                              schema="jjamtong.service-workspace.v2", evidence_inputs={})


if __name__ == "__main__":
    unittest.main()
