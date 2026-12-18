from copy import deepcopy
import unittest

from jjamtong.tools.evidence_web.flow_store import prepare_audit_redelivery, reconcile_recovery_audit


class AuditRedeliveryTest(unittest.TestCase):
    def setUp(self):
        self.refs = ["abcde%03d-0000-4abc-8def-111111111111" % n for n in range(5)]
        self.rows = [dict(auditRef=ref, atUnix=100 + i, revisionSha256="a" * 64,
                          decision="released") for i, ref in enumerate(self.refs)]
        self.rows[1].update(decision="restricted", revisionSha256=None)
        self.previous = reconcile_recovery_audit(
            self.rows, self.refs[::-1], [dict(self.rows[4], decision="unavailable")],
            allowed_refs=self.refs)

    def prepare(self, received, **changes):
        args = dict(previous=self.previous, audits=self.rows, allowed_refs=self.refs[:4])
        args.update(changes)
        return prepare_audit_redelivery(received=received, **args)

    def test_only_still_missing_in_target_order(self):
        a, b, c, d, other = self.rows
        receipts = [c, c, dict(a, atUnix=4)]
        snapshot = deepcopy((self.previous, self.rows, receipts))
        result = self.prepare(receipts)
        self.assertEqual(result, dict(status="partial", records=[d, b],
                                      duplicate=[c["auditRef"]], conflict=[a["auditRef"]]))
        result["records"][0]["atUnix"] = 0
        self.assertEqual((self.previous, self.rows, receipts), snapshot)
        self.assertEqual(self.prepare([a, c])["records"], [d, b])
        self.assertEqual(self.prepare([a, b, c, d]),
                         dict(status="matched", records=[], duplicate=[], conflict=[]))

    def test_retry_needs_fresh_inputs_and_preserves_original(self):
        a = self.rows[0]
        original = deepcopy(self.rows)
        for source in [None, self.rows[1:], self.rows + [a],
                       self.rows + [dict(a, atUnix=22)], [dict(a, raw="hidden"), *self.rows[1:]]]:
            self.assertEqual(self.prepare([], audits=source), {"status": "unknown"})
        self.assertEqual(self.prepare(None), {"status": "unknown"})
        self.assertEqual(self.prepare([]), dict(status="ready", records=self.rows[3::-1],
                                                duplicate=[], conflict=[]))
        self.assertEqual(self.rows, original)

    def test_revoked_access_and_inconsistent_selection(self):
        for allowed in [None, [], self.refs[1:]]:
            self.assertEqual(self.prepare([], allowed_refs=allowed), {"status": "restricted"})
        for prior in [None, {"status": "unknown"}, dict(self.previous, status="matched"),
                      dict(self.previous, missing=self.refs),
                      dict(self.previous, missing=[self.refs[0]] * 2)]:
            self.assertEqual(self.prepare([], previous=prior), {"status": "unknown"})
        self.assertEqual(self.prepare([], previous=dict(self.previous, missing=[])),
                         dict(status="no_targets", records=[]))
