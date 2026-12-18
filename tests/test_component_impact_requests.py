from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_deployment_impact import impact_sample
from jjamtong.tools.evidence_web.flow_join import query_component_deployment_impact, query_component_impact_requests
from jjamtong.tools.evidence_web.workload_evidence import Request


def request_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_peer_segment_asset_components": evidence["assetComponents"]})
    data, kw = impact_sample(prior)
    page = (query_component_deployment_impact(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_deployment_impact"]["synthetic"])
    first, second = (link.execution for link in kw["impact_links"])
    selected = next(item for item in page["references"]
                    if item["deploymentSha256"] == sha256(first.deployment.encode()).hexdigest())
    def pair(run, tick):
        return run, Request("call-" + str(tick), tick, run.resource, "edge", 12)
    other = [replace(first, **change) for change in (
        dict(environment="dev"), dict(organization="outside"), dict(build="c"*64),
        dict(resource=("kubernetes", "west", "previous")))]
    pairs = [pair(first, tick) for tick in (9, 8, 11)] + [pair(run, 10) for run in [second] + other]
    return data, dict(kw, impact_page=page, selected_impact=selected, impact_requests=pairs,
                      impact_request_grants={first}, impact_request_coverage="complete")


def request_results(evidence):
    data, kw = request_sample(evidence)
    (run, request), *others = kw["impact_requests"]
    def query(**changes):
        return query_component_impact_requests(data, **dict(kw, **changes))
    return dict(actual=query_component_impact_requests(data), synthetic=query(),
                empty=query(impact_requests=others), missing=query(impact_requests=None),
                late=query(impact_requests=[(run, replace(request, collected_at=13))]),
                gap=query(impact_request_coverage="partial"), restricted=query(impact_request_grants=set()),
                mismatch=query(selected_impact=dict(kw["selected_impact"], assetSha256="0"*64)))


class ImpactRequestsTest(unittest.TestCase):
    def test_replay(self):
        results = request_results(None)
        page = results["synthetic"]
        self.assertEqual("missing_scope", results["actual"]["reason"])
        self.assertEqual(("complete", 1, 9, 11, "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "start", "end", "execution", "causation")))
        self.assertEqual([dict(sourceSha256=sha256(b"edge").hexdigest(),
                               referenceSha256=sha256(b"call-9").hexdigest(),
                               occurredAt=9, collectedAt=12)], page["references"])
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual("restricted", results["restricted"]["status"])
        for key, reason in (("late", "late_request"), ("gap", "request_gap"),
                            ("missing", "request_gap"), ("mismatch", "unverified_impact")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("references", results[key])

    def test_window_and_authority(self):
        data, kw = request_sample()
        def query(**changes):
            return query_component_impact_requests(data, **dict(kw, **changes))
        first, second = kw["impact_links"]
        run, request = kw["impact_requests"][0]
        self.assertEqual("empty", query(impact_links=[replace(first, valid_until=10), second],
                                        impact_requests=[(run, replace(request, occurred_at=10))])["status"])
        self.assertEqual("empty", query(impact_links=[replace(first, valid_until=14), second],
                                        impact_requests=[(run, replace(request, occurred_at=11))])["status"])
        self.assertEqual("request_gap", query(impact_requests=[(run, replace(request, resource=()))])["reason"])
        self.assertEqual("unverified_impact", query(impact_page=dict(kw["impact_page"], knownAt=13))["reason"])
        for key in ("event_grants", "impact_grants", "impact_asset_grants", "impact_request_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{key: set()}))
