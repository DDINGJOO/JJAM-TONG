"""Field grants on synthetic security event lookups."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityProjectionTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("east", "dev", "search")
        self.pair = dict(source="vault", reference="r1")
        self.origin = dict(self.pair, occurredAt=2, knownAt=4)
        self.events = [dict(scope=self.scope, origin=dict(self.origin, body="hidden"))]
        self.grant = dict(original=True, current=True, mapped=True,
                          references={("vault", "r1")})

    def read(self, **query):
        return query_security_events(self.events, {self.scope: self.grant}, self.scope,
                                     1, 5, 4, coverage="complete", **query)

    def test_reopen_applies_current_fields_and_revocation(self):
        self.assertEqual(self.read()["events"], [self.origin])
        self.grant["fields"] = set(self.pair)
        self.assertEqual(self.read()["events"], [self.pair])
        self.grant["fields"] = frozenset({"knownAt"})
        self.assertEqual(self.read(**self.pair),
                         dict(status="complete", count=1, events=[{"knownAt": 4}]))
        self.grant["current"] = False
        self.assertEqual(self.read(**self.pair), dict(status="restricted"))

    def test_invalid_fields_restrict_even_empty_windows(self):
        for fields in (set(), None, "source", ["reference"], {"source", "body"}):
            with self.subTest(fields=fields):
                self.grant["fields"] = fields
                self.assertEqual(self.read(**self.pair), dict(status="restricted"))
                self.assertEqual(self.read(), dict(status="restricted"))
        self.events.clear()
        self.grant["fields"] = set()
        self.assertEqual(self.read(), dict(status="restricted"))
