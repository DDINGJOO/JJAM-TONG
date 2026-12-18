import tempfile
import unittest
from pathlib import Path
from subprocess import run

from experiments.callgraph_strategy import fixtures


class FixtureContractTest(unittest.TestCase):
    def test_dead_inventory_uses_declared_port_parameter(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant, descriptor in (("flat", "(Lsynthetic/flat/Fixture$Port;)I"),
                                        ("split", "(Lsynthetic/split/ports/Port;)I")):
                result = fixtures.write_fixture(Path(temporary) / variant, variant)
                method = result["oracle"]["deadCodeInventory"]["unreachableMethods"][0]
                self.assertEqual(method["descriptor"], descriptor)

    def test_writes_flat_sources_and_closed_world_oracle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "flat"
            result = fixtures.write_fixture(root, "flat")

            self.assertEqual(str(root / "sources"), result["source_root"])
            self.assertEqual("synthetic.flat", result["include_package"])
            self.assertEqual("synthetic.flat.Fixture", result["entrypoint"])
            self.assertEqual("flat-nested-single-source", result["module"])
            self.assertTrue((root / "sources" / "synthetic" / "flat" / "Fixture.java").is_file())
            self._assert_oracle_contract(result["oracle"])

    def test_writes_split_top_level_sources_and_closed_world_oracle(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "split"
            result = fixtures.write_fixture(root, "split")

            self.assertEqual(str(root / "sources"), result["source_root"])
            self.assertEqual("synthetic.split", result["include_package"])
            self.assertEqual("synthetic.split.app.Main", result["entrypoint"])
            self.assertEqual("split-top-level-subpackages", result["module"])
            self.assertTrue((root / "sources" / "synthetic" / "split" / "app" / "Main.java").is_file())
            self.assertTrue((root / "sources" / "synthetic" / "split" / "ports" / "AddPort.java").is_file())
            self._assert_oracle_contract(result["oracle"])

    def test_rejects_nonfresh_root_and_unknown_variant(self):
        with tempfile.TemporaryDirectory() as temporary:
            existing = Path(temporary) / "existing"
            existing.mkdir()
            with self.assertRaises(ValueError):
                fixtures.write_fixture(existing, "flat")
            with self.assertRaises(ValueError):
                fixtures.write_fixture(Path(temporary) / "new", "unknown")

    def test_inputs_preserve_constructor_field_dispatch_and_no_ghost_allocation(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                result = fixtures.write_fixture(Path(temporary) / variant, variant)
                contents = "\n".join(
                    source.read_text(encoding="utf-8")
                    for source in Path(result["source_root"]).rglob("*.java")
                )
                self.assertIn("private static int privateDirect(int value)", contents)
                self.assertIn("private static int privateDirect(int left, int right)", contents)
                self.assertIn("Port port", contents)
                self.assertIn("new Holder(new AddPort())", contents)
                self.assertIn("new Holder(new MultiplyPort())", contents)
                self.assertIn("class GhostPort implements Port", contents)
                self.assertNotIn("new GhostPort()", contents)

    def test_main_derives_choose_branch_flag_from_command_line_argument_count(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                result = fixtures.write_fixture(Path(temporary) / variant, variant)
                main_source = self._main_source(result, variant)
                scenario_source = self._scenario_source(result, variant)
                self.assertIn("Scenario.run(args.length > 0)", main_source)
                self.assertIn("run(boolean flag)", scenario_source)
                self.assertIn("choose(flag,", scenario_source)

    def test_inputs_include_direct_field_assignment_scenario(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                result = fixtures.write_fixture(Path(temporary) / variant, variant)
                contents = "\n".join(
                    source.read_text(encoding="utf-8")
                    for source in Path(result["source_root"]).rglob("*.java")
                )
                self.assertIn("class AssignedHolder", contents)
                self.assertIn("AssignedHolder left = new AssignedHolder()", contents)
                self.assertIn("AssignedHolder right = new AssignedHolder()", contents)
                self.assertIn("left.port = new AddPort()", contents)
                self.assertIn("right.port = new MultiplyPort()", contents)
                self.assertIn("assignedLeftPath(left)", contents)
                self.assertIn("assignedRightPath(right)", contents)

    def test_oracle_method_keys_use_dotted_classes_and_slash_jvm_descriptors(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                oracle = fixtures.write_fixture(Path(temporary) / variant, variant)["oracle"]
                methods = list(oracle["scoredCallers"])
                methods.extend(pair[side] for pair in oracle["requiredPairs"] for side in ("caller", "target"))
                methods.extend(pair[side] for pair in oracle["forbiddenPairs"] for side in ("caller", "target"))
                self.assertTrue(all("/" not in method["class"] for method in methods))
                self.assertTrue(all(method["class"].startswith("synthetic.") for method in methods))
                self.assertTrue(all(method["descriptor"].startswith("(") for method in methods))
                self.assertTrue(any("/" in method["descriptor"] for method in methods))

    def test_oracle_uses_boolean_run_and_slash_object_descriptors(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                oracle = fixtures.write_fixture(Path(temporary) / variant, variant)["oracle"]
                methods = list(oracle["scoredCallers"])
                methods.extend(pair[side] for pair in oracle["requiredPairs"] for side in ("caller", "target"))
                descriptors = {(method["name"], method["descriptor"]) for method in methods}
                self.assertIn(("run", "(Z)I"), descriptors)
                self.assertTrue(all(
                    "." not in descriptor[descriptor.find("L") + 1:descriptor.find(";")]
                    for _, descriptor in descriptors
                    if "L" in descriptor
                ))

    def test_both_variants_compile_with_corretto_21_release_17(self):
        javac = Path("/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home/bin/javac")
        self.assertTrue(javac.is_file(), "installed Corretto 21 javac is required for this experiment")
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                result = fixtures.write_fixture(Path(temporary) / variant, variant)
                classes = Path(temporary) / (variant + "-classes")
                sources = sorted(Path(result["source_root"]).rglob("*.java"))
                completed = run(
                    [str(javac), "--release", "17", "-g", "-d", str(classes), *map(str, sources)],
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(0, completed.returncode, completed.stderr)

    def test_oracle_requires_live_direct_overload_and_field_dispatch_pairs(self):
        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("flat", "split"):
                result = fixtures.write_fixture(Path(temporary) / variant, variant)
                pairs = {
                    self._pair_key(pair)
                    for pair in result["oracle"]["requiredPairs"]
                }
                class_prefix = "synthetic.%s" % variant
                targets = {target for _, target in pairs}
                self.assertTrue(any("privateDirect" in target and "(I)I" in target for target in targets))
                self.assertTrue(any("privateDirect" in target and "(II)I" in target for target in targets))
                self.assertTrue(any("leftPath" in caller and "AddPort" in target for caller, target in pairs))
                self.assertTrue(any("rightPath" in caller and "MultiplyPort" in target for caller, target in pairs))
                self.assertTrue(any("assignedLeftPath" in caller and "AddPort" in target for caller, target in pairs))
                self.assertTrue(any("assignedRightPath" in caller and "MultiplyPort" in target for caller, target in pairs))
                self.assertFalse(any("GhostPort" in target for target in targets))
                self.assertTrue(all(caller.startswith(class_prefix) for caller, _ in pairs))

    def _assert_oracle_contract(self, oracle):
        self.assertEqual("jjamtong.callgraph-oracle.v1", oracle["schema"])
        self.assertEqual("application-method-pairs-excluding-initializers", oracle["projection"])
        self.assertTrue(oracle["scoredCallers"])
        self.assertTrue(oracle["requiredPairs"])
        self.assertTrue(oracle["forbiddenPairs"])
        self.assertTrue(oracle["explanations"])
        self.assertIn("unreachableMethods", oracle["deadCodeInventory"])
        self.assertTrue(oracle["scenarios"])
        self.assertTrue(oracle["sourceAssumptions"])

        callers = {self._method_key(method) for method in oracle["scoredCallers"]}
        required = {self._pair_key(pair) for pair in oracle["requiredPairs"]}
        forbidden = {self._pair_key(pair) for pair in oracle["forbiddenPairs"]}
        self.assertFalse(required & forbidden)
        method_keys = list(oracle["scoredCallers"])
        method_keys.extend(pair[side] for pair in oracle["requiredPairs"] for side in ("caller", "target"))
        method_keys.extend(pair[side] for pair in oracle["forbiddenPairs"] for side in ("caller", "target"))
        self.assertTrue(all(set(method) == {"class", "name", "descriptor"} for method in method_keys))
        self.assertTrue(all(set(pair) == {"caller", "target"} for pair in oracle["requiredPairs"]))
        self.assertTrue(all(set(pair) == {"caller", "target"} for pair in oracle["forbiddenPairs"]))
        self.assertTrue({caller for caller, _ in required} <= callers)
        self.assertFalse(any("<init>" in pair or "<clinit>" in pair for pair in required | forbidden))
        self.assertFalse(any("<init>" in caller or "<clinit>" in caller for caller in callers))

    @staticmethod
    def _method_key(method):
        return "%s#%s%s" % (method["class"], method["name"], method["descriptor"])

    def _pair_key(self, pair):
        return (self._method_key(pair["caller"]), self._method_key(pair["target"]))

    @staticmethod
    def _main_source(result, variant):
        relative = "synthetic/flat/Fixture.java" if variant == "flat" else "synthetic/split/app/Main.java"
        return (Path(result["source_root"]) / relative).read_text(encoding="utf-8")

    @staticmethod
    def _scenario_source(result, variant):
        relative = "synthetic/flat/Fixture.java" if variant == "flat" else "synthetic/split/app/Scenario.java"
        return (Path(result["source_root"]) / relative).read_text(encoding="utf-8")
