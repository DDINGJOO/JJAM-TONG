"""Synthetic pair reopens isolate unrelated timestamp errors."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecurityPairScopeTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("north", "test", "ledger")
        self.target = dict(source="alpha", reference="r1", occurredAt=3, knownAt=4)
        self.grant = dict(original=True, current=True, mapped=True,
                          references={("alpha", "r1")})

    def reopen(self, *origins):
        events = [dict(scope=self.scope, origin=origin) for origin in origins]
        return query_security_events(events, {self.scope: self.grant}, self.scope,
                                     2, 5, 6, coverage="complete",
                                     source="alpha", reference="r1")

    def test_either_valid_difference_excludes_invalid_times(self):
        unrelated = [dict(source="beta", reference="r1"),
                     dict(source="alpha", reference="r2"),
                     dict(source="beta"), dict(reference="r2")]
        self.assertEqual(self.reopen(*unrelated, self.target),
                         dict(status="complete", events=[self.target], count=1))
        self.assertEqual(self.reopen(*unrelated),
                         dict(status="complete", events=[], count=0))

    def test_target_and_uncertain_identity_keep_errors(self):
        for origin in (dict(self.target, knownAt=2), dict(source=" ", reference="r1"),
                       dict(source="alpha", reference=7), {}):
            with self.subTest(origin=origin):
                self.assertEqual(self.reopen(self.target, origin),
                                 dict(status="partial", reason="invalid_origin"))

    def test_revoked_pair_stays_restricted_even_for_empty_result(self):
        self.grant["references"] = {("beta", "r1"), ("alpha", "r2")}
        self.assertEqual(self.reopen(dict(source="beta")), dict(status="restricted"))
