"""Independent expected values for the pinned local service-history reader."""
import copy
import hashlib
import json
from pathlib import Path
import unittest

from jjamtong.tools.service_analysis.catalog import CatalogSnapshot
from jjamtong.tools.service_analysis.history import AnalysisSnapshot, HistorySnapshot, ServiceHistoryReader

ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = ROOT / "specs" / "examples"


def raw(name):
    return (EXAMPLES / name).read_bytes()


def pinned(cls, name, snapshot_id, tenant="tenant-alpha"):
    value = raw(name)
    return cls(value, snapshot_id, hashlib.sha256(value).hexdigest(), tenant)


def analysis_bytes(tenant="tenant-alpha"):
    return json.dumps({"schema": "jjamtong.analysis-reader.v1", "snapshotId": "analysis-a", "tenantId": tenant, "status": {"state": "AVAILABLE", "reasons": []}, "provenance": {"origin": "synthetic-analysis-fixture"}, "analyses": [
        {"analysisRunId": "analysis-a", "buildId": "build-jar-a", "indexSha256": "d" * 64, "status": {"state": "AVAILABLE", "reasons": []}},
        {"analysisRunId": "analysis-b", "buildId": "build-jar-b", "indexSha256": "e" * 64, "status": {"state": "AVAILABLE", "reasons": []}}
    ]}, separators=(",", ":")).encode()


def reader():
    catalog = pinned(CatalogSnapshot, "service-repository-catalog-v1.json", "catalog-layout-a")
    history = pinned(HistorySnapshot, "service-history-reader-v1.json", "history-a")
    payload = analysis_bytes()
    analysis = AnalysisSnapshot(payload, "analysis-a", hashlib.sha256(payload).hexdigest(), "tenant-alpha")
    return ServiceHistoryReader(catalog, history, analysis)


def reader_from_values(catalog_value=None, history_value=None, analysis_value=None):
    catalog_value = catalog_value or json.loads(raw("service-repository-catalog-v1.json"))
    history_value = history_value or json.loads(raw("service-history-reader-v1.json"))
    analysis_value = analysis_value or json.loads(analysis_bytes())
    catalog_payload = json.dumps(catalog_value, separators=(",", ":")).encode()
    history_payload = json.dumps(history_value, separators=(",", ":")).encode()
    analysis_payload = json.dumps(analysis_value, separators=(",", ":")).encode()
    return ServiceHistoryReader(
        CatalogSnapshot(catalog_payload, "catalog-layout-a", hashlib.sha256(catalog_payload).hexdigest(), "tenant-alpha"),
        HistorySnapshot(history_payload, "history-a", hashlib.sha256(history_payload).hexdigest(), "tenant-alpha"),
        AnalysisSnapshot(analysis_payload, "analysis-a", hashlib.sha256(analysis_payload).hexdigest(), "tenant-alpha"),
    )


def restricted(record, reason="HIDDEN_CANARY"):
    record["status"] = {"state": "AUTHORIZATION_RESTRICTED", "reasons": [reason]}


def public_response(value):
    return {key: value[key] for key in ("status", "items")}


class HistoryReaderTest(unittest.TestCase):
    def test_three_exact_snapshot_identities_are_returned(self):
        result = reader().builds_for_change("change-commit-only")
        self.assertEqual({"catalogSnapshot": "catalog-layout-a", "historySnapshot": "history-a", "analysisSnapshot": "analysis-a"}, {key: value["snapshotId"] for key, value in result["selection"].items()})

    def test_same_commit_has_independent_build_artifacts_and_commit_without_pr(self):
        result = reader().builds_for_change("change-commit-only")
        self.assertEqual(["build-jar-a", "build-jar-b"], [item["buildId"] for item in result["items"]])
        self.assertEqual(["artifact-a", "artifact-b"], [item["artifacts"][0]["artifactId"] for item in result["items"]])

    def test_reanalysis_remains_distinct_and_source_only_is_not_available(self):
        self.assertEqual(["analysis-a", "analysis-b"], [item["analysisRunId"] for item in reader().analyses_for_build("build-jar-a")["items"] + reader().analyses_for_build("build-jar-b")["items"]])
        source = reader().builds_for_change("change-pr")["items"][0]
        self.assertEqual("NOT_COLLECTED", source["status"]["state"])
        self.assertIn("SOURCE_ONLY_UNVERIFIED", source["status"]["reasons"])
        source_analyses = reader().analyses_for_build(source["buildId"])
        self.assertEqual([], source_analyses["items"])
        self.assertEqual(source["status"], source_analyses["status"])

    def test_wrong_trace_parent_is_a_controlled_non_success(self):
        result = reader().trace("trace-wrong-parent")
        self.assertEqual([], result["items"])
        self.assertEqual({"state": "UNRESOLVED", "reasons": ["BUILD_OR_ANALYSIS_MISMATCH"]}, result["status"])

    def test_digest_tenant_and_build_parent_mismatch_are_rejected(self):
        payload = raw("service-history-reader-v1.json")
        with self.assertRaisesRegex(ValueError, "HISTORY_DIGEST_MISMATCH"):
            HistorySnapshot(payload, "history-a", "0" * 64, "tenant-alpha")
        malformed = json.loads(payload); malformed["builds"][0]["repositoryId"] = "repo-other"
        changed = json.dumps(malformed, separators=(",", ":")).encode()
        with self.assertRaisesRegex(ValueError, "INVALID_BUILD_CHANGE_PARENT"):
            HistorySnapshot(changed, "history-a", hashlib.sha256(changed).hexdigest(), "tenant-alpha")
        with self.assertRaisesRegex(ValueError, "HISTORY_TENANT_MISMATCH"):
            other = analysis_bytes("other-tenant")
            ServiceHistoryReader(pinned(CatalogSnapshot, "service-repository-catalog-v1.json", "catalog-layout-a"), pinned(HistorySnapshot, "service-history-reader-v1.json", "history-a"), AnalysisSnapshot(other, "analysis-a", hashlib.sha256(other).hexdigest(), "other-tenant"))

    def test_trace_with_mutually_consistent_but_missing_build_is_unresolved(self):
        history_value = json.loads(raw("service-history-reader-v1.json"))
        history_value["traces"][0].update({"buildId": "build-absent", "analysisRunId": "analysis-absent", "indexSha256": "f" * 64})
        history_payload = json.dumps(history_value, separators=(",", ":")).encode()
        analysis_value = json.loads(analysis_bytes())
        analysis_value["analyses"].append({"analysisRunId": "analysis-absent", "buildId": "build-absent", "indexSha256": "f" * 64, "status": {"state": "AVAILABLE", "reasons": []}})
        analysis_payload = json.dumps(analysis_value, separators=(",", ":")).encode()
        value = ServiceHistoryReader(
            pinned(CatalogSnapshot, "service-repository-catalog-v1.json", "catalog-layout-a"),
            HistorySnapshot(history_payload, "history-a", hashlib.sha256(history_payload).hexdigest(), "tenant-alpha"),
            AnalysisSnapshot(analysis_payload, "analysis-a", hashlib.sha256(analysis_payload).hexdigest(), "tenant-alpha"),
        ).trace("trace-good")
        self.assertEqual([], value["items"])
        self.assertEqual({"state": "UNRESOLVED", "reasons": ["BUILD_OR_ANALYSIS_MISMATCH"]}, value["status"])

    def test_returned_data_cannot_mutate_the_reader(self):
        value = reader().builds_for_change("change-commit-only")
        value["items"][0]["artifacts"][0]["status"]["reasons"].append("POISON")
        self.assertEqual([], reader().builds_for_change("change-commit-only")["items"][0]["artifacts"][0]["status"]["reasons"])

    def test_builds_for_change_restricts_related_collection_records_before_returning_nested_artifacts(self):
        history_value = json.loads(raw("service-history-reader-v1.json"))
        restricted(history_value["builds"][1]["artifacts"][0], "LATER_ARTIFACT_CANARY")
        first = reader_from_values(history_value=history_value).builds_for_change("change-commit-only")
        history_value["builds"][1]["artifacts"][0]["artifactId"] = "artifact-hidden-renamed"
        history_value["builds"][1]["artifacts"].append({"artifactId": "artifact-hidden-extra", "sha256": "f" * 64, "status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["ANOTHER_HIDDEN_ARTIFACT"]}})
        second = reader_from_values(history_value=history_value).builds_for_change("change-commit-only")
        expected = {"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, "items": []}
        self.assertEqual(expected, public_response(first))
        self.assertEqual(public_response(first), public_response(second))

    def test_relevant_collection_restrictions_short_circuit_before_missing_resource_lookup(self):
        catalog_value = json.loads(raw("service-repository-catalog-v1.json"))
        history_value = json.loads(raw("service-history-reader-v1.json"))
        analysis_value = json.loads(analysis_bytes())
        restricted(history_value, "HISTORY_COLLECTION_CANARY")
        restricted(analysis_value, "ANALYSIS_COLLECTION_CANARY")
        self.assertEqual({"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, "items": []}, public_response(reader_from_values(catalog_value, history_value, analysis_value).builds_for_change("change-missing")))
        self.assertEqual({"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, "items": []}, public_response(reader_from_values(catalog_value, history_value, analysis_value).analyses_for_build("build-missing")))
        self.assertEqual({"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, "items": []}, public_response(reader_from_values(catalog_value, history_value, analysis_value).trace("trace-missing")))

    def test_analyses_and_trace_restrict_selected_relations_without_unrelated_scope_poisoning(self):
        analysis_value = json.loads(analysis_bytes())
        restricted(analysis_value["analyses"][0], "SELECTED_ANALYSIS_CANARY")
        self.assertEqual({"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, reader_from_values(analysis_value=analysis_value).analyses_for_build("build-jar-a")["status"])
        self.assertEqual([], reader_from_values(analysis_value=analysis_value).analyses_for_build("build-jar-a")["items"])

        history_value = json.loads(raw("service-history-reader-v1.json"))
        history_value["changes"].append({"changeId": "change-other", "repositoryId": "repo-shared", "kind": "COMMIT", "commitSha": "b2", "status": {"state": "AVAILABLE", "reasons": []}})
        history_value["builds"].append({"buildId": "build-other", "changeId": "change-other", "repositoryId": "repo-shared", "artifacts": [{"artifactId": "artifact-other", "sha256": "f" * 64, "status": {"state": "AVAILABLE", "reasons": []}}], "status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["UNRELATED_BUILD_CANARY"]}})
        self.assertEqual(["analysis-a"], [item["analysisRunId"] for item in reader_from_values(history_value=history_value).analyses_for_build("build-jar-a")["items"]])

    def test_trace_restriction_precedes_parent_mismatch_and_redaction_is_constant(self):
        history_value = json.loads(raw("service-history-reader-v1.json"))
        analysis_value = json.loads(analysis_bytes())
        history_value["traces"][0]["buildId"] = "build-absent"
        restricted(analysis_value["analyses"][0], "SECRET_REASON_ONE")
        first = reader_from_values(history_value=history_value, analysis_value=analysis_value).trace("trace-good")
        analysis_value["analyses"].append({"analysisRunId": "analysis-hidden-extra", "buildId": "build-other", "indexSha256": "f" * 64, "status": {"state": "AVAILABLE", "reasons": []}})
        restricted(analysis_value["analyses"][0], "SECRET_REASON_TWO")
        second = reader_from_values(history_value=history_value, analysis_value=analysis_value).trace("trace-good")
        self.assertEqual({"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, "items": []}, public_response(first))
        self.assertEqual(public_response(first), public_response(second))

    def test_present_restricted_repository_blocks_related_history_operations_only(self):
        catalog_value = json.loads(raw("service-repository-catalog-v1.json"))
        restricted(catalog_value["repositories"][0], "REPOSITORY_CANARY")
        subject = reader_from_values(catalog_value=catalog_value)
        for result in (subject.builds_for_change("change-commit-only"), subject.analyses_for_build("build-jar-a"), subject.trace("trace-good")):
            self.assertEqual({"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, result["status"])
            self.assertEqual([], result["items"])

    def test_response_defensively_redacts_any_restricted_result(self):
        value = reader()._response([{"hiddenId": "never-return"}], "AUTHORIZATION_RESTRICTED", ["SECRET_REASON_CANARY"])
        self.assertEqual({"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]}, "items": []}, public_response(value))

    def test_known_restriction_precedes_missing_catalog_repository(self):
        for target in ("change", "build", "artifact", None):
            with self.subTest(target=target):
                history = json.loads(raw("service-history-reader-v1.json"))
                change = next(row for row in history["changes"] if row["changeId"] == "change-commit-only")
                change["repositoryId"] = "repository-outside-catalog"
                builds = [row for row in history["builds"] if row["changeId"] == change["changeId"]]
                for build in builds:
                    build["repositoryId"] = change["repositoryId"]
                if target is not None:
                    record = {"change": change, "build": builds[0], "artifact": builds[1]["artifacts"][0]}[target]
                    restricted(record, "HIDDEN_MISSING_PARENT_CANARY")
                result = reader_from_values(history_value=history).builds_for_change(change["changeId"])
                expected = ({"state": "UNRESOLVED", "reasons": ["CATALOG_REPOSITORY_NOT_FOUND"]} if target is None
                            else {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["AUTHORIZATION_RESTRICTED"]})
                self.assertEqual(expected, result["status"])
                self.assertEqual([], result["items"])

    def test_restriction_propagation_matrix_respects_operation_scope(self):
        for target in ("catalog", "history", "analysis", "change", "repository", "build", "artifact", "analysis-record", "trace"):
            with self.subTest(target=target):
                catalog = json.loads(raw("service-repository-catalog-v1.json"))
                history = json.loads(raw("service-history-reader-v1.json"))
                analysis = json.loads(analysis_bytes())
                record = {"catalog": catalog, "history": history, "analysis": analysis,
                          "change": next(row for row in history["changes"] if row["changeId"] == "change-commit-only"),
                          "repository": next(row for row in catalog["repositories"] if row["repositoryId"] == history["builds"][0]["repositoryId"]),
                          "build": history["builds"][0], "artifact": history["builds"][0]["artifacts"][0],
                          "analysis-record": analysis["analyses"][0], "trace": history["traces"][0]}[target]
                restricted(record)
                subject = reader_from_values(catalog, history, analysis)
                for operation, resource in (("builds_for_change", "change-commit-only"), ("analyses_for_build", "build-jar-a"), ("trace", "trace-good")):
                    result = getattr(subject, operation)(resource)
                    relevant = not ((operation == "builds_for_change" and target in ("analysis", "analysis-record", "trace"))
                                    or (operation == "analyses_for_build" and target == "trace"))
                    self.assertEqual("AUTHORIZATION_RESTRICTED" if relevant else "AVAILABLE", result["status"]["state"])
                    if relevant:
                        self.assertEqual([], result["items"])
                        self.assertEqual(["AUTHORIZATION_RESTRICTED"], result["status"]["reasons"])
