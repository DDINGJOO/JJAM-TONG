from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_shared_user_outcomes import peer_sample
from jjamtong.tools.evidence_web.flow_join import (
    SharedAssetEvent, query_shared_failure_events, query_shared_user_outcomes,
)


def shared_event_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_downstream_shared_users": evidence["componentDownstreamSharedUsers"]})
    data, kw = peer_sample(prior)
    page = (query_shared_user_outcomes(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_shared_user_outcomes"]["synthetic"])
    failure = next(row for row in page["references"] if row["outcome"] == "failure")
    run, use = kw["peer_run"], kw["selected_use"]
    event = SharedAssetEvent(run, use.claim.resource, "monitor", "case-A", 9, 10, 12, use.generation)
    grants = {(run, event.asset, event.generation): {(event.source, event.reference)}}
    return data, dict(kw, peer_outcomes_page=page, selected_peer_failure=failure,
                      shared_events=[event, event], shared_event_coverage="complete",
                      shared_event_grants=grants)


def shared_failure_event_results(evidence):
    data, kw = shared_event_sample(evidence)
    event = kw["shared_events"][0]

    def query(**patch):
        return query_shared_failure_events(data, **dict(kw, **patch))

    return dict(actual=query_shared_failure_events(data), synthetic=query(),
                empty=query(shared_events=[replace(event, valid_from=8, valid_until=9)]),
                gap=query(shared_event_coverage="unknown"),
                late=query(shared_events=[replace(event, known_at=13)]),
                conflict=query(shared_events=[event, replace(event, valid_until=11)]),
                restricted=query(shared_event_grants={}),
                mismatch=query(selected_peer_failure=dict(kw["selected_peer_failure"], sourceSha256="0"*64)))


class SharedFailureEventsTest(unittest.TestCase):
    def test_overlap_and_unknowns(self):
        results = shared_failure_event_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 1, "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "causation", "propagation")))
        self.assertEqual([dict(sourceSha256=sha256(b"monitor").hexdigest(),
                               referenceSha256=sha256(b"case-A").hexdigest(),
                               validFrom=9, validUntil=10, knownAt=12)], page["references"])
        self.assertEqual(("empty", 0), (results["empty"]["status"], results["empty"]["count"]))
        self.assertEqual("late_shared_event", results["late"]["reason"])
        for key, status in (("gap", "partial"), ("late", "partial"), ("conflict", "conflict"),
                            ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("references", results[key])

    def test_replay_and_event_scope(self):
        data, kw = shared_event_sample()
        event = kw["shared_events"][0]
        page = kw["peer_outcomes_page"]

        def query(**patch):
            return query_shared_failure_events(data, **dict(kw, **patch))

        self.assertEqual("unverified_failure", query(outcomes_page=None)["reason"])
        self.assertEqual("unverified_peer_failure", query(peer_outcomes_page=None)["reason"])
        others = [replace(event, execution=replace(event.execution, **{key: "other"}))
                  for key in ("organization", "environment", "deployment", "build", "service")]
        others.extend([replace(event, generation="first"), replace(event, asset=("vm", "other", "a")),
                       replace(event, valid_from=10, valid_until=11)])
        self.assertEqual("empty", query(shared_events=others)["status"])
        success = next(r for r in page["references"] if r["outcome"] == "success")
        self.assertEqual("unknown", query(selected_peer_failure=success)["status"])
        for patch in (dict(generationSha256="0"*64),
                      dict(selectedPeer=dict(page["selectedPeer"], assetSourceSha256="0"*64))):
            self.assertEqual("unknown", query(peer_outcomes_page=dict(page, **patch))["status"])
        self.assertEqual("restricted", query(peer_grants=set())["status"])
        self.assertEqual("restricted", query(shared_events=[event, replace(event, source="other")])["status"])
        self.assertEqual("partial", query(shared_events=[replace(event, generation="")])["status"])
        self.assertEqual("partial", query(shared_events=[replace(event, known_at=True)])["status"])
        self.assertNotIn("references", query(peer_coverage="unknown"))
