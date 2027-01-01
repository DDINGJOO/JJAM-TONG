"""Replay #325 with python3 -B -S -m tests.test_agent_investigation_readiness --demo.

The offline replay prints public API responses for the same synthetic incident
before handoff, with collection problems, with full evidence, and after a grant
is revoked. Run the assertions from the repository root with
python3 -B -S -m unittest discover -s tests -p 'test_agent_investigation_readiness*.py' -v.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope, query_investigation_readiness


def replay():
    scope = Scope("quartz", "canary", "dispatch", "rollout-17", 20)
    request = dict(scope=scope, evidenceType="request", source="span-feed", version="traces-4",
                   originalRef="trace/11", kind="observed", collectedAt=21, knownAt=24,
                   payload="synthetic raw trace")
    asset = dict(request, evidenceType="asset", source="resource-index", version="inventory-8",
                 originalRef="topology/3", kind="candidate", collectedAt=18, knownAt=19,
                 payload="synthetic raw inventory")
    trace_check = dict(requirementId="trace", evidenceType="request", sources=["span-feed"],
                       requiresObservation=True)
    asset_check = dict(requirementId="asset-observation", evidenceType="asset",
                       sources=["resource-index"], requiresObservation=True)
    questions = [dict(questionId="which-request-ran", requirements=[trace_check]),
                 dict(questionId="which-asset-served-it", requirements=[trace_check, asset_check])]
    coverage = {"span-feed": "complete", "resource-index": "complete"}
    grants = dict.fromkeys(coverage, True)

    def read(rows):
        return query_investigation_readiness(
            iter(rows), {scope: True}, scope, questions=questions, source_grants=grants,
            source_coverage=coverage, source_versions={"span-feed": "traces-4",
                                                       "resource-index": "inventory-8"},
            as_of=25, known_at=26, max_age=6, limit=1,
        )

    hypothesis = dict(request, originalRef="hypothesis/side", kind="hypothesis", knownAt=None)
    before = read([hypothesis, request, dict(hypothesis, originalRef=None), asset])
    observed_asset = dict(asset, kind="observed", collectedAt=22, knownAt=25,
                          originalRef="resource-sample/3")
    coverage["resource-index"] = "partial"
    adverse = read([request, dict(request, originalRef="trace/12"), observed_asset])
    coverage["resource-index"] = "complete"
    completed = read([request, observed_asset])
    grants["resource-index"] = False
    return dict(beforeHandoff=before, collectionProblems=adverse, completed=completed,
                afterRevocation=read([request, observed_asset]))


class InvestigationReadinessPublicTest(unittest.TestCase):
    def test_terminal_consumer_can_verify_request_and_ask_for_asset(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp:
            receipt = Path(temp) / "readiness.json"
            with receipt.open("w", encoding="utf-8") as output:
                subprocess.run(
                    [sys.executable, "-B", "-S", "-m", "tests.test_agent_investigation_readiness",
                     "--demo"], cwd=root, stdout=output, check=True, timeout=30,
                )
            responses = json.loads(receipt.read_text(encoding="utf-8"))

        before = responses["beforeHandoff"]
        self.assertEqual(before["status"], "needs-evidence")
        request, handoff = before["questions"]
        self.assertEqual((request["status"], handoff["status"]), ("ready", "needs-evidence"))
        trace = request["requirements"][0]
        self.assertEqual(trace["status"], "confirmed")
        self.assertEqual(trace["sources"]["span-feed"]["records"], [
            dict(source="span-feed", originalRef="trace/11", version="traces-4", kind="observed",
                 collectedAt=21, knownAt=24, freshness="fresh"),
        ])
        self.assertEqual(trace["nextChecks"], [])
        self.assertNotIn("hypothesis/side", json.dumps(before))
        asset = handoff["requirements"][1]
        self.assertEqual(asset["sources"]["resource-index"]["status"], "no-data")
        self.assertEqual(asset["sources"]["resource-index"]["version"], "inventory-8")
        self.assertEqual(asset["nextChecks"], [dict(source="resource-index", reasons=["no-data"],
                                                  action="request-observation")])
        self.assertNotIn("topology/3", json.dumps(before))

        adverse = responses["collectionProblems"]["questions"][1]["requirements"]
        self.assertEqual(adverse[0]["sources"]["span-feed"]["status"], "truncated")
        self.assertEqual(adverse[0]["nextChecks"][0]["action"], "narrow-query")
        self.assertEqual(adverse[1]["sources"]["resource-index"]["status"], "partial")
        self.assertEqual(adverse[1]["nextChecks"][0]["reasons"], ["partial"])
        self.assertEqual(responses["completed"]["status"], "ready")

        revoked = responses["afterRevocation"]
        self.assertEqual(revoked["status"], "needs-evidence")
        self.assertEqual(revoked["questions"][0], request)
        self.assertEqual(revoked["questions"][1]["requirements"][1]["status"],
                         "authorization-restricted")
        self.assertNotIn("resource-index", json.dumps(revoked))
        self.assertNotIn("resource-sample/3", json.dumps(revoked))
        self.assertNotIn("synthetic raw", json.dumps(responses))


if __name__ == "__main__":
    if sys.argv[1:] == ["--demo"]:
        print(json.dumps(replay(), indent=2))
    else:
        unittest.main()
