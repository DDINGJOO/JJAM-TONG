"""Verify a GitHub Actions Gradle source-evidence artifact for local collection."""
from dataclasses import dataclass
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from jjamtong.tools.build_inventory.gradle_source_evidence import SCHEMA as EVIDENCE_SCHEMA

from .collector import GITHUB_ID, ImportError, SourceConfig, Transport, _ArtifactFetcher, _expect

MANIFEST_SCHEMA = "jjamtong.github-gradle-source-evidence.v1"
ARTIFACT_NAME = "jjamtong-gradle-source-{runId}-{runAttempt}"


@dataclass(frozen=True)
class VerifiedGradleSource:
    evidence_bytes: bytes
    revision: str
    repository_id: int
    run_id: str
    run_attempt: str
    artifact_id: str
    archive_sha256: str
    evidence_sha256: str


def fetch_gradle_source(config: SourceConfig, transport: Transport, run_id: str,
                        run_attempt: str) -> VerifiedGradleSource:
    """Return the original evidence bytes for the exact current successful attempt."""
    if not isinstance(run_attempt, str) or not GITHUB_ID.fullmatch(run_attempt):
        raise ValueError("run-attempt must be a positive numeric GitHub Actions attempt")
    fetcher = _ArtifactFetcher(config, transport)
    repository_id = fetcher.repository_id()
    artifact = fetcher.fetch(run_id, repository_id, ARTIFACT_NAME, "source-evidence.json",
                             partial(_verify_bundle, config), run_attempt=run_attempt)
    return VerifiedGradleSource(
        evidence_bytes=artifact.payload_bytes,
        revision=artifact.manifest["revision"],
        repository_id=repository_id,
        run_id=run_id,
        run_attempt=run_attempt,
        artifact_id=artifact.artifact_id,
        archive_sha256=artifact.archive_sha256,
        evidence_sha256=artifact.manifest["evidenceSha256"],
    )


def collect_verified_gradle(source: SourceConfig, artifact: VerifiedGradleSource,
                            checkout: Path, java_home: Path, output: Path, baseline=None):
    """Collect the artifact's exact source bytes through the shared project analyzer."""
    from jjamtong.tools.project_analysis import collect_gradle

    generation = f"gh-{artifact.repository_id}-{artifact.run_id}-{artifact.run_attempt}"
    delivery = {
        "repository": source.repository,
        "repositoryId": artifact.repository_id,
        "workflow": source.workflow,
        "revision": artifact.revision,
        "runId": artifact.run_id,
        "runAttempt": artifact.run_attempt,
        "artifactId": artifact.artifact_id,
        "archiveSha256": artifact.archive_sha256,
        "evidenceSha256": artifact.evidence_sha256,
    }
    with TemporaryDirectory(prefix="jjamtong-gradle-evidence-") as temporary:
        evidence = Path(temporary) / "source-evidence.json"
        evidence.write_bytes(artifact.evidence_bytes)
        return collect_gradle(evidence, checkout, java_home, source.tenant, output,
                              generation, baseline, delivery=delivery)


def _verify_bundle(config, manifest, evidence, evidence_bytes, run, repository_id):
    expected = {
        "schema": MANIFEST_SCHEMA,
        "repository": config.repository,
        "repositoryId": repository_id,
        "revision": run["head_sha"],
        "workflow": config.workflow,
        "runId": str(run["id"]),
        "runAttempt": str(run["run_attempt"]),
    }
    if not isinstance(manifest, dict) or set(manifest) != set(expected) | {"evidenceSha256"}:
        raise ImportError("MANIFEST_FIELDS_MISMATCH")
    evidence_sha = manifest["evidenceSha256"]
    if any(type(manifest[key]) is not type(value) for key, value in expected.items()) or not isinstance(evidence_sha, str):
        raise ImportError("MANIFEST_TYPES_MISMATCH")
    if any(manifest[key] != value for key, value in expected.items()):
        raise ImportError("MANIFEST_METADATA_MISMATCH")
    if sha256(evidence_bytes).hexdigest() != evidence_sha:
        raise ImportError("EVIDENCE_FILE_DIGEST_MISMATCH")

    if _expect(evidence, "SOURCE_EVIDENCE").get("schema") != EVIDENCE_SCHEMA:
        raise ImportError("SOURCE_EVIDENCE_SCHEMA_MISMATCH")
    model = _expect(evidence.get("model"), "GRADLE_MODEL")
    identity = {
        "repository": "https://github.com/" + config.repository,
        "revision": expected["revision"],
        "build": f"gh-{expected['runId']}-{expected['runAttempt']}",
    }
    if any(model.get(key) != value for key, value in identity.items()):
        raise ImportError("BUILD_IDENTITY_MISMATCH")
