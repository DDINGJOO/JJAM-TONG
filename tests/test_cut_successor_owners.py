from dataclasses import replace
import unittest

from tests.test_cut_consumer_successor import digest, successor_inputs
from jjamtong.tools.evidence_web.flow_join import query_cut_consumer_successor, query_cut_successor_owners


def owner_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_consumer_recovery": evidence["componentDependencyCutConsumerRecovery"]})
    data, kw = successor_inputs(previous)
    page = (query_cut_consumer_successor(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_consumer_successor"]["converging"])
    use, = kw["successor_uses"]
    run, binding = use.link.execution, page["successor"]
    claim = replace(use.claim, owner="current-team", source="asset-register", valid_from=14,
                    valid_until=15, collected_at=15)
    grant = run, binding["assetSha256"], binding["generationSha256"]
    return data, dict(kw, successor_page=page, successor_owner_coverage="complete",
                      successor_owner_grants={grant}, successor_owners=[(run, use.generation, claim)])


def successor_owners_sample(evidence=None):
    data, kw = owner_inputs(evidence)
    (run, generation, claim), = kw["successor_owners"]
    prior = kw["retired_use"]
    old = (prior.link.execution, prior.generation, replace(prior.claim, owner="retired-team"))

    def query(**patch):
        return query_cut_successor_owners(data, **dict(kw, **patch))

    def owners(**patch):
        return [(run, generation, replace(claim, **patch))]

    return dict(actual=query_cut_successor_owners(data), converging=query(successor_owners=[old] + owners()),
                retired=query(successor_owners=[old]), empty=query(successor_owners=[]),
                expired=query(successor_owners=owners(valid_from=12, valid_until=14)),
                late=query(successor_owners=owners(collected_at=16)),
                conflict=query(successor_owners=owners() + owners(owner="another-team")),
                restricted=query(successor_owner_grants=set()), mismatch=query(successor_page={}),
                gap=query(successor_owner_coverage="partial"))


class SuccessorOwnerTest(unittest.TestCase):
    def test_owner_at_request(self):
        results = successor_owners_sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual(("reported", "unknown", "unknown"),
                         (page["status"], page["actualOwnership"], page["serviceTeam"]))
        self.assertEqual((14, 14, 15), (page["successor"]["validFrom"], page["firstRequest"]["occurredAt"],
                                        page["knownAt"]))
        self.assertEqual(digest("new-14"), page["firstRequest"]["referenceSha256"])
        self.assertEqual([dict(ownerSha256=digest("current-team"), sourceSha256=digest("asset-register"),
                               validFrom=14, validUntil=15, collectedAt=15, kind="observed")], page["assetOwners"])
        for key, status in (("retired", "partial"), ("empty", "partial"), ("expired", "partial"),
                            ("late", "partial"), ("conflict", "conflict"), ("restricted", "restricted"),
                            ("mismatch", "unknown"), ("gap", "partial")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("assetOwners", results[key])
        self.assertEqual("late_contact", results["late"]["reason"])

    def test_scope_and_replay(self):
        data, kw = owner_inputs()
        (run, generation, claim), = kw["successor_owners"]

        def query(**patch):
            return query_cut_successor_owners(data, **dict(kw, **patch))

        for field in ("organization", "environment", "deployment", "build"):
            row = (replace(run, **{field: "other"}), generation, claim)
            self.assertEqual("partial", query(successor_owners=[row])["status"])
        for patch in (dict(organization="other"), dict(environment="other"), dict(valid_from=15, valid_until=18),
                      dict(resource=("other", "asset", "id"))):
            self.assertEqual("partial", query(successor_owners=[(run, generation, replace(claim, **patch))])["status"])
        self.assertEqual("partial", query(successor_owners=[(run, "old", claim)])["status"])
        for key in ("validFrom", "generationSha256", "buildIdentitySha256", "deploymentSha256"):
            page = kw["successor_page"]
            altered = dict(page, successor=dict(page["successor"], **{key: None}))
            self.assertEqual("unverified_successor", query(successor_page=altered)["reason"])
        self.assertEqual("restricted", query(successor_grants=set())["status"])
        for requests in ([], kw["successor_requests"][:1]):
            updated = dict(kw, successor_requests=requests)
            for key in ("successor_owners", "successor_owner_grants", "successor_owner_coverage", "successor_page"):
                updated.pop(key)
            page = query_cut_consumer_successor(data, **updated)
            self.assertEqual("empty", query(successor_requests=requests, successor_page=page)["status"])
