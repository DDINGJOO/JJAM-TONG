"""Portable source-root and explicit build-manifest regression checks."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from jjamtong.tools.boot_evidence import _explicit_manifest, record_manifest
from jjamtong.tools.module_sources import legacy_source_roots, module_digest, project_frame, records, source_files


class PortableSourceEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "project"; self.root.mkdir()
        self.one = self.root / "actual-one/java/pkg/One.java"; self.two = self.root / "actual-two/java/pkg/Two.java"
        for path, body in ((self.one, "package pkg; class One {}\n"), (self.two, "package pkg; class Two {}\n")):
            path.parent.mkdir(parents=True, exist_ok=True); path.write_text(body)
        self.artifact = self.root / "out/app.jar"; self.artifact.parent.mkdir(); self.artifact.write_bytes(b"artifact")
        subprocess.run(("git", "init", "-q", str(self.root)), check=True)
        for key, value in (("user.email", "test@example.invalid"), ("user.name", "test")):
            subprocess.run(("git", "-C", str(self.root), "config", key, value), check=True)
        subprocess.run(("git", "-C", str(self.root), "remote", "add", "origin", "https://example.invalid/repo.git"), check=True)
        subprocess.run(("git", "-C", str(self.root), "add", "."), check=True)
        subprocess.run(("git", "-C", str(self.root), "commit", "-qm", "fixture"), check=True)
        self.roots = ["actual-one/java", "actual-two/java"]

    def test_logical_module_uses_disjoint_nonstandard_roots(self):
        manifest = record_manifest(self.root, "logical-api", "b1", self.roots, self.artifact)
        self.assertEqual(self.roots, manifest["sourceRoots"])
        self.assertEqual(["pkg/One.java", "pkg/Two.java"], [item["path"] for item in manifest["sourceFiles"]])
        self.assertEqual(module_digest(self.root, self.roots), hashlib.sha256("".join(
            item["path"] + "\0" + item["sha256"] + "\n" for item in manifest["sourceFiles"]).encode()).hexdigest())
        self.assertEqual(project_frame(self.root, self.roots), project_frame(self.root, self.roots))
        same_name = self.root / "third/java/pkg/One.java"; same_name.parent.mkdir(parents=True)
        same_name.write_text("package pkg; class One {}\n")
        self.assertIsInstance(project_frame(self.root, self.roots + ["third/java"]), str)

    def test_explicit_manifest_rejects_changed_source_and_wrong_module_or_artifact(self):
        manifest = record_manifest(self.root, "logical-api", "b1", self.roots, self.artifact)
        path = Path(self.tmp.name) / "manifest.json"; path.write_text(json.dumps(manifest))
        self.assertEqual(manifest, _explicit_manifest(self.root, "logical-api", "b1", self.roots, self.artifact, path)[0])
        self.one.write_text("package pkg; class One { int changed; }\n")
        with self.assertRaisesRegex(ValueError, "clean committed"):
            _explicit_manifest(self.root, "logical-api", "b1", self.roots, self.artifact, path)
        self.one.write_text("package pkg; class One {}\n")
        subprocess.run(("git", "-C", str(self.root), "checkout", "--", "actual-one/java/pkg/One.java"), check=True)
        with self.assertRaisesRegex(ValueError, "match exactly"):
            _explicit_manifest(self.root, "other", "b1", self.roots, self.artifact, path)
        wrong = self.root / "out/wrong.jar"; wrong.write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            _explicit_manifest(self.root, "logical-api", "b1", self.roots, wrong, path)

    def test_rejects_traversal_overlap_symlink_and_duplicate_package_paths(self):
        for roots in (["../outside"], ["actual-one/java", "actual-one/java/pkg"]):
            with self.assertRaises(ValueError):
                records(self.root, roots)
        alias = self.root / "alias"; alias.symlink_to(self.root / "actual-one/java", target_is_directory=True)
        with self.assertRaises(ValueError):
            records(self.root, ["alias"])
        duplicate = self.root / "another/java/pkg/One.java"; duplicate.parent.mkdir(parents=True); duplicate.write_text("package pkg; class One {}\n")
        with self.assertRaisesRegex(ValueError, "Duplicate package"):
            records(self.root, ["actual-one/java", "another/java"])

    def test_rejects_descendant_linked_source_directory_and_file_for_all_direct_callers(self):
        source_root = self.root / "actual-one/java"
        for name, target, is_directory in (
            ("linked", self.root / "actual-two/java/pkg", True),
            ("Linked.java", self.two, False),
            ("build", self.root / "actual-two/java/pkg", True),
            (".local", self.root / "actual-two/java/pkg", True),
        ):
            linked = source_root / "pkg" / name
            linked.symlink_to(target, target_is_directory=is_directory)
            for helper in (source_files, records, module_digest, project_frame):
                with self.subTest(link=name, helper=helper.__name__), self.assertRaisesRegex(ValueError, "symlink"):
                    helper(self.root, ["actual-one/java"])
            linked.unlink()

    def test_discovery_excludes_local_cache_and_rejects_linked_source_root(self):
        selected = self.root / "web/src/main/java/pkg"
        selected.mkdir(parents=True)
        (selected / "Web.java").write_text("package pkg; class Web {}\n")
        cache = self.root / ".local/cache/src/main/java/pkg"
        cache.mkdir(parents=True)
        (cache / "Cached.java").write_text("package pkg; class Cached {}\n")
        self.assertEqual(legacy_source_roots(self.root), ["web/src/main/java"])
        linked = self.root / "other/src/main/java"
        linked.parent.mkdir(parents=True)
        linked.symlink_to(self.root / "actual-one/java", target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            legacy_source_roots(self.root)


if __name__ == "__main__":
    unittest.main()
