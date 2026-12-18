from dataclasses import replace
import unittest

from tests.test_cut_interval_request_outcomes import digest, outcome_inputs
from jjamtong.tools.evidence_web.flow_join import (
    IntervalRetryEvidence, query_cut_interval_request_outcomes, query_cut_interval_retry_lineage,
)


def lineage_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_successor_event_intervals": evidence["componentDependencyCutSuccessorEventIntervals"]})
    data, kw = outcome_inputs(previous)
    page = (query_cut_interval_request_outcomes(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_interval_request_outcomes"]["converging"])
    before, failed, ok, after = kw["interval_requests"]
    retry = IntervalRetryEvidence(failed, after, "retry", "dispatcher", "transfer", 15)
    independent = IntervalRetryEvidence(before, ok, "independent", "client", "other-action", 13)
    return data, dict(kw, request_outcomes_page=page, retry_pair=(failed, after),
                      retry_grants=set(kw["interval_request_grants"]), retry_records=[retry, independent])


def sample(evidence=None):
    data, kw = lineage_inputs(evidence)
    first, failed, ok, after = kw["interval_requests"]
    retry, independent = kw["retry_records"]

    def query(**patch):
        return query_cut_interval_retry_lineage(data, **dict(kw, **patch))

    return dict(actual=query_cut_interval_retry_lineage(data), converging=query(),
                independent=query(retry_pair=(first, ok)), missing=query(retry_pair=(first, after)),
                late=query(retry_records=[replace(retry, known_at=16)]),
                conflict=query(retry_records=[retry, replace(retry, relation="independent", reference="opposite")]),
                cycle=query(retry_records=[retry, replace(retry, prior=after, following=failed, reference="back")]),
                mismatch=query(request_outcomes_page={}), restricted=query(retry_grants=set()))


class IntervalRetryTest(unittest.TestCase):
    def test_explicit_pairs(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["converging"]
        self.assertEqual(("complete", "retry", "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "relation", "causation", "recovery")))
        old, new = page["prior"], page["following"]
        self.assertEqual((13, 14), (old["occurredAt"], new["occurredAt"]))
        self.assertEqual((digest("delayed"), digest("new-14")), (old["referenceSha256"], new["referenceSha256"]))
        self.assertNotEqual(old["generationSha256"], new["generationSha256"])
        self.assertEqual([dict(sourceSha256=digest("dispatcher"), referenceSha256=digest("transfer"), knownAt=15)],
                         page["evidence"])
        self.assertEqual("independent", result["independent"]["relation"])
        self.assertEqual("success", result["independent"]["following"]["outcome"])
        self.assertEqual("missing_retry_evidence", result["missing"]["reason"])
        self.assertEqual("late_retry_evidence", result["late"]["reason"])
        self.assertEqual("conflict", result["conflict"]["status"])
        self.assertEqual("retry_endpoint_mismatch", result["cycle"]["reason"])
        self.assertEqual("unverified_request_outcomes", result["mismatch"]["reason"])
        self.assertEqual(dict(origin="synthetic", status="restricted"), result["restricted"])

    def test_boundaries(self):
        data, kw = lineage_inputs()
        retry, independent = kw["retry_records"]
        first, failed, ok, after = kw["interval_requests"]

        def query(*rows, **patch):
            return query_cut_interval_retry_lineage(data, **dict(kw, retry_records=rows, **patch))

        for name in ("organization", "environment", "build", "service"):
            other = replace(after, execution=replace(after.execution, **{name: "outside"}))
            self.assertEqual("retry_endpoint_mismatch", query(replace(retry, following=other))["reason"])
        for other in (replace(after, generation=failed.generation),
                      replace(after, request=replace(after.request, source="other")),
                      replace(after, request=replace(after.request, request_id="other"))):
            self.assertEqual("retry_endpoint_mismatch", query(replace(retry, following=other))["reason"])
        self.assertEqual("restricted", query(retry, interval_request_grants=set())["status"])
        self.assertEqual("restricted", query(retry, retry_grants={(after.execution, after.asset, after.generation)})["status"])
        self.assertEqual("conflict", query(retry, replace(retry, prior=first, reference="second-parent"))["status"])
        self.assertEqual("conflict", query(retry, replace(retry, known_at=14))["status"])
        self.assertEqual(query(retry), query(retry, retry))
        self.assertEqual("unknown", query(replace(retry, known_at=13))["status"])
        self.assertEqual("unknown", query(replace(retry, following=ok))["status"])
        self.assertEqual("unknown", query(replace(retry, source=""))["status"])
        self.assertEqual("unknown", query(retry, retry_pair=(ok, after))["status"])
        self.assertEqual("unknown", query(independent)["status"])
