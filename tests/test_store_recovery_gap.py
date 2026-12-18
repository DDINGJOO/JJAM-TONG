from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_store import FlowStore


def trace(key, start, end, count=1):
    return dict(traceSha256=key * 64, startUnixNano=start, endUnixNano=end, spanCount=count)


class RecoveryGapTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.build = "a" * 64
        self.rows = [trace("1", "2", "6"), trace("2", "4", "7")]
        self.old = self.save("before", self.rows)
        self.saved = self.old[0].path.read_bytes()

    def save(self, name, rows, *, partial=False, build=None):
        store = FlowStore(self.root / name)
        evidence = dict(status="partial" if partial else "matched", buildSha256=build or self.build,
                        sourceSha256="b"*64, logSha256="c"*64, traces=rows,
                        matchedSpans=sum(row["spanCount"] for row in rows),
                        mismatchedSpans=0, conflictingSpans=0, rejectedBatches=int(partial))
        source = self.root / "input"
        source.write_bytes(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                           previous=None, evidence=evidence), indent=2).encode()
                           + (b"" if name == "before" else b"\n"))
        pin = sha256(source.read_bytes()).hexdigest()
        return store, store.save(source, pin), pin

    def compare(self, current):
        now, store, collection = current
        before, prior_store, prior_collection = self.old
        return now.compare_recovery_gap(
            store, collection, self.build, previous_path=before.path,
            previous_store_sha256=prior_store, previous_collection_sha256=prior_collection)

    def blocked(self, current, reason):
        self.assertEqual(self.compare(current), dict(status="unavailable", reason=reason,
                                                    missingRequestRange="unknown"))

    def test_equivalent_encodings(self):
        for name, rows in [("newline", self.rows), ("reordered", [self.rows[1], trace("1", "02", "6")])]:
            result = self.compare(self.save(name, rows))
            self.assertEqual(result["status"], "compared")
            self.assertEqual(result["recoveredOnly"], [])
            self.assertEqual(result["changed"], [])
            self.assertIsNone(result["missingRequestRange"])

    def test_retry_separates_new_requests_from_changed_bounds_and_counts(self):
        early, late = trace("f", "9", "11"), trace("3", "12", "100")
        current = self.save("restored", [early, trace("1", "1", "6"), late, trace("2", "4", "7", 2)])
        path = current[0].path
        good = path.read_bytes()
        path.write_bytes(b"truncated")
        self.blocked(current, "digest_mismatch")
        self.assertEqual(self.old[0].path.read_bytes(), self.saved)
        path.write_bytes(good)
        result = self.compare(current)
        self.assertEqual(result["recoveredOnly"], [late, early])
        self.assertEqual(result["missingRequestRange"], dict(startUnixNano="9", endUnixNano="100"))
        self.assertEqual([r["traceSha256"] for r in result["changed"]], ["1"*64, "2"*64])
        self.assertEqual(result["changed"][0]["before"]["startUnixNano"], "2")
        self.assertEqual(result["changed"][1]["after"]["spanCount"], 2)
        self.assertEqual(path.read_bytes(), good)
        self.assertEqual(self.old[0].path.read_bytes(), self.saved)

    def test_both_copies_must_be_verified(self):
        good = self.save("good", self.rows)
        partial = self.save("partial", self.rows, partial=True)
        other = self.save("other", self.rows, build="d"*64)
        self.blocked(other, "different_build")
        self.blocked(partial, "incomplete_generation")
        self.blocked(self.old, "same_generation")
        good[0].path.chmod(0o644)
        self.blocked(good, "restricted")
        good[0].path.chmod(0o600)
        self.old[0].path.chmod(0o644)
        self.blocked(good, "restricted")
        self.old[0].path.chmod(0o600)
        self.old = self.old[0], "e"*64, self.old[2]
        self.blocked(good, "digest_mismatch")
        self.old = partial
        self.blocked(good, "incomplete_generation")
        self.old = other
        self.blocked(good, "different_build")
