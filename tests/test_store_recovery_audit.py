from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.flow_store import FlowStore


class RecoveryAuditTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.path = root / "restored"
        self.ref = "01234567-1234-4abc-8def-0123456789ab"
        self.revision = "private/policy-v3"
        self.ids = ["1" * 64, "2" * 64]
        rows = [dict(traceSha256=key, startUnixNano="12", endUnixNano="20", spanCount=1)
                for key in self.ids]
        data = dict(status="matched", buildSha256="a"*64, sourceSha256="b"*64,
                    logSha256="c"*64, traces=rows, matchedSpans=2,
                    mismatchedSpans=0, conflictingSpans=0, rejectedBatches=0)
        source = root / "input"
        source.write_text(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                          previous=None, evidence=data)))
        collection = sha256(source.read_bytes()).hexdigest()
        store = FlowStore(self.path).save(source, collection)
        self.pins = dict(storeSha256=store, collectionSha256=collection, buildSha256="a"*64)
        self.policy = dict(**self.pins, revision=self.revision, allowed=self.ids, deleted=[])
        self.good = self.path.read_bytes()

    def audit(self, **changes):
        options = dict(audit_ref=self.ref, at_unix=12, current_revision=self.revision,
                       policy=self.policy)
        options.update(changes)
        return FlowStore(self.path).audit_recovery(*self.pins.values(), **options)

    def test_only_decision_survives_deletion_or_revocation(self):
        expected = dict(decision="released", auditRef=self.ref, atUnix=12,
                        revisionSha256=sha256(self.revision.encode()).hexdigest())
        for policy in (self.policy, dict(self.policy, deleted=self.ids),
                       dict(self.policy, allowed=[]), dict(self.policy, allowed=self.ids[:1])):
            self.assertEqual(self.audit(policy=policy), expected)
        for policy in (None, dict(self.policy, revision="old"), dict(self.policy, deleted=None)):
            self.assertEqual(self.audit(policy=policy), dict(expected, decision="restricted"))
        self.assertEqual(self.audit(current_revision=None),
                         dict(expected, decision="restricted", revisionSha256=None))
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_corrupt_copy_then_restore(self):
        self.path.write_bytes(b"broken")
        failed = self.audit()
        self.assertEqual(failed["decision"], "unavailable")
        self.path.write_bytes(self.good)
        ref = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
        self.assertEqual(self.audit(audit_ref=ref, at_unix=13),
                         dict(failed, auditRef=ref, atUnix=13, decision="released"))
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_invalid_audit_metadata(self):
        for value in (self.ids[0], str(self.path), self.ref + "\n", None):
            with self.assertRaises(ValueError):
                self.audit(audit_ref=value)
        for value in (True, -1, 1.2, 2**70):
            with self.assertRaises(ValueError):
                self.audit(at_unix=value)
