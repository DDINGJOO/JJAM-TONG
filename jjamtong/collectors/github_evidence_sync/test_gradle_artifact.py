"""Exercise the Gradle transport contract with offline Actions responses."""
import io
import json
import unittest
import warnings
import zipfile
from hashlib import sha256
from unittest.mock import patch

from .collector import ImportError, SourceConfig
from .gradle_artifact import VerifiedGradleSource, fetch_gradle_source


class FixtureTransport:
    def __init__(self, repository="studio-orbit/invoice-engine", workflow="source.yml",
                 branch="main", event="push", run_id=1740, attempt=2, repository_id=983,
                 workflow_id=62, revision="a1" * 20, root="services/invoice/src/main/java"):
        self.config = SourceConfig(repository, workflow, branch, "fixture-tenant")
        self.requested_run, self.requested_attempt = str(run_id), str(attempt)
        self.repository = {"id": repository_id, "full_name": repository}
        self.run = {
            "id": run_id, "run_attempt": attempt, "head_sha": revision,
            "status": "completed", "conclusion": "success", "event": event,
            "head_branch": branch, "workflow_id": workflow_id,
            "repository": {"id": repository_id}, "head_repository": {"id": repository_id},
        }
        self.workflow = {"id": workflow_id, "path": self.config.workflow}
        self.manifest = {
            "schema": "jjamtong.github-gradle-source-evidence.v1", "repository": repository,
            "repositoryId": repository_id, "revision": revision, "workflow": self.config.workflow,
            "runId": str(run_id), "runAttempt": str(attempt),
        }
        self.evidence = {
            "schema": "jjamtong.gradle-source-evidence.v1",
            "model": {"repository": f"https://github.com/{repository}", "revision": revision,
                      "build": f"gh-{run_id}-{attempt}"},
            "sourceRoots": {"paths": [root]},
            "selection": {"sets": ["service"]},
        }
        self.repo_path = f"/repos/{repository}"
        self.run_path = f"{self.repo_path}/actions/runs/{run_id}"
        self.workflow_path = f"{self.repo_path}/actions/workflows/{workflow_id}"
        self.name = f"jjamtong-gradle-source-{run_id}-{attempt}"
        self.artifacts_path = f"{self.run_path}/artifacts?name={self.name}&per_page=100&page=1"
        self.archive_url = f"https://api.github.com{self.repo_path}/actions/artifacts/301/zip"
        self.artifact = {
            "id": 301, "name": self.name, "expired": False, "archive_download_url": self.archive_url,
            "workflow_run": {"id": run_id, "repository_id": repository_id,
                             "head_repository_id": repository_id, "head_branch": branch,
                             "head_sha": revision},
        }
        self.calls = []
        self.package()

    @property
    def evidence_bytes(self):
        return (json.dumps(self.evidence, indent=2) + "\n").encode("utf-8")

    def package(self, *, raw_evidence=None, extra=()):
        evidence = self.evidence_bytes
        manifest = {"evidenceSha256": sha256(evidence).hexdigest(), **self.manifest}
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("source-evidence.json", evidence if raw_evidence is None else raw_evidence)
            for name, payload in extra:
                archive.writestr(name, payload)
        self.archive = output.getvalue()
        self.artifact["size_in_bytes"] = len(self.archive)
        self.artifact["digest"] = "sha256:" + sha256(self.archive).hexdigest()

    def json(self, path):
        self.calls.append(path)
        return {
            self.repo_path: self.repository, self.run_path: self.run, self.workflow_path: self.workflow,
            self.artifacts_path: {"total_count": 1, "artifacts": [self.artifact]},
        }[path]

    def bytes(self, url):
        self.calls.append(url)
        if url != self.archive_url:
            raise AssertionError("unexpected artifact download URL")
        return self.archive

    def fetch(self):
        return fetch_gradle_source(self.config, self, self.requested_run, self.requested_attempt)


class GradleArtifactTests(unittest.TestCase):
    def test_verifies_and_returns_exact_bytes_for_distinct_workflows(self):
        sources = [
            FixtureTransport(),
            FixtureTransport("harbor-labs/route-catalog", ".github/workflows/export-java.yaml",
                             "release/catalog", "workflow_dispatch", 68947, 4, 1761, 115,
                             "4b" * 20, "components/routing/server/impl"),
        ]
        for source in sources:
            with self.subTest(repository=source.config.repository):
                self.assertEqual(VerifiedGradleSource(
                    evidence_bytes=source.evidence_bytes,
                    revision=source.manifest["revision"], repository_id=source.repository["id"],
                    run_id=source.manifest["runId"], run_attempt=source.manifest["runAttempt"],
                    artifact_id="301", archive_sha256=sha256(source.archive).hexdigest(),
                    evidence_sha256=sha256(source.evidence_bytes).hexdigest(),
                ), source.fetch())
                self.assertEqual([
                    source.repo_path, source.run_path, source.workflow_path, source.artifacts_path,
                    source.archive_url, source.run_path, source.workflow_path, source.repo_path,
                    source.artifacts_path,
                ], source.calls)

    def test_rejects_wrong_attempt_even_with_same_revision(self):
        source = FixtureTransport(attempt=3)
        with self.assertRaisesRegex(ImportError, "^RUN_ATTEMPT_MISMATCH$"):
            fetch_gradle_source(source.config, source, "1740", "2")
        self.assertNotIn(source.artifacts_path, source.calls)
        self.assertNotIn(source.archive_url, source.calls)
        calls = list(source.calls)
        with self.assertRaisesRegex(ValueError, "^run-attempt must be"):
            fetch_gradle_source(source.config, source, "1740", "03")
        self.assertEqual(calls, source.calls)

    def test_rejects_wrong_run_repository_workflow_or_archive_url_before_download(self):
        cases = [
            ("repository", "id", "983", "REPOSITORY_IDENTITY_MISMATCH"),
            ("run", "id", 1750, "RUN_ID_MISMATCH"),
            ("run", "event", "pull_request", "RUN_NOT_ALLOWED"),
            ("run", "conclusion", "failure", "RUN_NOT_ALLOWED"),
            ("run", "status", "in_progress", "RUN_NOT_ALLOWED"),
            ("run", "head_branch", "other", "RUN_NOT_ALLOWED"),
            ("run", "head_repository", {"id": 111}, "RUN_REPOSITORY_MISMATCH"),
            ("workflow", "id", 61, "WORKFLOW_MISMATCH"),
            ("workflow", "path", ".github/workflows/test.yml", "WORKFLOW_MISMATCH"),
            ("artifact", "name", "jjamtong-gradle-source-1740-1", "UNAVAILABLE"),
            ("artifact", "archive_download_url", FixtureTransport().archive_url + ";other",
             "ARTIFACT_METADATA_INCOMPLETE"),
        ]
        for metadata, key, value, reason in cases:
            source = FixtureTransport()
            getattr(source, metadata)[key] = value
            with self.subTest(metadata=metadata, key=key), self.assertRaisesRegex(ImportError, f"^{reason}$"):
                source.fetch()
            self.assertTrue(all(path.startswith("/") for path in source.calls))

    def test_rejects_manifest_contract_and_evidence_byte_mismatches(self):
        cases = [
            ("runAttempt", "1", "MANIFEST_METADATA_MISMATCH"),
            ("runAttempt", 2, "MANIFEST_TYPES_MISMATCH"),
            ("repositoryId", "983", "MANIFEST_TYPES_MISMATCH"),
            ("revision", "de" * 20, "MANIFEST_METADATA_MISMATCH"),
            ("workflow", "source.yml", "MANIFEST_METADATA_MISMATCH"),
            ("extra", "value", "MANIFEST_FIELDS_MISMATCH"),
            ("evidenceSha256", "A" * 64, "EVIDENCE_FILE_DIGEST_MISMATCH"),
        ]
        for key, value, reason in cases:
            source = FixtureTransport()
            source.manifest[key] = value
            source.package()
            with self.subTest(key=key, value=value), self.assertRaisesRegex(ImportError, f"^{reason}$"):
                source.fetch()
        source = FixtureTransport()
        source.package(raw_evidence=source.evidence_bytes.rstrip())
        with self.assertRaisesRegex(ImportError, "^EVIDENCE_FILE_DIGEST_MISMATCH$"):
            source.fetch()

    def test_rejects_identity_conflicts_even_with_valid_manifest_and_hashes(self):
        for key, value in (("repository", "https://github.com/other/target"),
                           ("revision", "de" * 20), ("build", "gh-1740-1")):
            source = FixtureTransport()
            source.evidence["model"][key] = value
            source.package()
            with self.subTest(key=key), self.assertRaisesRegex(ImportError, "^BUILD_IDENTITY_MISMATCH$"):
                source.fetch()
        source = FixtureTransport()
        source.evidence["schema"] = "jjamtong.gradle-source-evidence.v2"
        source.package()
        with self.assertRaisesRegex(ImportError, "^SOURCE_EVIDENCE_SCHEMA_MISMATCH$"):
            source.fetch()

    def test_rejects_archive_hash_mismatch(self):
        source = FixtureTransport()
        source.artifact["digest"] = "sha256:" + "0" * 64
        with self.assertRaisesRegex(ImportError, "^ARCHIVE_DIGEST_MISMATCH$"):
            source.fetch()

    def test_rejects_archive_entries_and_oversized_or_invalid_json(self):
        cases = [
            ({"extra": [("../outside.json", b"{} b")]}, "INVALID_ARCHIVE_CONTENTS"),
            ({"extra": [("source-evidence.json", b"{} b")]}, "INVALID_ARCHIVE_CONTENTS"),
            ({"raw_evidence": b" " * (10 * 1024 * 1024 + 1)}, "INVALID_ARCHIVE_CONTENTS"),
            ({"raw_evidence": b'{"model":{"build":"x","build":"y"}}'}, "DUPLICATE_JSON_KEY"),
            ({"raw_evidence": b'{"model":{"invalid":NaN}}'}, "INVALID_JSON_CONSTANT"),
        ]
        for overrides, reason in cases:
            source = FixtureTransport()
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                source.package(**overrides)
            with self.subTest(reason=reason), self.assertRaisesRegex(ImportError, f"^{reason}$"):
                source.fetch()

    def test_rejects_rewrite_of_run_repository_or_artifact_after_download(self):
        cases = [
            ("run", {"run_attempt": 3}, "RUN_METADATA_CHANGED"),
            ("repository", {"id": 1000}, "REPOSITORY_IDENTITY_MISMATCH"),
            ("workflow", {"path": ".github/workflows/replacement.yml"}, "WORKFLOW_MISMATCH"),
            ("artifact", {"digest": "sha256:" + "0" * 64}, "ARTIFACT_METADATA_CHANGED"),
        ]
        for metadata, changes, reason in cases:
            source = FixtureTransport()
            original_download = source.bytes

            def download(url):
                archive = original_download(url)
                setattr(source, metadata, {**getattr(source, metadata), **changes})
                return archive

            with self.subTest(metadata=metadata), patch.object(source, "bytes", side_effect=download):
                with self.assertRaisesRegex(ImportError, f"^{reason}$"):
                    source.fetch()
                self.assertIn(source.archive_url, source.calls)
