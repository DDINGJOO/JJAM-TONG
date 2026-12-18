from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_shared_event_owner_change import owner_change_sample
from jjamtong.tools.evidence_web.flow_join import query_shared_event_owner_change, query_shared_event_service_handoff


def service_handoff_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_shared_failure_events": evidence["componentSharedFailureEvents"]})
    data, kw = owner_change_sample(prior)
    page = (query_shared_event_owner_change(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_shared_event_owner_change"]["synthetic"])
    old, = kw["shared_uses"]
    run = replace(old.link.execution, deployment="west", build="b"*64, resource=("vm", "west", "node", "v3"))
    new = replace(old, link=replace(old.link, execution=run, valid_from=12, collected_at=12, source="probe-west"),
                  claim=replace(old.claim, deployment=run.deployment, resource=("west", "disk", "disk-2"),
                                source="registry-west", valid_from=12, valid_until=18), generation="third")
    return data, dict(kw, owner_change_page=page, service_history_coverage="complete", service_uses=[old, new],
                      service_grants={(u.link.execution, u.claim.resource, u.generation) for u in (old, new)})


def shared_event_service_handoff_results(evidence):
    data, kw = service_handoff_sample(evidence)
    old, new = kw["service_uses"]
    retained = replace(old, claim=replace(old.claim, valid_until=13))
    replaced = replace(new, claim=replace(new.claim, resource=old.claim.resource))
    conflict = replace(new, link=replace(new.link, execution=replace(new.link.execution, build="d"*64)))

    def query(*uses, **patch):
        args = dict(kw)
        if uses:
            args.update(service_uses=uses, service_grants=kw["service_grants"] |
                        {(u.link.execution, u.claim.resource, u.generation) for u in uses})
        return query_shared_event_service_handoff(data, **dict(args, **patch))

    return dict(actual=query_shared_event_service_handoff(data), synthetic=query(),
                retained=query(retained, retained), replaced=query(replaced),
                concurrent=query(new, retained), missing=query(old), gap=query(service_history_coverage="unknown"),
                late=query(replace(new, claim=replace(new.claim, collected_at=13))),
                conflict=query(new, conflict), restricted=query(service_grants=kw["peer_grants"]),
                mismatch=query(owner_change_page=dict(kw["owner_change_page"], selectedEvent=None)))


class ServiceHandoffTest(unittest.TestCase):
    def test_bindings(self):
        results = shared_event_service_handoff_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual("moved", page["change"])
        self.assertEqual("unknown", page["serviceTeam"])
        current, = page["atInvestigation"]
        self.assertEqual("observed", current["assetKind"])
        self.assertEqual(12, current["validFrom"])
        self.assertEqual(sha256(b"probe-west").hexdigest(), current["linkSourceSha256"])
        self.assertEqual(sha256(b"b"*64).hexdigest(), current["buildIdentitySha256"])
        self.assertEqual(sha256(b"c"*64).hexdigest(), page["atFailure"]["buildIdentitySha256"])
        for name in ("retained", "replaced", "concurrent"):
            self.assertEqual(name, results[name]["change"])
        self.assertEqual(1, len(results["retained"]["atInvestigation"]))
        self.assertEqual(2, len(results["concurrent"]["atInvestigation"]))
        for key, status in (("missing", "partial"), ("gap", "partial"), ("late", "partial"),
                            ("restricted", "restricted"), ("conflict", "conflict"), ("mismatch", "unknown")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("atInvestigation", results[key])

    def test_scope_and_boundaries(self):
        data, kw = service_handoff_sample()
        old, new = kw["service_uses"]

        def query(**patch):
            return query_shared_event_service_handoff(data, **dict(kw, **patch))

        declared = replace(new, claim=replace(new.claim, kind="declared"))
        self.assertEqual(query(service_uses=[declared]), dict(
            origin="synthetic", status="partial", reason="unobserved_asset", assetKind="declared"))
        for key in ("organization", "environment", "service"):
            other = replace(new.link.execution, **{key: "elsewhere"})
            use = replace(new, link=replace(new.link, execution=other))
            self.assertEqual("partial", query(service_uses=[use])["status"])
        for end in (11, 12):
            expired = replace(old, claim=replace(old.claim, valid_until=end))
            self.assertEqual("partial", query(service_uses=[expired])["status"])
        self.assertNotIn("change", query(service_coverage="unknown"))
        self.assertEqual("restricted", query(shared_event_grants={})["status"])
        self.assertEqual("unknown", query(selected_peer_failure=None)["status"])
        self.assertEqual("unknown", query(selected_shared_event=None)["status"])
