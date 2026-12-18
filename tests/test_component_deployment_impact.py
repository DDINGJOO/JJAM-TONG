from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_segment_asset_components import component_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_component_deployment_impact, query_peer_segment_asset_components,
)
from jjamtong.tools.evidence_web.workload_evidence import Link


def impact_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_peer_segment_asset_events": evidence["assetEvents"]})
    data, kw = component_sample(prior)
    page = (query_peer_segment_asset_components(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_peer_segment_asset_components"]["synthetic"])
    run, claim = kw["owner_claims"][0]
    peers = [replace(run, service=name, deployment=name + "-release", build=letter * 64,
                     resource=("kubernetes", "west", name)) for name, letter in
             (("ledger", "a"), ("reader", "b"))]
    return data, dict(kw, components_page=page, selected_component=page["components"][0],
                      impact_links=[Link(p, "observed", "runtime", 9, 11, 11) for p in peers],
                      impact_manifests=[replace(kw["manifests"][0], execution=p, source="sbom")
                                        for p in peers],
                      impact_assets=[(p, replace(claim, service=p.service, deployment=p.deployment))
                                     for p in peers],
                      impact_grants=set(peers), impact_coverage="complete",
                      impact_asset_grants={(run.organization, run.environment, claim.resource)})


def impact_results(evidence):
    data, kw = impact_sample(evidence)
    first, second = kw["impact_manifests"]
    old = replace(first.execution, resource=("kubernetes", "west", "previous"))

    def query(**changes):
        return query_component_deployment_impact(data, **dict(kw, **changes))

    return dict(actual=query_component_deployment_impact(data), synthetic=query(),
                missing=query(impact_manifests=()), gap=query(impact_coverage="unknown"),
                late=query(impact_manifests=(replace(first, known_at=13), second)),
                generation=query(impact_manifests=(replace(first, execution=old), second)),
                empty=query(impact_manifests=[replace(m, components=(("parser", "1"),))
                                              for m in (first, second)]),
                restricted=query(impact_grants={first.execution}),
                mismatch=query(selected_component=dict(kw["selected_component"], knownAt=11)))


class ImpactTest(unittest.TestCase):
    def test_shared_asset(self):
        results = impact_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 2, "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "execution", "propagation")))
        refs = page["references"]
        self.assertEqual(1, len({r["assetSha256"] for r in refs}))
        self.assertEqual({sha256(name).hexdigest() for name in (b"ledger-release", b"reader-release")},
                         {r["deploymentSha256"] for r in refs})
        self.assertEqual({sha256(b"sbom").hexdigest()}, {r["manifestSourceSha256"] for r in refs})
        self.assertEqual("empty", results["empty"]["status"])
        for key, expected in (("missing", "missing_manifest"), ("late", "late_manifest"),
                              ("generation", "missing_manifest"), ("gap", "impact_gap"),
                              ("mismatch", "unverified_component")):
            self.assertEqual(expected, results[key]["reason"])
            self.assertNotIn("references", results[key])
        self.assertEqual("restricted", results["restricted"]["status"])

    def test_scopes_and_inputs(self):
        data, kw = impact_sample()
        def query(**changes):
            return query_component_deployment_impact(data, **dict(kw, **changes))
        link, other = kw["impact_links"]
        for name in ("organization", "environment"):
            foreign = replace(link, execution=replace(link.execution, **{name: "other"}))
            self.assertEqual(1, query(impact_links=(foreign, other, other))["count"])
        self.assertEqual("missing_asset", query(impact_assets=())["reason"])
        self.assertEqual("late_link", query(impact_links=(replace(link, collected_at=13),))["reason"])
        self.assertEqual("empty", query(impact_links=(replace(link, valid_until=9, valid_from=7),))["status"])
        for key in ("impact_asset_grants", "impact_grants", "event_grants", "manifest_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{key: set()}))
        self.assertEqual("unknown", query(components_page=dict(kw["components_page"], count=2))["status"])
