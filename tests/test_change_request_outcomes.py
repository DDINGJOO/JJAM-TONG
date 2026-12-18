from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_change_replacement import replacement_sample
from jjamtong.tools.evidence_web.flow_join import (
    ChangeRequestOutcome, Request, query_change_request_outcomes, query_component_change_replacement,
)


def outcome_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_change_deployments": evidence["componentChangeDeployments"]})
    data, kw = replacement_sample(prior)
    page = (query_component_change_replacement(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_change_replacement"]["synthetic"])
    event = kw["replacements"][0]
    before, after = event.previous, event.successor.link.execution
    operation = "create-export"

    def record(run, key, at, outcome):
        return ChangeRequestOutcome(run, operation, Request(key, at, run.resource, "gateway", 12), outcome)

    rows = [record(before, "one", 9, "failure"), record(after, "two", 10, "success"),
            record(after, "three", 12, "success")]
    return data, dict(kw, replacement_page=page, outcomes=rows, operation=operation,
                      outcome_grants={(before, operation), (after, operation)}, outcome_coverage="complete")


def outcome_results(evidence):
    data, kw = outcome_sample(evidence)
    first, second, third = kw["outcomes"]

    def query(**patch):
        return query_change_request_outcomes(data, **dict(kw, **patch))

    return dict(actual=query_change_request_outcomes(data), synthetic=query(),
                duplicate=query(outcomes=[first, first, second, third]),
                conflict=query(outcomes=[first, replace(first, outcome="success")]),
                empty=query(outcomes=[]), gap=query(outcome_coverage="partial"),
                late=query(outcomes=[replace(first, request=replace(first.request, collected_at=13))]),
                mismatch=query(replacement_page=dict(kw["replacement_page"], replacementAt=11)),
                restricted=query(outcome_grants={(first.execution, first.operation)}))


class ChangeRequestOutcomesTest(unittest.TestCase):
    def test_outcomes(self):
        results = outcome_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(page, results["duplicate"])
        self.assertEqual(("complete", "unknown", "unknown"),
                         (page["status"], page["causation"], page["incidentResolution"]))
        for side, expected in (("before", (9, 10, 0, 1)), ("after", (10, 13, 2, 0))):
            self.assertEqual(expected, tuple(page[side][k] for k in ("start", "end", "success", "failure")))
        self.assertEqual([dict(sourceSha256=sha256(b"gateway").hexdigest(),
                               referenceSha256=sha256(b"one").hexdigest(),
                               occurredAt=9, collectedAt=12, outcome="failure")], page["before"]["references"])
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual(0, results["empty"]["after"]["failure"])
        for case, reason in (("conflict", "conflicting_outcome"), ("late", "late_outcome"),
                             ("gap", "outcome_gap"), ("mismatch", "unverified_replacement")):
            self.assertEqual(reason, results[case]["reason"])
            self.assertNotIn("before", results[case])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_scope_and_boundaries(self):
        data, kw = outcome_sample()
        prior, current, _ = kw["outcomes"]
        ignored = [replace(prior, execution=replace(prior.execution, **{field: "foreign"}))
                   for field in ("organization", "environment", "service", "build", "deployment")]
        ignored.extend([replace(prior, operation="inspect"),
                        replace(prior, request=replace(prior.request, occurred_at=10)),
                        replace(current, request=replace(current.request, occurred_at=9))])
        self.assertEqual("empty", query_change_request_outcomes(data, **dict(kw, outcomes=ignored))["status"])
        self.assertEqual("unverified_replacement", query_change_request_outcomes(
            data, **dict(kw, replacement_page=dict(kw["replacement_page"], selectedDeployment={})))["reason"])
