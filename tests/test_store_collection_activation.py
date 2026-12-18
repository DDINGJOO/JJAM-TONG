from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class CollectionActivationTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.marker = self.root / "selection"
        self.original = self.snapshot("first", "a")
        self.candidate = self.snapshot("second", "b", extra=True)
        self.grants = {self.original[1], self.candidate[1]}

    def snapshot(self, name, log, extra=False, **changes):
        traces = [dict(traceSha256=k * 64, spanCount=1, startUnixNano="1", endUnixNano="2")
                  for k in ("ed" if extra else "d")]
        data = dict(buildSha256="3" * 64, sourceSha256="4" * 64, logSha256=log * 64,
                    status="matched", matchedSpans=len(traces), conflictingSpans=0,
                    rejectedBatches=0, mismatchedSpans=0, traces=traces)
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                              evidence=dict(data, **changes))).encode()
        source = self.root / "input"
        source.write_bytes(raw)
        pin = sha256(raw).hexdigest()
        path = self.root / name
        return path, FlowStore(path).save(source, pin), pin

    def activate(self, status="selected", marker=None, selected=None):
        result = FlowStore(marker or self.marker).activate_collection(
            self.original, self.candidate, selected or self.candidate[1], allowed_stores=self.grants)
        self.assertEqual(status, result["status"])
        self.assertNotIn(str(self.root), json.dumps(result))
        self.assertNotIn("d" * 64, json.dumps(result))
        return result.get("activationSha256")

    def resume(self, pin, marker=None):
        return FlowStore(marker or self.marker).resume_collection_activation(
            pin, self.original, self.candidate, allowed_stores=self.grants)

    def test_explicit_rollback_and_grant_change(self):
        pin = self.activate()
        raw = self.marker.read_bytes()
        self.assertEqual(pin, sha256(raw).hexdigest())
        self.assertNotIn(str(self.root).encode(), raw)
        self.assertNotIn(b"trace", raw)
        self.assertEqual(dict(status="active", storeSha256=self.candidate[1],
                              collectionSha256=self.candidate[2]), self.resume(pin))
        self.grants.remove(self.candidate[1])
        self.assertEqual(dict(status="restricted"), self.resume(pin))
        self.activate("restricted", self.root / "denied")
        self.grants.add(self.candidate[1])
        self.candidate[0].write_bytes(b"damaged")
        self.assertEqual(dict(status="invalid-store"), self.resume(pin))
        self.activate("conflict", selected=self.original[1])
        rollback = self.root / "rollback"
        restored = self.activate(marker=rollback, selected=self.original[1])
        self.assertEqual(self.original[1], self.resume(restored, rollback)["storeSha256"])
        self.assertEqual(raw, self.marker.read_bytes())
        self.assertEqual(b"damaged", self.candidate[0].read_bytes())
        self.assertEqual(self.original[1], sha256(self.original[0].read_bytes()).hexdigest())

    def test_write_failure_and_lost_reply(self):
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", side_effect=OSError("private")):
            self.activate("retry-required")
        self.assertFalse(self.marker.exists())
        publish = FlowStore._publish

        def interrupt(store, raw):
            self.assertTrue(publish(store, raw))
            raise OSError("private")

        with patch.object(FlowStore, "_publish", interrupt):
            self.activate("retry-required")
        inode = self.marker.stat().st_ino
        self.assertEqual("active", self.resume(self.activate())["status"])
        self.assertEqual(inode, self.marker.stat().st_ino)
        for path, pin, _ in (self.original, self.candidate):
            self.assertEqual(pin, sha256(path.read_bytes()).hexdigest())

    def test_marker_integrity_and_paths(self):
        for path, _, _ in (self.original, self.candidate):
            self.activate("conflict", path)
        self.activate("invalid-store", selected="0" * 64)
        pin = self.activate()
        self.assertEqual(dict(status="invalid-record"), self.resume("f" * 64))
        raw = self.marker.read_bytes().replace(b".v1", b".v2")
        self.marker.write_bytes(raw)
        self.assertEqual(dict(status="invalid-record"), self.resume(sha256(raw).hexdigest()))
        self.marker.write_bytes(b"{")
        self.assertEqual(dict(status="invalid-record"), self.resume(pin))

    def test_untrusted_collection_and_non_extensions(self):
        path, digest, _ = self.candidate
        self.candidate = path, digest, "0" * 64
        self.activate("invalid-store")
        for name, changes in (("incomplete", dict(status="partial", rejectedBatches=1)),
                              ("different-build", dict(buildSha256="7" * 64))):
            self.candidate = self.snapshot(name, "c", extra=True, **changes)
            self.grants.add(self.candidate[1])
            self.activate(name)
        self.assertFalse(self.marker.exists())


if __name__ == "__main__":
    unittest.main()
