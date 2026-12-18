from hashlib import sha256
import json
import unittest

import test_flow_refresh_cycle as fixtures
from jjamtong.tools.evidence_web.flow_collect import refresh


class RefreshReceiptTest(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.RefreshCycleTest()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.data = self.case.data
        self.pin = "8" * 64
        self.data["verifiedRefreshSha256"] = self.pin

    def read(self, pin):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="improve",
                              previous="9" * 64, evidence=self.data)).encode()
        self.case.path.write_bytes(raw)
        files = self.case.files
        return refresh(self.case.path, sha256(raw).hexdigest(), files.source,
                       files.log, refresh_pin=pin)

    def repin_sample(self):
        rows = [dict(traceSha256=r["ref"], spanCount=r["spans"],
                     startUnixNano=r["startUnixNano"],
                     endUnixNano=str(int(r["startUnixNano"]) + r["spanWindowNs"]))
                for r in self.data["requests"]]
        rows.sort(key=lambda row: row["traceSha256"])
        raw = json.dumps([self.data["buildSha256"], rows], sort_keys=True,
                         separators=(",", ":")).encode()
        self.data["sampleSha256"] = sha256(raw).hexdigest()

    def test_reversed_order_and_legacy(self):
        for pin in (None, "0" * 64):
            with self.assertRaises(ValueError):
                self.read(pin)
        self.assertEqual(self.read(self.pin)["status"], "reused")
        del self.data["verifiedRefreshSha256"]
        with self.assertRaises(ValueError):
            self.read(self.pin)
        self.assertEqual(self.case.run_refresh()["status"], "reused")

    def test_recomputed_window_and_build(self):
        row = self.data["requests"][0]
        row["spanWindowNs"] += 1
        self.repin_sample()
        with self.assertRaisesRegex(ValueError, "sample differs"):
            self.read(self.pin)
        row["spanWindowNs"] -= 1
        self.data["buildSha256"] = "7" * 64
        self.repin_sample()
        with self.assertRaisesRegex(ValueError, "sample differs"):
            self.read(self.pin)

    def test_changed_manifest_is_not_a_retry(self):
        files = self.case.files
        files.source.write_text(json.dumps(dict(buildIdentity=dict(
            files.identity, module="other/module"))))
        result = self.read(self.pin)
        self.assertEqual(result["status"], "different-build")
        self.assertIsNone(result["delta"])
