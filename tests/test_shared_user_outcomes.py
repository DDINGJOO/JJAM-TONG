from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_downstream_shared_users import shared_sample
from jjamtong.tools.evidence_web.flow_join import (
    ChangeRequestOutcome, Request, query_downstream_shared_users, query_shared_user_outcomes,
)


def peer_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_downstream_contacts": evidence["componentDownstreamContacts"]})
    data, kw = shared_sample(prior)
    page = (query_downstream_shared_users(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_downstream_shared_users"]["synthetic"])
    peer, = kw["shared_uses"]
    run = peer.link.execution
    failed = ChangeRequestOutcome(run, "write", Request("r", 9, run.resource, "east", 12), "failure")
    ok = ChangeRequestOutcome(run, "read", Request("r", 9, run.resource, "west", 10), "success")
    return data, dict(kw, shared_page=page, selected_peer=page["references"][0], peer_run=run,
                      peer_outcome_coverage="complete", peer_outcomes=[failed, ok, failed],
                      peer_grants={(run, peer.claim.resource, peer.generation)})


def shared_outcome_results(evidence):
    data, kw = peer_sample(evidence)
    failed = kw["peer_outcomes"][0]
    peer = kw["selected_peer"]

    def query(**patch):
        return query_shared_user_outcomes(data, **dict(kw, **patch))

    return dict(actual=query_shared_user_outcomes(data), synthetic=query(),
                empty=query(peer_outcomes=[]), gap=query(peer_outcome_coverage="unknown"),
                late=query(peer_outcomes=[replace(failed, request=replace(failed.request, collected_at=13))]),
                conflict=query(peer_outcomes=[failed, replace(failed, outcome="success")]),
                mismatch=query(selected_peer=dict(peer, assetSourceSha256="0"*64)),
                restricted=query(peer_grants=set()))


class PeerOutcomesTest(unittest.TestCase):
    def test_request_identity(self):
        results = shared_outcome_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 2, 1, 1, 1, "unknown"), tuple(page[k] for k in
                         ("status", "count", "success", "failure", "duplicates", "propagation")))
        self.assertEqual({sha256(b"east").hexdigest(): "failure", sha256(b"west").hexdigest(): "success"},
                         {r["sourceSha256"]: r["outcome"] for r in page["references"]})
        self.assertEqual(("empty", 0), (results["empty"]["status"], results["empty"]["count"]))
        for key, status in (("gap", "partial"), ("late", "partial"), ("mismatch", "unknown"),
                            ("conflict", "conflict"), ("restricted", "restricted")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("references", results[key])
        self.assertEqual("late_peer_outcome", results["late"]["reason"])

    def test_execution_and_cutoff(self):
        data, kw = peer_sample()
        failed = kw["peer_outcomes"][0]

        def query(**patch):
            return query_shared_user_outcomes(data, **dict(kw, **patch))

        others = [replace(failed, execution=replace(failed.execution, **{key: "other"}))
                  for key in ("organization", "environment", "service", "build", "deployment")]
        others.extend(replace(failed, request=replace(failed.request, occurred_at=t)) for t in (8, 10, 11))
        self.assertEqual("empty", query(peer_outcomes=others)["status"])
        self.assertNotIn("references", query(peer_coverage="unknown"))
        self.assertEqual("partial", query(peer_outcomes=None)["status"])
        for key in ("generationSha256", "knownAt"):
            self.assertEqual("unknown", query(shared_page=dict(kw["shared_page"], **{key: "x"}))["status"])
        self.assertEqual("restricted", query(shared_grants=set())["status"])
        self.assertEqual("unknown", query(peer_run=others[0].execution)["status"])
        self.assertEqual("partial", query(peer_outcomes=[replace(failed, outcome="")])["status"])
