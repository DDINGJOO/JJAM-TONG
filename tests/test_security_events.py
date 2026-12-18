"""Synthetic connector replacement and current permission checks."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityEventsTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("north", "qa", "ledger")
        self.ref = "archive/sample"
        self.origin = {"source": "archive", "reference": self.ref,
                       "occurredAt": 10, "knownAt": 14}
        self.event = {"scope": self.scope, "origin": dict(self.origin, body="hidden")}
        self.replica = dict(self.event, source="next", reference="next/copy",
                            knownAt=25, contact="hidden", token="hidden")
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {self.ref}}

    def read(self, *events, known_at=15, coverage="complete", reference=None):
        return query_security_events(events, {self.scope: self.grant}, self.scope,
                                     10, 12, known_at, coverage=coverage,
                                     reference=reference)

    def test_replacement_preserves_original_projection_and_cutoff(self):
        for event in (self.event, self.replica):
            self.assertEqual(self.read(event, known_at=14),
                             {"status": "complete", "count": 1, "events": [self.origin]})
            self.assertEqual(self.read(event, known_at=13), self.read())

    def test_scope_and_exclusive_end(self):
        for field in self.scope._fields:
            other = self.scope._replace(**{field: "elsewhere"})
            self.assertEqual(self.read(self.replica, dict(self.event, scope=other)),
                             self.read(self.replica))
        outside = dict(self.event, origin=dict(self.origin, occurredAt=12))
        self.assertEqual(self.read(outside), {"status": "complete", "events": [], "count": 0})

    def test_incomplete_inputs_never_report_zero(self):
        for coverage, reason in (("unknown", "gap"), ("delayed", "delayed"),
                                 ("timeout", "timeout")):
            self.assertEqual(self.read(coverage=coverage),
                             {"status": "partial", "reason": reason})
        self.assertEqual(self.read(dict(self.replica, origin={})),
                         {"status": "partial", "reason": "invalid_origin"})

    def test_default_permissions_do_not_replace_mapping_or_prior_access(self):
        del self.grant["mapped"]
        self.assertEqual(self.read(self.replica), {"status": "mapping_unknown"})
        self.grant.update(mapped=True, original=False)
        self.assertEqual(self.read(self.replica), {"status": "restricted"})

    def test_reopen_after_revocation_discloses_nothing(self):
        self.assertEqual(self.read(self.replica, reference=self.ref)["events"], [self.origin])
        self.grant["references"].clear()
        self.assertEqual(self.read(self.replica, reference=self.ref), {"status": "restricted"})
        self.assertEqual(self.read(self.replica), {"status": "restricted"})
        self.grant.update(current=False)
        self.assertEqual(self.read(), {"status": "restricted"})
