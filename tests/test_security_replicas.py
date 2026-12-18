"""Synthetic replicas in a single authorized snapshot."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityReplicasTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("east", "test", "billing")
        self.origin = {"source": "audit", "reference": "r",
                       "occurredAt": 3, "knownAt": 5}
        self.grant = {"original": True, "current": True, "mapped": True,
                      "references": {("audit", "r"), ("stream", "r")}}

    def read(self, *origins, **options):
        events = [{"scope": self.scope, "origin": origin, "receiver": index}
                  for index, origin in enumerate(origins)]
        return query_security_events(events, {self.scope: self.grant}, self.scope,
                                     2, 8, 9, coverage="complete", **options)

    def test_only_identical_originals_collapse_on_request(self):
        copy = dict(self.origin, payload="ignored")
        other = dict(self.origin, source="stream")
        self.assertEqual(self.read(self.origin, copy)["count"], 2)
        self.assertEqual(self.read(self.origin, copy, other, deduplicate=True),
                         {"status": "complete", "events": [self.origin, other], "count": 2})
        self.grant["references"] = {"r"}
        self.assertEqual(self.read(self.origin, other, deduplicate=True),
                         {"status": "partial", "reason": "ambiguous_source"})

    def test_conflicts_respect_cutoff_and_later_denial(self):
        denied = dict(self.origin, source="private")
        for changed in (dict(self.origin, occurredAt=4), dict(self.origin, knownAt=6)):
            self.assertEqual(self.read(self.origin, changed, deduplicate=True),
                             {"status": "partial", "reason": "replica_conflict"})
            self.assertEqual(self.read(self.origin, changed, denied, deduplicate=True),
                             {"status": "restricted"})
        future = dict(self.origin, knownAt=10)
        self.assertEqual(self.read(self.origin, future, deduplicate=True), self.read(self.origin))
