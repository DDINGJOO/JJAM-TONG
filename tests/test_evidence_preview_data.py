"""Check the synthetic preview against the real index and trace contracts."""
import unittest

from jjamtong.platform.evidence.contracts import prepare
from experiments.web_preview.data import ROOT_METHOD, TRACE_ID, build_sample
from jjamtong.tools.method_evidence.evidence import method_key, method_trace_candidates, query


class PreviewDataTests(unittest.TestCase):
    def setUp(self):
        (self.first, self.second), self.capture, self.config = build_sample()

    def test_two_versions_of_the_same_module_have_distinct_branching_graphs(self):
        a, b = self.first, self.second
        self.assertEqual(["preview-a", "preview-b"], [a["analysisRunId"], b["analysisRunId"]])
        for key in ("repository", "module"):
            self.assertEqual(a["buildIdentity"][key], b["buildIdentity"][key])
        for key in ("build", "revision", "artifactSha256"):
            self.assertNotEqual(a["buildIdentity"][key], b["buildIdentity"][key])
        self.assertNotEqual(a["methods"], b["methods"])
        for index in (a, b):
            for projection in prepare(index).values():
                self.assertEqual(0, projection["coverage"]["danglingCalls"])
                self.assertEqual({"release", "insert" if index is a else "save"},
                                 {call["target"]["name"] for *_, call in projection["edges"]
                                  if call["caller"]["name"] == "reserve"})

    def test_only_matching_build_resolves_the_capture(self):
        observed = query(self.second, self.capture, TRACE_ID, self.config)
        self.assertEqual("OBSERVED", observed["status"])
        self.assertEqual([ROOT_METHOD, "reserve", "save"], [s["method"] for s in observed["spans"]])
        self.assertEqual(["collected", "collected"], [edge["parentState"] for edge in observed["edges"]])
        for span in observed["spans"]:
            self.assertEqual("unique-name-resolved", span["symbolStatus"])
        rejected = query(self.first, self.capture, TRACE_ID, self.config)
        self.assertEqual("MISMATCH", rejected["status"])
        self.assertIn("BUILD_IDENTITY_MISMATCH", rejected["collectionReasons"])
        self.assertEqual([], rejected["spans"])

    def test_method_lookup_distinguishes_unobserved_branch_and_other_build(self):
        for index, name, expected in ((self.first, ROOT_METHOD, "MISMATCH"),
                                      (self.second, ROOT_METHOD, "MATCHED"),
                                      (self.second, "release", "EMPTY")):
            method = next(item for item in index["methods"] if item["name"] == name)
            for analyzer in index["staticEvidence"]:
                result = method_trace_candidates(index, self.capture, analyzer, method_key(method),
                                                 self.config, 10, 0)
                self.assertEqual(expected, result["status"])
                self.assertEqual([TRACE_ID] if expected == "MATCHED" else [],
                                 [trace["traceId"] for trace in result["traces"]])
