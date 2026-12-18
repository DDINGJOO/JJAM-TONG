from dataclasses import replace
import json
import unittest

from tests.test_cut_retry_component_calls import call_inputs, digest
from jjamtong.tools.evidence_web.flow_join import (
    RetryComponentAccess, query_cut_retry_component_calls, query_cut_retry_component_targets,
)


def target_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_retry_component_versions": evidence["componentDependencyCutRetryComponentVersions"]})
    data, kw = call_inputs(previous)
    page = (query_cut_retry_component_calls(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_retry_component_calls"]["converging"])
    asset = ("region", "queue", "jobs")
    rows = [RetryComponentAccess(call, call.parent.execution.organization, call.parent.execution.environment,
                                 asset, "alpha", call.started_at, call.ended_at, "audit", ref, call.ended_at)
            for call, ref in zip(kw["retry_component_calls"], ("x", "y"))]
    grants = {(r.call.parent.execution, asset, r.generation) for r in rows}
    grants.add((rows[1].call.parent.execution, asset, "beta"))
    return data, dict(kw, component_calls_page=page, component_accesses=rows,
                      component_target_grants=grants, component_access_coverage="complete")


def sample(evidence=None):
    data, kw = target_inputs(evidence)
    a, b = kw["component_accesses"]

    def query(**patch):
        return query_cut_retry_component_targets(data, **dict(kw, **patch))

    return dict(actual=query_cut_retry_component_targets(data), converging=query(),
                replacement=query(component_accesses=[a, replace(b, generation="beta")]),
                oneSide=query(component_accesses=[a]), gap=query(component_access_coverage="partial"),
                restricted=query(component_target_grants=set()), mismatch=query(component_calls_page={}),
                late=query(component_accesses=[a, replace(b, known_at=16)]),
                conflict=query(component_accesses=[a, replace(b, reference=a.reference)]))


class RetryTargetsTest(unittest.TestCase):
    def test_comparison(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        page = result["converging"]
        self.assertEqual(("complete", "shared", "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "relation", "causation", "recovery")))
        self.assertEqual("replaced", result["replacement"]["relation"])
        self.assertEqual("unknown", result["oneSide"]["relation"])
        self.assertEqual("unobserved", result["oneSide"]["following"]["observation"])
        for side, start, call, ref in (("prior", 13, "a", "x"), ("following", 14, "b", "y")):
            self.assertEqual([dict(callSourceSha256=digest("observer"), callReferenceSha256=digest(call),
                                   assetSha256=digest('["region","queue","jobs"]'), generationSha256=digest("alpha"),
                                   startedAt=start, endedAt=start + 1, knownAt=start + 1,
                                   sourceSha256=digest("audit"), referenceSha256=digest(ref))], page[side]["accesses"])
        for key, status in (("gap", "partial"), ("restricted", "restricted"), ("mismatch", "unknown"),
                            ("conflict", "conflict"), ("late", "partial")):
            self.assertEqual(status, result[key]["status"])
            self.assertNotIn("prior", result[key])

    def test_bindings(self):
        data, kw = target_inputs()
        a, b = kw["component_accesses"]

        def query(*rows):
            return query_cut_retry_component_targets(data, **dict(kw, component_accesses=rows))

        self.assertEqual(digest(json.dumps(kw["component_calls_page"], sort_keys=True)),
                         query(a, b)["componentCallsSha256"])
        self.assertEqual(query(a, b), query(b, a, b))
        self.assertEqual("unobserved", query()["prior"]["observation"])
        self.assertEqual("overlap", query(a, b, replace(b, generation="beta", reference="z"))["relation"])
        for patch in (dict(call=replace(a.call, reference="other")), dict(call=replace(a.call, source="other")),
                      dict(call=replace(a.call, parent=b.call.parent)), dict(started_at=12), dict(ended_at=15),
                      dict(known_at=13), dict(organization="other"), dict(environment="other"),
                      dict(generation="unknown"), dict(asset=("another", "queue", "jobs"))):
            self.assertNotIn("prior", query(replace(a, **patch), b))
        self.assertEqual("restricted", query_cut_retry_component_targets(
            data, **dict(kw, component_call_grants=set()))["status"])
