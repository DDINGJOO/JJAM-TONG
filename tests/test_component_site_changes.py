from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_caller_sites import site_sample
from jjamtong.tools.evidence_web.flow_join import (
    SiteChange, SyntheticChangeManifest, query_component_caller_sites, query_component_site_changes,
)


def change_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_method_callers": evidence["componentMethodCallers"]})
    data, kw = site_sample(prior)
    page = (query_component_caller_sites(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_caller_sites"]["synthetic"])
    site = kw["sites"][0]
    selected = next(row for row in page["references"]
                    if row["locationSha256"] == sha256(site.location.encode()).hexdigest())
    manifest = SyntheticChangeManifest(site.edge.callee.segment.execution, "builder", 10,
                                       ("rev-a", "rev-b", "rev-c"))
    first = SiteChange(site, "rev-a", "map-a", 11)
    changes = [first, replace(first, change="rev-b", source="map-b", collected_at=12),
               replace(first, change="newer"), replace(first, change="rev-c", site=kw["sites"][1])]
    return data, dict(kw, sites_page=page, selected_site=selected, change_manifest=manifest,
                      site_changes=changes, change_grants={site}, change_coverage="complete")


def change_results(evidence):
    data, kw = change_sample(evidence)

    def query(**changes):
        return query_component_site_changes(data, **dict(kw, **changes))

    return dict(actual=query_component_site_changes(data), synthetic=query(),
                empty=query(site_changes=kw["site_changes"][2:]), gap=query(site_changes=None),
                missing=query(change_manifest=None), restricted=query(change_grants=set()),
                late=query(site_changes=[replace(kw["site_changes"][0], collected_at=13)]),
                mismatch=query(selected_site=dict(kw["selected_site"], locationSha256="0"*64)))


class SiteChangesTest(unittest.TestCase):
    def test_build_membership(self):
        results = change_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 2, "unknown"), (page["status"], page["count"], page["causation"]))
        self.assertEqual(dict(sourceSha256=sha256(b"builder").hexdigest(), collectedAt=10),
                         page["changeManifest"])
        self.assertCountEqual(page["references"], [
            dict(changeSha256=sha256(c).hexdigest(), sourceSha256=sha256(s).hexdigest(), collectedAt=t)
            for c, s, t in [(b"rev-a", b"map-a", 11), (b"rev-b", b"map-b", 12)]])
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])
        for key, reason in (("gap", "change_gap"), ("missing", "change_manifest_gap"),
                            ("late", "change_late"), ("mismatch", "unverified_site")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("references", results[key])

    def test_scope_and_replay(self):
        data, kw = change_sample()
        manifest = kw["change_manifest"]
        item = kw["site_changes"][0]
        edge = item.site.edge
        method = edge.callee

        def query(**changes):
            return query_component_site_changes(data, **dict(kw, **changes))

        self.assertEqual(1, query(site_changes=[item, item])["count"])
        self.assertEqual("restricted", query(change_grants={kw["sites"][1]})["status"])
        self.assertEqual("restricted", query(site_grants=set())["status"])
        self.assertEqual("unverified_site", query(sites_page=dict(kw["sites_page"], knownAt=13))["reason"])
        self.assertEqual("change_manifest_late", query(change_manifest=replace(manifest, collected_at=13))["reason"])
        self.assertEqual("change_gap", query(change_coverage="partial")["reason"])
        self.assertEqual("change_gap", query(site_changes=[replace(item, source="")])["reason"])
        wrong = [replace(item.site, source="other"), replace(item.site, location="moved"),
                 replace(item.site, edge=replace(edge, caller_module="other"))]
        for key in ("organization", "environment", "build"):
            run = replace(manifest.execution, **{key: "other"})
            self.assertEqual("change_manifest_gap", query(change_manifest=replace(manifest, execution=run))["reason"])
            other = replace(method, segment=replace(method.segment, execution=run))
            wrong.append(replace(item.site, edge=replace(edge, callee=other)))
        for site in wrong:
            self.assertEqual("empty", query(site_changes=[replace(item, site=site)])["status"])
