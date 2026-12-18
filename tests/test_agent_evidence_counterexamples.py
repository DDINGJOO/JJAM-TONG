"""#15. Each case is an alternative outcome for the read query in #14.

Refs point into either reader's synthetic source records. The deployment
index is an extra source only in the conflict case. No provider is called.
"""
from copy import deepcopy
import json
from pathlib import Path
import unittest


SPECS = Path(__file__).resolve().parents[1] / "specs"
EXAMPLES = SPECS / "examples"

# Expected status, collection coverage, unresolved question and permitted links.
EXPECTED = {
    "complete-scan-without-matches": ("no-data", "complete", "request-execution", []),
    "source-timeout": ("query-failed", "unknown", "source-availability", []),
    "permission-denied": ("authorization-restricted", "unknown", "read-access", []),
    "permission-unmapped": ("authorization-restricted", "unknown", "permission-mapping", []),
    "unsupported-conversion": ("unsupported", "unknown", "record-conversion", []),
    "collection-gap-without-matches": ("partial", "partial", "collection-window", []),
    "only-later-trace": ("partial", "partial", "earlier-request", ["traces/52"]),
    "same-deployment-event": ("correlation-only", "sample", "causal-link",
                              ["traces/41", "traces/52", "events/7"]),
    "incompatible-builds": ("conflict", "sample", "deployment-build",
                            ["traces/52", "deployments/2"]),
}


class AgentCounterexamples(unittest.TestCase):
    def setUp(self):
        path = EXAMPLES / "agent-evidence-counterexamples-v1.json"
        self.example = json.loads(path.read_text(encoding="utf-8"))
        self.responses = self.example["responses"]
        self.assertEqual(self.example["queryFrom"], "agent-evidence-v1.json")
        self.base = json.loads((EXAMPLES / self.example["queryFrom"]).read_text(encoding="utf-8"))

    def test_scope_and_open_evaluation_decisions(self):
        self.assertEqual(self.example["schema"], "agent-evidence-counterexamples.v1")
        self.assertEqual(self.example["issue"], 15)
        self.assertEqual(self.base["issue"], 14)
        self.assertEqual(self.base["query"]["operation"], "read")
        feature = (SPECS / "features/04-agent-evidence.feature").read_text(encoding="utf-8")
        self.assertCountEqual(self.example["scenarios"], [f"BDD-AGT-{i:03d}" for i in range(1, 5)])
        for scenario in self.example["scenarios"]:
            self.assertIn(scenario, feature)
        self.assertEqual(self.example["evaluation"], dict.fromkeys(
            ("analysisSpeed", "accuracy", "questionSet", "baseline", "measurementMethod"), "pending"))

    def check_response(self, case, response):
        status, coverage, gap, refs = EXPECTED[case]
        fields = response.copy()
        links = fields.pop("refs", None)
        self.assertEqual(fields, dict(status=status, coverage=coverage, cause="unknown",
                                      unverified=[gap]))
        self.assertIsInstance(links, list)
        self.assertCountEqual(links, refs)

    def test_alternative_responses(self):
        self.assertEqual(set(self.responses), set(EXPECTED))
        for case, response in self.responses.items():
            with self.subTest(case=case):
                self.check_response(case, response)
        for case in ("permission-unmapped", "unsupported-conversion"):
            self.assertEqual(self.base["limits"][case],
                             {"status": self.responses[case]["status"], "records": []})

    def test_links_support_only_the_stated_relationship(self):
        query = self.base["query"]
        index = self.example["additionalFactForConflict"]
        for reader in ("before", "after"):
            records = self.base[reader]["records"] + [index]
            facts = {row["originalRef"]: row for row in records}
            self.assertEqual(len(facts), len(records))
            for response in self.responses.values():
                for ref in response["refs"]:
                    row = facts[ref]
                    self.assertEqual(row["access"], "team-a:read")
                    self.assertTrue(query["from"] <= row["validAt"] < query["until"])
                    self.assertTrue(row["validAt"] <= row["collectedAt"] <= query["knownAt"])
            earlier, later, event = (facts[key] for key in ("traces/41", "traces/52", "events/7"))
            self.assertLess(earlier["durationMs"], later["durationMs"])
            self.assertEqual(event["relation"], "coincides-with")
            self.assertEqual(event["deployment"], later["deployment"])
            self.assertEqual(index["deployment"], later["deployment"])
            self.assertEqual(index["validAt"], later["validAt"])
            self.assertEqual((index["source"], index["version"], index["relation"], index["build"]),
                             ("deployment-index", "3", "reports-build", "build-A"))
            self.assertNotEqual(index["build"], later["build"])

    def test_nonempty_errors_and_silent_failures_are_rejected(self):
        for case, response in self.responses.items():
            if case == "complete-scan-without-matches":
                continue
            with self.subTest(case=case), self.assertRaises(AssertionError):
                self.check_response(case, self.responses["complete-scan-without-matches"])
            if not response["refs"]:
                for leak in ({"refs": ["traces/52"]}, {"records": self.base["before"]["records"]}):
                    with self.subTest(case=case, field=list(leak)), self.assertRaises(AssertionError):
                        self.check_response(case, dict(response, **leak))

    def test_neither_correlation_nor_conflict_resolves_cause(self):
        for case in ("same-deployment-event", "incompatible-builds"):
            response = deepcopy(self.responses[case])
            response["refs"].reverse()
            self.check_response(case, response)
            for change in ({"cause": "release-2"}, {"unverified": []},
                           {"refs": response["refs"][:-1]}, {"build": "build-B"}):
                with self.subTest(case=case, change=change), self.assertRaises(AssertionError):
                    self.check_response(case, dict(response, **change))
