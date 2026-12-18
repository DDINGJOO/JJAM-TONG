from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_segment_asset_contacts import contact_sample
from jjamtong.tools.evidence_web.flow_join import (
    SyntheticAssetEvent, query_peer_segment_asset_contacts, query_peer_segment_asset_events,
)


def asset_event_sample(evidence=None, before=False):
    if evidence is None:
        data, kw = contact_sample(before=before)
        contacts = query_peer_segment_asset_contacts(data, **kw)
    else:
        prior = dict(evidence, parallel={"pm_core_peer_segment_request_assets": evidence["requestAssets"]})
        data, kw = contact_sample(prior, before)
        contacts = evidence["parallel"]["pm_core_peer_segment_asset_contacts"]["before" if before else "synthetic"]
    run, claim = kw["owner_claims"][0]
    event = SyntheticAssetEvent(run, claim.resource, "sample-feed", "old" if before else "new",
                                claim.valid_from, claim.valid_until, 12)
    grants = {(run, kw["selected_asset"]["assetSha256"]): {(event.source, event.reference)}}
    return data, dict(kw, contacts_page=contacts, asset_events=(event,), event_grants=grants,
                      event_coverage="complete")


def asset_event_results(evidence):
    data, kw = asset_event_sample(evidence)
    previous, old = asset_event_sample(evidence, True)
    event, = kw["asset_events"]

    def query(**changes):
        return query_peer_segment_asset_events(data, **dict(kw, **changes))

    return dict(actual=query_peer_segment_asset_events(data),
                before=query_peer_segment_asset_events(previous, **old), synthetic=query(),
                empty=query(asset_events=()), gap=query(event_coverage="unknown"),
                late=query(asset_events=(replace(event, known_at=13),)),
                generation=query(asset_events=(replace(event, execution=replace(
                    event.execution, resource=("kubernetes", "west", "prior"))),)),
                access=query(event_grants={}))


class AssetEventTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = asset_event_sample()
        self.event, = self.kw["asset_events"]

    def query(self, **changes):
        return query_peer_segment_asset_events(self.data, **dict(self.kw, **changes))

    def test_replacement(self):
        results = asset_event_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        for key, ref, start, end in (("before", b"old", 7, 9), ("synthetic", b"new", 9, 11)):
            row = results[key]
            self.assertEqual(("complete", 1, "unknown", "unknown", "unknown"),
                             tuple(row[k] for k in ("status", "count", "usage", "propagation", "causation")))
            self.assertEqual([dict(sourceSha256=sha256(b"sample-feed").hexdigest(),
                                   referenceSha256=sha256(ref).hexdigest(), validFrom=start,
                                   validUntil=end, knownAt=12)], row["references"])
        for key in ("empty", "late", "generation"):
            self.assertEqual(("empty", []), (results[key]["status"], results[key]["references"]))
        self.assertEqual("partial", results["gap"]["status"])

    def test_boundaries(self):
        for change in (dict(build="f"*64), dict(deployment="another"), dict(service="other"),
                       dict(organization="other"), dict(environment="other")):
            event = replace(self.event, execution=replace(self.event.execution, **change))
            self.assertEqual("empty", self.query(asset_events=(event,))["status"])
        for change in (dict(valid_from=7, valid_until=9), dict(valid_from=10),
                       dict(asset=("west", "cache", "previous"))):
            event = replace(self.event, **change)
            self.assertEqual("empty", self.query(asset_events=(event,))["status"])
        self.assertEqual("partial", self.query(asset_events=(replace(self.event, known_at=8),))["status"])
        conflicting = replace(self.event, known_at=11)
        self.assertEqual("conflicting_event", self.query(asset_events=(self.event, conflicting))["reason"])

    def test_replay_and_access(self):
        for changes in (dict(event_grants={}), dict(segment_grants=set()), dict(owner_grants=set()),
                        dict(asset_events=(replace(self.event, source="another"),))):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**changes))
        for key, change in (("contacts_page", dict(knownAt=12.0)), ("assets_page", dict(count=3)),
                            ("selected_asset", dict(validFrom=10)), ("selected_request", dict(occurredAt=8))):
            row = self.query(**{key: dict(self.kw[key], **change)})
            self.assertEqual("unknown", row["status"])
            self.assertNotIn("references", row)
