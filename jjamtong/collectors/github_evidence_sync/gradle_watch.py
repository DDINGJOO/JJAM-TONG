"""Poll one GitHub branch and select a verified Gradle source workspace locally."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import errno
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from urllib.parse import quote, urlencode
from uuid import uuid4

from jjamtong.tools.build_inventory.inventory import load_snapshot
from jjamtong.tools.service_analysis.live import (MAX_INPUT_BYTES, MAX_POINTER_BYTES, SCHEMA,
                                        _entry, _pointer_value, _read, publish_workspace)

from .collector import GITHUB_ID, SHA40, ImportError, SourceConfig, Transport, _ArtifactFetcher, _json
from .gradle_artifact import VerifiedGradleSource, fetch_gradle_source


_RUN_PAGE_SIZE = 30
_WATCH_SCHEMA = "jjamtong.github-gradle-watch.v1"
_EVENTS = ("push", "workflow_dispatch")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_GENERATION = re.compile(r"gh-[1-9][0-9]{0,19}-[1-9][0-9]{0,19}-[1-9][0-9]{0,19}-[0-9a-f]{32}")
_STAGING = re.compile(r"\.gradle-watch-stage-[0-9a-f]{32}")
_COLLECTION_REJECTIONS = {
    3: ("declared input file is missing", "DECLARED_INPUT_MISSING"),
    4: ("source directory must be an existing directory", "SOURCE_ROOT_MISSING"),
}


@dataclass(frozen=True)
class _Run:
    id: str
    attempt: str
    workflow_id: int
    number: int
    status: str
    conclusion: str | None

    @property
    def succeeded(self):
        return self.status == "completed" and self.conclusion == "success"


@dataclass(frozen=True)
class _Publication:
    run_id: str
    run_attempt: str
    revision: str
    current: Path
    baseline: Path | None


def _github_id(value):
    return type(value) is int and GITHUB_ID.fullmatch(str(value)) is not None


def _hex(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _generation_id(receipt):
    identity = {key: value for key, value in receipt.items() if key not in ("source", "workspace")}
    return receipt["generation"] + "-" + sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:32]


def _atomic_document(path, value):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".gradle-watch-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        _sync_directory(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def _sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _run_command(command, *, env, timeout, capture=False, cwd=None):
    with subprocess.Popen(command, cwd=cwd, env=env, text=True, start_new_session=True,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL) as process:
        try:
            stdout, _ = process.communicate(timeout=timeout)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, command)
        return stdout


def _git_environment():
    # Give Git and the analyzer's subprocesses no caller credentials, config,
    # checkout overrides, hooks, or filter drivers. The configured JDK is explicit.
    config = {
        "core.attributesFile": os.devnull,
        "core.hooksPath": os.devnull,
        "core.fsmonitor": "false",
        "core.autocrlf": "false",
        "http.followRedirects": "false",
        "http.lowSpeedLimit": "1000",
        "http.lowSpeedTime": "30",
    }
    env = {
        "PATH": os.defpath,
        "LANG": "C.UTF-8",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_CONFIG_COUNT": str(len(config)),
    }
    for i, (key, value) in enumerate(config.items()):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


def _checkout(source, revision, target, env):
    def git(*args, capture=False):
        try:
            return _run_command(["git", "-C", str(target), *args], env=env, capture=capture, timeout=120)
        except (OSError, subprocess.SubprocessError):
            raise ImportError("CHECKOUT_FAILED") from None

    target.mkdir()
    git("init", "--quiet", "--template=")
    git("remote", "add", "origin", "https://github.com/" + source.repository + ".git")
    git("fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", "origin", revision)
    git("checkout", "--quiet", "--detach", "--no-recurse-submodules", revision)
    if git("rev-parse", "HEAD", capture=True).strip() != revision:
        raise ImportError("CHECKOUT_REVISION_MISMATCH")


def _collect_source(source, artifact, checkout, java_home, output, baseline, env):
    # Keep Git invoked inside the analyzer under exactly the same environment.
    evidence_path = checkout.parent / "source-evidence.json"
    evidence_path.write_bytes(artifact.evidence_bytes)
    artifact_fields = asdict(artifact)
    del artifact_fields["evidence_bytes"]
    request = checkout.parent / "collect.json"
    request.write_text(json.dumps({
        "source": asdict(source), "artifact": artifact_fields, "evidence": str(evidence_path),
        "checkout": str(checkout), "java_home": str(java_home), "output": str(output),
        "baseline": str(baseline) if baseline is not None else None,
    }), encoding="utf-8")
    try:
        _run_command([sys.executable, "-m", "jjamtong.collectors.github_evidence_sync.gradle_watch", str(request)],
                     cwd=Path(__file__).resolve().parents[3], env=env, timeout=240)
    except subprocess.CalledProcessError as exc:
        rejection = _COLLECTION_REJECTIONS.get(exc.returncode)
        raise ImportError(rejection[1] if rejection else "SOURCE_COLLECTION_FAILED") from None
    except (OSError, subprocess.SubprocessError):
        raise ImportError("SOURCE_COLLECTION_FAILED") from None


def _run_collection(request_path):
    from .gradle_artifact import collect_verified_gradle

    request = _json(_read(Path(request_path), MAX_POINTER_BYTES))
    artifact = VerifiedGradleSource(evidence_bytes=Path(request["evidence"]).read_bytes(), **request["artifact"])
    baseline = request["baseline"]
    try:
        collect_verified_gradle(SourceConfig(**request["source"]), artifact, Path(request["checkout"]),
                                Path(request["java_home"]), Path(request["output"]),
                                Path(baseline) if baseline is not None else None)
    except ValueError as exc:
        for code, (message, _) in _COLLECTION_REJECTIONS.items():
            if str(exc) == message:
                return code
        raise
    return 0


class GradleWatcher:
    """Hold an exclusive local publication lock for the lifetime of the watcher."""

    def __init__(self, source: SourceConfig, transport: Transport, java_home: Path, state_dir: Path):
        self.source = source
        self.transport = transport
        self.java_home = Path(java_home).resolve()
        self.state_dir = Path(state_dir).absolute()
        self._api = _ArtifactFetcher(source, transport)
        self._lock = None

    def __enter__(self):
        if self._lock is not None:
            raise ImportError("WATCH_STATE_LOCKED")
        if any(p.is_symlink() and p not in (Path("/tmp"), Path("/var"))
               for p in (self.state_dir, *self.state_dir.parents)):
            raise ImportError("INVALID_WATCH_STATE")
        self.state_dir = self.state_dir.resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.state_dir / "watch.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ImportError("INVALID_WATCH_STATE")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno in (errno.EAGAIN, errno.EACCES):
                    raise ImportError("WATCH_STATE_LOCKED") from None
                raise
            self._discard_stage()
        except BaseException:
            os.close(fd)
            raise
        self._lock = fd
        return self

    def __exit__(self, *_exc):
        os.close(self._lock)
        self._lock = None

    @property
    def _pointer(self):
        return self.state_dir / "workspace.json"

    @property
    def _stage_record(self):
        return self.state_dir / ".gradle-watch-stage.json"

    @property
    def _candidate_pointer(self):
        return self.state_dir / ".gradle-watch-workspace"

    def _discard_stage(self):
        record = self._stage_record
        if record.exists() or record.is_symlink():
            value = _json(_read(record, MAX_POINTER_BYTES))
            if (not isinstance(value, dict) or set(value) != {"stage", "generation"}
                    or not _hex(_STAGING, value["stage"])
                    or value["generation"] is not None and not _hex(_GENERATION, value["generation"])):
                raise ImportError("INVALID_WATCH_STATE")
            stage = self.state_dir / value["stage"]
            if stage.is_symlink():
                raise ImportError("INVALID_WATCH_STATE")
            generation = value["generation"]
            if generation is not None:
                parent = self.state_dir / "generations"
                folder = parent / generation
                if parent.is_symlink() or folder.is_symlink():
                    raise ImportError("INVALID_WATCH_STATE")
                if folder.exists() and not self._points_to(generation):
                    receipt = _json(_read(folder / "receipt.json", MAX_POINTER_BYTES))
                    if (not isinstance(receipt, dict) or not isinstance(receipt.get("generation"), str)
                            or _generation_id(receipt) != generation):
                        raise ImportError("INVALID_WATCH_STATE")
                    shutil.rmtree(folder)
            if stage.exists():
                shutil.rmtree(stage)
            record.unlink()
        self._candidate_pointer.unlink(missing_ok=True)

    def _repository_id(self):
        value = self._api.api("/repos/" + self.source.repository, "REPOSITORY")
        repository_id = value.get("id")
        if not _github_id(repository_id) or value.get("full_name") != self.source.repository:
            raise ImportError("REPOSITORY_IDENTITY_MISMATCH")
        if value.get("private") is not False:
            raise ImportError("PUBLIC_CHECKOUT_REQUIRED")
        return repository_id

    def _scope(self, repository_id):
        return {"schema": _WATCH_SCHEMA, "repository": self.source.repository, "repositoryId": repository_id,
                "workflow": self.source.workflow, "branch": self.source.branch,
                "tenant": self.source.tenant, "javaHome": str(self.java_home)}

    def _binding(self, repository_id):
        path = self.state_dir / "binding.json"
        expected = self._scope(repository_id)
        if path.exists() or path.is_symlink():
            actual = _json(_read(path, MAX_POINTER_BYTES))
            if not isinstance(actual, dict) or type(actual.get("repositoryId")) is not int or actual != expected:
                raise ImportError("WATCH_STATE_BINDING_MISMATCH")
        elif self._pointer.exists() or self._pointer.is_symlink():
            raise ImportError("WATCH_STATE_BINDING_MISSING")
        else:
            _atomic_document(path, expected)

    def _head(self):
        path = f"/repos/{self.source.repository}/branches/{quote(self.source.branch, safe='')}"
        branch = self._api.api(path, "BRANCH")
        commit = branch.get("commit")
        if (branch.get("name") != self.source.branch or not isinstance(commit, dict)
                or not _hex(SHA40, commit.get("sha"))):
            raise ImportError("BRANCH_HEAD_INVALID")
        return commit["sha"]

    def _latest_run(self, head, repository_id):
        base = f"/repos/{self.source.repository}/actions/"
        workflow = self._api.api(base + "workflows/" + quote(self.source.workflow_filename, safe=""), "WORKFLOW")
        workflow_id = workflow.get("id")
        if not _github_id(workflow_id) or workflow.get("path") != self.source.workflow:
            raise ImportError("WORKFLOW_MISMATCH")
        query = urlencode({"branch": self.source.branch, "head_sha": head, "per_page": _RUN_PAGE_SIZE})
        seen_ids, selected = set(), {}
        count = total = 0
        for page in range(1, self.source.pages + 1):
            data = self._api.api(f"{base}workflows/{workflow_id}/runs?{query}&page={page}", "RUN_LIST")
            declared, runs = data.get("total_count"), data.get("workflow_runs")
            if type(declared) is not int or declared < 0 or not isinstance(runs, list) or len(runs) > _RUN_PAGE_SIZE:
                raise ImportError("INVALID_RUN_LIST")
            if page == 1:
                total = declared
            if declared != total or total > self.source.pages * _RUN_PAGE_SIZE:
                raise ImportError("RUN_PAGINATION_INCOMPLETE")
            count += len(runs)
            if count > total:
                raise ImportError("INVALID_RUN_LIST")
            for run in runs:
                if not isinstance(run, dict) or not _github_id(run.get("id")) or run["id"] in seen_ids:
                    raise ImportError("INVALID_RUN_LIST")
                seen_ids.add(run["id"])
                candidate = self._candidate(run, workflow_id, head, repository_id)
                if candidate is not None:
                    if candidate.number in selected:
                        raise ImportError("INVALID_RUN_LIST")
                    selected[candidate.number] = candidate
            if count == total:
                return selected[max(selected)] if selected else None
            if len(runs) != _RUN_PAGE_SIZE:
                raise ImportError("RUN_PAGINATION_INCOMPLETE")
        raise ImportError("RUN_PAGINATION_INCOMPLETE")

    def _candidate(self, run, workflow_id, head, repository_id):
        if (type(run.get("workflow_id")) is not int or run["workflow_id"] != workflow_id or run.get("head_sha") != head
                or run.get("head_branch") != self.source.branch or run.get("event") not in _EVENTS):
            return None
        if any(not isinstance(run.get(key), dict) or run[key].get("id") != repository_id
               or type(run[key]["id"]) is not int for key in ("repository", "head_repository")):
            return None
        if (not _github_id(run.get("run_attempt")) or not _github_id(run.get("run_number"))
                or not isinstance(run.get("status"), str) or not run["status"]
                or run.get("conclusion") is not None and not isinstance(run["conclusion"], str)):
            raise ImportError("INVALID_RUN_LIST")
        return _Run(str(run["id"]), str(run["run_attempt"]), workflow_id, run["run_number"],
                    run["status"], run.get("conclusion"))

    def _prior(self, repository_id):
        if not self._pointer.exists() and not self._pointer.is_symlink():
            return None
        pointer = _pointer_value(_read(self._pointer, MAX_POINTER_BYTES))
        generation = pointer["generation"]
        folder = self.state_dir / "generations" / generation
        expected = folder.relative_to(self.state_dir).as_posix()
        if (pointer["schema"] != SCHEMA or pointer["runtime"] is not None
                or not isinstance(pointer["current"], dict) or pointer["current"].get("path") != expected + "/source.json"
                or pointer["baseline"] is not None and (not isinstance(pointer["baseline"], dict)
                    or pointer["baseline"].get("path") != expected + "/baseline.json")):
            raise ImportError("INVALID_WATCH_PUBLICATION")
        current = _entry(self.state_dir, pointer["current"])
        baseline = _entry(self.state_dir, pointer["baseline"]) if pointer["baseline"] is not None else None
        receipt = _json(_read(folder / "receipt.json", MAX_POINTER_BYTES))
        self._validate_receipt(receipt, repository_id)
        delivery = receipt["gradleSourceDelivery"]
        if (generation != _generation_id(receipt) or receipt.get("source") != str(current)
                or receipt.get("workspace") != str(folder / "workspace.json")
                or receipt.get("watchScope") != self._scope(repository_id)
                or receipt.get("watchInputs") != self._input_digests(pointer)):
            raise ImportError("INVALID_WATCH_PUBLICATION")
        self._verify_snapshots(folder, receipt)
        return _Publication(delivery["runId"], delivery["runAttempt"], delivery["revision"], current, baseline)

    @staticmethod
    def _input_digests(pointer):
        return {key: pointer[key]["sha256"] if pointer[key] is not None else None for key in ("current", "baseline")}

    def _verify_snapshots(self, folder, receipt):
        evidence = receipt["gradleSourceEvidence"]
        build = load_snapshot(folder / "gradle-build-snapshot.json")
        identity = (build.tenant, build.repository, build.revision, build.build,
                    build.manifest_sha256, build.verification_sha256)
        if identity != (self.source.tenant, evidence["repository"], evidence["revision"], evidence["build"],
                        evidence.get("manifestSha256"), evidence.get("verificationSha256")):
            raise ImportError("INVALID_WATCH_BUILD_SNAPSHOT")
        source = _json(_read(folder / "source.json", MAX_INPUT_BYTES))
        service = source.get("service") if isinstance(source, dict) else None
        if (not isinstance(service, dict) or service.get("revision") != evidence["revision"]
                or service.get("dirty") is not False):
            raise ImportError("INVALID_WATCH_SOURCE_SNAPSHOT")

    def _validate_receipt(self, receipt, repository_id):
        if not isinstance(receipt, dict) or receipt.get("status") != "PUBLISHED":
            raise ImportError("INVALID_WATCH_RECEIPT")
        delivery, evidence = receipt.get("gradleSourceDelivery"), receipt.get("gradleSourceEvidence")
        if not isinstance(delivery, dict) or not isinstance(evidence, dict):
            raise ImportError("INVALID_WATCH_RECEIPT")
        revision, run_id, attempt = (delivery.get(key) for key in ("revision", "runId", "runAttempt"))
        if (delivery.get("repository") != self.source.repository or delivery.get("repositoryId") != repository_id
                or type(delivery["repositoryId"]) is not int or delivery.get("workflow") != self.source.workflow
                or not _hex(SHA40, revision) or not _hex(GITHUB_ID, run_id) or not _hex(GITHUB_ID, attempt)
                or not _hex(GITHUB_ID, delivery.get("artifactId")) or not _hex(_SHA256, delivery.get("archiveSha256"))
                or not _hex(_SHA256, delivery.get("evidenceSha256"))
                or receipt.get("generation") != f"gh-{repository_id}-{run_id}-{attempt}"
                or evidence.get("repository") != "https://github.com/" + self.source.repository
                or evidence.get("revision") != revision or evidence.get("build") != f"gh-{run_id}-{attempt}"):
            raise ImportError("INVALID_WATCH_RECEIPT")

    def _publish(self, artifact, head, run, prior):
        stage = self.state_dir / (".gradle-watch-stage-" + uuid4().hex)
        _atomic_document(self._stage_record, {"stage": stage.name, "generation": None})
        try:
            stage.mkdir(mode=0o700)
            checkout = stage / "checkout"
            output = stage / "analysis"
            if prior is None:
                baseline = None
            else:
                baseline = prior.baseline if prior.revision == head else prior.current
            env = {**_git_environment(), "TMPDIR": str(stage)}
            _checkout(self.source, head, checkout, env)
            _collect_source(self.source, artifact, checkout, self.java_home, output, baseline, env)
            receipt_path = output / "receipt.json"
            receipt = _json(_read(receipt_path, MAX_POINTER_BYTES))
            self._validate_receipt(receipt, artifact.repository_id)
            delivery = receipt["gradleSourceDelivery"]
            if any(delivery[key] != getattr(artifact, attr) for key, attr in (
                ("revision", "revision"), ("runId", "run_id"), ("runAttempt", "run_attempt"),
                ("artifactId", "artifact_id"), ("archiveSha256", "archive_sha256"), ("evidenceSha256", "evidence_sha256"),
            )):
                raise ImportError("INVALID_WATCH_RECEIPT")
            self._verify_snapshots(output, receipt)
            staged_pointer = _pointer_value(_read(output / "workspace.json", MAX_POINTER_BYTES))
            receipt["watchScope"] = self._scope(artifact.repository_id)
            receipt["watchInputs"] = self._input_digests(staged_pointer)
            # A deliberate force-push can return to a previously published run.
            # Its new comparison context must receive a distinct generation ID.
            receipt["watchPublicationId"] = uuid4().hex
            generation = _generation_id(receipt)
            generations = self.state_dir / "generations"
            if generations.is_symlink():
                raise ImportError("INVALID_WATCH_STATE")
            generations.mkdir(exist_ok=True, mode=0o700)
            final = generations / generation
            receipt["source"] = str(final / "source.json")
            receipt["workspace"] = str(final / "workspace.json")
            _atomic_document(receipt_path, receipt)
            _atomic_document(self._stage_record, {"stage": stage.name, "generation": generation})
            for path in (output / "source.json", output / "baseline.json", output / "gradle-build-snapshot.json"):
                if path.exists():
                    with path.open("rb") as stream:
                        os.fsync(stream.fileno())
            _sync_directory(output)
            os.replace(output, final)
            _sync_directory(generations)
            candidate = publish_workspace(self._candidate_pointer, generation=generation, current=final / "source.json",
                                          baseline=final / "baseline.json" if baseline is not None else None)
            if self._input_digests(candidate) != receipt["watchInputs"]:
                raise ImportError("INVALID_WATCH_PUBLICATION")

            latest = self._latest_run(head, artifact.repository_id)
            if latest != run or self._candidate(self._api.run(run.id), run.workflow_id, head, artifact.repository_id) != run:
                return {"status": "stale", "reason": "RUN_CHANGED_DURING_COLLECTION"}
            if self._head() != head:
                return {"status": "stale", "reason": "HEAD_CHANGED_DURING_COLLECTION"}
            os.replace(self._candidate_pointer, self._pointer)
            _sync_directory(self.state_dir)
            return {"status": "published", "generation": generation, "workspace": str(self._pointer)}
        finally:
            self._discard_stage()

    def _points_to(self, generation):
        if not self._pointer.exists() and not self._pointer.is_symlink():
            return False
        try:
            return _pointer_value(_read(self._pointer, MAX_POINTER_BYTES))["generation"] == generation
        except (ValueError, OSError):
            # An uncertain pointer must never cause deletion of its input files.
            return True

    def poll(self) -> dict:
        if self._lock is None:
            raise ImportError("WATCH_STATE_NOT_LOCKED")
        result = {}
        try:
            repository_id = self._repository_id()
            self._binding(repository_id)
            prior = self._prior(repository_id)
            head = self._head()
            result["head_sha"] = head
            run = self._latest_run(head, repository_id)
            if run is None:
                return {**result, "status": "pending", "reason": "NO_MATCHING_RUN"}
            result.update(run_id=run.id, run_attempt=run.attempt)
            if not run.succeeded:
                settled = run.status == "completed"
                return {**result, "status": "error" if settled else "pending",
                        "reason": "RUN_UNSUCCESSFUL" if settled else "RUN_IN_PROGRESS"}
            if prior is not None and (prior.revision, prior.run_id, prior.run_attempt) == (head, run.id, run.attempt):
                if self._candidate(self._api.run(run.id), run.workflow_id, head, repository_id) != run:
                    return {**result, "status": "stale", "reason": "RUN_DETAIL_CHANGED"}
                return {**result, "status": "unchanged", "workspace": str(self._pointer)}
            artifact = fetch_gradle_source(self.source, self.transport, run.id, run.attempt)
            if (artifact.revision, artifact.repository_id, artifact.run_id, artifact.run_attempt) != (head, repository_id, run.id, run.attempt):
                raise ImportError("ARTIFACT_HEAD_MISMATCH")
            return {**result, **self._publish(artifact, head, run, prior)}
        except ImportError as exc:
            return {**result, "status": "error", "reason": str(exc)}
        except (OSError, ValueError):
            return {**result, "status": "error", "reason": "WATCH_STATE_OR_PUBLICATION_FAILED"}


if __name__ == "__main__":
    raise SystemExit(_run_collection(sys.argv[1]))
