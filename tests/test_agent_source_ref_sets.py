"""Select multiple original references per authorized source in #14."""

import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_agent_sources


class AgentSourceRefSetsTest(unittest.TestCase):
    scope = Scope("lab", "east", "queue", "b3", 6)
    row = dict(scope=scope, source="stream", originalRef="A", version="2", collectedAt=5)
    refs = {"stream": {"A", "B"}, "index": frozenset({"a", "C"})}

    def read(self, rows, **options):
        return query_agent_sources(rows, {self.scope: True}, self.scope,
                                   source_coverage={"stream": "complete", "index": "complete"},
                                   **options)

    def test_source_isolation_before_limits_and_gaps_after_limit(self):
        rows = [dict(self.row, source=source, originalRef=ref)
                for source in ("stream", "index") for ref in ("a", "A", "B", "C")]
        rows.append(dict(self.row, source="index", originalRef=None))
        result = self.read(rows, source_ref_sets=self.refs, source_limits={"stream": 2, "index": 1})
        self.assertEqual(result["status"], "truncated")
        stream, index = result["sources"]["stream"], result["sources"]["index"]
        self.assertEqual(stream["status"], "complete")
        self.assertEqual([r["originalRef"] for r in stream["records"]], ["A", "B"])
        self.assertEqual([r["originalRef"] for r in index["records"]], ["a"])
        self.assertEqual(index["gaps"], ["missing-origin"])

    def test_intersection_can_be_empty(self):
        rows = [self.row, dict(self.row, originalRef="B"), dict(self.row, source="index"),
                dict(self.row, source="index", originalRef="C")]
        sources = self.read(rows, source_ref_sets=self.refs,
                            source_refs={"stream": "B", "index": "A"})["sources"]
        self.assertEqual([r["originalRef"] for r in sources["stream"]["records"]], ["B"])
        self.assertEqual(sources["index"]["status"], "no-data")

    def test_only_authorized_sources_require_sets(self):
        result = self.read([self.row], source_grants={"stream": True},
                           source_ref_sets={"stream": {"A"}})
        self.assertEqual(result["gaps"], ["authorization-restricted"])
        self.assertEqual(list(result["sources"]), ["stream"])
        self.assertEqual(result["sources"]["stream"]["status"], "complete")
        self.assertEqual(self.read(None, source_grants={}, source_ref_sets={}),
                         {"status": "authorization-restricted", "records": []})

    def test_invalid_or_missing_sets_fail_before_scan(self):
        invalid = [{"A"}, {"stream": {"A"}}]
        invalid.extend({"stream": {"A"}, "index": value}
                       for value in (None, set(), "C", ["C"], {"C", " "}, {1}))
        for refs in invalid:
            with self.subTest(refs=refs), self.assertRaises(ValueError):
                self.read(None, source_ref_sets=refs)
