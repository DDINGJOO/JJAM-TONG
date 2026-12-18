"""Exercise watcher publication, restart, and GitHub races with offline Actions."""
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, quote, urlsplit

from jjamtong.tools.build_inventory.inventory import capture, save_snapshot
from jjamtong.tools.service_analysis.live import LiveSourceWorkspace, publish_workspace

from . import gradle_watch
from .collector import ImportError
from .gradle_watch import _checkout, _collect_source
from .test_gradle_artifact import FixtureTransport


class Actions:
    def __init__(self, delivery):
        self.source = delivery.config
        self.deliveries = []
        self.downloads = []
        self.calls = []
        self.listed = None
        self.repository = {**delivery.repository, "private": False}
        self.workflow = delivery.workflow
        self.head = delivery.run["head_sha"]
        self.add(delivery, number=1)

    def add(self, delivery, number):
        delivery.run["run_number"] = number
        artifact_id = delivery.run["id"] + 100_000
        delivery.archive_url = f"https://api.github.com{delivery.repo_path}/actions/artifacts/{artifact_id}/zip"
        delivery.artifact.update(id=artifact_id, archive_download_url=delivery.archive_url)
        self.deliveries.append(delivery)
        return delivery

    def json(self, path):
        self.calls.append(path)
        root = f"/repos/{self.source.repository}"
        branch = quote(self.source.branch, safe="")
        workflows = f"{root}/actions/workflows/"
        workflow_id = self.workflow["id"]
        if path == root:
            return self.repository
        if path == f"{root}/branches/{branch}":
            return {"name": self.source.branch, "commit": {"sha": self.head}}
        if path in (workflows + self.source.workflow_filename, workflows + str(workflow_id)):
            return self.workflow
        route = urlsplit(path)
        if route.path == workflows + f"{workflow_id}/runs":
            query = parse_qs(route.query)
            if query["branch"] != [self.source.branch]:
                raise AssertionError(path)
            runs = self.listed if self.listed is not None else [delivery.run for delivery in self.deliveries]
            matching = [run for run in runs if run["head_sha"] == query["head_sha"][0]]
            per_page = int(query["per_page"][0])
            offset = (int(query["page"][0]) - 1) * per_page
            return {"total_count": len(matching), "workflow_runs": matching[offset:offset + per_page]}
        for delivery in self.deliveries:
            if path == delivery.run_path:
                return delivery.run
            if path == delivery.artifacts_path:
                return {"total_count": 1, "artifacts": [delivery.artifact]}
        raise AssertionError(path)

    def bytes(self, url):
        for delivery in self.deliveries:
            if url == delivery.archive_url:
                self.downloads.append(delivery.requested_run)
                return delivery.archive
        raise AssertionError(url)


def make_collection(source, artifact, checkout, _java, output, baseline, _env):
    output.mkdir()
    root, = json.loads(artifact.evidence_bytes)["sourceRoots"]["paths"]
    java_path = Path(root) / "Selected.java"
    java = checkout / java_path
    java.parent.mkdir(parents=True)
    payload = b"class Selected {}\n"
    java.write_bytes(payload)
    repository = f"https://github.com/{source.repository}"
    build_id = f"gh-{artifact.run_id}-{artifact.run_attempt}"
    empty = {"state": "unavailable", "files": []}
    build = capture({
        "schema": "jjamtong.build-manifest.v1", "repository": repository,
        "revision": artifact.revision, "build": build_id, "recordedAt": "2026-01-02T03:04:05.678901Z",
        "producer": {"name": "fixture", "version": "1"}, "moduleCoverage": "complete",
        "modules": [{"id": root.split("/")[0], "descriptor": "build.gradle",
                     "dependencies": {"state": "present", "modules": []}, "artifacts": empty,
                     "inputs": {"sources": {"state": "present", "files": [
                         {"path": java_path.as_posix(), "sha256": sha256(payload).hexdigest()}]},
                                "generatedSources": empty, "classpath": empty, "toolchain": empty, "conditions": empty}}],
    }, checkout, source.tenant)
    save_snapshot(build, output / "gradle-build-snapshot.json")
    snapshot = output / "source.json"
    snapshot.write_text(json.dumps({
        "schema": "jjamtong.service-source.v1",
        "service": {"revision": artifact.revision, "dirty": False, "sourceSha256": sha256(payload).hexdigest()},
        "metrics": {}, "limitations": [], "methods": [], "edges": [], "endpoints": [],
        "modules": [{"id": root.split("/")[0], "sourceRoots": [root]}],
    }))
    if baseline is not None:
        baseline = Path(shutil.copyfile(baseline, output / "baseline.json"))
    generation = f"gh-{artifact.repository_id}-{artifact.run_id}-{artifact.run_attempt}"
    (output / "receipt.json").write_text(json.dumps({
        "status": "PUBLISHED", "generation": generation,
        "gradleSourceDelivery": {"repository": source.repository, "repositoryId": artifact.repository_id,
                                 "workflow": source.workflow, "revision": artifact.revision,
                                 "runId": artifact.run_id, "runAttempt": artifact.run_attempt,
                                 "artifactId": artifact.artifact_id, "archiveSha256": artifact.archive_sha256,
                                 "evidenceSha256": artifact.evidence_sha256},
        "gradleSourceEvidence": {"repository": repository, "revision": artifact.revision, "build": build_id,
                                 "manifestSha256": build.manifest_sha256, "verificationSha256": build.verification_sha256},
    }))
    publish_workspace(output / "workspace.json", generation=generation, current=snapshot, baseline=baseline)


class GradleWatchTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.state = self.root / "state"
        self.java = self.root / "jdk"
        self.initial = FixtureTransport()
        self.actions = Actions(self.initial)
        checkout = patch.object(gradle_watch, "_checkout", side_effect=lambda _s, _r, path, _e: path.mkdir())
        collect = patch.object(gradle_watch, "_collect_source", side_effect=make_collection)
        self.checkout = checkout.start()
        self.collect = collect.start()
        self.addCleanup(checkout.stop)
        self.addCleanup(collect.stop)

    def watcher(self, source=None):
        return gradle_watch.GradleWatcher(source or self.actions.source, self.actions, self.java, self.state)

    def poll(self, source=None):
        with self.watcher(source) as watcher:
            return watcher.poll()

    def add(self, run_id, number, revision, attempt=1, **options):
        source = self.actions.source
        return self.actions.add(FixtureTransport(source.repository, source.workflow, source.branch,
                                                 run_id=run_id, attempt=attempt,
                                                 repository_id=self.actions.repository["id"],
                                                 workflow_id=self.actions.workflow["id"], revision=revision,
                                                 **options), number)

    def pointer(self):
        return json.loads((self.state / "workspace.json").read_bytes())

    def revisions(self):
        pointer = self.pointer()
        return [json.loads((self.state / pointer[key]["path"]).read_bytes())["service"]["revision"]
                if pointer[key] else None for key in ("current", "baseline")]

    def test_verified_distinct_identities_and_restart(self):
        alternate = FixtureTransport("harbor-labs/route-catalog", "export-java.yaml", "release/catalog",
                                     "workflow_dispatch", 6912, 4, 71, 115, "4b" * 20, "components/routing/impl")
        for delivery in (self.initial, alternate):
            with self.subTest(repository=delivery.config.repository):
                self.actions = Actions(delivery)
                self.state = self.root / delivery.config.workflow_filename
                result = self.poll()
                self.assertEqual("published", result["status"], result)
                self.assertIn(f"/repos/{delivery.config.repository}/branches/{quote(delivery.config.branch, safe='')}",
                              self.actions.calls)
                snapshot = json.loads((self.state / self.pointer()["current"]["path"]).read_bytes())
                self.assertEqual(delivery.evidence["sourceRoots"]["paths"], snapshot["modules"][0]["sourceRoots"])
                self.assertEqual(result["generation"], LiveSourceWorkspace(result["workspace"]).pipeline_status({})["generation"])
                unchanged = self.poll()
                self.assertEqual("unchanged", unchanged["status"], unchanged)
                self.assertEqual([delivery.requested_run], self.actions.downloads)

    def test_newer_unfinished_or_failed_run_preserves_last_success(self):
        first = self.poll()
        self.assertEqual("published", first["status"], first)
        old = self.pointer()
        self.actions.head = "b3" * 20
        self.assertEqual("NO_MATCHING_RUN", self.poll()["reason"])
        self.add(9000, 2, self.actions.head)
        newest = self.add(1200, 3, self.actions.head)
        newest.run.update(status="queued", conclusion=None)
        self.assertEqual("RUN_IN_PROGRESS", self.poll()["reason"])
        newest.run.update(status="completed", conclusion="failure")
        self.assertEqual("RUN_UNSUCCESSFUL", self.poll()["reason"])
        self.assertEqual(old, self.pointer())
        self.assertEqual([self.initial.requested_run], self.actions.downloads)
        newest.run["conclusion"] = "success"
        result = self.poll()
        self.assertEqual("published", result["status"], result)
        self.assertEqual("1200", result["run_id"])
        self.assertEqual([self.actions.head, self.initial.run["head_sha"]], self.revisions())
        self.add(1300, 4, self.actions.head, attempt=2)
        self.assertEqual("published", self.poll()["status"])
        self.assertEqual([self.actions.head, self.initial.run["head_sha"]], self.revisions())

    def test_head_and_attempt_races_leave_no_partial_generation(self):
        first = self.poll()
        self.assertEqual("published", first["status"], first)
        old = self.pointer()
        self.actions.head = "b3" * 20
        next_run = self.add(2300, 2, self.actions.head)

        def advance(*args):
            make_collection(*args)
            self.actions.head = "ab" * 20

        self.collect.side_effect = advance
        stale = self.poll()
        self.assertEqual(("stale", "HEAD_CHANGED_DURING_COLLECTION"), (stale["status"], stale["reason"]))
        self.assertEqual(old, self.pointer())

        self.actions.head = next_run.run["head_sha"]
        self.actions.listed = [deepcopy(next_run.run)]

        def rerun(*args):
            make_collection(*args)
            next_run.run.update(run_attempt=2, status="in_progress", conclusion=None)

        self.collect.side_effect = rerun
        self.assertEqual("RUN_CHANGED_DURING_COLLECTION", self.poll()["reason"])
        self.assertEqual(old, self.pointer())
        self.assertEqual([old["generation"]], [path.name for path in (self.state / "generations").iterdir()])
        self.assertFalse(list(self.state.glob(".gradle-watch-*")))

    def test_cached_run_list_cannot_report_unchanged_after_attempt_changes(self):
        self.assertEqual("published", self.poll()["status"])
        self.actions.listed = [deepcopy(self.initial.run)]
        self.initial.run.update(run_attempt=3, status="in_progress", conclusion=None)
        result = self.poll()
        self.assertEqual(("stale", "RUN_DETAIL_CHANGED"), (result["status"], result["reason"]))
        self.assertEqual([self.initial.requested_run], self.actions.downloads)

    def test_actual_rewind_uses_distinct_publication_and_restart_binding(self):
        first = self.poll()
        self.actions.head = "b3" * 20
        self.add(2500, 2, self.actions.head)
        second = self.poll()
        previous_head = self.actions.head
        self.actions.head = self.initial.run["head_sha"]
        rewind = self.poll()
        self.assertEqual({"published"}, {result["status"] for result in (first, second, rewind)})
        self.assertEqual(3, len({result["generation"] for result in (first, second, rewind)}))
        self.assertEqual([self.actions.head, previous_head], self.revisions())
        different_tenant = replace(self.actions.source, tenant="new-scope")
        self.assertEqual("WATCH_STATE_BINDING_MISMATCH", self.poll(different_tenant)["reason"])
        self.assertEqual("unchanged", self.poll()["status"])
        build_path = self.state / "generations" / rewind["generation"] / "gradle-build-snapshot.json"
        build = json.loads(build_path.read_bytes())
        build_path.write_text(json.dumps({**build, "tenant": different_tenant.tenant}))
        self.assertEqual("INVALID_WATCH_BUILD_SNAPSHOT", self.poll()["reason"])
        self.actions.repository["id"] += 1
        self.assertEqual("WATCH_STATE_BINDING_MISMATCH", self.poll()["reason"])

    def test_recovery_only_discards_recorded_unpublished_generation(self):
        first = self.poll()
        old_pointer = self.pointer()
        current = self.state / "generations" / first["generation"]
        receipt = json.loads((current / "receipt.json").read_bytes())
        receipt["watchPublicationId"] = "ce" * 16
        generation = gradle_watch._generation_id(receipt)
        pending = current.with_name(generation)
        pending.mkdir()
        (pending / "receipt.json").write_text(json.dumps(receipt))
        abandoned = self.state / (".gradle-watch-stage-" + "c7" * 16)
        unrelated = self.state / (".gradle-watch-stage-" + "ef" * 16)
        abandoned.mkdir()
        unrelated.mkdir()
        (self.state / ".gradle-watch-stage.json").write_text(json.dumps({"stage": abandoned.name, "generation": generation}))
        self.assertEqual("unchanged", self.poll()["status"])
        self.assertEqual(old_pointer, self.pointer())
        self.assertFalse(abandoned.exists())
        self.assertFalse(pending.exists())
        self.assertTrue(unrelated.exists())

    def test_lock_and_public_checkout_required(self):
        watcher = self.watcher()
        with watcher:
            with self.assertRaisesRegex(ImportError, "^WATCH_STATE_LOCKED$"):
                with self.watcher():
                    self.fail("two watchers held the same lock")
        self.actions.repository["private"] = True
        self.assertEqual("PUBLIC_CHECKOUT_REQUIRED", self.poll()["reason"])
        self.assertFalse(self.checkout.called)

    def test_checkout_commands_use_only_fixed_public_git_and_verified_commit(self):
        revision = self.initial.run["head_sha"]
        with patch.dict(os.environ, {"GIT_CONFIG_COUNT": "99", "JJAMTONG_GITHUB_TOKEN": "fixture-token"}), \
                patch.object(gradle_watch, "_run_command", return_value=revision) as run:
            _checkout(self.actions.source, revision, self.root / "checkout", gradle_watch._git_environment())
        commands = [call.args[0][3:] for call in run.call_args_list]
        self.assertEqual(["init", "--quiet", "--template="], commands[0])
        self.assertEqual(["remote", "add", "origin", f"https://github.com/{self.actions.source.repository}.git"], commands[1])
        self.assertEqual(["fetch", "--quiet", "--depth=1", "--no-tags", "--no-recurse-submodules", "origin", revision], commands[2])
        self.assertEqual(["checkout", "--quiet", "--detach", "--no-recurse-submodules", revision], commands[3])
        for call in run.call_args_list:
            self.assertNotIn("JJAMTONG_GITHUB_TOKEN", call.kwargs["env"])
            self.assertNotEqual("99", call.kwargs["env"]["GIT_CONFIG_COUNT"])
            self.assertEqual("https", call.kwargs["env"]["GIT_ALLOW_PROTOCOL"])

    def test_absent_source_root_is_distinct_from_analyzer_failure(self):
        checkout = self.root / "checkout"
        checkout.mkdir()
        self.initial.evidence["sourceRoots"] = {"schema": "jjamtong.gradle-evaluated-source-roots.v1", "modules": [
            {"id": "app", "sourceSets": [{"name": "main", "status": "complete", "directories": [
                {"path": "out/generated/java", "origin": "gradle evaluated"},
            ]}]},
        ]}
        self.initial.evidence["selection"] = {"modules": [{"id": "app", "sourceSets": ["main"]}]}
        self.initial.package()
        artifact = self.initial.fetch()
        output = self.root / "output"
        with self.assertRaisesRegex(ImportError, "^SOURCE_ROOT_MISSING$"):
            _collect_source(self.actions.source, artifact, checkout, self.java, output, None, gradle_watch._git_environment())
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
