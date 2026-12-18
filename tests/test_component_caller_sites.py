from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_method_callers import caller_sample
from jjamtong.tools.evidence_web.flow_join import (
    CallSite, query_component_caller_sites, query_component_method_callers,
)


def site_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_segment_methods": evidence["componentSegmentMethods"]})
    data, kw = caller_sample(prior)
    page = (query_component_method_callers(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_method_callers"]["synthetic"])
    edge = kw["calls"][0]
    selected = next(row for row in page["references"]
                    if row["sourceSha256"] == sha256(edge.source.encode()).hexdigest())
    site = CallSite(edge, "cart:18", "runtime-a", 11, "observed")
    sites = [site, replace(site, location="cart:27", source="runtime-b", collected_at=12),
             replace(site, kind="static", location="guess")]
    sites.extend(replace(site, edge=other, location="other") for other in kw["calls"][1:])
    return data, dict(kw, callers_page=page, selected_caller=selected, sites=sites,
                      site_grants={edge}, site_coverage="complete")


def site_results(evidence):
    data, kw = site_sample(evidence)

    def query(**changes):
        return query_component_caller_sites(data, **dict(kw, **changes))

    return dict(actual=query_component_caller_sites(data), synthetic=query(),
                empty=query(sites=kw["sites"][2:]), gap=query(sites=None),
                late=query(sites=[replace(kw["sites"][0], collected_at=13)]),
                missing=query(calls=None), restricted=query(site_grants=set()),
                mismatch=query(selected_caller=dict(kw["selected_caller"], sourceSha256="0"*64)))


class CallerSitesTest(unittest.TestCase):
    def test_positions(self):
        results = site_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 2, "unknown"), (page["status"], page["count"], page["causation"]))
        self.assertCountEqual(page["references"], [
            dict(locationSha256=sha256(loc).hexdigest(), sourceSha256=sha256(src).hexdigest(), collectedAt=t)
            for loc, src, t in [(b"cart:18", b"runtime-a", 11), (b"cart:27", b"runtime-b", 12)]])
        self.assertEqual("empty", results["empty"]["status"])
        for key, reason in (("gap", "site_gap"), ("late", "site_late"), ("missing", "call_gap"),
                            ("mismatch", "unverified_caller")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("references", results[key])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_edge_and_scope(self):
        data, kw = site_sample()
        site = kw["sites"][0]
        edge = site.edge
        target = edge.callee

        def query(**changes):
            return query_component_caller_sites(data, **dict(kw, **changes))

        self.assertEqual(1, query(sites=[site, site])["count"])
        for key in ("event_grants", "trace_grants", "method_grants", "call_grants"):
            self.assertEqual("restricted", query(**{key: set()})["status"])
        self.assertEqual("restricted", query(site_grants={kw["calls"][1]})["status"])
        self.assertEqual("site_gap", query(site_coverage="partial")["reason"])
        self.assertEqual("unverified_caller", query(callers_page=dict(kw["callers_page"], knownAt=13))["reason"])
        wrong = [replace(edge, caller_module="elsewhere"), replace(edge, source="other"),
                 replace(edge, callee=replace(target, method="different()"))]
        for span in kw["trace_segments"][1:]:
            other = replace(target.segment, execution=span.execution, reference=span.reference
                            if span.execution == target.segment.execution else target.segment.reference)
            wrong.append(replace(edge, callee=replace(target, segment=other)))
        for other in wrong:
            self.assertEqual("empty", query(sites=[replace(site, edge=other)])["status"])
        for patch in (dict(source=""), dict(location=" "), dict(kind="unknown"), dict(collected_at=8)):
            self.assertEqual("site_gap", query(sites=[replace(site, **patch)])["reason"])
