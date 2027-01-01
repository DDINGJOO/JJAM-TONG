"""Owner-exported workspaces, including an optional real offline Cargo replay."""
from hashlib import sha256
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from jjamtong.tools.build_inventory import cargo, discovery


def package(root, name, ident, kind):
    return dict(id=ident, name=name, source=None, version="1.2.3",
                manifest_path=str(root / "Cargo.toml"), dependencies=[],
                targets=[dict(kind=[kind], name=name, src_path=str(root / "logic.rs"))])


def workspace(root=Path("/private/export")):
    lib = package(root / "crates" / "numeric", "numbers", "opaque-a", "lib")
    app = package(root, "task", "opaque-b", "bin")
    app["dependencies"] = [
        dict(name="numbers", rename="engine", path=str(root / "crates" / "numeric"),
             source=None, kind="dev", optional=False, target="cfg(unix)"),
        dict(name="numbers", rename=None, source="registry+private", kind=None,
             optional=True, target=None)]
    return dict(version=1, resolve=None, workspace_root=str(root), packages=[lib, app],
                workspace_members=["opaque-b", "opaque-a"])


@unittest.skipUnless(os.name == "posix", "requires POSIX descriptor reader")
class CargoDiscovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "export.json"

    def read(self, data, status="OK"):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.file.write_bytes(raw)
        with patch("subprocess.Popen", side_effect=AssertionError("target executed")):
            result = discovery.discover(str(self.root), "cargo", self.file.name,
                                        metadata_sha256=sha256(raw).hexdigest())
        self.assertEqual(result["status"], status, result)
        if status != "OK":
            self.assertEqual(result["candidates"], [])
        return result

    def cli(self, raw, status="OK", pin=None):
        self.file.write_bytes(raw)
        proc = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.build_inventory",
                               "discover", "--adapter", "cargo", "--root", self.root, "--entry", self.file.name,
                               "--metadata-sha256", pin or sha256(raw).hexdigest()],
                              capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, int(status != "OK"), proc.stderr)
        self.assertFalse(proc.stderr)
        result = json.loads(proc.stdout)
        self.assertEqual(result["status"], status, result)
        return result

    def test_relocation_and_alias_preserve_dependency_scope(self):
        first = self.read(workspace())
        moved = workspace(PureWindowsPath("D:/build tree/core"))
        moved["packages"].reverse()
        moved["workspace_members"].reverse()
        second = self.read(moved)
        self.assertEqual(first["candidates"], second["candidates"])
        self.assertNotEqual(first["metadataSha256"], second["metadataSha256"])
        app, lib = first["candidates"]
        internal, external = app["dependencies"]
        self.assertEqual(internal["modulePath"], lib["modulePath"])
        self.assertEqual(internal["alias"], "engine")
        self.assertTrue(internal["targetConditional"])
        self.assertEqual(internal["kind"], "dev")
        self.assertEqual(external["scope"], "external")
        self.assertNotIn("modulePath", external)
        for private in ("opaque-", "/private", "registry+private", "cfg(unix)"):
            self.assertNotIn(private, json.dumps(first))

    def test_pin_precedes_parsing_and_path_checks(self):
        self.cli(b"private broken json", "MISMATCH", "0" * 64)
        self.read(b'{"version":1,"version":1}', "INVALID")
        self.read(b"x" * (cargo.MAX_BYTES + 1), "PARTIAL")
        self.file.unlink()
        self.file.symlink_to("unavailable")
        for entry in ("../export.json", self.file.name, str(self.file)):
            result = discovery.discover(str(self.root), "cargo", entry, metadata_sha256="a" * 64)
            self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(discovery.discover(str(self.root), "cargo", self.file.name)["status"], "UNKNOWN")

    def test_no_deps_export_and_cli_error_redaction(self):
        self.read({**workspace(), "resolve": {"nodes": []}}, "UNSUPPORTED")
        self.read({**workspace(), "workspace_members": ["opaque-a"]}, "UNSUPPORTED")
        result = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.build_inventory",
                                 "discover", "--ad=cargo", "--root", self.root,
                                 "--bad", "/private/example-secret"], capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 2)
        self.assertNotIn(b"example-secret", result.stdout + result.stderr)

    def test_missing_ambiguous_unsupported_or_unbounded_inputs(self):
        for change, status in [
            ({"version": 2}, "UNSUPPORTED"), ({"version": True}, "UNSUPPORTED"),
            ({"workspace_members": ["absent"]}, "PARTIAL"),
            ({"workspace_members": ["id"] * 1001}, "PARTIAL"),
            ({"workspace_members": ["opaque-a"] * 2}, "AMBIGUOUS"),
            ({"packages": [workspace()["packages"][0]] * 2}, "AMBIGUOUS"),
            ({"workspace_root": "/private/exp"}, "PARTIAL"),
            ({"packages": [None]}, "INVALID"),
        ]:
            with self.subTest(status=status):
                self.read({**workspace(), **change}, status)
        for change, status in [
            ({"targets": []}, "PARTIAL"), ({"targets": [{}] * 4097}, "PARTIAL"),
            ({"manifest_path": "/private/export/../secret/Cargo.toml"}, "INVALID"),
            ({"manifest_path": "/private/export/Cargo.toml"}, "AMBIGUOUS"),
            ({"name": "unrelated"}, "INVALID")
        ]:
            data = workspace()
            data["packages"][0].update(change)
            self.read(data, status)
        data = workspace()
        data["packages"][0]["targets"][0]["kind"] = ["future"]
        self.read(data, "UNSUPPORTED")
        data = workspace()
        data["packages"][1]["dependencies"][0]["path"] = "/private/export/other"
        self.read(data, "PARTIAL")

    def test_java_auto_discovery_keeps_its_existing_scope(self):
        (self.root / "pom.xml").write_text("<project/>")
        self.read(workspace())
        self.assertEqual(discovery.discover(str(self.root))["adapter"], "maven")
        with self.assertRaises(ValueError):
            discovery.discover(str(self.root), "maven", metadata_sha256="b" * 64)

    @unittest.skipUnless(shutil.which("cargo"), "real Cargo replay requires cargo on PATH")
    def test_real_single_package_then_virtual_workspace(self):
        project = self.root / "source tree"
        project.mkdir()
        def write(path, text):
            target = project / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")

        def export():
            env = dict(os.environ, CARGO_HOME=str(self.root / "empty-cache"))
            raw = subprocess.check_output(["cargo", "metadata", "--offline", "--no-deps",
                                           "--format-version", "1"], cwd=project, env=env, timeout=15)
            result = self.cli(raw)
            self.assertNotIn(str(project), json.dumps(result))
            self.assertEqual(result["mode"], "DECLARED_CANDIDATES")
            return result["candidates"]

        write("Cargo.toml", '[package]\nname="runner"\nversion="1.0.0"\nedition="2021"\n'
              '[[bin]]\nname="tool.v2"\npath="cmd/start.rs"\n')
        write("cmd/start.rs", "fn main() {}")
        write("build.rs", 'compile_error!("must never build");')
        single, = export()
        self.assertEqual(single["modulePath"], ".")
        self.assertIn("tool.v2", [target["name"] for target in single["targets"]])
        full = subprocess.check_output(["cargo", "metadata", "--offline", "--format-version", "1"],
                                       cwd=project, env=dict(os.environ, CARGO_HOME=str(self.root / "empty-cache")),
                                       timeout=15)
        self.cli(full, "UNSUPPORTED")
        self.assertEqual({row["role"] for row in single["targets"]}, {"executable", "auxiliary"})
        write("Cargo.toml", '[workspace]\nmembers=["units/*", "server"]\nresolver="2"\n')
        write("units/cpu/Cargo.toml", '[package]\nname="kernel"\nversion="2.0.0"\nedition="2021"\n'
              '[lib]\npath="math/core.rs"\ncrate-type=["rlib","cdylib"]\n')
        write("units/cpu/math/core.rs", "pub fn size() -> u8 { 2 }")
        write("server/Cargo.toml", '[package]\nname="gateway"\nversion="0.2.0"\nedition="2021"\n'
              '[dependencies]\ncalc={package="kernel",path="../units/cpu"}\n')
        write("server/src/main.rs", "fn main() {assert_eq!(calc::size(),2);}")
        app, lib = export()
        self.assertEqual(lib["targets"][0]["source"], "units/cpu/math/core.rs")
        self.assertEqual(lib["targets"][0]["role"], "library")
        self.assertEqual(app["dependencies"][0]["alias"], "calc")
        self.assertEqual(app["dependencies"][0]["modulePath"], "units/cpu")
        self.assertEqual(app["registrationStatus"], "REGISTRATION_PENDING")
        self.assertFalse((project / "target").exists())
