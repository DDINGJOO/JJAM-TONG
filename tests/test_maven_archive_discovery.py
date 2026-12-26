"""Offline acceptance tests for local Maven registration discovery (#374)."""

from __future__ import annotations

import bz2
from collections.abc import Callable, Iterator
from contextlib import contextmanager, redirect_stdout
import gzip
from hashlib import sha256
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from jjamtong.tools.build_inventory import discover_maven_archive
from jjamtong.tools.build_inventory import discovery, maven_archive, maven_archive_cli, test_inventory


ROOT = Path(__file__).resolve().parents[1]
REVISION = "a" * 40
SCHEMA = "jjamtong.maven-archive-read.v1"
CLI = "jjamtong.tools.build_inventory.maven_archive_cli"


def pom(*modules: str) -> bytes:
    declarations = "".join(f"<module>{name}</module>" for name in modules)
    return ("<project><artifactId>fixture-private-artifact</artifactId>"
            "<url>https://example.invalid/private-origin</url>"
            f"<modules>{declarations}</modules></project>").encode()


def synthetic_tar(
    *entries: tuple[str, bytes | None | tarfile.TarInfo], revision: str | None = REVISION,
) -> bytes:
    stream = BytesIO()
    metadata = {"comment": revision} if revision else None
    with tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT, pax_headers=metadata) as archive:
        for name, data in entries:
            if isinstance(data, tarfile.TarInfo):
                archive.addfile(data)
            else:
                item = tarfile.TarInfo(name)
                if data is None:
                    item.type = tarfile.DIRTYPE
                    archive.addfile(item)
                else:
                    item.size = len(data)
                    archive.addfile(item, BytesIO(data))
    return stream.getvalue()


@contextmanager
def git_tree(files: dict[str, bytes]) -> Iterator[tuple[Callable[..., bytes], str]]:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
    }
    with tempfile.TemporaryDirectory() as directory:
        def git(*args: str) -> bytes:
            return subprocess.run(
                ["git", "-c", "user.name=Fixture Owner", "-c", "user.email=owner@example.invalid",
                 "-c", "commit.gpgsign=false", *args],
                env=env, cwd=directory, capture_output=True, check=True, timeout=5,
            ).stdout

        git("init", "--quiet", "--template=")
        for name, data in files.items():
            path = Path(directory, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        git("add", "--", ".")
        git("commit", "--quiet", "-m", "first")
        yield git, git("rev-parse", "HEAD").decode("ascii").strip()


def git_exports(files: dict[str, bytes], scope: tuple[str, ...] = ()) -> tuple[str, bytes, bytes, bytes]:
    """Source owner exports two commits with identical trees, and the first full tree."""
    with git_tree(files) as (git, revision):
        selection = ("--", *scope) if scope else ()
        first = git("archive", "--format=tar", revision, *selection)
        full = git("archive", "--format=tar", revision) if scope else first
        git("commit", "--quiet", "--allow-empty", "-m", "same tree")
        second = git("archive", "--format=tar", "HEAD", *selection)
    return revision, first, second, full


class MavenArchiveDiscoveryTests(unittest.TestCase):
    operator: Path

    @classmethod
    def setUpClass(cls):
        operator = tempfile.TemporaryDirectory()
        cls.addClassCleanup(operator.cleanup)
        cls.operator = Path(operator.name)
        shutil.copytree(ROOT / "jjamtong", cls.operator / "jjamtong",
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.archive = self.root / "source.tar"
        self.approval = self.root / "current-read.json"

    def approve(
        self, raw: bytes, *, allowed: tuple[str, ...] = ("pom.xml",), entry: str = "pom.xml",
        revision: str = REVISION, **fields: str,
    ) -> None:
        document = {
            "schema": SCHEMA,
            "readAccess": "granted",
            "tenant": "tenant-example",
            "sourceRef": "source-example",
            "revision": revision,
            "archiveSha256": sha256(raw).hexdigest(),
            "entryPom": entry,
            "allowedPoms": list(allowed),
            **fields,
        }
        self.approval.write_text(json.dumps(document), encoding="utf-8")

    def discover(self, raw, **approval):
        self.archive.write_bytes(raw)
        self.approve(raw, **approval)
        return discover_maven_archive(self.archive, self.approval)

    def cli_main(self):
        stdout = StringIO()
        with redirect_stdout(stdout):
            code = maven_archive_cli.main([
                "--archive", str(self.archive), "--approval", str(self.approval),
            ])
        return code, json.loads(stdout.getvalue())

    def operator_snapshot(self) -> dict[Path, str | None]:
        return {path.relative_to(self.operator): sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                for path in self.operator.rglob("*")}

    def cli(self):
        # Use the documented read-only launch from a writable, cache-free
        # product copy without the producer checkout or Maven executable.
        before = self.operator_snapshot()
        empty = self.root / "empty"
        empty.mkdir(exist_ok=True)
        process = subprocess.run(
            [sys.executable, "-B", "-m", CLI, "--archive", str(self.archive),
             "--approval", str(self.approval)],
            cwd=self.operator, env={
                "PATH": str(empty), "HOME": str(empty), "XDG_CACHE_HOME": str(empty),
            },
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual("", process.stderr)
        self.assertEqual(before, self.operator_snapshot())
        self.assertEqual([], list(empty.iterdir()))
        self.assertNotIn(str(self.root), process.stdout)
        self.assertNotIn("example.invalid", process.stdout)
        self.assertNotIn("fixture-private-artifact", process.stdout)
        return process.returncode, json.loads(process.stdout)

    def test_approval_gate_precedes_archive_io_and_suppresses_metadata(self):
        raw = synthetic_tar(("pom.xml", pom()))
        self.archive.write_bytes(raw)
        self.approve(raw)
        code, granted = self.cli()
        self.assertEqual((0, "OK"), (code, granted["status"]))
        for access in ("revoked", "denied", "unconfirmed"):
            with self.subTest(access=access):
                self.approve(raw, readAccess=access)
                with patch.object(maven_archive.os, "open", wraps=os.open) as open_input:
                    code, result = self.cli_main()
                self.assertEqual([str(self.approval)], [call.args[0] for call in open_input.call_args_list])
                expected = ({"status": "UNKNOWN", "reason": "APPROVAL_UNVERIFIED"}
                            if access == "unconfirmed" else {"status": "RESTRICTED"})
                self.assertEqual((1, expected), (code, result))
        self.assertEqual((1, {"status": "UNKNOWN", "reason": "APPROVAL_UNVERIFIED"}), self.cli())
        self.approve(raw, readAccess="revoked")
        self.assertEqual((1, {"status": "RESTRICTED"}), self.cli())
        for approval in (None, self.root / "missing"):
            self.assertEqual({"status": "UNKNOWN", "reason": "APPROVAL_MISSING"},
                             discover_maven_archive(self.archive, approval))

    def test_incomplete_or_invalid_approval_does_not_open_archive(self):
        for key in ("tenant", "sourceRef", "revision", "archiveSha256", "entryPom", "allowedPoms"):
            with self.subTest(key=key):
                self.approve(b"unused")
                document = json.loads(self.approval.read_text())
                del document[key]
                self.approval.write_text(json.dumps(document))
                with patch.object(maven_archive, "_read_local", wraps=maven_archive._read_local) as read:
                    self.assertEqual("APPROVAL_UNVERIFIED",
                                     discover_maven_archive(self.archive, self.approval)["reason"])
                read.assert_called_once_with(self.approval, maven_archive.MAX_APPROVAL_BYTES)
        for allowed, tenant in (
            ((), "tenant-example"),
            (("pom.xml", "pom.xml"), "tenant-example"),
            (("pom.xml", "../pom.xml"), "tenant-example"),
            (("pom.xml", "C:/escape/pom.xml"), "tenant-example"),
            (("pom.xml",), "https://example.invalid"),
        ):
            with self.subTest(allowed=allowed, tenant=tenant):
                self.approve(b"unused", allowed=allowed, tenant=tenant)
                with patch.object(maven_archive, "_read_local", wraps=maven_archive._read_local) as read:
                    self.assertEqual({"status": "UNKNOWN", "reason": "APPROVAL_UNVERIFIED"},
                                     discover_maven_archive(self.archive, self.approval))
                read.assert_called_once_with(self.approval, maven_archive.MAX_APPROVAL_BYTES)

    def test_digest_commit_evidence_and_format_are_independent(self):
        archive = synthetic_tar(("pom.xml", pom()))
        self.archive.write_bytes(archive)
        self.approve(archive + b"changed")
        self.assertEqual({"status": "INVALID", "reason": "ARCHIVE_DIGEST_MISMATCH"},
                         discover_maven_archive(self.archive, self.approval))
        missing = {"status": "UNKNOWN", "reason": "COMMIT_EVIDENCE_MISSING"}
        unsupported = {"status": "UNSUPPORTED", "reason": "UNSUPPORTED_ARCHIVE_FORMAT"}
        invalid = {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"}
        empty = synthetic_tar(revision=None)
        block = tarfile.BLOCKSIZE
        for name, raw, expected in (
            ("empty TAR", empty, missing),
            ("empty TAR with only end markers", empty[:2 * block], missing),
            ("truncated end", empty[:block], invalid),
            ("damaged second end block", empty[:block] + b"x" + empty[block + 1:], invalid),
            ("misaligned end", empty + b"\x00", invalid),
            ("compressed empty TAR", gzip.compress(empty), unsupported),
            ("compressed Git TAR", gzip.compress(archive), unsupported),
        ):
            with self.subTest(name=name):
                self.assertEqual(expected, self.discover(raw))
        for revision_evidence in (None, "not-a-commit", REVISION):
            raw = synthetic_tar(("pom.xml", pom()), revision=revision_evidence)
            member_end = (2 if revision_evidence is None else 4) * block
            for structure, contents in (("complete", raw), ("truncated", raw[:member_end])):
                with self.subTest(revision=revision_evidence, structure=structure), patch.object(
                    maven_archive, "discover_maven", wraps=discovery.discover_maven,
                ) as shared:
                    result = self.discover(contents)
                    if structure == "truncated":
                        self.assertEqual(invalid, result)
                        shared.assert_not_called()
                    elif revision_evidence != REVISION:
                        self.assertEqual(missing, result)
                        shared.assert_not_called()
                    else:
                        self.assertEqual(("OK", REVISION), (result["status"], result["provenance"]["revision"]))
                        shared.assert_called_once()
        no_poms = self.discover(synthetic_tar())
        self.assertEqual(("PARTIAL", REVISION, []),
                         (no_poms["status"], no_poms["provenance"]["revision"], no_poms["candidates"]))
        self.assertEqual([{"source": {"kind": "read-approval"}, "reason": "descriptor missing",
                           "pomPath": "pom.xml"}], no_poms["gaps"])

    def test_invalid_members_reject_the_entire_candidate_set(self):
        regular = ("pom.xml", pom())
        symlink = tarfile.TarInfo("src/shortcut")
        symlink.type, symlink.linkname = tarfile.SYMTYPE, "pom.xml"
        hardlink = tarfile.TarInfo("other")
        hardlink.type, hardlink.linkname = tarfile.LNKTYPE, "pom.xml"
        for name, entry in (
            ("duplicate", regular), ("duplicate dir/file", ("pom.xml", None)),
            ("absolute", ("/outside/text", b"x")), ("traversal", ("dir/../other", b"x")),
            ("symlink", ("unused", symlink)),
            ("hardlink", ("unused", hardlink)),
        ):
            with self.subTest(name=name):
                self.assertEqual(
                    {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"},
                    self.discover(synthetic_tar(regular, entry)),
                )
        raw = synthetic_tar(regular)
        for bad_end in (raw[:2048], raw + raw):
            self.assertEqual({"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"},
                             self.discover(bad_end))

    def test_tar_parent_kind_and_order_gate_cli_candidates(self):
        for parent, literal in (("units", "units"), ("build/units/pom.xml", "build/units/pom.xml")):
            child = f"{parent}/pom.xml"
            for parent_kind, parent_data in (("file", b"regular"), ("directory", None), ("implicit", None)):
                allowed = ("pom.xml", child)
                if parent_kind == "file" and parent.endswith("/pom.xml"):
                    allowed += (parent,)
                for child_first in (False, True):
                    entries: list[tuple[str, bytes | None]] = [(child, pom())]
                    if parent_kind != "implicit":
                        entries.insert(int(child_first), (parent, parent_data))
                    # A lexical neighbor is neither the parent nor its child.
                    entries.append((f"{parent}-notes", b"ordinary file"))
                    for limited in (False, True):
                        tail = [("notes/" + "x" * 120, b"ordinary file")] if limited else []
                        raw = synthetic_tar(("pom.xml", pom(literal)), *entries, *tail)
                        self.archive.write_bytes(raw)
                        self.approve(raw, allowed=allowed)
                        with self.subTest(parent=parent, kind=parent_kind, child_first=child_first,
                                          limited=limited), patch.object(
                            maven_archive, "_MAX_PAX_BYTES", 80,
                        ), patch.object(maven_archive, "discover_maven", wraps=discovery.discover_maven) as walk:
                            code, result = self.cli_main()
                            if parent_kind == "file":
                                self.assertEqual((1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"}),
                                                 (code, result))
                                walk.assert_not_called()
                            elif limited:
                                self.assertEqual((0, {"status": "PARTIAL", "gaps": [
                                    {"source": {"kind": "git-archive"}, "reason": "TAR metadata byte limit reached"},
                                ]}), (code, result))
                                walk.assert_not_called()
                            else:
                                self.assertEqual((0, "OK", []), (code, result["status"], result["gaps"]))
                                self.assertEqual(["pom.xml", child], [item["pomPath"] for item in result["candidates"]])
                                walk.assert_called_once()

    def test_scoped_partial_results_identify_authorized_declaration_sources(self):
        archive = synthetic_tar(
            ("app/pom.xml", pom("missing", "private-sibling", "${private-property}", "/outside/private", "")
             .replace(b"</project>", b"<profiles><profile><modules><module>profile-private</module>"
                      b"</modules></profile></profiles></project>")),
            ("ignored.txt", b"<project><artifactId>not-a-pom</artifactId></project>"),
        )
        result = self.discover(archive, entry="app/pom.xml",
                               allowed=("app/pom.xml", "app/missing/pom.xml", "spare/pom.xml"))
        scope = {"kind": "pom-module", "pomPath": "app/pom.xml"}
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(["app/pom.xml"], [item["pomPath"] for item in result["candidates"]])
        self.assertIn({"source": scope, "reason": "declared module descriptor missing",
                       "pomPath": "app/missing/pom.xml"}, result["gaps"])
        self.assertIn({"source": {"kind": "read-approval"}, "reason": "approved POM missing from archive",
                       "pomPath": "spare/pom.xml"}, result["gaps"])
        for reason in ("module descriptor outside approval", "module property expression is unresolved",
                       "module path escapes root or is invalid"):
            self.assertIn({"source": scope, "reason": reason}, result["gaps"])
        self.assertIn({"source": scope, "reason": "empty module declaration", "pomPath": "app/pom.xml"},
                      result["gaps"])
        self.assertIn({"source": scope, "reason": "profile module declarations are unresolved",
                       "pomPath": "app/pom.xml"}, result["gaps"])
        code, output = self.cli()
        self.assertEqual((0, result), (code, output))
        for literal in ("private-sibling", "private-property", "/outside/private", "profile-private",
                        "ignored.txt", "not-a-pom"):
            self.assertNotIn(literal, json.dumps(output))
        missing = self.discover(synthetic_tar(("note.txt", b"no descriptors")))
        self.assertEqual(("PARTIAL", []), (missing["status"], missing["candidates"]))
        self.assertEqual([{"source": {"kind": "read-approval"}, "pomPath": "pom.xml",
                           "reason": "descriptor missing"}], missing["gaps"])

    def test_size_module_and_depth_budgets_preserve_gaps_and_source(self):
        archive = synthetic_tar(("pom.xml", pom("api", "tools")),
                                ("api/pom.xml", pom() + b" " * 300), ("tools/pom.xml", pom()))
        allowed = ("pom.xml", "api/pom.xml", "tools/pom.xml")
        source = {"kind": "pom-module", "pomPath": "pom.xml"}
        cases = (
            ("MAX_DESCRIPTOR_BYTES", 256, "descriptor byte limit reached", "api/pom.xml",
             ["pom.xml", "tools/pom.xml"]),
            ("MAX_MODULES", 2, "module expansion limit reached", "pom.xml", ["pom.xml", "api/pom.xml"]),
            ("MAX_DEPTH", 0, "depth limit reached", "api/pom.xml", ["pom.xml"]),
        )
        for limit, value, reason, target, candidates in cases:
            with self.subTest(limit=limit), patch.object(discovery, limit, value):
                result = self.discover(archive, allowed=allowed)
                self.assertEqual("PARTIAL", result["status"])
                self.assertEqual(candidates, [item["pomPath"] for item in result["candidates"]])
                self.assertIn({"source": source, "reason": reason, "pomPath": target}, result["gaps"])
        self.assertEqual("OK", self.discover(archive, allowed=allowed)["status"])
        with patch.object(maven_archive, "MAX_ARCHIVE_BYTES", len(archive) - 1):
            self.assertEqual({"status": "PARTIAL", "gaps": [
                {"source": {"kind": "git-archive"}, "reason": "archive byte limit reached"},
            ]}, self.discover(archive, allowed=allowed))
        with patch.object(maven_archive, "_MAX_PAX_BYTES", 16):
            self.assertEqual({"status": "PARTIAL", "gaps": [
                {"source": {"kind": "git-archive"}, "reason": "TAR metadata byte limit reached"},
            ]}, self.discover(archive, allowed=allowed))
        repeated_property = ("${private}",) * 5
        unresolved = synthetic_tar(("pom.xml", pom(*repeated_property)))
        with patch.object(discovery, "MAX_MODULES", 2):
            result = self.discover(unresolved)
            self.assertEqual("PARTIAL", result["status"])
            self.assertEqual(
                ["module property expression is unresolved"] * 2 + ["module expansion limit reached"],
                [gap["reason"] for gap in result["gaps"]],
            )
        mixed = synthetic_tar(("pom.xml", pom("api<extra/>suffix", "${private}", "tools")),
                              ("api/pom.xml", pom()), ("tools/pom.xml", pom()))
        with patch.object(discovery, "MAX_MODULES", 2):
            result = self.discover(mixed, allowed=allowed)
        self.assertEqual(("PARTIAL", ["pom.xml"]),
                         (result["status"], [item["pomPath"] for item in result["candidates"]]))
        self.assertEqual(["module declaration contains nested XML", "module property expression is unresolved",
                          "module expansion limit reached"], [gap["reason"] for gap in result["gaps"]])
        with patch.object(discovery, "MAX_DEPTH", 0):
            result = self.discover(synthetic_tar(("pom.xml", pom("api"))),
                                   allowed=("pom.xml", "api/pom.xml"))
        self.assertIn({"source": {"kind": "read-approval"}, "reason": "approved POM missing from archive",
                       "pomPath": "api/pom.xml"}, result["gaps"])

    def test_archive_byte_limit_preserves_unsupported_format(self):
        with git_tree({"pom.xml": pom()}) as (git, revision):
            tar = git("archive", "--format=tar", revision)
        compressed = gzip.compress(tar, compresslevel=0)
        header_size = tarfile.BLOCKSIZE
        # A valid gzip extra subfield can place the POSIX marker at TAR's magic offset.
        extra_data = bytes(241) + tarfile.POSIX_MAGIC + bytes(3)
        extra = b"JT" + len(extra_data).to_bytes(2, "little") + extra_data
        fixed_header = compressed[:3] + bytes([compressed[3] | 4]) + compressed[4:10]
        compressed_body = compressed[len(fixed_header):]
        extended_gzip = fixed_header + len(extra).to_bytes(2, "little") + extra + compressed_body
        # Cover the entire first block with the extra field and align the file as a TAR would be.
        minimum_extra_size = header_size - len(fixed_header) - 2  # The gzip extra length uses two bytes.
        extra_size = minimum_extra_size + (-len(compressed_body)) % header_size
        extra = b"JT" + (extra_size - 4).to_bytes(2, "little") + bytes(extra_size - 4)
        ustar = tarfile.TarInfo("notes.txt").tobuf(format=tarfile.USTAR_FORMAT)

        def overlay_posix_header(raw: bytes) -> bytes:
            first_block = bytearray(raw[:100] + ustar[100:])
            first_block[148:156] = b" " * 8
            first_block[148:156] = f"{sum(first_block):06o}\0 ".encode("ascii")
            return bytes(first_block) + raw[header_size:]

        aligned_gzip = overlay_posix_header(fixed_header + extra_size.to_bytes(2, "little") + extra + compressed_body)
        # ZIP's local extra field covers TAR's header fields. The ZIP comment supplies alignment.
        zipped = BytesIO()
        zip_member = zipfile.ZipInfo("source.tar")
        zip_member.extra = b"JT" + header_size.to_bytes(2, "little") + bytes(header_size)
        with zipfile.ZipFile(zipped, "w") as package:
            package.writestr(zip_member, tar)
        plain_zip = zipped.getvalue()
        with zipfile.ZipFile(zipped, "a") as package:
            package.comment = bytes(-len(plain_zip) % header_size)
        aligned_zip = overlay_posix_header(zipped.getvalue())
        damaged_tar = b"?" + tar[1:]
        self.assertEqual(tar, gzip.decompress(extended_gzip))
        self.assertEqual(tarfile.POSIX_MAGIC, extended_gzip[257:265])
        self.assertEqual(tar, gzip.decompress(aligned_gzip))
        for raw in (plain_zip, aligned_zip):
            with zipfile.ZipFile(BytesIO(raw)) as package:
                self.assertEqual(tar, package.read("source.tar"))
        for raw in (aligned_gzip, aligned_zip):
            self.assertEqual(0, len(raw) % header_size)
            self.assertEqual(tarfile.POSIX_MAGIC, raw[257:265])
            self.assertTrue(tarfile.TarInfo.frombuf(raw[:header_size], "utf-8", "surrogateescape").isreg())
        oversized_tar = (0, {"status": "PARTIAL", "gaps": [
            {"source": {"kind": "git-archive"}, "reason": "archive byte limit reached"},
        ]})
        unsupported = (1, {"status": "UNSUPPORTED", "reason": "UNSUPPORTED_ARCHIVE_FORMAT"})
        invalid = (1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"})
        for form, raw, rejection in (
            ("git-tar", tar, None), ("gzip", compressed, unsupported),
            ("gzip-with-tar-marker", extended_gzip, unsupported),
            ("gzip-with-valid-tar-header", aligned_gzip, unsupported),
            ("zip", plain_zip, unsupported), ("zip-with-valid-tar-header", aligned_zip, unsupported),
            ("damaged-tar", damaged_tar, invalid),
        ):
            self.archive.write_bytes(raw)
            self.approve(raw, revision=revision)
            self.assertGreater(len(raw), header_size)
            for maximum in (header_size, len(raw)):
                with self.subTest(form=form, maximum=maximum), patch.object(
                    maven_archive, "MAX_ARCHIVE_BYTES", maximum,
                ), patch.object(
                    maven_archive, "_check_archive_format", wraps=maven_archive._check_archive_format,
                ) as probe, patch.object(
                    maven_archive, "_scan_archive", wraps=maven_archive._scan_archive,
                ) as scan, patch.object(
                    maven_archive, "discover_maven", wraps=discovery.discover_maven,
                ) as discover, patch.object(maven_archive.os, "read", wraps=os.read) as read_prefix:
                    code, result = self.cli_main()
                    probe.assert_called_once_with(raw[:header_size], len(raw))
                    self.assertEqual([header_size] if maximum < len(raw) else [],
                                     [call.args[1] for call in read_prefix.call_args_list])
                    if rejection is not None or maximum < len(raw):
                        self.assertEqual(rejection or oversized_tar, (code, result))
                        scan.assert_not_called()
                        discover.assert_not_called()
                    else:
                        self.assertEqual((0, "OK", revision, []),
                                         (code, result["status"], result["provenance"]["revision"], result["gaps"]))
                        self.assertEqual(["pom.xml"], [item["pomPath"] for item in result["candidates"]])
                        scan.assert_called_once()
                        discover.assert_called_once()

    def test_bzip2_format_and_printable_tar_names_at_both_archive_budgets(self):
        block = tarfile.BLOCKSIZE
        part = (0, {"status": "PARTIAL", "gaps": [
            {"source": {"kind": "git-archive"}, "reason": "archive byte limit reached"},
        ]})
        unknown = (1, {"status": "UNKNOWN", "reason": "COMMIT_EVIDENCE_MISSING"})
        invalid = (1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"})
        unsupported = (1, {"status": "UNSUPPORTED", "reason": "UNSUPPORTED_ARCHIVE_FORMAT"})
        cases = []
        for name in ("BZh-notes.txt", "BZh9-summary.txt", "BZh91AY&SY-notes.txt"):
            raw = synthetic_tar((name, b"x"), revision=None)
            bad_checksum = raw[:148] + b"!" + raw[149:]
            cases.append((name, raw, None))
            cases.append((f"{name} bad checksum", bad_checksum, invalid))
        contents = b"".join(sha256(bytes([index])).digest() for index in range(64))
        original = synthetic_tar(("reports/summary.bin", contents), revision=None)
        compressed = bz2.compress(original)
        self.assertEqual(original, bz2.decompress(compressed))
        cases.append(("bzip2 stream", compressed, unsupported))

        for form, raw, rejected in cases:
            self.assertGreater(len(raw), block)
            self.archive.write_bytes(raw)
            self.approve(raw)
            for maximum in (block, len(raw)):
                with self.subTest(form=form, maximum=maximum), patch.object(
                    maven_archive, "MAX_ARCHIVE_BYTES", maximum,
                ), patch.object(maven_archive, "_scan_archive", wraps=maven_archive._scan_archive) as scan, \
                     patch.object(maven_archive, "discover_maven", wraps=discovery.discover_maven) as discover:
                    prefix_only = maximum < len(raw)
                    self.assertEqual(rejected or (part if prefix_only else unknown), self.cli_main())
                    if rejected is None and not prefix_only:
                        scan.assert_called_once()
                    else:
                        scan.assert_not_called()
                    discover.assert_not_called()

    def test_archive_byte_limit_preserves_visible_entry_policy(self):
        block = tarfile.BLOCKSIZE
        invalid = (1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"})
        outside = (1, {"status": "INVALID", "reason": "POM_OUTSIDE_APPROVAL"})
        missing_commit = (1, {"status": "UNKNOWN", "reason": "COMMIT_EVIDENCE_MISSING"})
        partial = (0, {"status": "PARTIAL", "gaps": [
            {"source": {"kind": "git-archive"}, "reason": "archive byte limit reached"},
        ]})
        symlink = tarfile.TarInfo("support/shortcut")
        symlink.type, symlink.linkname = tarfile.SYMTYPE, "pom.xml"
        hardlink = tarfile.TarInfo("another/path")
        hardlink.type, hardlink.linkname = tarfile.LNKTYPE, "pom.xml"
        regular_with_linkname = tarfile.TarInfo("notes.txt")
        regular_with_linkname.linkname = "pom.xml"
        nested = "extensions/adapter/pom.xml"
        root_only = ("pom.xml",)
        for shape, entry, allowed, full_result in (
            ("symlink", (symlink.name, symlink), root_only, invalid),
            ("hardlink", (hardlink.name, hardlink), root_only, invalid),
            ("linkname on regular file", (regular_with_linkname.name, regular_with_linkname), root_only, invalid),
            ("path traversal", ("components/../notes", b"x"), root_only, invalid),
            ("drive path", ("c:workspace/results", b"x"), root_only, invalid),
            ("unapproved POM", (nested, pom()), root_only, outside),
            ("approved POM", (nested, pom()), (*root_only, nested), missing_commit),
            ("directory named pom.xml", (nested, None), root_only, missing_commit),
        ):
            for first in (True, False):
                # A legal TAR name can start with the printable bzip2 prefix.
                entries = (entry,) if first else (("BZh-notes.txt", b"ordinary file"), entry)
                raw = synthetic_tar(*entries, revision=None)
                self.archive.write_bytes(raw)
                self.approve(raw, allowed=allowed)
                for maximum in (block, len(raw)):
                    prefix_only = maximum < len(raw)
                    expected = full_result
                    if prefix_only and (not first or full_result == missing_commit):
                        expected = partial
                    with self.subTest(shape=shape, first=first, maximum=maximum), patch.object(
                        maven_archive, "MAX_ARCHIVE_BYTES", maximum,
                    ), patch.object(maven_archive, "_scan_archive", wraps=maven_archive._scan_archive) as scan, \
                         patch.object(maven_archive, "discover_maven", wraps=discovery.discover_maven) as discover:
                        self.assertEqual(expected, self.cli_main())
                        if prefix_only:
                            scan.assert_not_called()
                        else:
                            scan.assert_called_once()
                        discover.assert_not_called()

    def test_archive_byte_limit_preserves_first_block_integrity_checks(self):
        block = tarfile.BLOCKSIZE
        invalid = (1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"})
        partial = (0, {"status": "PARTIAL", "gaps": [
            {"source": {"kind": "git-archive"}, "reason": "archive byte limit reached"},
        ]})
        missing_commit = (1, {"status": "UNKNOWN", "reason": "COMMIT_EVIDENCE_MISSING"})
        for shape, entries, member_end, truncation in (
            ("empty TAR", (), 0, None),
            ("block-aligned member", (("notes.txt", b"x" * (4 * block)),), 5 * block, 2 * block),
            ("padded member", (("reports/summary.txt", b"y" * (block + 1)),), 3 * block, 2 * block + 1),
        ):
            complete = synthetic_tar(*entries, revision=None)[:member_end + 2 * block]
            cases = [
                ("intact", complete),
                ("partial end block", complete[:-1]),
                ("misaligned tail", complete + b"\x00"),
            ]
            if truncation is not None:
                cases.append(("missing second end block", complete[:-block]))
                cases.append(("truncated member", complete[:truncation]))
            for form, raw in cases:
                self.archive.write_bytes(raw)
                self.approve(raw)
                for maximum in (block, len(raw)):
                    with self.subTest(shape=shape, form=form, maximum=maximum), patch.object(
                        maven_archive, "MAX_ARCHIVE_BYTES", maximum,
                    ), patch.object(maven_archive, "discover_maven", wraps=discovery.discover_maven) as discover:
                        expected = invalid
                        if form == "intact":
                            expected = partial if maximum < len(raw) else missing_commit
                        self.assertEqual(expected, self.cli_main())
                        discover.assert_not_called()

    def test_local_pax_requires_a_following_entry_within_visible_archive_layout(self):
        block = tarfile.BLOCKSIZE
        path = "deploy/" + "x" * 120 + "/pom.xml"
        descriptor = pom()
        invalid = (1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"})
        missing_commit = (1, {"status": "UNKNOWN", "reason": "COMMIT_EVIDENCE_MISSING"})

        def partial(reason: str):
            return (0, {"status": "PARTIAL", "gaps": [{"source": {"kind": "git-archive"}, "reason": reason}]})

        for revision in (None, REVISION):
            raw = synthetic_tar((path, descriptor), revision=revision)
            with tarfile.open(fileobj=BytesIO(raw), mode="r:") as exported:
                member = exported.getmember(path)
            local_header = tarfile.TarInfo.frombuf(raw[member.offset:member.offset + block], "utf-8", "strict")
            self.assertEqual(tarfile.XHDTYPE, local_header.type)
            self.assertEqual(revision is None, member.offset == 0)
            self.assertGreater(local_header.size, 80)
            target_offset = member.offset_data - block
            member_end = member.offset_data + (member.size + block - 1) // block * block
            end_markers = bytes(2 * block)
            target_header = raw[target_offset:member.offset_data]
            corrupt_checksum = bytes([target_header[0] ^ 1]) + target_header[1:]
            placeholder = tarfile.TarInfo("../placeholder/pom.xml")
            placeholder.size = member.size
            link = tarfile.TarInfo("linked-entry")
            link.type, link.linkname = tarfile.SYMTYPE, "pom.xml"
            directory = tarfile.TarInfo("directory-entry")
            directory.type, directory.size = tarfile.DIRTYPE, member.size
            oversized = tarfile.TarInfo("large-entry")
            oversized.size = len(raw)
            target_headers = (
                ("target present", target_header, True),
                ("PAX path overrides placeholder", placeholder.tobuf(format=tarfile.USTAR_FORMAT), True),
                ("bad target checksum", corrupt_checksum, False),
                ("link target", link.tobuf(format=tarfile.USTAR_FORMAT), False),
                ("directory with payload", directory.tobuf(format=tarfile.USTAR_FORMAT), False),
                ("target extends beyond archive", oversized.tobuf(format=tarfile.USTAR_FORMAT), False),
            )
            forms = [
                ("no room for target", raw[:target_offset] + end_markers, False),
                ("padding instead of target", raw[:target_offset] + end_markers * 2, False),
            ]
            forms.extend(
                (form, raw[:target_offset] + header + raw[member.offset_data:member_end] + end_markers, usable)
                for form, header, usable in target_headers
            )
            for form, archive, usable in forms:
                self.archive.write_bytes(archive)
                self.approve(archive, entry=path, allowed=(path,), revision=revision or REVISION)
                for budget in ("archive", "metadata", "full"):
                    with self.subTest(revision_present=revision is not None, form=form, budget=budget), patch.object(
                        maven_archive, "MAX_ARCHIVE_BYTES", block if budget == "archive" else len(archive),
                    ), patch.object(maven_archive, "_MAX_PAX_BYTES", 80 if budget == "metadata" else 1024), patch.object(
                        maven_archive, "discover_maven", wraps=discovery.discover_maven,
                    ) as walk, patch.object(
                        maven_archive, "_pax_fields", wraps=maven_archive._pax_fields,
                    ) as read_pax:
                        outcome = self.cli_main()
                        self.assertEqual(budget == "full" and usable,
                                         any(call.args[1] == member.offset + block for call in read_pax.call_args_list))
                        if budget == "archive" and (revision is not None or form != "no room for target"):
                            self.assertEqual(partial("archive byte limit reached"), outcome)
                        elif not usable:
                            self.assertEqual(invalid, outcome)
                        elif budget == "metadata":
                            self.assertEqual(partial("TAR metadata byte limit reached"), outcome)
                        elif revision is None:
                            self.assertEqual(missing_commit, outcome)
                        else:
                            code, result = outcome
                            self.assertEqual((0, "OK", revision, []), (
                                code, result["status"], result["provenance"]["revision"], result["gaps"],
                            ))
                            self.assertEqual([path], [item["pomPath"] for item in result["candidates"]])
                            walk.assert_called_once()
                            continue
                        walk.assert_not_called()

            if revision is not None:
                # A global PAX commit record can be followed by exactly the two end blocks.
                global_only = self.discover(raw[:member.offset] + end_markers, revision=revision)
                self.assertEqual(("PARTIAL", revision, []), (
                    global_only["status"], global_only["provenance"]["revision"], global_only["candidates"],
                ))
                self.assertEqual([{"source": {"kind": "read-approval"}, "reason": "descriptor missing",
                                   "pomPath": "pom.xml"}], global_only["gaps"])

    def test_invalid_member_headers_reject_before_discovery(self):
        block = tarfile.BLOCKSIZE
        raw = synthetic_tar(("pom.xml", pom()), ("notes.txt", b""))
        with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
            offset = archive.getmember("notes.txt").offset

        member = tarfile.TarInfo("notes.txt")
        negative_size = bytearray(member.tobuf(format=tarfile.USTAR_FORMAT))
        negative_size[124:136] = b"\xff" * 12  # Binary size of -1.
        negative_size[148:156] = b" " * 8
        negative_size[148:156] = f"{sum(negative_size):06o}\0 ".encode("ascii")
        empty_pax = tarfile.TarInfo("metadata")
        empty_pax.type = tarfile.XHDTYPE
        empty_local_pax = empty_pax.tobuf(format=tarfile.USTAR_FORMAT)
        empty_pax.type = tarfile.XGLTYPE
        empty_global_pax = empty_pax.tobuf(format=tarfile.USTAR_FORMAT)
        invalid = (1, {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"})
        partial = (0, {"status": "PARTIAL", "gaps": [
            {"source": {"kind": "git-archive"}, "reason": "archive byte limit reached"},
        ]})
        for defect, position, header in (
            ("negative first size", 0, bytes(negative_size)),
            ("negative later size", offset, bytes(negative_size)),
            ("empty global PAX", 0, empty_global_pax),
            ("empty first local PAX", 0, empty_local_pax),
            ("empty later local PAX", offset, empty_local_pax),
            ("non-POSIX later header", offset, member.tobuf(format=tarfile.GNU_FORMAT)),
        ):
            damaged = raw[:position] + header + raw[position + block:]
            self.archive.write_bytes(damaged)
            self.approve(damaged)
            for maximum in (block, len(damaged)):
                with self.subTest(defect=defect, maximum=maximum), \
                     patch.object(maven_archive, "MAX_ARCHIVE_BYTES", maximum), \
                     patch.object(maven_archive, "discover_maven", wraps=discovery.discover_maven) as discover:
                    expected = partial if position >= maximum else invalid
                    self.assertEqual(expected, self.cli_main())
                    discover.assert_not_called()

    def test_empty_module_declarations_consume_only_the_archive_declaration_budget(self):
        read_paths: list[str] = []

        def record_discovery(
            *, entry: str, read_descriptor: Callable[[str, int], bytes],
            resolve_pom_reference: Callable[[str, str], str | None],
        ):
            def read(path: str, maximum: int) -> bytes:
                read_paths.append(path)
                return read_descriptor(path, maximum)

            return discovery.discover_maven(entry=entry, read_descriptor=read,
                                            resolve_pom_reference=resolve_pom_reference)

        empty = "empty module declaration"
        limit = "module expansion limit reached"
        checkout = (self.root / "checkout").resolve()
        for base, module in (("", "worker"), ("deploy/gateway/", "components/compute")):
            entry = f"{base}pom.xml"
            child = f"{base}{module}/pom.xml"
            for modules, maximum, reaches_child, reasons in (
                ((module,), 2, True, []),
                (("", module), 2, True, [empty]),
                (("", " \t", module), 2, False, [empty, limit]),
                (("", " \t", module), 3, True, [empty]),
                ((module, ""), 2, True, [limit]),
            ):
                files = {entry: pom(*modules), child: pom()}
                for name, data in files.items():
                    path = checkout / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                raw = synthetic_tar(*files.items())
                self.archive.write_bytes(raw)
                self.approve(raw, entry=entry, allowed=tuple(files))
                read_paths.clear()
                with self.subTest(entry=entry, modules=modules, maximum=maximum), patch.object(
                    discovery, "MAX_MODULES", maximum,
                ), patch.object(maven_archive, "discover_maven", side_effect=record_discovery):
                    code, archive = self.cli_main()
                    disk = discovery.discover_maven(str(checkout), entry)
                    expected_paths = [entry, child] if reaches_child else [entry]
                    self.assertEqual(expected_paths, read_paths)
                    self.assertEqual((0, "PARTIAL" if reasons else "OK"), (code, archive["status"]))
                    self.assertEqual(expected_paths, [item["pomPath"] for item in archive["candidates"]])
                    self.assertEqual([
                        {"source": {"kind": "pom-module", "pomPath": entry}, "pomPath": entry, "reason": reason}
                        for reason in reasons
                    ], archive["gaps"])
                    self.assertEqual(empty in reasons, empty in archive["limitations"])
                    self.assertEqual(("OK", [], [entry, child]), (
                        disk["status"], disk["gaps"], [item["descriptorPath"] for item in disk["candidates"]],
                    ))
                    self.assertEqual([module], disk["candidates"][0]["modulePaths"])
                    self.assertEqual(any(not literal.strip() for literal in modules), empty in disk["limitations"])

    def test_metadata_limit_preserves_confirmed_approval_violations(self):
        root = ("pom.xml", pom())
        outside = ("sibling/pom.xml", pom())
        extended = ("unrelated/" + "x" * 120 + ".txt", b"ordinary file")
        for placement, entries in (
            ("absent", (extended,)), ("before", (outside, extended)), ("after", (extended, outside)),
        ):
            raw = synthetic_tar(root, *entries)
            self.archive.write_bytes(raw)
            for revision in (REVISION, "b" * 40):
                self.approve(raw, revision=revision)
                for limit in (80, 1024):
                    with self.subTest(
                        placement=placement, revision_matches=revision == REVISION, limit=limit,
                    ), patch.object(maven_archive, "_MAX_PAX_BYTES", limit), patch.object(
                        maven_archive, "discover_maven", wraps=discovery.discover_maven,
                    ) as shared:
                        code, result = self.cli_main()
                        if revision != REVISION:
                            self.assertEqual((1, {"status": "INVALID", "reason": "COMMIT_MISMATCH"}),
                                             (code, result))
                        elif placement == "before" or (placement == "after" and limit == 1024):
                            self.assertEqual((1, {"status": "INVALID", "reason": "POM_OUTSIDE_APPROVAL"}),
                                             (code, result))
                        elif limit == 80:
                            self.assertEqual((0, {"status": "PARTIAL", "gaps": [
                                {"source": {"kind": "git-archive"}, "reason": "TAR metadata byte limit reached"},
                            ]}), (code, result))
                        else:
                            self.assertEqual((0, "OK"), (code, result["status"]))
                            self.assertEqual(["pom.xml"], [item["pomPath"] for item in result["candidates"]])
                            shared.assert_called_once()
                            continue
                        shared.assert_not_called()

    def test_scoped_reader_reuses_discovery_and_preserves_directory_callers(self):
        parent = pom("worker")
        child = pom()
        (self.root / "pom.xml").write_bytes(parent)
        (self.root / "worker").mkdir()
        (self.root / "worker" / "pom.xml").write_bytes(child)
        on_disk = discovery.discover_maven(str(self.root.resolve()))
        with patch.object(maven_archive, "discover_maven", wraps=discovery.discover_maven) as shared:
            archived = self.discover(synthetic_tar(("pom.xml", parent), ("worker/pom.xml", child)),
                                     allowed=("pom.xml", "worker/pom.xml"))
            shared.assert_called_once()
        self.assertEqual(("OK", "OK"), (on_disk["status"], archived["status"]))
        self.assertEqual(
            [(entry["descriptorPath"], entry["descriptorSha256"]) for entry in on_disk["candidates"]],
            [(entry["pomPath"], entry["pomSha256"]) for entry in archived["candidates"]],
        )
        self.assertNotIn("declaredBy", on_disk["candidates"][1])
        for bad_pom in (b"<!DOCTYPE project><project/>", b"<unrelated/>"):
            self.assertEqual("INVALID", self.discover(synthetic_tar(("pom.xml", bad_pom)))["status"])

    def test_module_xml_shape_is_shared_by_archive_and_directory_callers(self):
        checkout = (self.root / "checkout").resolve()
        reason = "module declaration contains nested XML"
        for base, module in (("", "api"), ("deploy/gateway/", "components/worker")):
            entry = f"{base}pom.xml"
            child = f"{base}{module}/pom.xml"
            sibling = f"{base}support/pom.xml"
            for declaration, resolves in (
                (module, True),
                (f"  <![CDATA[{module}]]>  ", True),
                (f"{module}<extra/>suffix", False),
                (f"<extra/>{module}", False),
            ):
                files = {entry: pom(declaration, "support"), child: pom(), sibling: pom()}
                for name, data in files.items():
                    path = checkout / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                raw = synthetic_tar(*files.items())
                self.archive.write_bytes(raw)
                self.approve(raw, entry=entry, allowed=tuple(files))
                with self.subTest(entry=entry, declaration=declaration):
                    disk = discovery.discover(str(checkout), adapter="maven", entry=entry)
                    code, archive = self.cli_main()
                    status = "OK" if resolves else "PARTIAL"
                    paths = [entry, child, sibling] if resolves else [entry, sibling]
                    self.assertEqual((status, status, 0), (disk["status"], archive["status"], code))
                    self.assertEqual(paths, [item["descriptorPath"] for item in disk["candidates"]])
                    self.assertEqual(paths, [item["pomPath"] for item in archive["candidates"]])
                    self.assertEqual([module, "support"] if resolves else ["support"],
                                     disk["candidates"][0]["modulePaths"])
                    self.assertEqual([] if resolves else [{"path": entry, "reason": reason}], disk["gaps"])
                    source = {"kind": "pom-module", "pomPath": entry}
                    self.assertEqual([] if resolves else [{"source": source, "pomPath": entry, "reason": reason}],
                                     archive["gaps"])
                    self.assertEqual(source, archive["candidates"][-1]["declaration"])

    def test_git_and_directory_resolve_the_final_pom_path(self):
        cases = (
            ("deploy/pom.xml", "..", "pom.xml"),
            ("region/edge/relay/pom.xml", "../../.././", "pom.xml"),
            ("isolated/pom.xml", "../..", None),
            ("services/api/pom.xml", "../tools", "services/tools/pom.xml"),
        )
        files = {entry: pom(literal) for entry, literal, _ in cases}
        files.update({"pom.xml": pom(), "services/tools/pom.xml": pom()})
        revision, without_root, _, archive = git_exports(files, ("deploy", "region", "isolated", "services"))
        on_disk = self.root / "descriptors"
        for path, data in files.items():
            descriptor = on_disk / path
            descriptor.parent.mkdir(parents=True, exist_ok=True)
            descriptor.write_bytes(data)

        self.archive.write_bytes(archive)
        for entry, literal, target in cases:
            with self.subTest(entry=entry, declaration=literal):
                disk = discovery.discover_maven(str(on_disk.resolve()), entry)
                self.approve(archive, revision=revision, entry=entry, allowed=tuple(files))
                code, result = self.cli()
                source = {"kind": "pom-module", "pomPath": entry}
                paths = [entry]
                if target is None:
                    reason = "module path escapes root or is invalid"
                    self.assertEqual((0, "PARTIAL", "PARTIAL"), (code, result["status"], disk["status"]))
                    self.assertEqual([{"source": source, "reason": reason}], result["gaps"])
                    self.assertEqual([{"path": literal, "reason": reason}], disk["gaps"])
                else:
                    paths.append(target)
                    self.assertEqual((0, "OK", "OK"), (code, result["status"], disk["status"]))
                    self.assertEqual([], result["gaps"])
                    self.assertEqual(source, result["candidates"][1]["declaration"])
                fingerprints = [(path, sha256(files[path]).hexdigest()) for path in paths]
                self.assertEqual(fingerprints, [(item["pomPath"], item["pomSha256"]) for item in result["candidates"]])
                self.assertEqual(fingerprints, [(item["descriptorPath"], item["descriptorSha256"])
                                               for item in disk["candidates"]])

        entry = "deploy/pom.xml"
        without_root_approval = tuple(path for path in files if path != "pom.xml")
        for allowed, gap in (
            (tuple(files), {"reason": "declared module descriptor missing", "pomPath": "pom.xml"}),
            (without_root_approval, {"reason": "module descriptor outside approval"}),
        ):
            with self.subTest(root_approved="pom.xml" in allowed):
                result = self.discover(without_root, revision=revision, entry=entry, allowed=allowed)
                self.assertEqual(("PARTIAL", revision), (result["status"], result["provenance"]["revision"]))
                self.assertEqual([entry], [item["pomPath"] for item in result["candidates"]])
                self.assertEqual([{"source": {"kind": "pom-module", "pomPath": entry}, **gap}], result["gaps"])
        self.assertEqual({"status": "INVALID", "reason": "POM_OUTSIDE_APPROVAL"},
                         self.discover(archive, revision=revision, entry=entry, allowed=without_root_approval))

    def test_module_entry_type_and_approval_scope_agree_for_git_tar_and_disk(self):
        reference = "aggregators/modules/plugins:batch/pom.xml"
        directory_pom = f"{reference}/pom.xml"
        for kind, target, note in (
            ("file", reference, "aggregators/modules/plugins:batch/notes.txt"),
            ("directory", directory_pom, f"{reference}/notes.txt"),
        ):
            paths = {
                "aggregators/pom.xml": "modules/plugins:batch/pom.xml",
                "aggregators/internal/region/pom.xml": (
                    "../../modules/plugins:batch" if kind == "file" else "../../modules/plugins:batch/pom.xml"
                ),
            }
            files = {entry: pom(literal) for entry, literal in paths.items()}
            files.update({target: pom(), note: b"ordinary file"})
            with git_tree(files) as (git, revision):
                full = git("archive", "--format=tar", revision)
                without_target = git("archive", "--format=tar", revision, "--", *paths)
                with_note = git("archive", "--format=tar", revision, "--", *paths, note)
            for raw, target_is_directory in ((without_target, False), (with_note, kind == "directory")):
                with tarfile.open(fileobj=BytesIO(raw), mode="r:") as exported:
                    self.assertNotIn(target, exported.getnames())
                    self.assertEqual(target_is_directory, reference in exported.getnames())
            allowed_poms = (*paths, target)
            on_disk = self.root / kind
            for path, data in files.items():
                file = on_disk / path
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(data)

            for entry, literal in paths.items():
                with self.subTest(kind=kind, entry=entry, declaration=literal):
                    disk = discovery.discover_maven(str(on_disk.resolve()), entry)
                    self.archive.write_bytes(full)
                    self.approve(full, revision=revision, entry=entry, allowed=allowed_poms)
                    code, result = self.cli()
                    self.assertEqual((0, "OK", "OK"), (code, result["status"], disk["status"]))
                    self.assertEqual(([], []), (result["gaps"], disk["gaps"]))
                    fingerprints = [(path, sha256(files[path]).hexdigest()) for path in (entry, target)]
                    self.assertEqual(fingerprints, [(item["pomPath"], item["pomSha256"])
                                                    for item in result["candidates"]])
                    self.assertEqual(fingerprints, [(item["descriptorPath"], item["descriptorSha256"])
                                                    for item in disk["candidates"]])
                    source = {"kind": "pom-module", "pomPath": entry}
                    candidate = result["candidates"][1]
                    self.assertEqual((revision, source, "REGISTRATION_PENDING", str(Path(target).parent)),
                                     (candidate["revision"], candidate["declaration"],
                                      candidate["registrationStatus"], candidate["modulePath"]))

                    def declared_missing(path: str) -> dict:
                        return {"source": source, "reason": "declared module descriptor missing", "pomPath": path}

                    def approved_missing(path: str) -> dict:
                        return {"source": {"kind": "read-approval"}, "reason": "approved POM missing from archive",
                                "pomPath": path}

                    for selection, raw in (("omit tree", without_target), ("retain notes", with_note)):
                        if kind == "directory" and selection == "retain notes":
                            both = [declared_missing(directory_pom), approved_missing(reference)]
                        elif not literal.endswith("/pom.xml"):
                            both = [declared_missing(reference), approved_missing(directory_pom)]
                        else:
                            both = [{"source": source, "reason": "module descriptor type is unknown"},
                                    approved_missing(reference), approved_missing(directory_pom)]
                        for scope, gaps in (
                            ((target,), [declared_missing(target)]),
                            ((), [{"source": source, "reason": "module descriptor outside approval"}]),
                            ((reference, directory_pom), both),
                        ):
                            with self.subTest(selection=selection, scope=scope):
                                self.archive.write_bytes(raw)
                                self.approve(raw, revision=revision, entry=entry, allowed=(*paths, *scope))
                                code, result = self.cli_main()
                                self.assertEqual((0, "PARTIAL", revision),
                                                 (code, result["status"], result["provenance"]["revision"]))
                                self.assertEqual([entry], [item["pomPath"] for item in result["candidates"]])
                                self.assertEqual(gaps, result["gaps"])
                    self.assertEqual({"status": "INVALID", "reason": "POM_OUTSIDE_APPROVAL"},
                                     self.discover(full, revision=revision, entry=entry, allowed=tuple(paths)))

    def test_directory_maven_checks_depth_before_module_type_lookup(self):
        root = self.root.resolve()
        (root / "units").write_bytes(b"blocking regular file")
        real = root / "real"
        real.mkdir()
        (real / "pom.xml").write_bytes(pom())
        (root / "modules").symlink_to(real, target_is_directory=True)
        (root / "alias").mkdir()
        (root / "alias/pom.xml").symlink_to(real, target_is_directory=True)
        (root / "nested/pom.xml").mkdir(parents=True)
        (root / "nested/pom.xml/pom.xml").write_bytes(pom())
        for module, resolved in (
            ("units/pom.xml", None), ("modules/pom.xml", None), ("alias/pom.xml", None),
            ("real/pom.xml", "real/pom.xml"), ("nested/pom.xml", "nested/pom.xml/pom.xml"),
        ):
            (root / "pom.xml").write_bytes(pom(module))
            for depth in (0, 1):
                with self.subTest(module=module, depth=depth), patch.object(discovery, "MAX_DEPTH", depth), \
                     patch.object(discovery.SafeReader, "is_directory", autospec=True,
                                  side_effect=discovery.SafeReader.is_directory) as lookup, \
                     patch.object(discovery.SafeReader, "read_bytes", autospec=True,
                                  side_effect=discovery.SafeReader.read_bytes) as read:
                    result = discovery.discover_maven(str(root))
                    read_paths = [call.args[1] for call in read.call_args_list]
                    paths = [item["descriptorPath"] for item in result["candidates"]]
                    if depth == 0:
                        lookup.assert_not_called()
                        self.assertEqual(["pom.xml"], read_paths)
                        self.assertEqual(("PARTIAL", ["pom.xml"]), (result["status"], paths))
                        self.assertEqual([{"path": module, "reason": "depth limit reached"}], result["gaps"])
                    else:
                        self.assertEqual([module], [call.args[1] for call in lookup.call_args_list])
                        if resolved is None:
                            self.assertEqual(["pom.xml"], read_paths)
                            self.assertEqual(("INVALID", []), (result["status"], paths))
                        else:
                            self.assertEqual(["pom.xml", resolved], read_paths)
                            self.assertEqual(("OK", read_paths, []), (result["status"], paths, result["gaps"]))

        raw = synthetic_tar(("pom.xml", pom("units/pom.xml")), ("units/pom.xml/pom.xml", pom()))
        approved = ("pom.xml", "units/pom.xml", "units/pom.xml/pom.xml")
        with patch.object(discovery, "MAX_DEPTH", 0):
            archive_result = self.discover(raw, allowed=approved)
        self.assertEqual(("PARTIAL", ["pom.xml"]),
                         (archive_result["status"], [item["pomPath"] for item in archive_result["candidates"]]))
        self.assertEqual([
            {"source": {"kind": "pom-module", "pomPath": "pom.xml"}, "reason": "depth limit reached"},
            {"source": {"kind": "read-approval"}, "reason": "approved POM missing from archive",
             "pomPath": "units/pom.xml"},
        ], archive_result["gaps"])

    def test_maven_depth_boundary_preserves_known_cycles_without_more_io(self):
        entry, unit, neighbor = "spaces/pom.xml", "spaces/unit/pom.xml", "spaces/neighbor/pom.xml"
        checkout = (self.root / "checkout").resolve()
        duplicate = "duplicate or cycle declaration"
        source = {"kind": "pom-module", "pomPath": unit}
        archive_read, archive_lookup = Mock(), Mock()

        def observe_archive_walk(
            *, entry: str, read_descriptor: Callable[[str, int], bytes],
            resolve_pom_reference: Callable[[str, str], str | None],
        ) -> dict:
            archive_read.side_effect = read_descriptor
            archive_lookup.side_effect = resolve_pom_reference
            return discovery.discover_maven(entry=entry, read_descriptor=archive_read,
                                            resolve_pom_reference=archive_lookup)

        for literals, depth, paths, gap_path, reasons in (
            (("../unit",), 1, [entry, unit], unit, [duplicate]),
            (("../unit",), 2, [entry, unit], unit, [duplicate]),
            (("../neighbor", ".././neighbor"), 1, [entry, unit], neighbor, ["depth limit reached"] * 2),
            (("../neighbor", ".././neighbor"), 2, [entry, unit, neighbor], neighbor, [duplicate]),
        ):
            files = {entry: pom("unit/pom.xml"), unit: pom(*literals), neighbor: pom()}
            for name, data in files.items():
                descriptor = checkout / name
                descriptor.parent.mkdir(parents=True, exist_ok=True)
                descriptor.write_bytes(data)
            raw = synthetic_tar(*files.items())
            self.archive.write_bytes(raw)
            self.approve(raw, entry=entry, allowed=tuple(files))
            archive_read.reset_mock()
            archive_lookup.reset_mock()
            with self.subTest(literals=literals, depth=depth), patch.object(discovery, "MAX_DEPTH", depth):
                with patch.object(discovery.SafeReader, "is_directory", autospec=True,
                                  side_effect=discovery.SafeReader.is_directory) as lookup, \
                     patch.object(discovery.SafeReader, "read_bytes", autospec=True,
                                  side_effect=discovery.SafeReader.read_bytes) as read:
                    disk = discovery.discover_maven(str(checkout), entry)
                with patch.object(maven_archive, "discover_maven", side_effect=observe_archive_walk):
                    code, archive = self.cli_main()

                self.assertEqual([unit], [call.args[1] for call in lookup.call_args_list])
                archive_lookup.assert_called_once_with(unit, f"{unit}/pom.xml")
                self.assertEqual(paths, [call.args[1] for call in read.call_args_list])
                self.assertEqual(paths, [call.args[0] for call in archive_read.call_args_list])
                self.assertEqual((0, "PARTIAL", "PARTIAL"), (code, archive["status"], disk["status"]))
                self.assertEqual(paths, [item["descriptorPath"] for item in disk["candidates"]])
                self.assertEqual(paths, [item["pomPath"] for item in archive["candidates"]])
                self.assertEqual([{"path": gap_path, "reason": reason} for reason in reasons], disk["gaps"])
                self.assertEqual([{"source": source, "pomPath": gap_path, "reason": reason} for reason in reasons],
                                 archive["gaps"])

    def test_maven_explicit_pom_cycles_at_depth_boundary(self):
        archive_read, archive_lookup = Mock(), Mock()

        def observe_walk(
            *, entry: str, read_descriptor: Callable[[str, int], bytes],
            resolve_pom_reference: Callable[[str, str], str | None],
        ) -> dict:
            archive_read.side_effect = read_descriptor
            archive_lookup.side_effect = resolve_pom_reference
            return discovery.discover_maven(entry=entry, read_descriptor=archive_read,
                                            resolve_pom_reference=archive_lookup)

        for kind, base, branch, loop, to_entry in (
            ("file", "catalog/east", "relay", "./pom.xml", ".././pom.xml"),
            ("directory", "spaces/pom.xml", "unit", "../pom.xml", "../.././pom.xml"),
        ):
            entry = f"{base}/pom.xml"
            probe = f"{base}/probe/pom.xml"
            reference = f"{base}/{branch}/pom.xml"
            novel_reference = f"{base}/plugins/pom.xml"
            child = reference if kind == "file" else f"{reference}/pom.xml"
            novel = f"{novel_reference}/pom.xml" if kind == "file" else novel_reference
            files = {
                entry: pom("probe", f"{branch}/pom.xml"),
                probe: pom(f"../{branch}/./pom.xml", to_entry,
                           "../plugins/pom.xml", "../plugins/./pom.xml"),
                child: pom(loop),
                novel: pom(),
            }
            checkout = (self.root / kind).resolve()
            for path, data in files.items():
                descriptor = checkout / path
                descriptor.parent.mkdir(parents=True, exist_ok=True)
                descriptor.write_bytes(data)
            with git_tree(files) as (git, revision):
                raw = git("archive", "--format=tar", revision)
            self.archive.write_bytes(raw)
            self.approve(raw, entry=entry, revision=revision, allowed=tuple(files))

            for depth in (1, 2):
                archive_read.reset_mock()
                archive_lookup.reset_mock()
                with self.subTest(kind=kind, depth=depth), patch.object(discovery, "MAX_DEPTH", depth):
                    with patch.object(discovery.SafeReader, "is_directory", autospec=True,
                                      side_effect=discovery.SafeReader.is_directory) as lookup, \
                         patch.object(discovery.SafeReader, "read_bytes", autospec=True,
                                      side_effect=discovery.SafeReader.read_bytes) as read:
                        disk = discovery.discover_maven(str(checkout), entry)
                    with patch.object(maven_archive, "discover_maven", side_effect=observe_walk):
                        code, archive = self.cli_main()

                    paths = [entry, probe, child] if depth == 1 else [entry, probe, child, novel]
                    lookups = [reference] if depth == 1 else [reference, novel_reference]
                    self.assertEqual(lookups, [call.args[1] for call in lookup.call_args_list])
                    self.assertEqual([(path, f"{path}/pom.xml") for path in lookups],
                                     [call.args for call in archive_lookup.call_args_list])
                    self.assertEqual(paths, [call.args[1] for call in read.call_args_list])
                    self.assertEqual(paths, [call.args[0] for call in archive_read.call_args_list])
                    self.assertEqual((0, "PARTIAL", "PARTIAL"), (code, archive["status"], disk["status"]))
                    self.assertEqual(paths, [item["descriptorPath"] for item in disk["candidates"]])
                    self.assertEqual([(path, revision, sha256(files[path]).hexdigest()) for path in paths],
                                     [(item["pomPath"], item["revision"], item["pomSha256"])
                                      for item in archive["candidates"]])

                    duplicate = "duplicate or cycle declaration"
                    expected_gaps: list[tuple[str | None, str, str]] = [
                        (child, duplicate, probe), (entry, duplicate, probe),
                    ]
                    if depth == 1:
                        expected_gaps.extend([(None, "depth limit reached", probe)] * 2)
                    else:
                        expected_gaps.append((novel, duplicate, probe))
                    expected_gaps.append((child, duplicate, child))
                    self.assertEqual([
                        {"path": novel_reference if path is None else path, "reason": reason}
                        for path, reason, _ in expected_gaps
                    ], disk["gaps"])
                    self.assertEqual([
                        {"source": {"kind": "pom-module", "pomPath": source}, "reason": reason,
                         **({"pomPath": path} if path is not None else {})}
                        for path, reason, source in expected_gaps
                    ], archive["gaps"])

    def test_real_git_exports_without_a_checkout_and_reject_changed_scope_and_revision(self):
        root_pom = pom()
        revision, archive, next_archive, _ = git_exports({
            "pom.xml": root_pom, "note.txt": b"readme", "reports/latency:p95.txt": b"report",
        })
        with tarfile.open(fileobj=BytesIO(archive), mode="r:") as exported:
            self.assertIn("reports/latency:p95.txt", exported.getnames())
        self.archive.write_bytes(archive)
        self.approve(archive, revision=revision)
        code, result = self.cli()
        self.assertEqual((0, "OK"), (code, result["status"]))
        self.assertEqual([{
            "pomPath": "pom.xml", "modulePath": ".", "pomSha256": sha256(root_pom).hexdigest(),
            "revision": revision, "declaration": {"kind": "read-approval"},
            "registrationStatus": "REGISTRATION_PENDING",
        }], result["candidates"])
        self.assertNotIn("reports/latency:p95.txt", json.dumps(result))
        for drive_path in ("C:/escape", "c:escape"):
            with self.subTest(drive_path=drive_path):
                self.assertEqual({"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"},
                                 self.discover(synthetic_tar(("pom.xml", root_pom), (drive_path, b"report"))))
        with tarfile.open(fileobj=BytesIO(next_archive), mode="r:") as exported:
            stream = exported.extractfile("pom.xml")
            if stream is None:
                self.fail("the next Git export has no root POM stream")
            with stream:
                self.assertEqual(root_pom, stream.read())
            self.assertNotEqual(revision, exported.pax_headers["comment"])
        self.archive.write_bytes(next_archive)
        self.approve(next_archive, revision=revision)
        self.assertEqual((1, {"status": "INVALID", "reason": "COMMIT_MISMATCH"}), self.cli())

        base = "project/deploy/gateway"
        leaf = "worker-" + "x" * 101  # Git's TAR writer needs a local PAX path record here.
        entry = f"{base}/pom.xml"
        api = f"{base}/components/api/pom.xml"
        worker = f"{base}/components/api/{leaf}/pom.xml"
        tooling = "project/deploy/tooling/pom.xml"
        files = {entry: pom("components/api", "../tooling"), api: pom(leaf), tooling: pom(),
                 worker: pom(), "project/sibling/pom.xml": pom()}
        revision, archive, _, full = git_exports(files, ("project/deploy",))
        allowed = (entry, api, tooling, worker)
        self.archive.write_bytes(archive)
        self.approve(archive, entry=entry, allowed=allowed, revision=revision)
        code, result = self.cli()
        self.assertEqual((0, "OK"), (code, result["status"]))
        self.assertEqual({"kind": "git-archive", "tenant": "tenant-example", "sourceRef": "source-example",
                          "revision": revision, "archiveSha256": sha256(archive).hexdigest(),
                          "entryPom": entry}, result["provenance"])
        candidates = result["candidates"]
        self.assertEqual(list(allowed), [item["pomPath"] for item in candidates])
        for item in candidates:
            self.assertEqual(sha256(files[item["pomPath"]]).hexdigest(), item["pomSha256"])
            self.assertEqual(revision, item["revision"])
            self.assertEqual("REGISTRATION_PENDING", item["registrationStatus"])
        self.assertEqual([{"kind": "read-approval"}, {"kind": "pom-module", "pomPath": entry},
                          {"kind": "pom-module", "pomPath": entry}, {"kind": "pom-module", "pomPath": api}],
                         [item["declaration"] for item in candidates])
        self.archive.write_bytes(full)
        self.approve(full, entry=entry, allowed=allowed, revision=revision)
        self.assertEqual((1, {"status": "INVALID", "reason": "POM_OUTSIDE_APPROVAL"}), self.cli())

    @unittest.skipUnless("FLOW_PROOF_INPUT" in os.environ, "prior flow evidence is opt-in")
    def test_z_prior_evidence_and_compatible_git_input(self):
        try:
            with Path(os.environ["FLOW_PROOF_INPUT"]).open("rb") as stream:
                raw = stream.read(1024 * 1024 + 1)
            self.assertLessEqual(len(raw), 1024 * 1024)
            pin = os.environ.get("FLOW_PROOF_INPUT_SHA256")
            if pin:
                self.assertTrue(sha256(raw).hexdigest() == pin, "prior evidence digest mismatch")
            prior = json.loads(raw)
            join = prior["evidence"]["join"]
            self.assertTrue(prior.get("schema") == join.get("schema") == "jjamtong.flow.v1")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            raise self.failureException("could not read the prior flow and its join evidence") from None

        self.archive.write_bytes(raw)
        missing_approval = discover_maven_archive(self.archive, None)
        self.assertEqual({"status": "UNKNOWN", "reason": "APPROVAL_MISSING"}, missing_approval)
        # Probe format with synthetic test grants. The recorded JSON supplies no Git authorization.
        container = self.discover(raw)
        nested = self.discover(json.dumps(join, separators=(",", ":")).encode())
        for result in (container, nested):
            self.assertEqual({"status": "UNSUPPORTED", "reason": "UNSUPPORTED_ARCHIVE_FORMAT"}, result)

        revision, archive, _, _ = git_exports({"pom.xml": pom()})
        self.archive.write_bytes(archive)
        self.approve(archive, revision=revision)
        exit_code, result = self.cli()
        self.assertEqual((0, "OK"), (exit_code, result["status"]))
        self.assertEqual(1, len(result["candidates"]))
        candidate = result["candidates"][0]
        self.assertTrue(candidate["revision"] == revision and candidate["pomSha256"] == sha256(pom()).hexdigest())
        proof = {
            "recordedContainer": container,
            "recordedJoin": nested,
            "recordedApproval": missing_approval,
            "syntheticGitArchive": {
                "status": result["status"], "candidateCount": len(result["candidates"]),
                "registrationStatus": candidate["registrationStatus"], "exitCode": exit_code,
                "revisionMatched": candidate["revision"] == revision,
                "fingerprintMatched": candidate["pomSha256"] == sha256(pom()).hexdigest(),
            },
        }
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


def load_tests(loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None) -> unittest.TestSuite:
    # The directory discovery probe shares SafeReader's parent traversal with inventory capture.
    return unittest.TestSuite((loader.loadTestsFromModule(test_inventory), tests))


if __name__ == "__main__":
    unittest.main()
