from hashlib import sha256
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


class RecoverPrimaryTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.original = root / "old"
        self.copy = root / "archive" / "backup"
        self.copy.parent.mkdir()
        self.dest = root / "new"
        self.store = FlowStore(self.original)
        self.evidence = dict(status="unresolved", sourceSha256="a"*64, logSha256="b"*64,
                             buildSha256="c"*64, traces=[], matchedSpans=0, mismatchedSpans=0,
                             rejectedBatches=0, conflictingSpans=0)
        source = root / "source"
        source.write_bytes(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                           previous=None, evidence=self.evidence)).encode())
        pin = sha256(source.read_bytes()).hexdigest()
        self.pins = self.store.save(source, pin), pin
        self.store.create_replica(self.copy, *self.pins)
        self.raw = self.copy.read_bytes()

    def recover(self):
        return self.store.recover_primary(self.copy, self.dest, *self.pins)

    def blocked(self, reason):
        self.assertEqual(self.recover(), dict(status="unavailable", reason=reason))
        self.assertFalse(self.dest.exists())

    def test_retry_and_independent_read(self):
        self.original.unlink()
        with patch("jjamtong.tools.evidence_web.flow_store.os.write", side_effect=OSError("private")):
            self.blocked("write_error")
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.assertFalse(list(self.dest.parent.glob(".flow-*")))
        self.assertEqual(self.recover(), dict(status="recovered", storeSha256=self.pins[0]))
        self.assertEqual(stat.S_IMODE(self.dest.stat().st_mode), 0o600)
        self.assertFalse(self.dest.samefile(self.copy))
        self.assertEqual(self.recover()["reason"], "occupied")
        self.copy.unlink()
        self.assertEqual(FlowStore(self.dest).load(*self.pins), self.evidence)
        self.assertFalse(self.original.exists())

    def test_unusable_replica_and_pins(self):
        self.original.write_bytes(b"lost")
        self.copy.write_bytes(b"damaged")
        self.blocked("corrupt")
        self.assertEqual(self.copy.read_bytes(), b"damaged")
        self.copy.write_bytes(self.raw.replace(self.pins[1].encode(), b"0"*64))
        self.blocked("different_collection")
        self.copy.write_bytes(self.raw)
        self.copy.chmod(0o644)
        self.blocked("restricted")
        self.copy.chmod(0o600)
        self.pins = self.pins[0], "f"*64
        self.blocked("invalid_record")
        self.copy.unlink()
        self.blocked("missing")
        self.assertEqual(self.original.read_bytes(), b"lost")

    def test_no_bypass_or_replacement(self):
        self.blocked("primary_verified")
        with patch("jjamtong.tools.evidence_web.flow_store._read", side_effect=PermissionError) as read:
            self.blocked("restricted")
            read.assert_called_once()
        self.original.unlink()
        self.dest.write_bytes(b"other")
        self.assertEqual(self.recover()["reason"], "occupied")
        self.assertEqual(self.dest.read_bytes(), b"other")
        self.dest.unlink()
        self.dest.symlink_to(self.copy.absolute())
        self.assertEqual(self.recover()["reason"], "alias")
        self.dest.unlink()
        os.link(self.copy, self.dest)
        self.assertEqual(self.recover()["reason"], "occupied")
        self.assertEqual(self.copy.read_bytes(), self.raw)
        self.dest.unlink()
        self.dest = self.copy.parent / ".." / self.original.name
        self.blocked("alias")
