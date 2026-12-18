from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_change_request_outcomes import outcome_sample
from jjamtong.tools.evidence_web.flow_join import (
    DownstreamFailure, Request, query_change_failure_downstream, query_change_request_outcomes,
)


def downstream_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_change_replacement": evidence["componentChangeReplacement"]})
    data, kw = outcome_sample(prior)
    page = (query_change_request_outcomes(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_change_request_outcomes"]["synthetic"])
    parent = kw["outcomes"][0]
    item = kw["deployments"][1]
    run = item.link.execution
    call = Request("child-7", 9, run.resource, "collector", 11)
    claim = item.claims[0]
    return data, dict(kw, outcomes_page=page, selected_failure=page["before"]["references"][0],
                      failures=[DownstreamFailure(parent, run, call)], mappings=[(item.link, claim)],
                      failure_grants={(parent.execution, parent.operation)}, target_grants={run},
                      asset_permissions={(run.organization, run.environment, claim.resource)},
                      failure_coverage="complete")


def downstream_results(evidence):
    data, kw = downstream_sample(evidence)
    failure = kw["failures"][0]
    link, claim = kw["mappings"][0]
    parent = failure.parent
    foreign = replace(parent, request=replace(parent.request, source="other"))
    alternate = replace(claim, resource=("east", "topic", "secondary"))

    def query(**patch):
        return query_change_failure_downstream(data, **dict(kw, **patch))

    return dict(actual=query_change_failure_downstream(data), synthetic=query(),
                empty=query(failures=[]), otherSource=query(failures=[replace(failure, parent=foreign)]),
                build=query(mappings=[(replace(link, execution=replace(failure.target, build="old")), claim)]),
                conflict=query(mappings=[(link, claim), (link, alternate)],
                               asset_permissions=kw["asset_permissions"] | {
                                   (claim.organization, claim.environment, alternate.resource)}),
                gap=query(failure_coverage="unknown"),
                late=query(failures=[replace(failure, call=replace(failure.call, collected_at=13))]),
                mismatch=query(selected_failure=kw["outcomes_page"]["after"]["references"][0]),
                restricted=query(asset_permissions=set()))


class ChangeFailureDownstreamTest(unittest.TestCase):
    def test_selected_failure(self):
        results = downstream_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        result = results["synthetic"]
        self.assertEqual(("complete", 1, "unknown", "before"),
                         tuple(result[k] for k in ("status", "count", "causation", "side")))
        row, = result["references"]
        for key, text in (("service", "archive"), ("deployment", "archive-canary"),
                          ("buildIdentity", "e"*64), ("callSource", "collector"),
                          ("linkSource", "monitor"), ("assetSource", "inventory")):
            self.assertEqual(sha256(text.encode()).hexdigest(), row[key+"Sha256"])
        for case in ("otherSource", "empty"):
            self.assertEqual(("empty", 0), (results[case]["status"], results[case]["count"]))
        for case, reason in (("build", "missing_mapping"), ("conflict", "ambiguous_mapping"),
                             ("late", "late_call"), ("gap", "downstream_gap"),
                             ("mismatch", "unverified_failure")):
            self.assertEqual(reason, results[case]["reason"])
            self.assertNotIn("references", results[case])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_scope_and_time(self):
        data, kw = downstream_sample()
        failure, = kw["failures"]
        link, claim = kw["mappings"][0]

        def query(**patch):
            return query_change_failure_downstream(data, **dict(kw, **patch))

        for field in ("organization", "environment"):
            run = replace(failure.target, **{field: "other"})
            self.assertEqual("empty", query(failures=[replace(failure, target=run)])["status"])
        for grant in ("failure_grants", "target_grants"):
            self.assertEqual("restricted", query(**{grant: set()})["status"])
        self.assertEqual("late_mapping", query(mappings=[(link, replace(claim, collected_at=13))])["reason"])
        self.assertEqual("missing_mapping", query(mappings=[(link, replace(claim, valid_until=9))])["reason"])
        self.assertEqual("unverified_failure", query(outcomes_page=dict(kw["outcomes_page"], knownAt=13))["reason"])
        self.assertEqual("downstream_gap", query(failures=[
            replace(failure, call=replace(failure.call, occurred_at=10))])["reason"])
