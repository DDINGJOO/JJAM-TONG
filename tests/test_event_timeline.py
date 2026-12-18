import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_event_timeline


class EventTimelineTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("tenant", "west", "mail")
        self.asset = ("site", "cache", "node/3")
        self.grant = dict(original=True, current=True, mapped=True,
                          references={("audit", ref) for ref in ("early", "now", "late")})
        self.impact = dict(status="candidates", organization="tenant", environment="west",
                           resource=list(self.asset), validAt=20, knownAt=19,
                           candidates=[dict(service="mail", deployment="d2", evidence=[
                               dict(source="catalog", validFrom=1, validUntil=40, collectedAt=19)])])
        self.args = dict(impact=self.impact, scope=self.scope, permissions={self.scope: self.grant},
                         resource=self.asset, deployment="d2", deployed_at=20,
                         start=15, end=25, known_at=27, coverage="complete")

    def event(self, ref, at, known, **changes):
        row = dict(scope=self.scope, resource=self.asset, origin=dict(
            source="audit", reference=ref, occurredAt=at, knownAt=known, body="omit"))
        row.update(changes)
        return row

    def query(self, events, **changes):
        return query_event_timeline(events=events, **dict(self.args, **changes))

    def test_order_and_cutoffs(self):
        early = self.event("early", 15, 27)
        out = self.query([self.event("late", 22, 23), early, self.event("now", 20, 20),
                          early, self.event("outside", 25, 25), self.event("future", 24, 28)])
        self.assertEqual(out["status"], "complete")
        self.assertEqual([(r["reference"], r["occurredPhase"], r["knownPhase"], r["delaySeconds"])
                          for r in out["events"]], [("early", "before", "after", 12),
                                                    ("now", "at", "at", 0),
                                                    ("late", "after", "after", 1)])
        self.assertNotIn("body", out["events"][0])
        self.assertEqual(self.query([early, self.event("early", 16, 27)])["reason"],
                         "replica_conflict")

    def test_shared_asset_and_missing_mapping(self):
        other = self.scope._replace(service="feed")
        self.impact["candidates"].append(dict(service="feed", deployment="d3", evidence=[{}]))
        for changes in (dict(deployment="d3"), dict(resource=("site", "cache", "other")),
                        dict(deployed_at=21), dict(impact=dict(self.impact, knownAt=28)),
                        dict(impact={"status": "unknown"})):
            self.assertEqual(self.query([], **changes), {"status": "mapping_unknown"})
        stale = dict(self.impact, knownAt=18)
        self.assertEqual(self.query([], impact=stale), {"status": "mapping_unknown"})
        out = self.query([self.event("x", 20, 20, scope=other),
                          self.event("x", 20, 20, scope=self.scope._replace(environment="east")),
                          self.event("x", 20, 20, resource=["site", "disk", "node/3"])])
        self.assertEqual((out["status"], out["events"]), ("complete", []))
        self.assertEqual(self.query([self.event("early", 20, 20, resource=None)])["status"],
                         "partial")

    def test_missing_asset_only_affects_visible_events(self):
        visible = self.event("now", 20, 20)
        expected = self.query([visible])
        for at, known in ((14, 15), (25, 25), (24, 28)):
            with self.subTest(at=at, known=known):
                outside = self.event("early", at, known, resource=None)
                self.assertEqual(self.query([outside, visible]), expected)
        missing = self.event("early", 19, 21, resource=None)
        denied = self.event("private", 19, 21, resource=None)
        self.assertEqual(self.query([visible, missing]),
                         {"status": "partial", "reason": "missing_asset"})
        for rows in ([visible, denied], [missing, denied], [denied, missing]):
            self.assertEqual(self.query(rows), {"status": "restricted"})

    def test_access_and_coverage(self):
        row = self.event("early", 19, 22)
        self.assertEqual(self.query([row], coverage="unknown"), {"status": "partial", "reason": "gap"})
        for change in (dict(current=False), dict(original=False), dict(references=set()),
                       dict(fields={"knownAt"})):
            grant = dict(self.grant, **change)
            self.assertEqual(self.query([row], permissions={self.scope: grant}), {"status": "restricted"})
