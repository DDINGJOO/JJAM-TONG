import datetime
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.platform.evidence.contracts import VersionMismatch
from .collection_status import CollectionStatusWorkspace


class Live:
    def pipeline_status(self, _params):
        return {"generation": "generation-one"}


class CollectionStatusTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "status.json"
        self.now = datetime.datetime(2026, 11, 24, tzinfo=datetime.timezone.utc)
        self.subject = CollectionStatusWorkspace(Live(), self.path, now=lambda: self.now)

    def write(self, **changes):
        item = {"heartbeatAt": self.now.isoformat(), "lastStatus": "CURRENT", "history": [],
                "lastReason": "secret-password-should-never-appear", "dockerCursor": self.now.isoformat()}
        item.update(changes)
        self.write_modules({"unrelated-worker": item})

    def write_modules(self, modules):
        self.path.write_text(json.dumps({"schema": "jjamtong.local-log-capture.v1", "modules": modules}))

    def test_recent_is_not_complete_and_does_not_expose_raw_errors(self):
        self.write(history=[{"status": "UNVERIFIED"}])
        result = self.subject.collection_status({})
        self.assertEqual("RECENT", result["status"])
        self.assertEqual("PARTIAL", result["modules"][0]["coverage"])
        self.assertNotIn("secret-password", json.dumps(result))
        self.assertIn("HISTORICAL_COVERAGE_UNVERIFIED", result["modules"][0]["reasons"])

    def reader(self):
        return {"contract": "docker-resource-jsonl.v2", "transportTimestamps": False,
                "generation": "a" * 64, "observedAt": self.now.isoformat()}

    def test_old_success_without_reader_is_explicitly_unverified(self):
        self.write()
        item = self.subject.collection_status({})['modules'][0]
        self.assertEqual('RECENT', item['health'])
        self.assertEqual('UNVERIFIED', item['integrity']['status'])
        self.assertIsNone(item['integrity']['affectedFrom'])
        self.assertIn('READER_PROVENANCE_MISSING', item['integrity']['reasons'])

    def test_current_reader_does_not_certify_original_input(self):
        self.write(reader=self.reader())
        item = self.subject.collection_status({})['modules'][0]
        self.assertEqual('DECLARED', item['reader']['status'])
        self.assertEqual('UNKNOWN', item['integrity']['status'])
        self.assertIn('INPUT_INTEGRITY_NOT_INDEPENDENTLY_VERIFIED', item['integrity']['reasons'])

    def test_historical_uncertainty_survives_current_empty_coverage_history(self):
        self.write(reader=self.reader(), historicalIntegrity={
            'status': 'UNVERIFIED', 'reason': 'PRIOR_READER_PROVENANCE_UNKNOWN',
            'affectedFrom': None, 'priorObservationUntil': None, 'observedAt': self.now.isoformat()})
        item = self.subject.collection_status({})['modules'][0]
        self.assertEqual('UNVERIFIED', item['integrity']['status'])
        self.assertEqual('PARTIAL', item['coverage'])
        self.assertIsNone(item['integrity']['priorObservationUntil'])

    def test_unknown_contract_not_reflected_and_invalid_configuration_not_success(self):
        self.write(reader={'contract': 'secret-unknown-reader'})
        result = self.subject.collection_status({})
        self.assertEqual('UNSUPPORTED', result['modules'][0]['reader']['status'])
        self.assertEqual('UNVERIFIED', result['modules'][0]['integrity']['status'])
        self.assertNotIn('secret-unknown-reader', json.dumps(result))
        for changes in [{'transportTimestamps': True}, {'generation': 'secret-invalid'}, {'observedAt': 'bad'}]:
            self.write(reader=dict(self.reader(), **changes))
            self.assertEqual('UNAVAILABLE', self.subject.collection_status({})['status'])

    def test_binding_is_allowlisted_and_does_not_prove_authenticity(self):
        binding = {'tenant': 'tenant-x', 'sourceId': 'accounting-worker', 'runId': 'release-11',
                   'indexSha256': 'b' * 64, 'telemetryConfigSha256': 'c' * 64, 'token': 'secret-token'}
        self.write(reader=self.reader(), binding=binding)
        result = self.subject.collection_status({})
        item = result['modules'][0]
        self.assertEqual('release-11', item['source']['snapshot']['runId'])
        self.assertEqual('DECLARED', item['source']['status'])
        self.assertEqual('NOT_INDEPENDENTLY_AUTHENTICATED', item['source']['authentication'])
        self.assertNotIn('secret-token', json.dumps(result))
        self.assertEqual('UNKNOWN', item['integrity']['status'])
        # Different reader/health shape cannot grant trust to source declarations.
        other = dict(binding, sourceId='invoice-stream', runId='monorepo-module-8',
                     indexSha256='d' * 64, telemetryConfigSha256='e' * 64)
        self.write(reader={'contract': 'unsupported'}, binding=other, lastStatus='FAILED')
        second = self.subject.collection_status({})['modules'][0]
        self.assertEqual('FAILED', second['health'])
        self.assertEqual('UNSUPPORTED', second['reader']['status'])
        self.assertEqual('monorepo-module-8', second['source']['snapshot']['runId'])
        self.assertEqual('DECLARED', second['source']['status'])
        self.assertEqual('NOT_INDEPENDENTLY_AUTHENTICATED', second['source']['authentication'])
        self.write(binding=dict(binding, sourceId='../secret'))
        self.assertEqual('UNAVAILABLE', self.subject.collection_status({})['status'])

    def test_stopped_poller_becomes_stale_without_build_inference(self):
        self.write(heartbeatAt=(self.now - datetime.timedelta(seconds=45)).isoformat())
        self.assertEqual("STALE", self.subject.collection_status({})["status"])

    def test_failed_attempt_stays_failed_despite_fresh_heartbeat(self):
        self.write(lastStatus="FAILED")
        self.assertEqual("FAILED", self.subject.collection_status({})["status"])

    def test_failure_reason_is_allowlisted_without_exposing_local_error(self):
        self.write(lastStatus="FAILED", lastReason="CONTAINER_ABSENT:unrelated-worker")
        item = self.subject.collection_status({})["modules"][0]
        self.assertEqual("SOURCE_CONTAINER_UNAVAILABLE", item["failureReason"])
        self.assertNotIn("CONTAINER_ABSENT", json.dumps(item))

        for local_reason in (
                None, {"message": "database-password=secret"}, ["secret-token"], "database unavailable",
                "CONTAINER_ABSENT:", "CONTAINER_ABSENT:../secret", "CONTAINER_ABSENT:worker/secret-token",
                "CONTAINER_ABSENT:worker:prefix-trick"):
            self.write(lastStatus="FAILED", lastReason=local_reason)
            result = self.subject.collection_status({})
            self.assertEqual("UNCLASSIFIED_FAILURE", result["modules"][0]["failureReason"])
            self.assertNotIn("secret", json.dumps(result))

    def test_container_absent_reason_must_name_the_current_module(self):
        current = self.now.isoformat()
        self.write_modules({
            "billing-worker": {"heartbeatAt": current, "lastStatus": "FAILED", "history": [],
                               "lastReason": "CONTAINER_ABSENT:orders-worker", "dockerCursor": current},
            "orders-worker": {"heartbeatAt": current, "lastStatus": "FAILED", "history": [],
                              "lastReason": "CONTAINER_ABSENT:orders-worker", "dockerCursor": current},
        })
        modules = {item["module"]: item for item in self.subject.collection_status({})["modules"]}
        self.assertEqual("UNCLASSIFIED_FAILURE", modules["billing-worker"]["failureReason"])
        self.assertEqual("SOURCE_CONTAINER_UNAVAILABLE", modules["orders-worker"]["failureReason"])

    def test_failure_reason_retains_classification_when_stale_and_ignores_leftover_errors(self):
        current = self.now.isoformat()
        stale = (self.now - datetime.timedelta(seconds=45)).isoformat()
        self.write_modules({
            "independent-stopped": {"heartbeatAt": stale, "lastStatus": "FAILED", "history": [],
                                    "lastReason": "CONTAINER_ABSENT:independent-stopped", "dockerCursor": current},
            "other-active": {"heartbeatAt": current, "lastStatus": "CURRENT", "history": [],
                             "lastReason": "CONTAINER_ABSENT:private-leftover", "dockerCursor": current},
            "other-partial": {"heartbeatAt": current, "lastStatus": "PARTIAL", "history": [],
                              "lastReason": "secret-leftover", "dockerCursor": current},
        })
        result = self.subject.collection_status({})
        modules = {item["module"]: item for item in result["modules"]}
        self.assertEqual("STALE", modules["independent-stopped"]["health"])
        self.assertEqual("FAILED", modules["independent-stopped"]["lastStatus"])
        self.assertEqual("SOURCE_CONTAINER_UNAVAILABLE", modules["independent-stopped"]["failureReason"])
        self.assertIsNone(modules["other-active"]["failureReason"])
        self.assertIsNone(modules["other-partial"]["failureReason"])
        self.assertNotIn("private-leftover", json.dumps(result))
        self.assertNotIn("secret-leftover", json.dumps(result))

    def test_clock_error_does_not_report_recent(self):
        self.write(heartbeatAt=(self.now + datetime.timedelta(minutes=1)).isoformat())
        self.assertEqual("UNKNOWN", self.subject.collection_status({})["status"])

    def test_retention_is_a_bounded_observation_independent_of_collection_failure(self):
        self.write()
        self.assertEqual({'status': 'UNKNOWN'}, self.subject.collection_status({})['modules'][0]['retention'])
        measurement = {'usedBytes': 9, 'limitBytes': 10, 'warningRemainingBytes': 2,
                       'observedAt': self.now.isoformat(), 'path': 'private-segment'}
        for used, expected, remaining in [(7, 'AVAILABLE', 3), (8, 'NEAR_LIMIT', 2),
                                           (10, 'AT_LIMIT', 0), (11, 'AT_LIMIT', 0)]:
            with self.subTest(used=used):
                self.write(retention=dict(measurement, usedBytes=used))
                item = self.subject.collection_status({})['modules'][0]
                self.assertEqual(expected, item['retention']['status'])
                self.assertEqual(remaining, item['retention']['remainingBytes'])
                self.assertIsNone(item['failureReason'])
                self.assertNotIn('private-segment', json.dumps(item))
        for malformed in [dict(measurement, usedBytes=True), dict(measurement, usedBytes=2 ** 60),
                          dict(measurement, observedAt='secret-invalid'), dict(measurement, limitBytes=0)]:
            self.write(retention=malformed, lastStatus='FAILED', lastReason='RAW_RETENTION_LIMIT: secret')
            item = self.subject.collection_status({})['modules'][0]
            self.assertEqual({'status': 'UNKNOWN'}, item['retention'])
            self.assertEqual('UNCLASSIFIED_FAILURE', item['failureReason'])
            self.assertNotIn('secret', json.dumps(item))

    def test_invalid_missing_and_symlink_are_unavailable(self):
        self.assertEqual("UNAVAILABLE", self.subject.collection_status({})["status"])
        self.path.write_text('{"modules": []}')
        self.assertEqual("UNAVAILABLE", self.subject.collection_status({})["status"])
        target = self.path.with_name("target.json")
        self.path.rename(target)
        self.path.symlink_to(target)
        self.assertEqual("UNAVAILABLE", self.subject.collection_status({})["status"])

    def test_generation_and_unknown_query_fields_reject(self):
        self.write()
        with self.assertRaises(VersionMismatch):
            self.subject.collection_status({"workspace_generation": "old-generation"})
        with self.assertRaises(ValueError):
            self.subject.collection_status({"path": "/arbitrary"})
        self.assertEqual("RECENT", self.subject.collection_status({"workspace_generation": "generation-one"})["status"])

    def test_absent_configuration_is_distinct(self):
        self.assertEqual("NOT_CONFIGURED", CollectionStatusWorkspace(Live()).collection_status({})["status"])


if __name__ == "__main__":
    unittest.main()
