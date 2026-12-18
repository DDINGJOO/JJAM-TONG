from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_store import FlowStore


class RecoveryReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.keys = ["1" * 64, "2" * 64, "3" * 64]
        self.rows = [dict(traceSha256=key, startUnixNano=str(i), endUnixNano=str(i+1),
                          spanCount=i) for i, key in enumerate(self.keys, 1)]
        build = "a" * 64
        data = dict(status="matched", buildSha256=build, sourceSha256="b"*64,
                    logSha256="c"*64, traces=self.rows, matchedSpans=6,
                    mismatchedSpans=0, conflictingSpans=0, rejectedBatches=0)
        source = root / "input"
        source.write_text(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                          previous=None, evidence=data)))
        collection = sha256(source.read_bytes()).hexdigest()
        self.path = root / "restored"
        store = FlowStore(self.path).save(source, collection)
        self.pins = dict(storeSha256=store, collectionSha256=collection, buildSha256=build)
        self.policy = dict(**self.pins, revision="rev1", allowed=self.keys, deleted=[])
        self.good = self.path.read_bytes()

    def read(self, policy, revision="rev1"):
        return FlowStore(self.path).release_recovery(
            *self.pins.values(), current_revision=revision, policy=policy)

    def test_current_deletion_and_revocation_hide_every_other_field(self):
        self.assertEqual(self.read(self.policy), dict(status="released", traces=self.rows))
        fresh = dict(self.policy, revision="rev2", allowed=self.keys[:2], deleted=self.keys[:1])
        self.assertEqual(self.read(self.policy, "rev2"), dict(status="restricted"))
        self.assertEqual(self.read(fresh, "rev2"), dict(status="released", traces=self.rows[1:2]))
        for policy in (dict(fresh, allowed=[]), dict(fresh, deleted=self.keys)):
            self.assertEqual(self.read(policy, "rev2"), dict(status="released", traces=[]))
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_unknown_or_mismatched_policy(self):
        for policy in [None, {}, dict(self.policy, deleted=None), dict(self.policy, allowed="*"),
                       dict(self.policy, deleted=[None]), dict(self.policy, obsolete=True),
                       *[dict(self.policy, **{key:"f"*64}) for key in self.pins]]:
            self.assertEqual(self.read(policy), dict(status="restricted"))
        self.assertEqual(self.read(self.policy, None), dict(status="restricted"))
        self.pins["buildSha256"] = "f"*64
        self.assertEqual(self.read(dict(self.policy, **self.pins)),
                         dict(status="unavailable", reason="different_build"))
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_corrupt_copy_and_retry(self):
        self.path.write_bytes(b"broken")
        self.assertEqual(self.read(self.policy), dict(status="unavailable", reason="digest_mismatch"))
        self.path.write_bytes(self.good)
        self.path.chmod(0o644)
        self.assertEqual(self.read(self.policy), dict(status="unavailable", reason="restricted"))
        self.path.chmod(0o600)
        self.assertEqual(self.read(dict(self.policy, deleted=self.keys[1:])),
                         dict(status="released", traces=self.rows[:1]))
        self.assertEqual(self.path.read_bytes(), self.good)
