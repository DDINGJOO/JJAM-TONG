from copy import deepcopy
import unittest

from jjamtong.tools.evidence_web.flow_store import reconcile_recovery_audit


class AuditReconcileTest(unittest.TestCase):
    def setUp(self):
        self.refs = ["%08d-0000-4000-8000-000000000000" % n for n in range(4)]
        self.rows = [dict(auditRef=ref, atUnix=i, revisionSha256="f" * 64, decision=decision)
                     for i, (ref, decision) in enumerate(zip(
                         self.refs, ["unavailable", "released", "restricted", "released"]))]
        self.targets = self.refs[:3]

    def compare(self, received, **changes):
        args = dict(audits=self.rows, targets=self.targets, allowed_refs=self.targets)
        args.update(changes)
        return reconcile_recovery_audit(received=received, **args)

    def test_retry_only_missing_without_mutation(self):
        original = deepcopy(self.rows)
        a, b, c, other = deepcopy(self.rows)
        receipts = [b, other, a]
        self.assertEqual(self.compare(receipts),
                         dict(status="partial", missing=self.refs[2:3], duplicate=[], conflict=[]))
        self.assertEqual(self.compare(receipts + [c]),
                         dict(status="matched", missing=[], duplicate=[], conflict=[]))
        self.assertEqual(self.rows, original)
        self.assertEqual(receipts, [original[1], original[3], original[0]])

    def test_duplicate_and_disagreement_are_independent(self):
        a, b, c, other = self.rows
        for change in [dict(decision="released"), dict(revisionSha256="a"*64), dict(atUnix=77)]:
            result = self.compare([b, b, a, dict(a, **change), other])
            self.assertEqual(result, dict(status="partial", missing=self.refs[2:3],
                                          duplicate=self.refs[:2], conflict=self.refs[:1]))

    def test_incomplete_or_invalid_sources_do_not_confirm_delivery(self):
        self.assertEqual(self.compare([])["missing"], self.targets)
        for rows in [None, self.rows + [dict(self.rows[0], trace="private")],
                     [dict(self.rows[0], atUnix=False)], [dict(self.rows[1], revisionSha256=None)]]:
            self.assertEqual(self.compare(rows), dict(status="unknown"))
        for changes in [dict(audits=self.rows[1:]), dict(audits=self.rows * 2),
                        dict(targets=[]), dict(targets=self.targets * 2)]:
            self.assertEqual(self.compare(self.rows, **changes), dict(status="unknown"))

    def test_revocation_hides_all_selected_references(self):
        for allowed in [None, [], self.targets[1:]]:
            self.assertEqual(self.compare([], allowed_refs=allowed), dict(status="restricted"))
