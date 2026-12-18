from dataclasses import replace
import unittest

from tests.test_cut_successor_handoff import digest, handoff_inputs
from jjamtong.tools.evidence_web.flow_join import query_cut_successor_handoff, query_cut_successor_owner_change


def owner_change_inputs(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_cut_successor_teams": evidence["componentDependencyCutSuccessorTeams"]})
    data, kw = handoff_inputs(previous)
    page = (query_cut_successor_handoff(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_successor_handoff"]["converging"])
    use = kw["retired_use"]
    run, binding = use.link.execution, page["retired"]
    claim = replace(use.claim, owner="former-owner", source="previous-ledger", valid_from=12,
                    valid_until=14, collected_at=15)
    grant = run, binding["assetSha256"], binding["generationSha256"]
    return data, dict(kw, successor_handoff_page=page, retired_owner_coverage="complete",
                      retired_owner_grants={grant}, retired_owners=[(run, use.generation, claim)])


def successor_owner_change_sample(evidence=None):
    data, kw = owner_change_inputs(evidence)
    (run, generation, claim), = kw["retired_owners"]
    (_, team), = kw["retired_teams"]
    same_team = [(run, replace(team, team="response-team"))]
    same_page = (dict(kw["successor_handoff_page"], retiredTeams=[dict(kw["successor_handoff_page"]["retiredTeams"][0],
                                                            teamSha256=digest("response-team"))],
                      teamComparison="same") if evidence is None else
                 evidence["parallel"]["pm_core_cut_successor_handoff"]["same"])

    def query(**patch):
        return query_cut_successor_owner_change(data, **dict(kw, **patch))

    def rows(**patch):
        return [(run, generation, replace(claim, **patch))]

    same_owner = rows(owner="current-team")
    steady = dict(retired_teams=same_team, successor_handoff_page=same_page)
    return dict(actual=query_cut_successor_owner_change(data), converging=query(),
                teamOnly=query(retired_owners=same_owner), ownerOnly=query(**steady),
                same=query(retired_owners=same_owner, **steady), empty=query(retired_owners=[]),
                gap=query(retired_owner_coverage="partial"), late=query(retired_owners=rows(collected_at=16)),
                expired=query(retired_owners=rows(valid_from=9, valid_until=12)),
                conflict=query(retired_owners=rows() + same_owner), restricted=query(retired_owner_grants=set()),
                successorRestricted=query(successor_owner_grants=set()), mismatch=query(successor_handoff_page={}),
                other=query(retired_owners=rows(environment="elsewhere")))


class OwnerChangeTest(unittest.TestCase):
    def test_independent_changes(self):
        results = successor_owner_change_sample()
        self.assertEqual("missing_scope", results["actual"]["reason"])
        for key, team, owner in (("converging", "changed", "changed"), ("teamOnly", "changed", "same"),
                                 ("ownerOnly", "same", "changed"), ("same", "same", "same")):
            page = results[key]
            self.assertEqual((team, owner), (page["teamComparison"], page["ownerComparison"]))
            self.assertEqual(["unknown"] * 3, [page[k] for k in ("actualOwnership", "causation", "actualHandoff")])
            self.assertEqual(digest("previous-ledger"), page["retiredOwners"][0]["sourceSha256"])
            self.assertEqual(digest("asset-register"), page["successorOwners"][0]["sourceSha256"])
        for key, status in (("empty", "partial"), ("expired", "partial"), ("gap", "partial"),
                            ("late", "partial"), ("conflict", "conflict"), ("other", "partial"),
                            ("restricted", "restricted"), ("successorRestricted", "restricted"),
                            ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertLessEqual(set(results[key]), {"status", "origin", "reason"})

    def test_scope_and_generation(self):
        data, kw = owner_change_inputs()
        (run, generation, claim), = kw["retired_owners"]

        def query(**patch):
            return query_cut_successor_owner_change(data, **dict(kw, **patch))

        for field in ("organization", "environment", "build", "deployment"):
            row = replace(run, **{field: "other"}), generation, claim
            self.assertEqual("partial", query(retired_owners=[row])["status"])
        self.assertEqual("partial", query(retired_owners=[(run, "new-generation", claim)])["status"])
        self.assertEqual("restricted", query(retired_owner_grants=kw["successor_owner_grants"])["status"])
        page = kw["successor_handoff_page"]
        for side in ("retired", "successor"):
            modified = dict(page, **{side: dict(page[side], generationSha256=digest("other"))})
            self.assertEqual("unverified_handoff", query(successor_handoff_page=modified)["reason"])
        for name in ("retired_team_grants", "successor_team_grants"):
            self.assertEqual({"origin": "synthetic", "status": "restricted"}, query(**{name: set()}))
