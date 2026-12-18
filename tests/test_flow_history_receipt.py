from hashlib import sha256
import unittest

import test_flow_history_cycle as cycle
from jjamtong.tools.evidence_web.flow_store import FlowStore


class ReusedHistoryTest(unittest.TestCase):
    def setUp(self):
        fixture = cycle.HistoryCycleTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.target = fixture.path
        self.parent = fixture.parent
        self.refresh = fixture.refresh
        self.current = self.refresh["collection"]
        rows = sorted(self.current["traces"], key=lambda row: row["traceSha256"])
        self.pin = sha256(cycle.compact([self.current["buildSha256"], rows])).hexdigest()

    def update_file(self):
        source = self.target.with_name("refresh")
        raw = cycle.compact(dict(schema="jjamtong.flow.v1", stage="improve",
                                 previous=self.parent, evidence=self.refresh))
        source.write_bytes(raw)
        return source, sha256(raw).hexdigest(), self.parent

    def reject(self, **pins):
        args = self.update_file()
        with self.assertRaises(ValueError):
            FlowStore(self.target).save_reused_history(*args, **pins)
        self.assertFalse(self.target.exists())

    def test_reordered_requests_and_legacy_save(self):
        for index in range(2):
            self.current["traces"].reverse()
            self.target = self.target.with_name("archive" + str(index))
            args = self.update_file()
            digest = FlowStore(self.target).save_reused_history(*args, prior_sample_sha256=self.pin)
            history = FlowStore(self.target).load_canonical_history(digest, *args[1:])
            self.assertEqual(history["sampleSha256"], self.pin)
            self.assertEqual(history["refresh"], self.refresh)
            self.assertEqual(FlowStore(self.target).save_history(*args), digest)

    def test_missing_or_wrong_receipt(self):
        self.reject()
        self.reject(prior_sample_sha256="0" * 64)

    def test_rehashed_interval_and_build(self):
        row = self.current["traces"][0]
        original = row["endUnixNano"]
        row["endUnixNano"] = "19"
        self.reject(prior_sample_sha256=self.pin)
        row["endUnixNano"] = original
        self.current["buildSha256"] = self.refresh["previousBuildSha256"] = "e" * 64
        self.reject(prior_sample_sha256=self.pin)

    def test_recollection_is_not_reuse(self):
        self.refresh["status"] = "recollected"
        self.reject(prior_sample_sha256=self.pin)
        FlowStore(self.target).save_history(*self.update_file())
