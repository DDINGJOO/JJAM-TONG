from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_shared_failure_events import shared_event_sample
from jjamtong.tools.evidence_web.flow_join import (
    AssetTeamPeriod, query_shared_failure_events, query_shared_event_owner_change,
)


def owner_change_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_shared_user_outcomes": evidence["componentSharedUserOutcomes"]})
    data, kw = shared_event_sample(prior)
    page = (query_shared_failure_events(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_shared_failure_events"]["synthetic"])
    run, use = kw["peer_run"], kw["selected_use"]
    first = AssetTeamPeriod(run.organization, run.environment, use.claim.resource, use.generation,
                            "orchard", "catalog-a", 9, 12, 10)
    second = replace(first, team="harbor", source="catalog-b", valid_from=12, valid_until=15, collected_at=12)
    return data, dict(kw, shared_events_page=page, selected_shared_event=page["references"][0],
                      team_history=[first, second], team_history_coverage="complete",
                      team_history_grants={(run, first.asset, first.generation)})


def shared_event_owner_change_results(evidence):
    data, kw = owner_change_sample(evidence)
    first, second = kw["team_history"]

    def query(**patch):
        return query_shared_event_owner_change(data, **dict(kw, **patch))

    return dict(actual=query_shared_event_owner_change(data), synthetic=query(),
                unchanged=query(team_history=[first, replace(second, team=first.team)]),
                missing=query(team_history=[first]), gap=query(team_history_coverage="unknown"),
                late=query(team_history=[first, replace(second, collected_at=13)]),
                conflict=query(team_history=[first, second, replace(first, team="third")]),
                restricted=query(team_history_grants=set()),
                mismatch=query(selected_shared_event=dict(kw["selected_shared_event"], sourceSha256="0"*64)))


class OwnerChangeTest(unittest.TestCase):
    def test_period_boundaries_and_unknowns(self):
        results = shared_event_owner_change_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertIs(True, page["changed"])
        self.assertIs(False, results["unchanged"]["changed"])
        for key, tick, team, source in (("atFailure", 9, b"orchard", b"catalog-a"),
                                        ("atInvestigation", 12, b"harbor", b"catalog-b")):
            point = page[key]
            self.assertEqual(tick, point["at"])
            self.assertEqual(sha256(team).hexdigest(), point["teamSha256"])
            self.assertEqual(sha256(source).hexdigest(), point["references"][0]["sourceSha256"])
        for key, status in (("gap", "partial"), ("missing", "partial"), ("late", "partial"),
                            ("conflict", "conflict"), ("restricted", "restricted"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertIsNone(results[key].get("changed"))
        self.assertEqual("late_asset_team", results["late"]["atInvestigation"]["reason"])
        self.assertNotIn("atFailure", results["restricted"])

    def test_scope_and_replay(self):
        data, kw = owner_change_sample()
        first, second = kw["team_history"]

        def query(**patch):
            return query_shared_event_owner_change(data, **dict(kw, **patch))

        others = [replace(first, **{k: "elsewhere"}) for k in ("organization", "environment", "generation")]
        others.append(replace(first, asset=("other", "vm", "r")))
        self.assertIsNone(query(team_history=others + [second])["changed"])
        page = query(team_history=[first, first, second] + others)
        self.assertEqual(1, len(page["atFailure"]["references"]))
        self.assertIs(True, page["changed"])
        self.assertEqual("partial", query(team_history=[replace(first, valid_from=True), second])["status"])
        self.assertEqual("restricted", query(shared_event_grants={})["status"])
        for key in ("selected_event", "selected_shared_event"):
            self.assertEqual("unknown", query(**{key: None})["status"])
        for patch in (dict(generationSha256="0"*64),
                      dict(selectedPeerFailure=dict(kw["selected_peer_failure"], occurredAt=8))):
            self.assertEqual("unknown", query(shared_events_page=dict(kw["shared_events_page"], **patch))["status"])
