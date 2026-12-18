from hashlib import sha256
import json
import unittest
from unittest.mock import patch

import test_flow_history_join
from jjamtong.tools.evidence_web.flow_join import join_canonical_history, join_history
from jjamtong.tools.evidence_web.flow_store import FlowStore


def compact(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode()


class JoinCycleTest(unittest.TestCase):
    def setUp(self):
        fixture = test_flow_history_join.HistoryJoinTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.legacy = fixture.args
        self.options = dict(synthetic=fixture.ctx, sample_sha256=fixture.pin,
                            permissions=fixture.grants)
        source = fixture.root / "update"
        raw = compact(dict(schema="jjamtong.flow.v1", stage="improve",
                           previous=fixture.analysis, evidence=fixture.history["refresh"]))
        source.write_bytes(raw)
        pin = sha256(raw).hexdigest()
        target = fixture.root / "store"
        stored = FlowStore(target).save_history(source, pin, fixture.analysis)
        self.args = target, stored, pin, fixture.analysis

    def test_verified_relations_and_missing_scope(self):
        record = join_canonical_history(*self.args, **self.options)
        self.assertEqual(record, join_history(*self.args, **self.options))
        row, = record["evidence"]["relations"]
        self.assertEqual("match", row["deployment"]["status"])
        self.assertEqual(1, row["assets"]["count"])
        row, = join_canonical_history(*self.args)["evidence"]["relations"]
        self.assertEqual("unknown", row["deployment"]["status"])
        self.assertEqual("unknown", row["assets"]["status"])

    def test_same_sample_different_provenance(self):
        path, _, pin, parent = self.args
        original = path.read_bytes()
        for field in ("logSha256", "sourceSha256"):
            with self.subTest(field=field):
                record = json.loads(original)
                record["evidence"]["refresh"]["collection"][field] = "8" * 64
                raw = compact(record)
                path.write_bytes(raw)
                args = path, sha256(raw).hexdigest(), pin, parent
                row, = join_history(*args, **self.options)["evidence"]["relations"]
                self.assertEqual("match", row["deployment"]["status"])
                with patch("jjamtong.tools.evidence_web.flow_join._relations") as link:
                    with self.assertRaises(ValueError):
                        join_canonical_history(*args, **self.options)
                    link.assert_not_called()

    def test_legacy_encoding_requires_trusted_store(self):
        self.assertEqual("recorded", join_history(*self.legacy)["evidence"]["origin"])
        with self.assertRaises(ValueError):
            join_canonical_history(*self.legacy)
