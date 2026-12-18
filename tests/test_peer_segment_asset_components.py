from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_segment_asset_events import asset_event_sample
from jjamtong.tools.evidence_web.flow_join import (
    SyntheticBuildManifest, query_peer_segment_asset_events, query_peer_segment_asset_components,
)


def component_sample(evidence=None, before=False):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_peer_segment_asset_contacts": evidence["assetContacts"]})
    data, kw = asset_event_sample(prior, before)
    if evidence is None:
        events = query_peer_segment_asset_events(data, **kw)
    else:
        events = evidence["parallel"]["pm_core_peer_segment_asset_events"]["before" if before else "synthetic"]
    run = kw["asset_events"][0].execution
    manifest = SyntheticBuildManifest(run, "inventory", 12, (("parser", "1" if before else "2"),))
    return data, dict(kw, events_page=events, selected_event=events["references"][0],
                      manifests=(manifest,), manifest_grants={run}, manifest_coverage="complete")


def component_results(evidence):
    data, kw = component_sample(evidence)
    previous, old = component_sample(evidence, True)
    manifest, = kw["manifests"]

    def query(**changes):
        return query_peer_segment_asset_components(data, **dict(kw, **changes))

    return dict(actual=query_peer_segment_asset_components(data),
                before=query_peer_segment_asset_components(previous, **old), synthetic=query(),
                missing=query(manifests=()), late=query(manifests=(replace(manifest, known_at=13),)),
                empty=query(manifests=(replace(manifest, components=()),)),
                other=query(manifests=old["manifests"]), gap=query(manifest_coverage="partial"),
                access=query(manifest_grants=set()), mismatch=query(selected_event=old["selected_event"]))


class ComponentTest(unittest.TestCase):
    def test_inventory(self):
        results = component_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        for phase, version in (("before", b"1"), ("synthetic", b"2")):
            page = results[phase]
            self.assertEqual(("complete", 1, "unknown", "unknown"),
                             tuple(page[k] for k in ("status", "count", "execution", "causation")))
            self.assertEqual([dict(nameSha256=sha256(b"parser").hexdigest(),
                                   versionSha256=sha256(version).hexdigest(),
                                   sourceSha256=sha256(b"inventory").hexdigest(), knownAt=12)],
                             page["components"])
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual([], results["empty"]["components"])
        self.assertEqual("partial", results["gap"]["status"])
        self.assertEqual("restricted", results["access"]["status"])
        for key, reason in (("missing", "missing_manifest"), ("late", "late_manifest"),
                            ("other", "missing_manifest"), ("mismatch", "unverified_component_event")):
            self.assertEqual(("unknown", reason), (results[key]["status"], results[key]["reason"]))
            self.assertNotIn("components", results[key])

    def test_execution_scope(self):
        data, kw = component_sample()
        manifest, = kw["manifests"]
        for change in (dict(organization="other"), dict(environment="other"), dict(service="other"),
                       dict(resource=("cluster", "east", "next")), dict(deployment="other"), dict(build="e"*64)):
            other = replace(manifest, execution=replace(manifest.execution, **change),
                            components=(("parser", "3"),))
            page = query_peer_segment_asset_components(data, **dict(kw, manifests=(manifest, other)))
            self.assertEqual(1, page["count"])
            self.assertEqual(sha256(b"2").hexdigest(), page["components"][0]["versionSha256"])

    def test_replay_and_gaps(self):
        data, kw = component_sample()
        for change in (dict(event_grants={}), dict(manifest_grants=set()), dict(segment_grants=set())):
            self.assertEqual(dict(origin="synthetic", status="restricted"),
                             query_peer_segment_asset_components(data, **dict(kw, **change)))
        for key in ("events_page", "selected_event", "selected_request", "selected_asset"):
            changed = dict(kw[key], knownAt=12.0)
            page = query_peer_segment_asset_components(data, **dict(kw, **{key: changed}))
            self.assertEqual("unknown", page["status"])
            self.assertNotIn("components", page)
        for change in (dict(known_at=True), dict(source=""), dict(components=(("name", ""),)),
                       dict(components=tuple(("lib", str(i)) for i in range(51)))):
            item = replace(kw["manifests"][0], **change)
            page = query_peer_segment_asset_components(data, **dict(kw, manifests=(item,)))
            self.assertEqual("partial", page["status"])
            self.assertNotIn("components", page)
