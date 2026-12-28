"""Black-box producer and operator checks using local Git repositories."""

from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from typing import Any
import unittest

from experiments.maven_archive_export.fixture import (
    HERE, cli, commit, create_repository, export_archive, git, pom, write_approval,
)


class MavenArchiveExportTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = TemporaryDirectory(dir=HERE)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repository = self.root / "producer"
        self.output = self.root / "source.tar"
        self.approval = self.root / "current-read.json"

    def result(self, process: subprocess.CompletedProcess[str]) -> dict[str, Any]:
        for private in (str(self.root), "fixture.example", "<project>", "worktree-secret"):
            self.assertNotIn(private, process.stdout + process.stderr)
        try:
            return json.loads(process.stdout)
        except json.JSONDecodeError as error:
            self.fail(f"Expected JSON from CLI (exit {process.returncode}): {process.stderr or error}")

    def export_ok(self, revision: str, entry: str, poms: dict[str, bytes]) -> str:
        allowed = tuple(sorted(poms, reverse=True))
        exported = export_archive(self.repository, self.output, revision, entry, allowed)
        result = self.result(exported)
        self.assertEqual(0, exported.returncode, result)
        digest = sha256(self.output.read_bytes()).hexdigest()
        self.assertEqual({
            "status": "OK", "revision": revision, "entryPom": entry,
            "allowedPoms": sorted(allowed), "archiveSha256": digest,
        }, result)
        with tarfile.open(self.output, "r:") as archive:
            directories = {str(parent) for path in poms for parent in PurePosixPath(path).parents
                           if str(parent) != "."}
            members = archive.getmembers()
            self.assertCountEqual([*poms, *directories], [item.name for item in members])
            for item in members:
                if item.name in directories:
                    self.assertTrue(item.isdir(), item.name)
                else:
                    self.assertTrue(item.isfile(), item.name)
                    stream = archive.extractfile(item)
                    assert stream is not None
                    with stream:
                        self.assertEqual(poms[item.name], stream.read())
        return digest

    def discover(self, *, approval: bool = True, archive: Path | None = None) -> tuple[int, dict[str, Any]]:
        arguments = ["--archive", str(archive if archive is not None else self.output)]
        if approval:
            arguments.extend(("--approval", str(self.approval)))
        process = cli(*arguments)
        return process.returncode, self.result(process)

    def assert_discovery(
        self, revision: str, digest: str, entry: str, poms: dict[str, bytes], parents: dict[str, str],
    ) -> None:
        write_approval(self.approval, revision=revision, digest=digest, entry=entry, allowed=tuple(poms))
        code, result = self.discover()
        self.assertEqual((0, "OK"), (code, result["status"]))
        self.assertEqual({
            "kind": "git-archive", "tenant": "fixture-tenant", "sourceRef": "fixture-source",
            "revision": revision, "archiveSha256": digest, "entryPom": entry,
        }, result["provenance"])
        self.assertCountEqual([{
            "pomPath": path, "modulePath": str(PurePosixPath(path).parent),
            "pomSha256": sha256(data).hexdigest(), "revision": revision,
            "declaration": ({"kind": "pom-module", "pomPath": parents[path]} if path in parents
                            else {"kind": "read-approval"}),
            "registrationStatus": "REGISTRATION_PENDING",
        } for path, data in poms.items()], result["candidates"])

    def assert_failed_export(
        self, revision: str | None, *, status: str | None = None, entry: str = "pom.xml",
        allowed: tuple[str, ...] = ("pom.xml",), output: Path | None = None,
    ) -> dict[str, Any]:
        target = self.output if output is None else output
        process = export_archive(self.repository, target, revision, entry, allowed)
        result = self.result(process)
        self.assertNotEqual(0, process.returncode, result)
        self.assertNotEqual("OK", result["status"])
        if status is not None:
            self.assertEqual(status, result["status"], result)
        self.assertNotIn("archiveSha256", result)
        return result

    def test_root_archive_and_independent_read_decision(self) -> None:
        poms = {"pom.xml": pom("standalone")}
        revision = create_repository(self.repository, poms)
        digest = self.export_ok(revision, "pom.xml", poms)
        shutil.rmtree(self.repository)
        self.assert_discovery(revision, digest, "pom.xml", poms, {})
        code, result = self.discover(approval=False)
        self.assertNotEqual(0, code)
        self.assertEqual("UNKNOWN", result["status"])
        original = self.output.read_bytes()
        write_approval(self.approval, revision=revision, digest=digest, entry="pom.xml",
                       allowed=("pom.xml",), access="revoked")
        self.assertEqual((1, {"status": "RESTRICTED"}), self.discover())
        self.assertEqual(original, self.output.read_bytes())
        self.assertEqual((1, {"status": "RESTRICTED"}), self.discover(archive=self.root / "absent.tar"))

    def test_nested_commit_bytes_preserve_worktree_and_omit_siblings(self) -> None:
        entry = "systems/gateway/pom.xml"
        child = "systems/gateway/plugins/http/pom.xml"
        poms = {entry: pom("gateway", "plugins/http"), child: pom("http")}
        revision = create_repository(self.repository, {
            **poms, "systems/gateway/plugins/other/pom.xml": pom("sibling"),
            "systems/gateway/plugins/http/Service.java": b"class Service {}\n",
        })
        changed = self.repository / child
        changed.write_bytes(pom("worktree-secret"))
        before = git(self.repository, "status", "--porcelain")
        digest = self.export_ok(revision, entry, poms)
        self.assertEqual(pom("worktree-secret"), changed.read_bytes())
        self.assertEqual(before, git(self.repository, "status", "--porcelain"))
        shutil.rmtree(self.repository)
        self.assert_discovery(revision, digest, entry, poms, {child: entry})

    def test_tar_digest_does_not_authorize_a_different_commit_with_the_same_pom(self) -> None:
        poms = {"pom.xml": pom("standalone")}
        original = create_repository(self.repository, poms)
        later = commit(self.repository, "same tree")
        digest = self.export_ok(later, "pom.xml", poms)
        write_approval(self.approval, revision=original, digest=digest, entry="pom.xml", allowed=("pom.xml",))
        code, result = self.discover()
        self.assertNotEqual(0, code)
        self.assertEqual("INVALID", result["status"])
        self.assertFalse(result.get("candidates"))

    def test_missing_revision_missing_pom_and_noncommit_objects(self) -> None:
        revision = create_repository(self.repository, {"pom.xml": pom("standalone")})
        self.assert_failed_export(None, status="UNKNOWN")
        self.assert_failed_export("1" * len(revision), status="UNKNOWN")
        result = self.assert_failed_export(revision, status="PARTIAL", allowed=("pom.xml", "missing/pom.xml"))
        self.assertTrue(result.get("reason") or result.get("gaps"), result)
        for expression in ("HEAD^{tree}", "HEAD:pom.xml"):
            with self.subTest(expression=expression):
                self.assert_failed_export(git(self.repository, "rev-parse", expression), status="UNSUPPORTED")
        self.assertFalse(self.output.exists())

    def test_wrong_modes_and_out_of_scope_paths_never_publish(self) -> None:
        create_repository(self.repository, {"pom.xml": pom("standalone"), "directory/pom.xml/readme": b"x"})
        (self.repository / "link").mkdir()
        (self.repository / "link/pom.xml").symlink_to("../pom.xml")
        revision = commit(self.repository, "link")
        for entry, allowed in (
            ("pom.xml", ("pom.xml", "link/pom.xml")),
            ("pom.xml", ("pom.xml", "directory/pom.xml")),
            ("pom.xml", ("link/pom.xml",)),
            ("pom.xml", ("pom.xml", "../pom.xml")),
        ):
            with self.subTest(entry=entry, allowed=allowed):
                self.assert_failed_export(revision, entry=entry, allowed=allowed)
                self.assertFalse(self.output.exists())

    def test_export_attributes_cannot_omit_or_substitute_a_pom(self) -> None:
        create_repository(self.repository, {"pom.xml": pom("standalone") + b"<!-- $Format:%H$ -->\n"})
        for attribute in ("export-ignore", "export-subst"):
            with self.subTest(attribute=attribute):
                (self.repository / ".gitattributes").write_text(f"pom.xml {attribute}\n", encoding="utf-8")
                revision = commit(self.repository, attribute)
                self.assert_failed_export(revision)
                self.assertFalse(self.output.exists())

    def test_limits_leave_no_output(self) -> None:
        revision = create_repository(self.repository, {"pom.xml": b"x" * (1024 * 1024 + 1)})
        for paths in (("pom.xml",), ("pom.xml", *(f"module-{i}/pom.xml" for i in range(1000)))):
            result = self.assert_failed_export(revision, allowed=paths, status="PARTIAL")
            self.assertEqual(result["source"]["revision"], revision)
            self.assertEqual(result["reason"], "EXPORT_LIMIT")
            self.assertFalse(self.output.exists())

    def test_literal_names_and_disabled_filters(self) -> None:
        path = "apps/[ops] tools/pom.xml"
        files = {path: pom("selected")}
        revision = create_repository(self.repository, {**files, "apps/o tools/pom.xml": pom("other")})
        self.export_ok(revision, path, files)
        self.output.unlink()
        git(self.repository, "config", "filter.local.smudge", "cat")
        self.assert_failed_export(revision, entry=path, allowed=(path,), status="UNSUPPORTED")
        self.assertFalse(self.output.exists())

    def test_collision_and_output_inside_checkout_do_not_write(self) -> None:
        revision = create_repository(self.repository, {"pom.xml": pom("standalone")})
        directory = self.root / "new-dir"
        process = cli("export", "--repository", str(self.repository), "--revision", revision,
                      "--entry-pom", "pom.xml", "--allow-pom", "pom.xml", "--output", str(directory) + "/")
        self.assertNotEqual(0, process.returncode)
        self.assertFalse(directory.exists())
        self.output.write_bytes(b"existing archive")
        self.assert_failed_export(revision)
        self.assertEqual(b"existing archive", self.output.read_bytes())
        inside = self.repository / "source.tar"
        self.assert_failed_export(revision, output=inside)
        self.assertFalse(inside.exists())
        alias = self.repository.with_name(self.repository.name.upper())
        if alias.exists() and alias.samefile(self.repository):
            nested = alias / "nested"
            nested.mkdir()
            for folder in (alias, nested):
                self.assert_failed_export(revision, output=folder / "source.tar", status="RESTRICTED")
                self.assertFalse((folder / "source.tar").exists())
            self.assertEqual("", git(self.repository, "status", "--porcelain"))

    @unittest.skipIf(os.geteuid() == 0, "requires an unprivileged caller")
    def test_read_and_write_denial_do_not_publish(self) -> None:
        revision = create_repository(self.repository, {"pom.xml": pom("standalone")})
        obj = self.repository / ".git" / "objects" / revision[:2] / revision[2:]
        mode = obj.stat().st_mode
        obj.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                obj.read_bytes()
            self.assert_failed_export(revision, status="RESTRICTED")
            self.assertFalse(self.output.exists())
        finally:
            obj.chmod(mode)
        self.repository.chmod(0)
        try:
            with self.assertRaises(PermissionError):
                list(self.repository.iterdir())
            self.assert_failed_export(revision, status="RESTRICTED")
        finally:
            self.repository.chmod(0o700)
        self.assertFalse(self.output.exists())
        output_directory = self.root / "unwritable"
        output_directory.mkdir(mode=0o500)
        try:
            self.assert_failed_export(revision, status="RESTRICTED", output=output_directory / "source.tar")
        finally:
            output_directory.chmod(0o700)
        self.assertEqual([], list(output_directory.iterdir()))


if __name__ == "__main__":
    unittest.main()
