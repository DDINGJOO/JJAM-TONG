from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class InterruptedSaveTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name) / "source"
        self.target = Path(temp.name) / "snapshot"
        self.evidence = dict(status="unresolved", buildSha256="a"*64, sourceSha256="b"*64,
                             logSha256="c"*64, matchedSpans=0, mismatchedSpans=0,
                             rejectedBatches=0, conflictingSpans=0, traces=[])
        self.pin = self.collect()

    def collect(self):
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                              evidence=self.evidence)).encode()
        self.source.write_bytes(raw)
        return sha256(raw).hexdigest()

    def test_short_write_and_restart(self):
        write = os.write

        def short_write(fd, raw):
            written = write(fd, raw[:10])
            self.assertFalse(self.target.exists())
            return written

        with patch("os.write", short_write), self.assertRaises(OSError):
            FlowStore(self.target).save(self.source, self.pin)
        self.assertEqual([self.source], list(self.source.parent.iterdir()))
        digest = FlowStore(self.target).save(self.source, self.pin)
        self.assertEqual(sha256(self.target.read_bytes()).hexdigest(), digest)
        self.assertEqual(self.evidence, FlowStore(self.target).load(digest, self.pin))
        self.assertEqual(0o600, self.target.stat().st_mode & 0o777)

    def test_failed_sync_or_publication_keeps_prior_version(self):
        prior = self.target.with_name("prior")
        digest = FlowStore(prior).save(self.source, self.pin)
        for operation, error in (("os.fsync", OSError), ("os.link", PermissionError)):
            with patch(operation, side_effect=error), self.assertRaises(error):
                FlowStore(self.target).save(self.source, self.pin)
            self.assertEqual({prior, self.source}, set(prior.parent.iterdir()))
            self.assertEqual(self.evidence, FlowStore(prior).load(digest, self.pin))

    def test_preserve_existing_or_damaged_snapshot(self):
        store = FlowStore(self.target)
        digest = store.save(self.source, self.pin)
        self.evidence["buildSha256"] = "f"*64
        other = self.collect()
        with self.assertRaises(ValueError):
            store.save(self.source, other)
        self.assertEqual("a"*64, store.load(digest, self.pin)["buildSha256"])
        self.target.write_bytes(b"{")
        with self.assertRaises(ValueError):
            store.save(self.source, other)
        self.assertEqual(b"{", self.target.read_bytes())

    def test_missing_collection(self):
        self.source.unlink()
        with self.assertRaises(ValueError):
            FlowStore(self.target).save(self.source, self.pin)
        self.assertFalse(self.target.exists())
