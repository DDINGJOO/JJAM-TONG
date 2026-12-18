"""Synthetic handoff of a shared asset and a late report."""
import unittest

from jjamtong.tools.evidence_web.agent_evidence import incident_brief


class IncidentBriefTest(unittest.TestCase):
    def setUp(self):
        scope = dict(organization="paper", environment="west", resource=["pool", "disk", "4"])

        def candidate(name, owner):
            link = dict(validFrom=1, validUntil=12, collectedAt=4, kind="observed",
                        assetOwner=owner, source="catalog")
            return dict(service=name, deployment="v3", evidence=[link], serviceOwnerStatus="unknown")

        self.asset = dict(scope, status="candidates", validAt=6, knownAt=5,
                          candidates=[candidate("mail", "eng"), candidate("news", "ops")],
                          assetOwners=["eng", "ops"], ownerConflict=True)
        self.event = dict(reference="evt-9", occurredAt=4, knownAt=7, occurredPhase="before",
                          knownPhase="after", delaySeconds=3, source="synthetic", payload="omit")
        self.timeline = dict(scope, service="news", deployment="v3", deployedAt=6,
                             start=2, end=9, knownAt=8, status="complete", events=[self.event], count=1)

    def read(self, **changes):
        return incident_brief(self.asset, dict(self.timeline, **changes),
                              origin="synthetic", environment="west")

    def test_selected_candidate_and_late_reference(self):
        result = self.read()
        self.assertEqual(result["selectedImpact"], "A2")
        self.assertTrue(result["ownerConflict"])
        self.assertEqual(result["candidates"][1]["serviceOwnerStatus"], "unknown")
        self.assertEqual(result["events"][0]["reference"], "evt-9")
        self.assertEqual(result["events"][0]["delaySeconds"], 3)
        self.assertNotIn("omit", str(result))
        self.assertEqual(result["cause"], "unknown")
        self.assertEqual(self.read(events=[], count=0)["events"], [])

    def test_scope_and_source(self):
        for key, value in dict(environment="east", resource=["other"], organization="z",
                               service="ads", deployment="v4", deployedAt=7).items():
            self.assertEqual(self.read(**{key: value}), {"status": "mismatch"})
        self.assertEqual(incident_brief(self.asset, self.timeline, origin="actual", environment="west"),
                         {"status": "mapping_unknown"})
        self.assertEqual(self.read(status="restricted"), {"status": "restricted"})
        self.assertEqual(self.read(status="partial", reason="gap"), {"status": "partial", "reason": "gap"})

    def test_no_unverified_references(self):
        self.assertEqual(self.read(count=2, events=[self.event] * 2), {"status": "invalid"})
        for change in (dict(delaySeconds=1), dict(knownAt=9), dict(source="unverified"),
                       dict(occurredPhase="after"), dict(knownAt=True)):
            self.assertEqual(self.read(events=[dict(self.event, **change)]), {"status": "invalid"})
        self.asset["candidates"][1]["evidence"][0]["validUntil"] = 6
        self.assertEqual(self.read(), {"status": "invalid"})
