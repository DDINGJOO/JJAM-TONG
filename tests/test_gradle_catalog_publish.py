"""Terminal acceptance tests for Gradle publication and the separate catalog reader."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from textwrap import dedent
import unittest

from experiments.gradle_catalog.prepare import prepare, write_approval


INVENTORY = "jjamtong.tools.build_inventory"
CATALOG = "jjamtong.tools.service_analysis.catalog_cli"
ROOT = Path(__file__).resolve().parents[1]
RESTRICTED = ("AUTHORIZATION_RESTRICTED", "CATALOG_SCOPE_RESTRICTED")
_OPEN_AUDIT = """
    import json, os, sys
    from functools import partial

    root = os.environ['AUDIT_ROOT']
    directories = json.loads(os.environ['AUDIT_DIRECTORIES'])
    real_open = os.open
    open_dir_fd = None

    def traced_open(path, flags, mode=0o777, *, dir_fd=None):
        global open_dir_fd
        open_dir_fd = dir_fd
        try:
            return real_open(path, flags, mode, dir_fd=dir_fd)
        finally:
            open_dir_fd = None

    def audit(event, args):
        if event != 'open' or isinstance(args[0], int):
            return
        path = os.fsdecode(args[0])
        if open_dir_fd is not None and not os.path.isabs(path):
            info = os.fstat(open_dir_fd)
            parent = directories.get(f'{info.st_dev}:{info.st_ino}')
            if parent is None:
                return
            path = os.path.join(parent, path)
        relative = os.path.relpath(path, root)
        if relative not in ('.', '..') and not relative.startswith('../'):
            print(relative, file=sys.stderr)

    # The interpreter's open event omits dir_fd. Supply it for os.open calls.
    os.open = partial(traced_open)
    if real_open in os.supports_dir_fd:
        os.supports_dir_fd.add(os.open)
    sys.addaudithook(audit)
"""
_CLEANUP_FAULT = """
    import os
    from functools import partial

    real_link, real_unlink = os.link, os.unlink
    published_staging = None

    def link(source, destination, *args, **kwargs):
        global published_staging
        real_link(source, destination, *args, **kwargs)
        if os.fspath(destination) == os.environ['FAULT_OUTPUT']:
            published_staging = os.fspath(source)

    def unlink(path, *args, **kwargs):
        if os.fspath(path) == published_staging:
            raise PermissionError('synthetic cleanup failure')
        real_unlink(path, *args, **kwargs)

    os.link, os.unlink = partial(link), partial(unlink)
"""


class GradleCatalogPublishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        self.fixtures = prepare(self.work / "fixtures")
        self.output = self.work / "registration.json"

    def cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", *map(str, args)], cwd=ROOT,
            env=env, capture_output=True, text=True, timeout=15,
        )

    def publish(self, fixture, *, root=None, approval=None, digest=None, audit=False,
                audit_root=None, cleanup_fault=False):
        root = Path(root or fixture["root"])
        env = {**os.environ, "PATH": "/nonexistent", "TMPDIR": str(self.work)}
        startup = ""
        if audit:
            scope = root if audit_root is None else Path(audit_root)
            directories = {}
            descendants = [Path(path) for path, _, _ in os.walk(scope)]
            for path in (*scope.parents, *descendants):
                info = path.stat()
                directories[f"{info.st_dev}:{info.st_ino}"] = str(path)
            env.update(AUDIT_ROOT=str(scope), AUDIT_DIRECTORIES=json.dumps(directories))
            startup += dedent(_OPEN_AUDIT)
        if cleanup_fault:
            env["FAULT_OUTPUT"] = str(self.output)
            startup += dedent(_CLEANUP_FAULT)
        if startup:
            hook = self.work / "hook"
            hook.mkdir(exist_ok=True)
            (hook / "sitecustomize.py").write_text(startup, encoding="utf-8")
            env["PYTHONPATH"] = str(hook)
        return self.cli(
            INVENTORY, "publish-gradle-service", "--root", root,
            "--approval", approval or fixture["approval"],
            "--approval-sha256", digest or fixture["approvalSha256"],
            "--output", self.output, env=env,
        )

    def assert_refused(self, result, expected, *, opens=(), output=None):
        self.assertEqual(1, result.returncode, (result.stdout, result.stderr))
        self.assertTrue(result.stdout, result.stderr)
        self.assertEqual({"status": {"state": expected[0], "reasons": [expected[1]]}},
                         json.loads(result.stdout))
        self.assert_project_opens(result, *opens)
        if output is None:
            self.assertFalse(self.output.exists())
        else:
            self.assertEqual(output, self.output.read_bytes())

    def assert_project_opens(self, result, *files):
        parents = {str(parent) for file in files for parent in Path(file).parents}
        self.assertEqual(list(files), [path for path in result.stderr.splitlines() if path not in parents])

    def approval(self, fixture):
        return json.loads(Path(fixture["approval"]).read_bytes())

    def revise_approval(self, fixture, document):
        fixture["approvalSha256"] = write_approval(Path(fixture["approval"]), document)

    def git(self, path, *args):
        return subprocess.check_output(["git", "-C", str(path), *args], timeout=10)

    def lookup(self, *, snapshot_id, digest, tenant, service):
        return self.cli(CATALOG, self.output, "--snapshot-id", snapshot_id, "--sha256", digest,
                        "--tenant-id", tenant, "--service-id", service, "--format", "json")

    def test_root_and_relocated_nested_module_publish_and_round_trip(self):
        cases = (
            ("root", "svc-smelter", "ref-copper", ":", ".", "settings.gradle", "build.gradle"),
            ("nested", "svc-arrivals", "ref-rail", ":stations:arrivals", "launch/sites/arrival-board",
             "settings.gradle.kts", "launch/sites/arrival-board/build.gradle.kts"),
        )
        revisions = set()
        for fixture_key, service, repo, module, path, settings, descriptor in cases:
            with self.subTest(fixture=fixture_key):
                self.output = self.work / f"{fixture_key}.catalog.json"
                fixture = self.fixtures[fixture_key]
                revision = self.git(fixture["root"], "rev-parse", "HEAD").decode().strip()
                revisions.add(revision)
                result = self.publish(fixture, audit=True)
                self.assertEqual(0, result.returncode, (result.stdout, result.stderr))
                self.assert_project_opens(result, settings, descriptor)
                published = json.loads(result.stdout)
                payload = self.output.read_bytes()
                digest = sha256(payload).hexdigest()
                approval_sha = sha256(Path(fixture["approval"]).read_bytes()).hexdigest()
                snapshot_id = f"gradle-{approval_sha}"
                self.assertEqual({"status": {"state": "AVAILABLE", "reasons": []},
                                  "sha256": digest, "tenantId": "local-lab", "snapshotId": snapshot_id},
                                 published)
                self.assertEqual("jjamtong.service-repository-catalog.v1", json.loads(payload)["schema"])
                self.assertNotIn(fixture["root"].encode(), payload)
                lookup = self.lookup(snapshot_id=snapshot_id, digest=digest, tenant="local-lab",
                                     service=service)
                self.assertEqual(0, lookup.returncode, lookup.stderr)
                catalog = json.loads(lookup.stdout)
                self.assertEqual("AVAILABLE", catalog["status"]["state"])
                self.assertEqual({"snapshotId": snapshot_id, "tenantId": "local-lab",
                                  "digestSha256": digest}, catalog["snapshot"])
                self.assertEqual(service, catalog["service"]["serviceId"])
                link, = catalog["items"]
                self.assertEqual((service, repo, path, "DECLARED"),
                                 (link["serviceId"], link["repositoryId"], link["pathScope"], link["trust"]))
                self.assertEqual(repo, link["repository"]["sourceRef"])
                self.assertEqual(revision, link["repository"]["provenance"]["version"]["revision"])
                source = link["provenance"]
                self.assertEqual("owner-approved-local-declaration", source["origin"])
                self.assertEqual({
                    "approvalSchema": "jjamtong.local-gradle-catalog-approval.v1",
                    "approvalSha256": approval_sha, "revision": revision,
                    "discoveryMode": "DECLARED_CANDIDATES", "moduleId": module, "modulePath": path,
                    "settingsPath": settings, "descriptor": descriptor,
                    "settingsSha256": sha256(self.git(fixture["root"], "show", f"HEAD:{settings}")).hexdigest(),
                    "descriptorSha256": sha256(self.git(fixture["root"], "show", f"HEAD:{descriptor}")).hexdigest(),
                }, source["version"])
        self.assertEqual(2, len(revisions))

    def test_relative_remap_literals_publish_at_the_canonical_approved_path(self):
        fixture = self.fixtures["nested"]
        root = Path(fixture["root"])
        settings = root / "settings.gradle.kts"
        original = settings.read_bytes()
        document = self.approval(fixture)
        module = document["module"]
        layouts = ("./launch/sites/arrival-board", "launch/./sites//arrival-board/",
                   "launch/unused/../sites/arrival-board")
        for index, literal in enumerate(layouts):
            with self.subTest(literal=literal):
                self.output = self.work / f"normalized-{index}.json"
                contents = original.replace(module["path"].encode(), literal.encode())
                settings.write_bytes(contents)
                settings_sha = sha256(contents).hexdigest()
                document["files"][0]["sha256"] = settings_sha
                self.revise_approval(fixture, document)

                result = self.publish(fixture, audit=True)
                self.assertEqual(0, result.returncode, (result.stdout, result.stderr))
                self.assert_project_opens(result, settings.name, module["descriptor"])
                published = json.loads(result.stdout)
                digest = sha256(self.output.read_bytes()).hexdigest()
                snapshot_id = "gradle-" + fixture["approvalSha256"]
                self.assertEqual({"status": {"state": "AVAILABLE", "reasons": []},
                                  "snapshotId": snapshot_id, "sha256": digest,
                                  "tenantId": document["tenantId"]}, published)
                found = self.lookup(snapshot_id=snapshot_id, digest=digest, tenant=document["tenantId"],
                                    service=document["serviceId"])
                self.assertEqual((0, ""), (found.returncode, found.stderr))
                link, = json.loads(found.stdout)["items"]
                self.assertEqual((document["serviceId"], document["repositoryRef"], module["path"], "DECLARED"),
                                 (link["serviceId"], link["repository"]["sourceRef"], link["pathScope"], link["trust"]))
                provenance = link["provenance"]
                self.assertEqual("owner-approved-local-declaration", provenance["origin"])
                self.assertEqual({
                    "approvalSchema": document["schema"], "approvalSha256": fixture["approvalSha256"],
                    "revision": document["revision"], "discoveryMode": "DECLARED_CANDIDATES",
                    "moduleId": module["id"], "modulePath": module["path"], "settingsPath": settings.name,
                    "settingsSha256": settings_sha, "descriptor": module["descriptor"],
                    "descriptorSha256": sha256((root / module["descriptor"]).read_bytes()).hexdigest(),
                }, provenance["version"])

    def test_approval_file_pin_requires_a_canonical_path(self):
        fixture = self.fixtures["nested"]
        document = self.approval(fixture)
        document["files"][1]["path"] = "./" + document["files"][1]["path"]
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture, audit=True), ("UNKNOWN", "APPROVAL_UNCONFIRMED"))

    def test_lookup_reports_missing_service_and_rejects_missing_or_mismatched_snapshot(self):
        result = self.publish(self.fixtures["root"])
        self.assertEqual(0, result.returncode, result.stderr)
        published = json.loads(result.stdout)
        pins = {"snapshot_id": published["snapshotId"], "digest": published["sha256"],
                "tenant": published["tenantId"], "service": "svc-smelter"}

        missing = self.lookup(**{**pins, "service": "absent-service"})
        self.assertEqual((0, ""), (missing.returncode, missing.stderr))
        response = json.loads(missing.stdout)
        self.assertEqual({"state": "MISSING", "reasons": ["SERVICE_ID_NOT_IN_SNAPSHOT"]}, response["status"])
        self.assertIsNone(response["service"])
        self.assertEqual([], response["items"])

        for pin, wrong in (("snapshot_id", "another-snapshot"), ("digest", "0" * 64),
                           ("tenant", "another-tenant")):
            with self.subTest(pin=pin):
                denied = self.lookup(**{**pins, pin: wrong})
                self.assertEqual((2, "", "catalog input rejected\n"),
                                 (denied.returncode, denied.stdout, denied.stderr))
        self.output.unlink()
        absent = self.lookup(**pins)
        self.assertEqual((2, "", "catalog input rejected\n"),
                         (absent.returncode, absent.stdout, absent.stderr))

    def test_equivalent_git_copy_is_denied_before_opening_descriptors(self):
        fixture = self.fixtures["root"]
        twin = self.work / "unapproved-copy"
        shutil.copytree(fixture["root"], twin)
        self.assertEqual(self.git(fixture["root"], "rev-parse", "HEAD"),
                         self.git(twin, "rev-parse", "HEAD"))
        self.assertEqual((Path(fixture["root"]) / "build.gradle").read_bytes(),
                         (twin / "build.gradle").read_bytes())
        self.assert_refused(self.publish(fixture, root=twin, audit=True), RESTRICTED)

    def test_discover_accepts_checked_parent_components_but_publish_denies_them(self):
        for fixture_key, status in (("root", "OK"), ("nested", "PARTIAL")):
            fixture = self.fixtures[fixture_key]
            root = Path(fixture["root"])
            approval = self.approval(fixture)
            (root / "access" / "branch").mkdir(parents=True)
            command = (INVENTORY, "discover", "--adapter", "gradle", "--root")
            direct = self.cli(*command, root)
            self.assertEqual((0, ""), (direct.returncode, direct.stderr))
            expected = json.loads(direct.stdout)
            self.assertEqual(status, expected["status"])
            self.assertEqual(approval["files"][0]["sha256"], expected["settingsSha256"])
            module = approval["module"]
            selected = next(item for item in expected["candidates"] if item["id"] == module["id"])
            self.assertEqual((module["path"], module["descriptor"], approval["files"][1]["sha256"]),
                             (selected["projectDir"] or ".", selected["buildFilePath"],
                              selected["buildFileSha256"]))
            for alias in (root / "access" / "..",
                          Path(os.path.relpath(root, ROOT)) / "access" / "branch" / ".." / ".."):
                with self.subTest(root=alias):
                    discovered = self.cli(*command, alias)
                    self.assertEqual((0, ""), (discovered.returncode, discovered.stderr))
                    self.assertEqual(expected, json.loads(discovered.stdout))
                    self.assert_refused(self.publish(fixture, root=alias, audit=True, audit_root=root),
                                        RESTRICTED)

    def test_missing_file_and_symlink_components_before_parent_are_denied(self):
        fixture = self.fixtures["root"]
        root = Path(fixture["root"])
        self.assertFalse((root / "missing").exists())
        (root / "link").symlink_to(root, target_is_directory=True)
        for component in ("missing", "build.gradle", "link"):
            with self.subTest(component=component):
                alias = root / component / ".."
                result = self.cli(INVENTORY, "discover", "--adapter", "gradle", "--root", alias)
                self.assertEqual((0, ""), (result.returncode, result.stderr))
                discovered = json.loads(result.stdout)
                self.assertEqual(("INVALID", []), (discovered["status"], discovered["candidates"]))
                self.assert_refused(self.publish(fixture, root=alias, audit=True, audit_root=root),
                                    RESTRICTED)

    def test_approval_path_with_parent_component_is_unconfirmed(self):
        fixture = self.fixtures["nested"]
        approval = Path(fixture["approval"])
        (approval.parent / "approval-path-anchor").mkdir()
        for component in ("approval-path-anchor", "missing"):
            with self.subTest(component=component):
                alias = approval.parent / component / ".." / approval.name
                self.assert_refused(self.publish(fixture, approval=alias, audit=True),
                                    ("UNKNOWN", "APPROVAL_UNCONFIRMED"))

    def test_search_only_ancestor_allows_publication_and_lookup(self):
        fixture = self.fixtures["nested"]
        ancestor = Path(fixture["root"]).parent
        mode = ancestor.stat().st_mode & 0o777
        ancestor.chmod(0o100)
        try:
            result = self.publish(fixture, audit=True)
        finally:
            ancestor.chmod(mode)
        self.assertEqual(0, result.returncode, (result.stdout, result.stderr))
        self.assert_project_opens(result, "settings.gradle.kts", "launch/sites/arrival-board/build.gradle.kts")
        published = json.loads(result.stdout)
        self.assertEqual({"state": "AVAILABLE", "reasons": []}, published["status"])
        self.assertEqual(sha256(self.output.read_bytes()).hexdigest(), published["sha256"])
        lookup = self.lookup(snapshot_id=published["snapshotId"], digest=published["sha256"],
                             tenant=published["tenantId"], service="svc-arrivals")
        self.assertEqual(0, lookup.returncode, lookup.stderr)
        link, = json.loads(lookup.stdout)["items"]
        self.assertEqual(("DECLARED", "launch/sites/arrival-board"), (link["trust"], link["pathScope"]))
        self.assertEqual(fixture["approvalSha256"], link["provenance"]["version"]["approvalSha256"])

    def test_selected_module_moved_outside_approval_is_never_opened(self):
        fixture = self.fixtures["nested"]
        document = self.approval(fixture)
        root = Path(fixture["root"])
        descriptor = document["module"]["descriptor"]
        other = root / "restricted-staging"
        other.mkdir()
        shutil.copyfile(root / descriptor, other / "build.gradle.kts")
        settings = root / "settings.gradle.kts"
        contents = settings.read_bytes().replace(b"launch/sites/arrival-board", b"restricted-staging")
        settings.write_bytes(contents)
        document["files"][0]["sha256"] = sha256(contents).hexdigest()
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture, audit=True), RESTRICTED,
                            opens=("settings.gradle.kts", descriptor))
        (root / descriptor).unlink()
        self.assert_refused(self.publish(fixture, audit=True), RESTRICTED,
                            opens=("settings.gradle.kts", descriptor))

    def test_changed_descriptor_and_changed_approval_cannot_publish(self):
        fixture = self.fixtures["root"]
        descriptor = Path(fixture["root"]) / "build.gradle"
        descriptor.write_bytes(b"// changed bytes in the same directory and revision\n")
        self.assert_refused(self.publish(fixture, audit=True), RESTRICTED,
                            opens=("settings.gradle", "build.gradle"))
        document = self.approval(fixture)
        document["serviceId"] = "not-approved"
        write_approval(Path(fixture["approval"]), document)
        self.assert_refused(self.publish(fixture, audit=True), RESTRICTED)

    def test_symlink_in_approved_descriptor_path_is_denied(self):
        fixture = self.fixtures["nested"]
        root = Path(fixture["root"])
        alias = self.work / "root-link"
        alias.symlink_to(root, target_is_directory=True)
        self.assert_refused(self.publish(fixture, root=alias, audit=True), RESTRICTED)
        actual = root / "launch" / "sites"
        outside = self.work / "retained-builds"
        actual.rename(outside)
        actual.symlink_to(outside, target_is_directory=True)
        self.assert_refused(self.publish(fixture), RESTRICTED)

    def test_approval_must_be_external_and_pin_both_descriptors(self):
        fixture = self.fixtures["root"]
        inside = Path(fixture["root"]) / "inside.json"
        shutil.copyfile(fixture["approval"], inside)
        unknown = ("UNKNOWN", "APPROVAL_UNCONFIRMED")
        self.assert_refused(self.publish(fixture, approval=inside, audit=True), unknown)
        document = self.approval(fixture)
        document["files"].pop()
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture, audit=True), unknown)

    def test_legacy_snapshot_with_no_service_approval_stays_unconfirmed(self):
        fixture = self.fixtures["root"]
        source = Path(fixture["root"])
        descriptor = "build.gradle"
        absent = {"state": "unavailable", "files": []}
        manifest = {
            "schema": "jjamtong.build-manifest.v1", "repository": "ref-copper",
            "revision": self.git(source, "rev-parse", "HEAD").decode().strip(), "build": "fixture",
            "recordedAt": "2026-01-02T03:04:05.678901Z",
            "producer": {"name": "owner-export", "version": "1"}, "moduleCoverage": "complete",
            "modules": [{
                "id": "root", "descriptor": descriptor,
                "artifacts": absent, "dependencies": {"state": "unavailable", "modules": []},
                "inputs": dict.fromkeys(
                    ("sources", "generatedSources", "classpath", "toolchain", "conditions"), absent),
            }],
        }
        write_approval(source / "manifest.json", manifest)
        legacy = self.work / "legacy.json"
        ancestor = source.parent
        mode = ancestor.stat().st_mode & 0o777
        ancestor.chmod(0o100)
        try:
            captured = self.cli(INVENTORY, "capture", "--root", source, "--manifest", "manifest.json",
                                "--tenant", "local-lab", "--output", legacy)
        finally:
            ancestor.chmod(mode)
        self.assertEqual(0, captured.returncode, captured.stderr)
        self.assertEqual("SAVED", json.loads(captured.stdout)["status"])
        self.assert_refused(self.publish(fixture, approval=legacy, digest=sha256(legacy.read_bytes()).hexdigest(),
                                         audit=True), ("UNKNOWN", "APPROVAL_UNCONFIRMED"))

    def test_dynamic_and_unsupported_layouts_return_unsupported(self):
        fixture = self.fixtures["root"]
        settings = Path(fixture["root"]) / "settings.gradle"
        for contents in (
            b"if (System.getenv('SELECTED')) { include(':extra') }\n",
            b"includeBuild('composite')\n",
            b'rootProject.buildFileName = "alternate.gradle"\n',
            b"// comment\rrootProject.buildFileName = 'alternate.gradle'\n",
            b"include(':parent')\nproject(':parent').projectDir = file('elsewhere')\ninclude(':parent:child')\n",
            b"include(':extra')\nproject(':extra').projectDir = file('launch/../../outside')\n",
            b"include(':extra')\nproject(':extra').projectDir = file('launch/..')\n",
        ):
            with self.subTest(contents=contents):
                settings.write_bytes(contents)
                document = self.approval(fixture)
                document["files"][0]["sha256"] = sha256(contents).hexdigest()
                self.revise_approval(fixture, document)
                self.assert_refused(self.publish(fixture), ("UNSUPPORTED", "GRADLE_LAYOUT_UNSUPPORTED"))
        document["settingsPath"] = "settings.gradle.d"
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture, audit=True), ("UNSUPPORTED", "GRADLE_LAYOUT_UNSUPPORTED"))

    def test_nested_kotlin_comment_cannot_register_the_commented_module(self):
        fixture = self.fixtures["nested"]
        settings = Path(fixture["root"]) / "settings.gradle.kts"
        contents = b"/* outer comment\n/* inner comment */\n" + settings.read_bytes() + b"// */\n"
        settings.write_bytes(contents)
        document = self.approval(fixture)
        document["files"][0]["sha256"] = sha256(contents).hexdigest()
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture, audit=True), ("UNSUPPORTED", "GRADLE_LAYOUT_UNSUPPORTED"),
                            opens=("settings.gradle.kts",))

    def test_kotlin_include_rejects_unsupported_token_whitespace(self):
        fixture = self.fixtures["nested"]
        settings = Path(fixture["root"]) / "settings.gradle.kts"
        original = settings.read_bytes()
        cases = {
            "vertical-tab": original.replace(b"include(", b"include(\v"),
            "leading-nonbreaking-space": original.replace(b"\ninclude(", b"\n\xc2\xa0include("),
        }
        for name, contents in cases.items():
            with self.subTest(name=name):
                self.output = self.work / f"{name}.catalog.json"
                settings.write_bytes(contents)
                document = self.approval(fixture)
                document["files"][0]["sha256"] = sha256(contents).hexdigest()
                self.revise_approval(fixture, document)
                self.assert_refused(self.publish(fixture, audit=True),
                                    ("UNSUPPORTED", "GRADLE_LAYOUT_UNSUPPORTED"), opens=(settings.name,))

    def test_kotlin_include_with_trailing_comma_is_unsupported(self):
        fixture = self.fixtures["nested"]
        settings = Path(fixture["root"]) / "settings.gradle.kts"
        contents = settings.read_bytes().replace(
            b'include(":stations:arrivals", ":timing")',
            b'include(\n\t":stations:arrivals",\n\t":timing",\n)',
        )
        settings.write_bytes(contents)
        document = self.approval(fixture)
        document["files"][0]["sha256"] = sha256(contents).hexdigest()
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture), ("UNSUPPORTED", "GRADLE_LAYOUT_UNSUPPORTED"))

    def test_ordinary_comments_and_quoted_markers_allow_registration(self):
        fixture = self.fixtures["nested"]
        settings = Path(fixture["root"]) / "settings.gradle.kts"
        contents = settings.read_bytes().replace(b'"railway"', b'"railway\xc2\xa0/* depot */"')
        contents = contents.replace(
            b'include(":stations:arrivals", ":timing")',
            b'include(\r\n\t":stations:arrivals",\r\n\t":timing"\r\n)',
        )
        contents = b'// /* in a line comment\v\r\n/* include(":unused") */\r\n' + contents
        settings.write_bytes(contents)
        document = self.approval(fixture)
        document["files"][0]["sha256"] = sha256(contents).hexdigest()
        self.revise_approval(fixture, document)
        result = self.publish(fixture)
        self.assertEqual((0, ""), (result.returncode, result.stderr))
        published = json.loads(result.stdout)
        found = self.lookup(snapshot_id=published["snapshotId"], digest=published["sha256"],
                            tenant=published["tenantId"], service="svc-arrivals")
        self.assertEqual((0, ""), (found.returncode, found.stderr))
        link, = json.loads(found.stdout)["items"]
        self.assertEqual(("DECLARED", sha256(contents).hexdigest()),
                         (link["trust"], link["provenance"]["version"]["settingsSha256"]))

    def test_approved_missing_and_byte_and_module_limits_are_partial(self):
        fixture = self.fixtures["root"]
        root = Path(fixture["root"])
        descriptor = root / "build.gradle"
        descriptor.unlink()
        self.assert_refused(self.publish(fixture), ("PARTIAL", "APPROVED_FILE_MISSING"))
        with descriptor.open("wb") as stream:
            stream.truncate(1024 * 1024 + 1)
        self.assert_refused(self.publish(fixture), ("PARTIAL", "DESCRIPTOR_BYTE_LIMIT"))

        descriptor.write_bytes(self.git(root, "show", "HEAD:build.gradle"))
        settings = "".join(f"include(':unit-{index}')\n" for index in range(1001)).encode()
        (root / "settings.gradle").write_bytes(settings)
        document = self.approval(fixture)
        document["files"][0]["sha256"] = sha256(settings).hexdigest()
        self.revise_approval(fixture, document)
        self.assert_refused(self.publish(fixture), ("PARTIAL", "GRADLE_MODULE_LIMIT"))

    def test_existing_registration_is_not_replaced(self):
        fixture = self.fixtures["root"]
        result = self.publish(fixture)
        self.assertEqual(0, result.returncode, result.stderr)
        payload = self.output.read_bytes()
        self.assert_refused(self.publish(fixture), ("UNKNOWN", "OUTPUT_ALREADY_EXISTS"), output=payload)
        self.assertFalse(list(self.work.glob("tmp*")))

    def test_cleanup_error_after_link_keeps_success_and_readable_registration(self):
        result = self.publish(self.fixtures["root"], cleanup_fault=True)
        self.assertEqual((0, "CATALOG_STAGING_CLEANUP_FAILED\n"), (result.returncode, result.stderr))
        published = json.loads(result.stdout)
        self.assertEqual({"state": "AVAILABLE", "reasons": []}, published["status"])
        self.assertEqual(sha256(self.output.read_bytes()).hexdigest(), published["sha256"])
        lookup = self.lookup(snapshot_id=published["snapshotId"], digest=published["sha256"],
                             tenant=published["tenantId"], service="svc-smelter")
        self.assertEqual((0, ""), (lookup.returncode, lookup.stderr))
        link, = json.loads(lookup.stdout)["items"]
        self.assertEqual(("DECLARED", "owner-approved-local-declaration"),
                         (link["trust"], link["provenance"]["origin"]))

    def test_cli_usage_failure_does_not_echo_scope(self):
        fixture = self.fixtures["root"]
        command = ("publish-gradle-service", "--root", fixture["root"], "--approval", fixture["approval"],
                   "--approval-sha256", fixture["approvalSha256"], "--output", self.output)
        invalid = f"--unexpected={self.work / 'synthetic-private-path'}"
        for position, arguments in (("before", (invalid, *command)), ("after", (*command, invalid))):
            with self.subTest(position=position):
                result = self.cli(INVENTORY, *arguments)
                self.assertEqual((2, ""), (result.returncode, result.stdout))
                self.assertEqual("Invalid arguments. Use publish-gradle-service --help.\n", result.stderr)
                self.assertFalse(self.output.exists())
