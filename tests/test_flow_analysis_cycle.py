import json
import unittest

import test_flow_history_analysis as fixtures
from jjamtong.tools.evidence_web.agent_evidence import Scope
from jjamtong.tools.evidence_web.flow_analysis import analyze_history


class AnalysisCycleTest(unittest.TestCase):
    def setUp(self):
        self.fixture = f = fixtures.HistoryAnalysisTest()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.pin = self.refresh_digest()

    def refresh_digest(self):
        f = self.fixture
        return fixtures.digest(fixtures.wrap(f.history["analysisSha256"], f.refresh))

    def read(self, pin, *, displayed=None, denied=False, build=None):
        f = self.fixture
        # Generate a valid legacy receipt including recomputed storage and join digests.
        legacy = f.read()
        screen = json.loads(f.path.read_bytes())
        if displayed is not None:
            screen["evidence"]["screen"]["verifiedRefreshSha256"] = displayed
        f.path.write_bytes(fixtures.encode(screen))
        join = legacy["joinSha256"]
        scope = Scope("local", "review", join, build or f.build, 1)
        if denied:
            f.path.unlink()
        return analyze_history(f.path, fixtures.digest(screen), join, refresh_pin=pin,
                               scope=scope, permissions={} if denied else {scope: True})

    def test_verified_and_legacy(self):
        legacy = self.read(None)
        self.assertNotIn("verifiedRefreshSha256", legacy)
        self.assertEqual(self.read(self.pin, displayed=self.pin),
                         dict(legacy, verifiedRefreshSha256=self.pin))
        self.assertEqual(legacy["comparison"], "unknown")
        for pin, shown in [(None, self.pin), (self.pin, None), (self.pin, "0"*64)]:
            with self.subTest(pin=pin, shown=shown), self.assertRaises(ValueError):
                self.read(pin, displayed=shown)

    def test_same_sample_recomputed_provenance(self):
        sample = self.read(self.pin, displayed=self.pin)["sampleSha256"]
        for key, value in [("sourceSha256", "1"*64), ("logSha256", "2"*64)]:
            self.fixture.refresh["collection"][key] = value
            changed = self.refresh_digest()
            self.assertNotEqual(changed, self.pin)
            self.assertEqual(self.read(changed, displayed=changed)["sampleSha256"], sample)
            for shown in (changed, self.pin):
                with self.subTest(key=key, shown=shown), self.assertRaises(ValueError):
                    self.read(self.pin, displayed=shown)

    def test_scope_before_read_and_build_match(self):
        self.assertEqual(self.read(self.pin, displayed=self.pin, denied=True),
                         {"status": "authorization-restricted", "requests": []})
        with self.assertRaises(ValueError):
            self.read(self.pin, displayed=self.pin, build="9"*64)


if __name__ == "__main__":
    unittest.main()
