"""Synthetic coverage checks when reopening a security event."""

import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_security_events


class SecuritySourceCoverageTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("north", "stage", "catalog")
        self.events = [
            dict(scope=self.scope, origin=dict(source=name, reference="shared",
                                              occurredAt=2, knownAt=3))
            for name in ("archive", "stream")
        ]
        self.grant = dict(original=True, current=True, mapped=True,
                          references={("archive", "shared"), ("stream", "shared")})

    def read(self, sources, *, source="archive", reference="shared", coverage="complete"):
        return query_security_events(
            self.events, {self.scope: self.grant}, self.scope, 1, 4, 5,
            source=source, reference=reference, coverage=coverage, source_coverage=sources,
        )

    def test_only_selected_origin_must_be_complete_within_complete_window(self):
        sources = {"archive": "complete", "stream": "delayed"}
        self.assertEqual(self.read(sources),
                         dict(status="complete", count=1, events=[self.events[0]["origin"]]))
        self.assertEqual(self.read(sources, source="stream"), dict(status="partial", reason="delayed"))
        self.assertEqual(self.read(sources, coverage="timeout"), dict(status="partial", reason="timeout"))

    def test_incomplete_source_cannot_appear_empty(self):
        self.events.clear()
        self.assertEqual(self.read({"stream": "complete"}), dict(status="partial", reason="gap"))
        self.assertEqual(self.read({"archive": "timeout"}), dict(status="partial", reason="timeout"))
        self.assertEqual(self.read({"archive": "complete"}), dict(status="complete", count=0, events=[]))

    def test_pair_and_current_permission_required_before_coverage(self):
        for query in (dict(source=None), dict(source=None, reference=None), dict(reference=None)):
            self.assertEqual(self.read({}, **query), dict(status="restricted"))
        self.grant["references"].remove(("archive", "shared"))
        for sources in ({}, {"archive": "complete"}, {"archive": "delayed"}):
            self.assertEqual(self.read(sources), dict(status="restricted"))
        self.grant["current"] = False
        self.assertEqual(self.read({}, source="stream"), dict(status="restricted"))
