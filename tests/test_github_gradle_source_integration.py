"""Bind a simulated Actions delivery to actual Gradle, Git and API results."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import zipfile

from tests.test_gradle_export_integration import GRADLE, JAVA_HOME, controller, git, make_checkout, produce, source_api, write
from jjamtong.collectors.github_evidence_sync import __main__ as sync

REPOSITORY = "shipping-team/warehouse"
REPOSITORY_ID = 410
WORKFLOW = ".github/workflows/java-sources.yaml"
BRANCH = "release/warehouse"


class OfflineActions:
    def __init__(self, spec, run_id, attempt, evidence_path):
        self.run_id, self.attempt = run_id, attempt
        self.revision = spec["revision"]
        self.artifact_id = run_id + 100
        self.base = f"/repos/{REPOSITORY}/actions"
        self.download_url = f"https://api.github.com{self.base}/artifacts/{self.artifact_id}/zip"
        source = evidence_path.read_bytes()
        manifest = {"schema": "jjamtong.github-gradle-source-evidence.v1", "repository": REPOSITORY,
                    "repositoryId": REPOSITORY_ID, "revision": self.revision, "workflow": WORKFLOW,
                    "runId": str(run_id), "runAttempt": str(attempt),
                    "evidenceSha256": hashlib.sha256(source).hexdigest()}
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("source-evidence.json", source)
        self.archive = stream.getvalue()
        self.digest = hashlib.sha256(self.archive).hexdigest()

    def json(self, path):
        if path == f"/repos/{REPOSITORY}":
            return {"id": REPOSITORY_ID, "full_name": REPOSITORY}
        if path == self.base + "/workflows/23":
            return {"id": 23, "path": WORKFLOW}
        run_path = f"{self.base}/runs/{self.run_id}"
        if path in (run_path, f"{run_path}/attempts/{self.attempt}"):
            return {"id": self.run_id, "run_attempt": self.attempt, "head_sha": self.revision,
                    "conclusion": "success", "status": "completed", "event": "push", "head_branch": BRANCH,
                    "workflow_id": 23, "repository": {"id": REPOSITORY_ID}, "head_repository": {"id": REPOSITORY_ID}}
        url = urlsplit(path)
        if url.path == run_path + "/artifacts":
            name, = parse_qs(url.query)["name"]
            assert name == f"jjamtong-gradle-source-{self.run_id}-{self.attempt}", name
            return {"total_count": 1, "artifacts": [{"name": name, "id": self.artifact_id, "expired": False,
                     "size_in_bytes": len(self.archive), "digest": f"sha256:{self.digest}",
                     "archive_download_url": self.download_url,
                     "workflow_run": {"id": self.run_id, "repository_id": REPOSITORY_ID,
                                      "head_repository_id": REPOSITORY_ID, "head_branch": BRANCH,
                                      "head_sha": self.revision}}]}
        raise AssertionError(path)

    def bytes(self, url):
        assert url == self.download_url, url
        return self.archive


def commit(root):
    git(root, "add", ".")
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "New API")


def delivery(root, spec, parent, run_id, attempt):
    parent.mkdir()
    spec = {**spec, "repository": f"https://github.com/{REPOSITORY}",
            "revision": git(root, "rev-parse", "HEAD"), "build": f"gh-{run_id}-{attempt}"}
    return OfflineActions(spec, run_id, attempt, produce(root, json.dumps(spec), parent))


def pull(actions, checkout, output, baseline=None):
    argv = ["pull-gradle", "--repository", REPOSITORY, "--workflow", WORKFLOW, "--branch", BRANCH,
            "--tenant", "warehouse-fixture", "--run-id", str(actions.run_id), "--run-attempt", str(actions.attempt),
            "--checkout", str(checkout), "--java-home", JAVA_HOME, "--output", str(output)]
    if baseline is not None:
        argv.extend(("--baseline", str(baseline)))
    errors = io.StringIO()
    with patch.dict(os.environ, {"JJAMTONG_GITHUB_TOKEN": "offline-fixture"}), \
            patch.object(sync, "GitHubTransport", return_value=actions), \
            redirect_stderr(errors), redirect_stdout(io.StringIO()):
        return sync.main(argv), errors.getvalue()


@unittest.skipUnless(GRADLE and JAVA_HOME, "Set JJAMTONG_TEST_GRADLE and JJAMTONG_TEST_JAVA_HOME")
class GitHubGradleSourceIntegrationTest(unittest.TestCase):
    def test_two_versions_and_retry_from_wrong_checkout_or_missing_generated_java(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp).resolve()
            root, spec, _ = make_checkout(parent, relocated=False)
            git(root, "remote", "set-url", "origin", f"https://github.com/{REPOSITORY}.git")
            write(root, "build.gradle", "plugins { id 'java' }\nsourceSets.main.java.srcDir('build/generated/java')\n")
            generated_path = "build/generated/java/ledger/GeneratedLedger.java"
            generated_java = "package ledger; public class GeneratedLedger {}\n"
            write(root, generated_path, generated_java)
            commit(root)
            before = delivery(root, spec, parent / "before", 801, 1)
            previous = parent / "previous-workspace"
            self.assertEqual(pull(before, root, previous), (0, ""))
            with source_api(previous / "workspace.json") as get:
                self.assertEqual(get("summary")["service"]["revision"], before.revision)
                self.assertEqual([item["path"] for item in get("endpoints")["items"]], ["/ledger/report"])

            controller(root, "src/main/java", "ledger", "/ledger/audit")
            commit(root)
            after = delivery(root, spec, parent / "after", 803, 2)

            stale = parent / "stale-workspace"
            status, error = pull(before, root, stale)
            self.assertEqual(status, 1)
            self.assertIn("does not match the clean checkout", error)
            self.assertFalse(stale.exists())
            self.assertFalse((stale / "workspace.json").exists())

            (root / generated_path).unlink()
            self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=all"), "")
            current = parent / "current-workspace"
            status, error = pull(after, root, current)
            self.assertEqual(status, 1, error)
            self.assertIn("declared input file is missing", error)
            self.assertFalse(current.exists())
            write(root, generated_path, generated_java)
            self.assertEqual(pull(after, root, current, previous / "source.json"), (0, ""))
            receipt = json.loads((current / "receipt.json").read_text(encoding="utf-8"))
            self.assertEqual(receipt["generation"], f"gh-{REPOSITORY_ID}-803-2")
            self.assertEqual(receipt["gradleSourceDelivery"]["archiveSha256"], after.digest)
            self.assertEqual(receipt["gradleSourceDelivery"]["revision"], after.revision)
            self.assertEqual(receipt["gradleSourceEvidence"]["revision"], after.revision)
            with source_api(current / "workspace.json") as get:
                summary = get("summary")
                self.assertEqual(summary["service"]["revision"], after.revision)
                self.assertEqual(summary["comparison"]["baseline"]["revision"], before.revision)
                routes = {item["path"]: item for item in get("endpoints")["items"]}
                self.assertEqual({route: item["changeStatus"] for route, item in routes.items()},
                                 {"/ledger/audit": "ADDED", "/ledger/report": "REMOVED"})
                self.assertEqual(get("graph", method_id=routes["/ledger/audit"]["handlerId"])["snapshotIdentity"]["revision"],
                                 after.revision)


if __name__ == "__main__":
    unittest.main()
