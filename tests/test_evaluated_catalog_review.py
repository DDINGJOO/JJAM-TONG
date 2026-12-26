"""Local Gradle review regression and optional owner-export integration."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Literal, overload
import unittest
from unittest.mock import call, patch

from jjamtong.tools.build_inventory.evaluated_catalog_review import _review_files, review_export
from jjamtong.tools.build_inventory.gradle_source_evidence import selected_layout


REPO = Path(__file__).resolve().parents[1]
REVIEW_CLI = "jjamtong.tools.build_inventory.evaluated_catalog_review"
CATALOG_CLI = "jjamtong.tools.service_analysis.catalog_cli"
RESTRICTED = {"status": {"state": "AUTHORIZATION_RESTRICTED", "reasons": ["CATALOG_SCOPE_RESTRICTED"]}}
UNSUPPORTED = {"status": {"state": "UNSUPPORTED", "reasons": ["GRADLE_EXPORT_SCHEMA_UNSUPPORTED"]}}
NO_APPROVAL = {"status": {"state": "UNKNOWN", "reasons": ["APPROVAL_NOT_AVAILABLE"]}}
INVALID_APPROVAL = {"status": {"state": "UNKNOWN", "reasons": ["APPROVAL_INCOMPLETE_OR_INVALID"]}}
EXPORT_SCHEMA = "jjamtong.gradle-source-evidence.v1"
SCOPE = "parts/sorter"
ROOT = SCOPE + "/inputs/active"
REPOSITORY = "https://example.invalid/fixture/sorter"
REVISION = "a" * 40


def encoded(document):
    return json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def evidence():
    unavailable = {"state": "unavailable", "files": []}

    def entry(name, directory, class_name):
        return {"name": name, "sources": {"state": "present", "files": [
            {"path": f"{directory}/{class_name}.java", "sha256": sha256(b"synthetic Java").hexdigest()}
        ]}}

    def declaration(name, directory):
        return {"name": name, "status": "complete", "directories": [
            {"path": directory, "origin": "gradle-source-set-java"}
        ]}

    return {
        "schema": EXPORT_SCHEMA,
        "model": {
            "schema": "jjamtong.gradle-evaluated-model.v1",
            "repository": REPOSITORY, "revision": REVISION, "build": "sorter-build",
            "recordedAt": "2026-12-01T01:23:45.123456Z",
            "producer": {"name": "jjamtong-gradle-source-evidence", "version": "1"},
            "gradleVersion": "8.7", "wrapperVersion": "8.7", "moduleCoverage": "complete",
            "modules": [{
                "id": "sorting", "projectPath": ":pipes:route", "projectDir": SCOPE,
                "buildFileName": "logic.gradle", "status": "evaluated",
                "sourceSets": [entry("orders", ROOT, "Order"), entry("main", "outside/other", "Other")],
                "artifacts": unavailable, "generatedSources": unavailable,
                "classpath": unavailable, "conditions": unavailable,
                "dependencies": {"state": "unavailable", "modules": []},
            }],
        },
        "sourceRoots": {"schema": "jjamtong.gradle-evaluated-source-roots.v1", "modules": [
            {"id": "sorting", "sourceSets": [
                declaration("main", "outside/other"), declaration("orders", ROOT),
            ]}
        ]},
        "selection": {"modules": [{"id": "sorting", "sourceSets": ["orders"]}]},
    }


def approval(raw, **changes):
    return {
        "schema": "jjamtong.evaluated-catalog-approval.v1", "exportSha256": sha256(raw).hexdigest(),
        "tenantId": "tenant-synthetic", "serviceId": "svc-sorting",
        "repositoryRef": "repo-ref-synthetic", "repository": REPOSITORY,
        "revision": REVISION, "moduleId": "sorting", "allowedPath": SCOPE, "gradleBuildRoot": ".", **changes,
    }


def evaluate(document, **changes):
    raw = encoded(document)
    return review_export(raw, encoded(approval(raw, **changes)))


class EvaluatedCatalogReviewTest(unittest.TestCase):
    @overload
    def run_cli(self, module: str, *args: object, exit_code: Literal[0] = 0) -> dict: ...

    @overload
    def run_cli(self, module: str, *args: object, exit_code: int) -> dict | None: ...

    def run_cli(self, module: str, *args: object, exit_code: int = 0) -> dict | None:
        command = [sys.executable, "-B", "-m", module, *map(str, args)]
        result = subprocess.run(command, cwd=REPO, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, exit_code, "unexpected CLI exit status")
        if exit_code != 0:
            self.assertEqual(result.stdout, b"")
            self.assertEqual(result.stderr, b"catalog input rejected\n")
            return None
        self.assertEqual(result.stderr, b"")
        output = json.loads(result.stdout)
        if not isinstance(output, dict):
            self.fail("expected a JSON object on CLI stdout")
        return output

    def review_cli(self, export_path, declaration_path):
        return self.run_cli(REVIEW_CLI, "--export", export_path, "--approval", declaration_path)

    def catalog_cli(self, directory, candidate, *, tenant, service):
        snapshot = candidate["review"]
        raw = encoded(snapshot)
        digest = candidate["reviewSha256"]
        self.assertEqual(sha256(raw).hexdigest(), digest)
        path = directory / "review.json"
        path.write_bytes(raw)
        arguments = (path, "--snapshot-id", snapshot["snapshotId"], "--sha256", digest,
                     "--tenant-id", tenant, "--service-id", service, "--format", "json")
        return self.run_cli(CATALOG_CLI, *arguments)

    def assert_catalog(self, output, *, service, ref, revision, module_path, project_path, scope,
                       module_id, descriptor, export_bytes, build_root="."):
        self.assertEqual(output["status"]["state"], "PARTIAL")
        reasons = output["status"]["reasons"]
        self.assertIn("REGISTRATION_PENDING", reasons)
        self.assertIn("CLASSPATH_UNAVAILABLE", reasons)
        self.assertIn("ARTIFACTS_UNAVAILABLE", reasons)
        self.assertEqual(output["service"]["serviceId"], service)
        self.assertEqual(len(output["items"]), 1)
        link = output["items"][0]
        self.assertEqual(link["trust"], "DECLARED")
        self.assertEqual(link["pathScope"], scope)
        self.assertEqual(link["repository"]["sourceRef"], ref)
        owner = link["repository"]["provenance"]
        self.assertEqual(owner["origin"], "owner-approved-local-declaration")
        self.assertEqual(owner["version"]["revision"], revision)
        self.assertEqual(owner["version"]["gradleBuildRoot"], build_root)
        provenance = link["provenance"]
        self.assertEqual(provenance["origin"], "gradle-evaluated-source")
        model = json.loads(export_bytes)["model"]
        self.assertEqual(provenance["recordedAt"], model["recordedAt"])
        self.assertIsNone(provenance["observedAt"])
        version = provenance["version"]
        self.assertEqual(version["revision"], revision)
        self.assertEqual(version["exportSha256"], sha256(export_bytes).hexdigest())
        self.assertEqual(version["moduleId"], module_id)
        self.assertEqual(version["modulePath"], module_path)
        self.assertEqual(version["projectPath"], project_path)
        self.assertEqual(version["descriptor"], descriptor)
        self.assertEqual(version["build"], model["build"])
        self.assertEqual(version["gradleVersion"], "8.7")
        self.assertEqual(version["wrapperVersion"], model["wrapperVersion"])
        self.assertEqual(version["exportSchema"], EXPORT_SCHEMA)
        self.assertEqual(version["producer"], "jjamtong-gradle-source-evidence")
        self.assertEqual(version["producerVersion"], model["producer"]["version"])
        self.assertFalse(output["truncated"])

    def synthetic_cli(self, directory):
        raw = encoded(evidence())
        export_path, approval_path = directory / "gradle.json", directory / "approval.json"
        export_path.write_bytes(raw)
        approval_path.write_bytes(encoded(approval(raw)))
        candidate = self.review_cli(export_path, approval_path)
        self.assertEqual(set(directory.iterdir()), {export_path, approval_path})
        self.assertEqual(candidate["sourceSelection"], [{"name": "orders", "directories": [ROOT]}])
        self.assertNotIn(REPOSITORY, json.dumps(candidate))
        self.assertNotIn("outside/other", json.dumps(candidate))
        output = self.catalog_cli(directory, candidate, tenant="tenant-synthetic", service="svc-sorting")
        self.assert_catalog(output, service="svc-sorting", ref="repo-ref-synthetic", revision=REVISION,
                            module_path=SCOPE, project_path=":pipes:route", scope=SCOPE,
                            module_id="sorting", descriptor=SCOPE + "/logic.gradle", export_bytes=raw)
        return candidate, output

    def test_two_stream_cli_and_separate_catalog_consumer(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            candidate, _ = self.synthetic_cli(directory)
            for digest, tenant in ((candidate["reviewSha256"], "different-tenant"),
                                   ("0" * 64, "tenant-synthetic")):
                with self.subTest(tenant=tenant):
                    self.run_cli(CATALOG_CLI, directory / "review.json", "--snapshot-id",
                                 candidate["review"]["snapshotId"], "--sha256", digest,
                                 "--tenant-id", tenant, "--format", "json", exit_code=2)

    def test_partial_evaluation_round_trips_only_within_the_approved_scope(self):
        moved_root = "parts/dispatch/generated/release"
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            export_path = directory / "gradle.json"
            approval_path = directory / "approval.json"
            for coverage in ("complete", "partial"):
                for selected_root in (ROOT, moved_root):
                    document = evidence()
                    module = document["model"]["modules"][0]
                    document["model"]["moduleCoverage"] = coverage
                    if coverage == "partial":
                        module["status"] = "partial"
                        module["sourceSets"][1]["sources"] = {"state": "unavailable", "files": []}
                    module["sourceSets"][0]["sources"]["files"][0]["path"] = selected_root + "/Order.java"
                    directories = document["sourceRoots"]["modules"][0]["sourceSets"][1]["directories"]
                    directories[0]["path"] = selected_root
                    raw = encoded(document)
                    export_path.write_bytes(raw)
                    for scope in (SCOPE, "parts"):
                        with self.subTest(coverage=coverage, root=selected_root, scope=scope):
                            approval_path.write_bytes(encoded(approval(raw, allowedPath=scope)))
                            result = self.review_cli(export_path, approval_path)
                            if scope == SCOPE and selected_root == moved_root:
                                self.assertEqual(result, RESTRICTED)
                                continue
                            self.assertEqual(result["sourceSelection"], [
                                {"name": "orders", "directories": [selected_root]},
                            ])
                            output = self.catalog_cli(directory, result, tenant="tenant-synthetic",
                                                      service="svc-sorting")
                            self.assert_catalog(output, service="svc-sorting", ref="repo-ref-synthetic",
                                                revision=REVISION, module_path=SCOPE,
                                                project_path=":pipes:route", scope=scope, module_id="sorting",
                                                descriptor=SCOPE + "/logic.gradle", export_bytes=raw)
                            reasons = set(output["status"]["reasons"])
                            partial = {"MODULE_COVERAGE_PARTIAL", "MODULE_EVALUATION_PARTIAL"}
                            self.assertEqual(reasons & partial, partial if coverage == "partial" else set())

    def test_same_export_requires_approval_in_repository_coordinates(self):
        raw = encoded(evidence())
        declaration = approval(raw)
        del declaration["gradleBuildRoot"]
        self.assertEqual(review_export(raw, encoded(declaration)), INVALID_APPROVAL)

        root_review = review_export(raw, encoded(approval(raw)))
        self.assertEqual(root_review["sourceSelection"], [{"name": "orders", "directories": [ROOT]}])
        build_root = "internal/build-ops"
        scope = f"{build_root}/{SCOPE}"
        nested = approval(raw, gradleBuildRoot=build_root)
        self.assertEqual(review_export(raw, encoded(nested)), RESTRICTED)

        with TemporaryDirectory() as tmp:
            result = review_export(raw, encoded(dict(nested, allowedPath=scope)))
            self.assertEqual(result["sourceSelection"], [
                {"name": "orders", "directories": [f"{build_root}/{ROOT}"]},
            ])
            self.assertNotEqual(result["review"]["snapshotId"], root_review["review"]["snapshotId"])
            output = self.catalog_cli(Path(tmp), result, tenant="tenant-synthetic", service="svc-sorting")
            self.assert_catalog(output, service="svc-sorting", ref="repo-ref-synthetic", revision=REVISION,
                                module_path=scope, project_path=":pipes:route", scope=scope, module_id="sorting",
                                descriptor=f"{scope}/logic.gradle", export_bytes=raw, build_root=build_root)

        document = evidence()
        document["model"]["modules"][0].update(projectDir="", projectPath=":")
        result = evaluate(document, gradleBuildRoot=build_root, allowedPath=build_root)
        version = result["review"]["provenance"]["version"]
        self.assertEqual(version["modulePath"], build_root)
        self.assertEqual(version["descriptor"], f"{build_root}/logic.gradle")

    def test_build_root_approval_requires_a_literal_repository_relative_path(self):
        raw = encoded(evidence())
        for root in (None, "", "./components", "sub/.", "../neighbor", "sub/../neighbor", "/opt/build",
                     "C:build", "C:/build", "sub\\build", "sub//build", "sub/build/", "sub/.GIT/build",
                     "sub/**", "sub/b?ild", "sub/[build]", "sub/\nroot"):
            with self.subTest(root=root):
                declaration = approval(raw, gradleBuildRoot=root, allowedPath=".")
                self.assertEqual(review_export(raw, encoded(declaration)), INVALID_APPROVAL)
        duplicate = b'{"gradleBuildRoot":"other",' + encoded(approval(raw))[1:]
        self.assertEqual(review_export(raw, duplicate), INVALID_APPROVAL)

    def test_scope_checks_selected_roots_and_files_independently(self):
        outside = "parts/sorter-other/selected"
        for build_root, prefix in ((".", ""), ("tools/auxiliary", "tools/auxiliary/")):
            for move_root, move_file in ((False, False), (True, True), (True, False), (False, True)):
                with self.subTest(build_root=build_root, move_root=move_root, move_file=move_file):
                    document = evidence()
                    if move_root:
                        directories = document["sourceRoots"]["modules"][0]["sourceSets"][1]["directories"]
                        directories[0]["path"] = outside
                    if move_file:
                        files = document["model"]["modules"][0]["sourceSets"][0]["sources"]["files"]
                        files[0]["path"] = outside + "/Order.java"
                    result = evaluate(document, allowedPath=prefix + SCOPE, gradleBuildRoot=build_root)
                    if move_root or move_file:
                        self.assertEqual(result, RESTRICTED)
                    else:
                        self.assertEqual(result["sourceSelection"], [
                            {"name": "orders", "directories": [prefix + ROOT]},
                        ])
        document = evidence()
        document["selection"]["modules"][0]["sourceSets"].append("main")
        self.assertEqual(evaluate(document), RESTRICTED)
        document = evidence()
        document["model"]["modules"][0]["sourceSets"][0]["sources"]["files"][0]["path"] = SCOPE + "/unrelated/Order.java"
        self.assertEqual(evaluate(document), {"status": {
            "state": "UNKNOWN", "reasons": ["SELECTED_FILE_ROOT_MISMATCH"],
        }})

    def test_collection_layout_and_catalog_review_share_export_version(self):
        layouts = {"orders": ROOT, "main": "outside/other"}
        with TemporaryDirectory() as tmp:
            checkout = Path(tmp).resolve()
            for path in layouts.values():
                (checkout / path).mkdir(parents=True)
            for name, root in layouts.items():
                for schema in (EXPORT_SCHEMA, "fixture.future.v2"):
                    with self.subTest(source_set=name, schema=schema):
                        document = evidence()
                        document["schema"] = schema
                        document["selection"]["modules"][0]["sourceSets"] = [name]
                        result = evaluate(document)
                        if schema != EXPORT_SCHEMA:
                            self.assertEqual(result, UNSUPPORTED)
                            with self.assertRaises(ValueError):
                                selected_layout(document, checkout)
                            continue

                        # The collection layout validates existing roots; the review also requires owner scope.
                        self.assertEqual(selected_layout(document, checkout), {
                            "schema": "jjamtong.source-layout.v1",
                            "modules": [{"id": "sorting", "sourceRoots": [root]}],
                        })
                        expected = [{"name": name, "directories": [root]}]
                        if name == "main":
                            self.assertEqual(result, RESTRICTED)
                            result = evaluate(document, allowedPath=".")
                        self.assertEqual(result["sourceSelection"], expected)

    def test_empty_directory_is_checked_when_its_source_set_is_selected(self):
        main_root = SCOPE + "/other-inputs"
        inside = SCOPE + "/another-input"
        outside = "parts/sorter-peer/another-input"
        for selected, extra_root, scope in (
            ("orders", inside, SCOPE),
            ("orders", outside, SCOPE),
            ("orders", outside, "parts"),
            ("main", outside, SCOPE),
        ):
            with self.subTest(selected=selected, extra_root=extra_root, scope=scope):
                document = evidence()
                declarations = document["sourceRoots"]["modules"][0]["sourceSets"]
                declarations[0]["directories"][0]["path"] = main_root
                files = document["model"]["modules"][0]["sourceSets"][1]["sources"]["files"]
                files[0]["path"] = main_root + "/Other.java"
                declarations[1]["directories"].append({
                    "path": extra_root, "origin": "gradle-source-set-java",
                })
                document["selection"]["modules"][0]["sourceSets"] = [selected]
                result = evaluate(document, allowedPath=scope)
                if (selected, extra_root, scope) == ("orders", outside, SCOPE):
                    self.assertEqual(result, RESTRICTED)
                else:
                    roots = sorted([ROOT, extra_root]) if selected == "orders" else [main_root]
                    self.assertEqual(result["sourceSelection"], [{"name": selected, "directories": roots}])

    def test_selected_file_digest_requires_hex_even_with_approved_export(self):
        fallback_root = SCOPE + "/fallback"
        for selected in (False, True):
            for escaped in (False, True):
                for valid_digest in (False, True):
                    with self.subTest(selected=selected, escaped=escaped, valid_digest=valid_digest):
                        document = evidence()
                        declarations = document["sourceRoots"]["modules"][0]["sourceSets"]
                        declarations[0]["directories"][0]["path"] = fallback_root
                        sources = document["model"]["modules"][0]["sourceSets"]
                        sources[1]["sources"]["files"][0]["path"] = fallback_root + "/Other.java"
                        if not selected:
                            document["selection"]["modules"][0]["sourceSets"] = ["main"]
                        file = sources[0]["sources"]["files"][0]
                        if escaped:
                            outside = "parts/sorter-peer/inputs"
                            declarations[1]["directories"][0]["path"] = outside
                            file["path"] = outside + "/Order.java"
                        if not valid_digest:
                            # Integer parsing accepts a leading plus, which a SHA-256 field cannot use.
                            file["sha256"] = "+" + file["sha256"][1:]

                        result = evaluate(document)
                        if selected and escaped:
                            self.assertEqual(result, RESTRICTED)
                        elif selected and not valid_digest:
                            self.assertEqual(result, {"status": {
                                "state": "UNKNOWN", "reasons": ["SELECTED_FILE_DIGEST_INVALID"],
                            }})
                        else:
                            expected = {"name": "orders", "directories": [ROOT]} if selected else {
                                "name": "main", "directories": [fallback_root],
                            }
                            self.assertEqual(result["sourceSelection"], [expected])

    def test_approval_and_identity_controls(self):
        document = evidence()
        raw = encoded(document)
        self.assertEqual(review_export(raw + b"\n", encoded(approval(raw))), RESTRICTED)
        for field, changed in (("revision", "f" * 40), ("repository", "https://example.invalid/other"),
                               ("moduleId", "some-other-module"), ("allowedPath", "parts/elsewhere")):
            with self.subTest(field=field):
                self.assertEqual(evaluate(document, **{field: changed}), RESTRICTED)
        for field in ("exportSha256", "repositoryRef", "repository", "revision", "tenantId", "serviceId",
                      "moduleId", "allowedPath", "gradleBuildRoot"):
            with self.subTest(missing=field):
                declaration = approval(raw)
                del declaration[field]
                result = review_export(raw, encoded(declaration))
                self.assertEqual(set(result), {"status"})
                self.assertEqual(result["status"]["state"], "UNKNOWN")
        for changed in ({"repositoryRef": REPOSITORY}, {"allowedPath": SCOPE + "/**"}, {"allowedPath": "../bad"}):
            with self.subTest(changed=changed):
                self.assertEqual(evaluate(document, **changed)["status"]["state"], "UNKNOWN")
        self.assertEqual(review_export(raw, None)["status"]["state"], "UNKNOWN")
        self.assertEqual(review_export(None, encoded(approval(raw)))["status"]["state"], "MISSING")
        duplicate = b'{"tenantId":"different-tenant",' + encoded(approval(raw))[1:]
        self.assertEqual(review_export(raw, duplicate)["status"]["state"], "UNKNOWN")

    def test_schema_and_partial_evaluation(self):
        for section in ("export", "model", "sourceRoots", "approval"):
            for schema, expected in (("fixture.future.v2", "UNSUPPORTED"), (None, "UNKNOWN"),
                                     ({"version": 2}, "UNKNOWN"), ("", "UNKNOWN")):
                with self.subTest(section=section, schema=schema):
                    document = evidence()
                    original = encoded(document)
                    declaration = approval(original)
                    target = {"export": document, "model": document["model"],
                              "sourceRoots": document["sourceRoots"], "approval": declaration}[section]
                    if schema is None:
                        del target["schema"]
                    else:
                        target["schema"] = schema
                    raw = encoded(document)
                    if section != "approval":
                        self.assertEqual(review_export(raw, encoded(declaration)), RESTRICTED)
                        declaration = approval(raw)
                    result = review_export(raw, encoded(declaration))
                    self.assertEqual(set(result), {"status"})
                    self.assertEqual(result["status"]["state"], expected)

        document = evidence()
        del document["selection"]
        self.assertEqual(evaluate(document)["status"]["state"], "UNKNOWN")
        document = evidence()
        document["sourceRoots"]["modules"][0]["sourceSets"][1].update(status="partial", directories=[])
        result = evaluate(document)
        self.assertEqual(result["status"]["state"], "UNKNOWN")
        self.assertEqual(set(result), {"status"})

        document = evidence()
        document["model"]["moduleCoverage"] = "partial"
        module = document["model"]["modules"][0]
        module["status"] = "partial"
        module["sourceSets"][1]["sources"] = {"state": "unavailable", "files": []}
        result = evaluate(document)
        self.assertEqual(result["review"]["provenance"]["origin"], "gradle-evaluated-source")
        self.assertIn("MODULE_EVALUATION_PARTIAL", result["status"]["reasons"])
        self.assertIn("MODULE_COVERAGE_PARTIAL", result["status"]["reasons"])
        document["selection"]["modules"][0]["sourceSets"] = ["main"]
        self.assertEqual(evaluate(document), RESTRICTED)
        declarations = document["sourceRoots"]["modules"][0]["sourceSets"]
        declarations[0]["directories"][0]["path"] = SCOPE + "/unavailable"
        self.assertEqual(evaluate(document), {"status": {
            "state": "UNKNOWN", "reasons": ["SELECTED_PATH_EVIDENCE_INCOMPLETE"],
        }})

    def test_path_evidence_requires_canonical_repository_coordinates(self):
        for location in ("approval", "module", "descriptor", "directory", "file"):
            with self.subTest(location=location):
                document = evidence()
                scope = "."
                module = document["model"]["modules"][0]
                if location == "approval":
                    scope = SCOPE + "/.git"
                elif location == "module":
                    module["projectDir"] = "C:modules"
                elif location == "descriptor":
                    module["buildFileName"] = ".GIT"
                elif location == "directory":
                    roots = document["sourceRoots"]["modules"][0]["sourceSets"][1]["directories"]
                    roots[0]["path"] += "/.git"
                else:
                    module["sourceSets"][0]["sources"]["files"][0]["path"] = ROOT + "/.git/Order.java"
                for build_root in (".", "tools/auxiliary"):
                    result = evaluate(document, allowedPath=scope, gradleBuildRoot=build_root)
                    self.assertEqual(set(result), {"status"})
                    self.assertEqual(result["status"]["state"], "UNKNOWN")
        self.assertIn("review", evaluate(evidence(), allowedPath="."))

    def test_missing_or_ambiguous_path_claim_never_becomes_a_review(self):
        for change in ("missing-roots", "empty-files", "duplicate-selection", "overlap", "unsafe", "origin"):
            with self.subTest(change=change):
                document = evidence()
                roots = document["sourceRoots"]["modules"][0]["sourceSets"][1]["directories"]
                if change == "missing-roots":
                    del document["sourceRoots"]
                elif change == "empty-files":
                    document["model"]["modules"][0]["sourceSets"][0]["sources"]["files"].clear()
                elif change == "duplicate-selection":
                    document["selection"]["modules"].append(deepcopy(document["selection"]["modules"][0]))
                elif change == "overlap":
                    roots.append(dict(roots[0], path=ROOT + "/nested"))
                elif change == "unsafe":
                    roots[0]["path"] += "/../outside"
                else:
                    roots[0]["origin"] = "maven-declaration"
                actual = evaluate(document)
                self.assertEqual(set(actual), {"status"})
                self.assertEqual(actual["status"]["state"], "UNKNOWN")

    def test_selected_paths_describe_one_file_tree(self):
        descriptor = SCOPE + "/logic.gradle"
        cases = (
            ("directory beside descriptor", descriptor + "-sources", None, None, True),
            ("directory is descriptor", descriptor, None, None, False),
            ("directory below descriptor", descriptor + "/nested", None, None, False),
            ("empty directory below descriptor", ROOT, descriptor + "/empty", None, False),
            ("file beside source file", ROOT, None, "Order.java-peer.java", True),
            ("file below source file", ROOT, None, "Order.java/Nested.java", False),
        )
        for name, root, empty_directory, extra_file, consistent in cases:
            for scope in (SCOPE, "parts/elsewhere"):
                with self.subTest(case=name, scope=scope):
                    document = evidence()
                    roots = document["sourceRoots"]["modules"][0]["sourceSets"][1]["directories"]
                    files = document["model"]["modules"][0]["sourceSets"][0]["sources"]["files"]
                    roots[0]["path"] = root
                    files[0]["path"] = f"{root}/Order.java"
                    if empty_directory is not None:
                        roots.append(dict(roots[0], path=empty_directory))
                    if extra_file is not None:
                        files.append(dict(files[0], path=f"{root}/{extra_file}"))
                    actual = evaluate(document, allowedPath=scope)
                    if scope != SCOPE:
                        self.assertEqual(actual, RESTRICTED)
                    elif consistent:
                        self.assertIn("review", actual)
                    else:
                        self.assertEqual(actual, {"status": {
                            "state": "UNKNOWN", "reasons": ["SELECTED_PATH_EVIDENCE_AMBIGUOUS"],
                        }})

    def test_bytes_consumer_does_not_open_a_checkout_or_execute_a_build(self):
        raw = encoded(evidence())
        declaration = encoded(approval(raw))
        forbidden = AssertionError("review attempted filesystem or process access")
        with patch("builtins.open", side_effect=forbidden), patch("os.open", side_effect=forbidden), \
                patch.object(Path, "open", side_effect=forbidden), patch("subprocess.Popen", side_effect=forbidden):
            result = review_export(raw, declaration)
            without_approval = _review_files("unused-export.json", None)
        self.assertIn("review", result)
        self.assertEqual(without_approval, NO_APPROVAL)

        with patch("builtins.open", side_effect=[BytesIO(declaration), BytesIO(raw)]) as read:
            self.assertEqual(_review_files("export", "approval"), result)
        self.assertEqual(read.call_args_list, [call("approval", "rb"), call("export", "rb")])

    def test_failed_input_stream_does_not_turn_into_a_catalog_candidate(self):
        raw = encoded(evidence())
        declaration = encoded(approval(raw))
        missing_root = approval(raw)
        del missing_root["gradleBuildRoot"]
        unknown_schema = encoded(approval(raw, schema="fixture.approval.future.v2"))
        cases = (
            ("missing approval", FileNotFoundError, None, "UNKNOWN", "APPROVAL_NOT_AVAILABLE"),
            ("unreadable approval", PermissionError, None, "UNKNOWN", "APPROVAL_READ_FAILED"),
            ("approval missing build root", encoded(missing_root), None, "UNKNOWN", "APPROVAL_INCOMPLETE_OR_INVALID"),
            ("unsupported approval", unknown_schema, None, "UNSUPPORTED", "APPROVAL_SCHEMA_UNSUPPORTED"),
            ("missing export", declaration, FileNotFoundError, "MISSING", "GRADLE_EXPORT_NOT_AVAILABLE"),
            ("unreadable export", declaration, PermissionError, "UNKNOWN", "GRADLE_EXPORT_READ_FAILED"),
            ("changed export", declaration, raw + b"\n", "AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED"),
        )
        for name, owner_input, gradle_input, state, reason in cases:
            with self.subTest(case=name):
                inputs = [owner_input] if gradle_input is None else [owner_input, gradle_input]
                responses = [BytesIO(value) if isinstance(value, bytes) else value for value in inputs]
                with patch("builtins.open", side_effect=responses) as read:
                    result = _review_files("export", "approval")
                self.assertEqual(result, {"status": {"state": state, "reasons": [reason]}})
                self.assertEqual(read.call_args_list, [call("approval", "rb"), call("export", "rb")][:len(inputs)])

    def assert_actual_gradle(self, inputs, out):
        cases = {
            "root": ("ledger", "ledger-core", ".", ".", ":", "build.gradle", "main", "src/main/java"),
            "relocated": ("shipping", "shipment", ".", "components/warehouse", ":shipping-query",
                          "components/warehouse/rules.gradle", "reports", "components/warehouse/input/release"),
            "nested": ("shipping", "shipment", "tooling/analytics", "tooling/analytics/components/warehouse",
                       ":shipping-query", "tooling/analytics/components/warehouse/rules.gradle",
                       "reports", "tooling/analytics/components/warehouse/input/release"),
        }
        observed = {}
        for case, (name, module_id, build_root, directory, project, descriptor, source_set, source) in cases.items():
            service, ref = f"svc-{name}", f"repo-{name}"
            export = inputs / f"{case}.json"
            result = self.review_cli(export, inputs / f"{case}-approval.json")
            output = self.catalog_cli(out, result, tenant="tenant-gradle-qa", service=service)
            self.assert_catalog(output, service=service, ref=ref, revision="2" * 40,
                                module_path=directory, project_path=project, scope=directory,
                                module_id=module_id, descriptor=descriptor, export_bytes=export.read_bytes(),
                                build_root=build_root)
            self.assertEqual(result["sourceSelection"], [{"name": source_set, "directories": [source]}])
            link = output["items"][0]
            observed[case] = {"status": output["status"], "trust": link["trust"],
                              "origin": link["provenance"]["origin"],
                              "gradleVersion": link["provenance"]["version"]["gradleVersion"]}

        approved, outside, nested = (json.loads((inputs / f"{case}.json").read_bytes())
                                      for case in ("relocated", "outside", "nested"))
        for field in ("repository", "revision", "build", "gradleVersion"):
            self.assertEqual(approved["model"][field], outside["model"][field])
            self.assertEqual(approved["model"][field], nested["model"][field])
        self.assertEqual(approved["selection"], outside["selection"])
        self.assertEqual(approved["selection"], nested["selection"])
        first, second, third = (item["model"]["modules"][0] for item in (approved, outside, nested))
        for key in ("id", "projectDir", "projectPath", "buildFileName"):
            self.assertEqual(first[key], second[key])
            self.assertEqual(first[key], third[key])
        selected_digests = []
        for item, expected_root in ((approved, "components/warehouse/input/release"),
                                    (outside, "components/warehouse-other/input/local"),
                                    (nested, "components/warehouse/input/release")):
            selected = next(row for row in item["sourceRoots"]["modules"][0]["sourceSets"]
                            if row["name"] == "reports")
            self.assertEqual([root["path"] for root in selected["directories"]], [expected_root])
            sources = next(row for row in item["model"]["modules"][0]["sourceSets"]
                           if row["name"] == "reports")
            files = sources["sources"]["files"]
            self.assertEqual([file["path"] for file in files], [expected_root + "/Report.java"])
            selected_digests.append(files[0]["sha256"])
        self.assertEqual(selected_digests[0], selected_digests[1])
        self.assertEqual(selected_digests[0], selected_digests[2])
        authorities = []
        for case in ("relocated", "outside"):
            raw = (inputs / f"{case}.json").read_bytes()
            declaration = json.loads((inputs / f"{case}-approval.json").read_bytes())
            self.assertEqual(declaration.pop("exportSha256"), sha256(raw).hexdigest())
            authorities.append(declaration)
        self.assertEqual(*authorities)
        rejected = self.review_cli(inputs / "outside.json", inputs / "outside-approval.json")
        self.assertEqual(rejected, RESTRICTED)
        for export, declaration in (("relocated", "outside"), ("outside", "relocated")):
            self.assertEqual(self.review_cli(inputs / f"{export}.json", inputs / f"{declaration}-approval.json"),
                             RESTRICTED)
        observed["outside"] = rejected["status"]

        nested_export = inputs / "nested.json"
        nested_approval = json.loads((inputs / "nested-approval.json").read_bytes())
        nested_outside = inputs / "nested-outside-approval.json"
        self.assertEqual(nested_approval["exportSha256"], sha256(nested_export.read_bytes()).hexdigest())
        self.assertEqual(json.loads(nested_outside.read_bytes()),
                         dict(nested_approval, allowedPath="components/warehouse"))
        rejected = self.review_cli(nested_export, nested_outside)
        self.assertEqual(rejected, RESTRICTED)
        observed["nestedOutside"] = rejected["status"]
        return observed

    def test_z_recorded_evidence(self):
        prior = os.environ.get("FLOW_PROOF_INPUT")
        gradle_inputs = os.environ.get("JJAMTONG_EVALUATED_CATALOG_QA_DIR")
        if not prior and not gradle_inputs:
            self.skipTest("Recorded artifacts are opt-in")
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            proof = {"gradle": {"state": "MISSING", "reasons": ["GRADLE_QA_INPUTS_NOT_SUPPLIED"]}}
            if gradle_inputs:
                proof["gradle"] = self.assert_actual_gradle(Path(gradle_inputs), directory)
            if prior:
                with Path(prior).open("rb") as stream:
                    raw = stream.read(10 * 1024 * 1024 + 1)
                self.assertLessEqual(len(raw), 10 * 1024 * 1024)
                container = json.loads(raw)
                supplied = container if isinstance(container, dict) else {}
                schema = supplied.get("schema")
                if schema == EXPORT_SCHEMA:
                    result = self.run_cli(REVIEW_CLI, "--export", prior)
                    self.assertEqual(result, NO_APPROVAL)
                else:
                    declaration_path = directory / "schema-probe-approval.json"
                    # This synthetic declaration pins incompatible bytes for a schema probe.
                    declaration_path.write_bytes(encoded(approval(raw)))
                    result = self.review_cli(prior, declaration_path)
                    self.assert_schema_probe(result, schema)
                proof["priorEnvelope"] = result["status"]
                attachments = supplied.get("evidence")
                nested = attachments.get("join") if isinstance(attachments, dict) else None
                if nested is not None:
                    schema = nested.get("schema") if isinstance(nested, dict) else None
                    if schema == EXPORT_SCHEMA:
                        projected = review_export(encoded(nested), None)
                        self.assertEqual(projected, NO_APPROVAL)
                    else:
                        projected = evaluate(nested)
                        self.assert_schema_probe(projected, schema)
                    proof["priorJoin"] = projected["status"]
                if not gradle_inputs:
                    synthetic_dir = directory / "synthetic"
                    synthetic_dir.mkdir()
                    candidate, output = self.synthetic_cli(synthetic_dir)
                    proof["synthetic"] = {"status": candidate["status"], "trust": output["items"][0]["trust"]}
        if prior:
            print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)

    def assert_schema_probe(self, result, schema):
        if isinstance(schema, str) and schema.strip():
            self.assertEqual(result, UNSUPPORTED)
        else:
            self.assertEqual(set(result), {"status"})
            self.assertEqual(result["status"]["state"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
