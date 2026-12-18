import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.platform.evidence.contracts import VersionMismatch
from .trace_integrity import TraceIntegrityWorkspace


class Runtime:
    def runtime_trace_bounded(self, params, max_spans=100):
        self.params, self.max_spans = params, max_spans
        return {"availability": "LINKED", "runtimeScope": {"tenant": "tenant", "sourceId": "source"},
                "ref": {"runId": "run", "indexSha256": "a" * 64}, "trace": {"status": "OBSERVED"}}


class TraceIntegrityWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name); self.runtime = Runtime(); self.trace = "b" * 32

    def report(self, **change):
        descriptor = lambda generation: {"tenant": "tenant", "sourceId": "source", "snapshot": {"runId": "run", "indexSha256": "a" * 64}, "generation": generation, "window": {"from": "2026-01-01T00:00:00Z", "to": "2026-01-01T01:00:00Z"}, "authority": "operator"}
        report = {"version": "trace-integrity-v2", "selection": {"kind": "TRACE_ID", "traceId": self.trace}, "selectedSpanCounts": {"original": 1, "candidate": 1}, "limits": {"maxBytes": 1, "maxLineBytes": 1, "maxSpans": 1, "timeoutSeconds": 1, "sampleLimit": 20}, "result": "MATCHED_INPUTS", "reasons": [], "provenance": {"original": descriptor("first"), "candidate": descriptor("second")}, "inputs": {key: {"observedBytes": 1, "contentSha256": "c" * 64, "contentComplete": True, "exactDuplicates": 0, "conflictingDuplicates": 0, "reasons": []} for key in ("original", "candidate")}, "differences": {"missing": [], "added": [], "changed": [], "duplicateCountChanged": [], "counts": {"missing": 0, "added": 0, "changed": 0, "duplicateCountChanged": 0}}}
        report.update(change); return report

    def configured(self, report=None, registry_name="registry.json"):
        raw = json.dumps(self.report() if report is None else report, separators=(",", ":")).encode(); target = self.base / "moved" / "report.json"; target.parent.mkdir(exist_ok=True); target.write_bytes(raw)
        registry = {"schema": "jjamtong.trace-integrity-registry.v1", "reports": [{"id": "renamed-source", "path": "moved/report.json", "sha256": hashlib.sha256(raw).hexdigest()}]}
        path = self.base / registry_name; path.write_text(json.dumps(registry)); return TraceIntegrityWorkspace(self.runtime, path)

    def query(self, workspace, **params):
        return workspace.trace_integrity({"method_id": "method", "trace_id": self.trace, **params})

    def test_pins_moved_relative_report_and_projects_safe_exact_scope(self):
        workspace = self.configured(); result = self.query(workspace)
        self.assertEqual(("AVAILABLE", 1, 1), (result["status"], len(result["reports"]), self.runtime.max_spans))
        self.assertEqual({"tenant": "tenant", "sourceId": "source", "snapshot": {"runId": "run", "indexSha256": "a" * 64}}, result["scope"])
        self.assertNotIn("path", json.dumps(result))

    def test_cross_trace_and_scope_do_not_disclose_report(self):
        workspace = self.configured(); self.assertEqual("NOT_FOUND", self.query(workspace, trace_id="c" * 32)["status"])
        report = self.report(); report["provenance"]["candidate"]["tenant"] = "other"
        self.assertEqual("UNAVAILABLE", self.query(self.configured(report))["status"])

    def test_valid_other_binding_is_not_exposed(self):
        report = self.report()
        for side in ("original", "candidate"):
            report["provenance"][side]["sourceId"] = "other-source"
        self.assertEqual("NOT_FOUND", self.query(self.configured(report))["status"])

    def test_actual_v2_partial_shape_remains_available_but_non_successful(self):
        report = self.report(result="PARTIAL_INPUTS", reasons=["SELECTED_TRACE_MISSING_CANDIDATE"],
                             selectedSpanCounts={"original": 1, "candidate": 0})
        report["differences"]["missing"] = [{"traceId": self.trace, "spanId": "1" * 16}]
        report["differences"]["counts"]["missing"] = 1
        result = self.query(self.configured(report))
        self.assertEqual(("AVAILABLE", "PARTIAL_INPUTS"), (result["status"], result["reports"][0]["result"]))

    def test_rejects_legacy_duplicate_and_success_lies_fail_closed(self):
        legacy = self.report(version="trace-integrity-v1"); self.assertEqual("UNSUPPORTED", self.query(self.configured(legacy))["status"])
        lie = self.report(selectedSpanCounts={"original": 0, "candidate": 0}); self.assertEqual("UNAVAILABLE", self.query(self.configured(lie))["status"])
        report = self.base / "report.json"; report.write_text('{"version":"x","version":"y"}')
        registry = {"schema": "jjamtong.trace-integrity-registry.v1", "reports": [{"id": "one", "path": "report.json", "sha256": hashlib.sha256(report.read_bytes()).hexdigest()}]}; config = self.base / "dup.json"; config.write_text(json.dumps(registry))
        self.assertEqual("UNAVAILABLE", self.query(TraceIntegrityWorkspace(self.runtime, config))["status"])

    def test_unconfigured_and_unknown_fields_are_safe(self):
        self.assertEqual("NOT_CONFIGURED", self.query(TraceIntegrityWorkspace(self.runtime))["status"])
        with self.assertRaises(ValueError): self.query(TraceIntegrityWorkspace(self.runtime), path="secret")

    def test_report_symlink_oversize_and_mutation_fail_closed(self):
        report = self.report(); raw = json.dumps(report).encode(); target = self.base / "target.json"; target.write_bytes(raw)
        link = self.base / "linked.json"; link.symlink_to(target)
        registry = {"schema": "jjamtong.trace-integrity-registry.v1", "reports": [{"id": "one", "path": "linked.json", "sha256": hashlib.sha256(raw).hexdigest()}]}
        config = self.base / "registry.json"; config.write_text(json.dumps(registry))
        self.assertEqual("UNAVAILABLE", self.query(TraceIntegrityWorkspace(self.runtime, config))["status"])
        target.write_bytes(b"x" * (256 * 1024 + 1)); registry["reports"][0]["path"] = "target.json"; registry["reports"][0]["sha256"] = hashlib.sha256(target.read_bytes()).hexdigest(); config.write_text(json.dumps(registry))
        self.assertEqual("UNAVAILABLE", self.query(TraceIntegrityWorkspace(self.runtime, config))["status"])
        workspace = self.configured(); moved = self.base / "moved" / "report.json"; moved.write_text("changed after startup")
        self.assertEqual("AVAILABLE", self.query(workspace)["status"])

    def test_stale_runtime_generation_is_not_converted_to_report_status(self):
        class Stale:
            def runtime_trace_bounded(self, _params, max_spans=100):
                raise VersionMismatch("stale")
        with self.assertRaises(VersionMismatch):
            self.query(TraceIntegrityWorkspace(Stale()))


if __name__ == "__main__": unittest.main()
