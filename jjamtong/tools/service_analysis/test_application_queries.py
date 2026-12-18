"""Consumer boundaries for optional, source-only application candidate evidence."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from .test_workspace import fixture
from .workspace import SourceWorkspace
from .__main__ import SERVICE_ROUTES
from .live import LiveSourceWorkspace, publish_workspace
from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.platform.evidence.contracts import VersionMismatch


def discovery(records=()):
    return {"schema": "jjamtong.source-applications.v1", "policy": "spring-static-run.v1",
            "status": "CANDIDATES_ONLY", "records": list(records),
            "limitations": [{"code": "SOURCE_ONLY", "message": "Not startup or registered API proof."}]}


def candidate(number=1, **changes):
    return {"id": str(number) * 64, "module": "web", "className": "sample.Board",
            "ownerMethodId": "handler", "path": "web/src/main/java/sample/Board.java",
            "line": number + 2, "column": 3, "kind": "SPRING_APPLICATION_STATIC_RUN",
            "status": "CANDIDATE", "typeEvidence": "EXPLICIT_IMPORT",
            "reasonCodes": ["UNSUPPORTED_SIGNATURE"] if changes.get("status") == "UNRESOLVED" else ["EXPLICIT_IMPORT"],
            **changes}


class ApplicationQueryTests(unittest.TestCase):
    def workspace(self, current, baseline=None):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        paths = []
        for name, data in (("current", current), ("baseline", baseline)):
            if data is not None:
                path = root / (name + ".json")
                path.write_text(json.dumps(data))
                paths.append(path)
        return SourceWorkspace(*paths)

    def test_legacy_absence_is_not_zero_apps_and_does_not_change_endpoints(self):
        workspace = self.workspace(fixture())
        result = workspace.applications({})
        self.assertEqual(result["availability"], "NOT_COLLECTED")
        self.assertIsNone(result["total"])
        self.assertEqual(result["items"], [])
        self.assertEqual(workspace.endpoints({})["total"], 2)

    def test_collected_empty_is_candidate_only_with_source_identity(self):
        data = fixture()
        data["applicationDiscovery"] = discovery()
        result = self.workspace(data).applications({})
        self.assertEqual(result["availability"], "CANDIDATES_ONLY")
        self.assertEqual(result["total"], 0)
        self.assertEqual(result["sourceIdentity"]["sourceSha256"], "b" * 64)
        self.assertTrue(result["limitations"])

    def test_explicit_old_and_new_policies_preserve_identity_but_unknown_policy_is_invalid(self):
        for policy in ("spring-static-run.v1", "spring-static-run.v2", "spring-static-run.v999"):
            with self.subTest(policy=policy):
                data = fixture()
                data["applicationDiscovery"] = {**discovery([candidate()]), "policy": policy}
                result = self.workspace(data).applications({})
                if policy.endswith("v999"):
                    self.assertEqual("INVALID", result["availability"])
                    self.assertIsNone(result["total"])
                else:
                    self.assertEqual("CANDIDATES_ONLY", result["availability"])
                    self.assertEqual(policy, result["policy"])
                    self.assertEqual("b" * 64, result["sourceIdentity"]["sourceSha256"])

    def test_pagination_and_baseline_never_merge_two_versions(self):
        current, baseline = fixture(), fixture()
        current["applicationDiscovery"] = discovery([candidate(2), candidate(1)])
        baseline["applicationDiscovery"] = discovery([candidate(3)])
        workspace = self.workspace(current, baseline)
        first = workspace.applications({"module": "web", "limit": "1"})
        second = workspace.applications({"offset": "1", "limit": "1"})
        self.assertEqual([first["items"][0]["line"], second["items"][0]["line"]], [3, 4])
        self.assertTrue(first["hasMore"])
        self.assertFalse(second["hasMore"])
        self.assertEqual(first["statusCounts"], {"CANDIDATE": 2, "UNRESOLVED": 0, "UNSUPPORTED": 0})
        self.assertEqual(first["statusCounts"], second["statusCounts"])
        previous = workspace.applications({"version": "baseline"})
        self.assertEqual(previous["snapshotVersion"], "baseline")
        self.assertEqual([x["line"] for x in previous["items"]], [5])

    def test_unknown_and_failed_parse_keep_partial_result(self):
        for changed in ("unknown", "parse-failure"):
            with self.subTest(changed=changed):
                data = fixture()
                data["applicationDiscovery"] = discovery([candidate(status="UNRESOLVED")])
                if changed == "parse-failure":
                    data["applicationDiscovery"] = discovery()
                    data["metrics"]["failedFiles"] = 1
                result = self.workspace(data).applications({})
                self.assertEqual(result["availability"], "PARTIAL")
                self.assertEqual(result["statusCounts"]["UNRESOLVED"], int(changed == "unknown"))

    def test_invalid_collection_is_not_successful_empty_evidence(self):
        for bad in (None, discovery([candidate(module="missing")]),
                    discovery([candidate(ownerMethodId="absent")]),
                    discovery([candidate(path="../private.java")]),
                    discovery([candidate(), candidate()])):
            with self.subTest(bad=bad):
                data = fixture()
                data["applicationDiscovery"] = bad
                result = self.workspace(data).applications({})
                self.assertEqual(result["availability"], "INVALID")
                self.assertIsNone(result["total"])

    def test_contradictory_status_or_unknown_reason_is_invalid(self):
        records = (candidate(typeEvidence="AMBIGUOUS_OR_SHADOWED"), candidate(reasonCodes=[]),
                   candidate(reasonCodes=["EXTERNAL_STARTUP_PROVED"]), candidate(typeEvidence="UNKNOWN_NEW_TYPE"),
                   candidate(ownerMethodId=None), candidate(reasonCodes=["UNSUPPORTED_SIGNATURE"]))
        for record in records:
            with self.subTest(record=record):
                data = fixture()
                data["applicationDiscovery"] = discovery([record])
                self.assertEqual(self.workspace(data).applications({})["availability"], "INVALID")

    def test_response_whitelist_and_query_budget(self):
        data = fixture()
        data["applicationDiscovery"] = discovery([candidate(arguments="never-return-this")])
        workspace = self.workspace(data)
        self.assertNotIn("never-return-this", json.dumps(workspace.applications({})))
        for params in ({"limit": "0"}, {"limit": "101"}, {"offset": "-1"},
                       {"version": "future"}, {"module": "absent"}, {"q": "unsupported"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                workspace.applications(params)

    def test_http_route_preserves_query_validation_and_candidate_state(self):
        data = fixture()
        data["applicationDiscovery"] = discovery([candidate()])
        server = WorkspaceServer(self.workspace(data), 0, routes=SERVICE_ROUTES)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = "http://127.0.0.1:%s/api/service/applications" % server.server_port
        with urlopen(base + "?module=web&limit=1", timeout=5) as response:
            result = json.load(response)
        self.assertEqual(result["availability"], "CANDIDATES_ONLY")
        self.assertEqual(result["items"][0]["id"], candidate()["id"])
        with self.assertRaises(HTTPError) as raised:
            urlopen(base + "?limit=101", timeout=5)
        self.assertEqual(raised.exception.code, 400)

    def test_live_publication_rejects_stale_generation_and_keeps_baseline_separate(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        current, previous = fixture(), fixture()
        current["applicationDiscovery"] = discovery([candidate()])
        for name, data in (("current", current), ("previous", previous)):
            (root / (name + ".json")).write_text(json.dumps(data))
        pointer = root / "workspace.json"
        publish_workspace(pointer, generation="one", current=root / "previous.json")
        live = LiveSourceWorkspace(pointer)
        self.assertEqual(live.applications({})["availability"], "NOT_COLLECTED")
        publish_workspace(pointer, generation="two", current=root / "current.json", baseline=root / "previous.json")
        self.assertEqual(live.applications({"workspace_generation": "two"})["items"][0]["id"], candidate()["id"])
        self.assertEqual(live.applications({"version": "baseline"})["availability"], "NOT_COLLECTED")
        with self.assertRaises(VersionMismatch):
            live.applications({"workspace_generation": "one"})


if __name__ == "__main__":
    unittest.main()
