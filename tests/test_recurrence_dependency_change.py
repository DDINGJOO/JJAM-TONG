from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_shared_service_recurrence import recurrence_sample
from jjamtong.tools.evidence_web.flow_join import (
    AssetUse, DependencyCall, Request, query_recurrence_dependency_change, query_shared_service_recurrence,
)


def dependency_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_shared_event_service_handoff": evidence["componentSharedEventServiceHandoff"]})
    data, kw = recurrence_sample(previous)
    page = (query_shared_service_recurrence(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_shared_service_recurrence"]["synthetic"])
    recurrence = next(r for row in page["deployments"] for r in row["references"] if r["outcome"] == "failure")
    before, after = kw["peer_outcomes"][0], kw["followups"][0]
    calls, uses = [], []
    for parent, service, zone in ((before, "billing", "blue"), (after, "billing", "green"),
                                  (before, "mailer", "blue"), (after, "queue", "green")):
        at = parent.request.occurred_at
        run = replace(parent.execution, service=service, deployment=zone,
                      resource=("vm", zone, service, "1"))
        link, claim = kw["mappings"][0]
        uses.append(AssetUse(replace(link, execution=run, kind="observed", source="probe-"+zone,
                                     valid_from=at, valid_until=at+1, collected_at=at),
                             replace(claim, service=service, deployment=zone, resource=(zone, "disk", service),
                                     source="registry-"+zone, kind="observed", valid_from=at,
                                     valid_until=at+1, collected_at=at), zone))
        calls.append(DependencyCall(parent, run, Request(service, at, run.resource, zone, at)))
    return data, dict(kw, recurrence_page=page, selected_recurrence=recurrence,
                      direct_calls=calls, dependency_uses=uses, dependency_coverage="complete",
                      parent_grants={before, after},
                      dependency_grants={(u.link.execution, u.claim.resource, u.generation) for u in uses})


def dependency_change_results(evidence):
    data, kw = dependency_sample(evidence)
    first = kw["direct_calls"][0]
    use = kw["dependency_uses"][0]

    def query(**patch):
        return query_recurrence_dependency_change(data, **dict(kw, **patch))

    return dict(actual=query_recurrence_dependency_change(data), synthetic=query(), empty=query(direct_calls=[]),
                gap=query(dependency_coverage="unknown"), restricted=query(dependency_grants=set()),
                conflict=query(dependency_uses=kw["dependency_uses"]+[replace(use, link=replace(use.link, source="x"))]),
                late=query(direct_calls=[replace(first, call=replace(first.call, collected_at=13))]),
                mismatch=query(selected_recurrence=dict(kw["selected_recurrence"], sourceSha256="0"*64)))


class DependencyChangeTest(unittest.TestCase):
    def test_comparison(self):
        results = dependency_change_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", "unknown"), (page["status"], page["causation"]))
        groups = {row["observation"]: row for row in page["services"]}
        self.assertEqual({"both", "before_only", "after_only"}, set(groups))
        common = groups["both"]
        self.assertTrue(common["bindingsChanged"])
        self.assertEqual(["deployment", "buildIdentity", "workload", "asset", "generation"], common["changed"])
        for side, zone in (("before", b"blue"), ("after", b"green")):
            row, = common[side]
            self.assertEqual(sha256(zone).hexdigest(), row["callSourceSha256"])
            self.assertEqual(sha256(b"registry-"+zone).hexdigest(), row["assetSourceSha256"])
        self.assertEqual("empty", results["empty"]["status"])
        for case, status in (("gap", "partial"), ("restricted", "restricted"), ("conflict", "conflict"),
                             ("late", "partial"), ("mismatch", "unknown")):
            self.assertEqual(status, results[case]["status"])
            self.assertNotIn("services", results[case])

    def test_context_and_boundary(self):
        data, kw = dependency_sample()
        first = kw["direct_calls"][0]
        use = kw["dependency_uses"][0]

        def query(**patch):
            return query_recurrence_dependency_change(data, **dict(kw, **patch))

        for field in ("organization", "environment"):
            foreign = replace(first.target, **{field: "other"})
            self.assertEqual("empty", query(direct_calls=[replace(first, target=foreign)])["status"])
        other = replace(first.parent, request=replace(first.parent.request, source="other"))
        self.assertEqual("empty", query(direct_calls=[replace(first, parent=other)])["status"])
        expired = replace(use, claim=replace(use.claim, valid_from=8, valid_until=9))
        self.assertEqual("missing_dependency_mapping", query(dependency_uses=[expired])["reason"])
        late = replace(use, link=replace(use.link, collected_at=13))
        self.assertEqual("late_dependency_mapping", query(dependency_uses=[late])["reason"])
        self.assertEqual("restricted", query(parent_grants=set())["status"])
        self.assertEqual("restricted", query(followup_grants=set())["status"])
        self.assertEqual("unknown", query(recurrence_page={})["status"])
        self.assertEqual("unknown", query(handoff_page={})["status"])
