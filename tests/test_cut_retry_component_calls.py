from dataclasses import replace
import json
import unittest

from tests.test_cut_retry_component_versions import digest, version_inputs
from jjamtong.tools.evidence_web.flow_join import (
    RetryComponentCall, query_cut_retry_component_calls, query_cut_retry_component_versions,
)


def call_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_retry_execution_paths": evidence["componentDependencyCutRetryExecutionPaths"]})
    data, kw = version_inputs(previous)
    page = (query_cut_retry_component_versions(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_component_versions"]["converging"])
    rows = [RetryComponentCall(parent, (*kw["retry_package"], version), start, start + 1,
                               "observer", ref, start + 1)
            for parent, version, start, ref in zip(kw["retry_pair"], ("1", "2"), (13, 14), ("a", "b"))]
    return data, dict(kw, component_versions_page=page, retry_component_calls=rows,
                      component_call_grants=set(kw["retry_execution_grants"]), component_call_coverage="complete")


def sample(evidence=None):
    data, kw = call_inputs(evidence)
    a, b = kw["retry_component_calls"]

    def query(**patches):
        return query_cut_retry_component_calls(data, **dict(kw, **patches))

    return dict(actual=query_cut_retry_component_calls(data), converging=query(),
                oneSide=query(retry_component_calls=[a]), gap=query(component_call_coverage="partial"),
                restricted=query(component_call_grants=set()), mismatch=query(component_versions_page={}),
                late=query(retry_component_calls=[a, replace(b, known_at=16)]),
                conflict=query(retry_component_calls=[a, replace(b, reference=a.reference)]))


class RetryCallsTest(unittest.TestCase):
    def test_comparison(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["converging"]
        self.assertEqual(("complete", "unknown", "unknown"), (page["status"], page["causation"], page["recovery"]))
        for side, start, version, ref in (("prior", 13, "1", "a"), ("following", 14, "2", "b")):
            self.assertEqual("observed", page[side]["observation"])
            self.assertEqual([dict(versionSha256=digest(version), startedAt=start, endedAt=start + 1,
                                   sourceSha256=digest("observer"), referenceSha256=digest(ref), knownAt=start + 1)],
                             page[side]["calls"])
        following = result["oneSide"]["following"]
        self.assertEqual((True, "unobserved", []), (following["included"], following["observation"], following["calls"]))
        for key, status in (("restricted", "restricted"), ("gap", "partial"), ("conflict", "conflict"),
                            ("mismatch", "unknown"), ("late", "partial")):
            self.assertEqual(status, result[key]["status"])
            self.assertNotIn("prior", result[key])

    def test_scope_and_time(self):
        data, kw = call_inputs()
        a, b = kw["retry_component_calls"]

        def query(*calls):
            return query_cut_retry_component_calls(data, **dict(kw, retry_component_calls=calls))

        self.assertEqual(digest(json.dumps(kw["component_versions_page"], sort_keys=True)),
                         query(a, b)["componentVersionsSha256"])
        self.assertEqual(query(a, b), query(b, a, b))
        self.assertEqual("unobserved", query()["prior"]["observation"])
        for parent in [kw["interval_requests"][0], replace(a.parent, generation="other")] + [
                replace(a.parent, execution=replace(a.parent.execution, **{field: "elsewhere"}))
                for field in ("organization", "environment")]:
            self.assertEqual("component_call_binding_mismatch", query(replace(a, parent=parent))["reason"])
        for patch in (dict(started_at=12), dict(ended_at=15, known_at=15), dict(known_at=13),
                      dict(component=(*kw["retry_package"], "2")), dict(component=("other", "broker", "1"))):
            self.assertNotIn("prior", query(replace(a, **patch), b))
