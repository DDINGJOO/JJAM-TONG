"""Contract tests for independent Spring call-graph correctness fixtures."""

import os
import tempfile
import unittest
from pathlib import Path
from subprocess import run

from experiments.callgraph_spring import fixtures


DEPENDENCIES = Path(".local/callgraph-spring-20261118/dependencies")
JAVAC = Path("/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home/bin/javac")
JAVA = Path("/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home/bin/java")


class SpringFixtureContractTest(unittest.TestCase):
    def test_annotation_fixture_declares_qualified_constructor_injection_and_unselected_port(self):
        result, sources = self._build("annotation")

        self.assertEqual("spring.annotation_constructor_qualified", result["module"])
        self.assertIn("@Qualifier(\"selectedPort\")", sources)
        self.assertIn("new AnnotationApi(port)", sources)
        self.assertIn("class SelectedPort implements ServicePort", sources)
        self.assertIn("class UnselectedPort implements ServicePort", sources)
        self.assertIn("@Bean(name = \"unselectedPort\")", sources)
        self._assert_oracle(result, "AnnotationMain$AnnotationApi", "AnnotationMain$SelectedPort")

    def test_profile_proxy_fixture_selects_profile_bean_and_uses_jdk_proxy_factory(self):
        result, sources = self._build("profile_proxy")

        self.assertEqual("spring.profile_factory_jdk_proxy", result["module"])
        self.assertIn("setActiveProfiles(\"fixture\")", sources)
        self.assertIn("@Profile(\"fixture\")", sources)
        self.assertIn("new ProxyFactory", sources)
        self.assertIn("factory.setInterfaces(Api.class)", sources)
        self.assertIn("Proxy.isProxyClass(api.getClass())", sources)
        self.assertEqual({"jdkProxy": True}, result["oracle"]["runtimeFacts"])
        self._assert_oracle(result, "ProfileMain$ProfileApi", "ProfileMain$FixturePort")

    def test_oracles_keep_runtime_observations_as_positive_lower_bounds_without_forbidden_pairs(self):
        for variant in ("annotation", "profile_proxy"):
            result, _ = self._build(variant)
            oracle = result["oracle"]

            self.assertEqual("jjamtong.callgraph-oracle.v1", oracle["schema"])
            self.assertEqual([], oracle["forbiddenPairs"])
            self.assertTrue(oracle["staticRequiredPairs"])
            self.assertTrue(oracle["runtimePositivePairs"])
            self.assertEqual(oracle["staticRequiredPairs"], oracle["requiredPairs"])
            self.assertEqual(1, len(oracle["staticRequiredPairs"]))
            self.assertEqual(1, len(oracle["declaredBytecodeTargets"]))
            self.assertIn("ServicePort#apply", self._pair_key(oracle["declaredBytecodeTargets"][0]))
            self.assertNotIn("ServicePort#apply", self._pair_key(oracle["staticRequiredPairs"][0]))
            self.assertIn("lower bound", oracle["runtimeObservationLimit"])
            self.assertIn("unknown rather than impossible", oracle["runtimeObservationLimit"])

    def test_oracle_roots_are_public_api_instance_methods_not_main(self):
        for variant in ("annotation", "profile_proxy"):
            result, _ = self._build(variant)
            root = result["oracle"]["roots"][0]

            self.assertEqual(root, result["oracle"]["root"])
            self.assertEqual("handle", root["name"])
            self.assertEqual("(Ljava/lang/String;)I", root["descriptor"])
            self.assertNotIn("Main#main", self._method_key(root))

    def test_oracle_distinguishes_container_or_proxy_boundary_from_direct_java_helper(self):
        for variant in ("annotation", "profile_proxy"):
            result, _ = self._build(variant)
            classifications = result["oracle"]["runtimePairClassification"]

            self.assertEqual(2, len(classifications))
            self.assertIn("direct-java-private", {item["classification"] for item in classifications})
            self.assertIn("frameworkBoundary", result["oracle"])
        profile, _ = self._build("profile_proxy")
        self.assertIn("incoming-api-proxy", profile["oracle"]["frameworkBoundary"])
        self.assertIn("does not model outgoing proxy dispatch", profile["oracle"]["frameworkBoundary"])

    def test_fixtures_compile_and_run_real_spring_contexts_when_exact_dependencies_are_available(self):
        jars = sorted(DEPENDENCIES.glob("*.jar"))
        if not jars:
            self.skipTest("exact Spring dependency JARs have not been extracted into .local inputs")
        self.assertTrue(JAVAC.is_file(), "Corretto 21 javac is required")
        self.assertTrue(JAVA.is_file(), "Corretto 21 java is required")

        with tempfile.TemporaryDirectory() as temporary:
            for variant in ("annotation", "profile_proxy"):
                result = fixtures.build_fixture(Path(temporary) / variant, variant)
                output = self._compile_and_run(result, Path(temporary) / (variant + "-classes"), jars)
                self.assertIn("result=" + ("12" if variant == "annotation" else "15"), output)
                self.assertIn("runtime-positive=" + (
                    "annotation.api.handle->annotation.selected.apply" if variant == "annotation"
                    else "profile.api.handle->profile.fixture.apply"
                ), output)
                self.assertIn("runtime-positive=" + (
                    "annotation.selected.apply->annotation.selected.helper" if variant == "annotation"
                    else "profile.fixture.apply->profile.fixture.helper"
                ), output)
                self.assertEqual(
                    self._pair_keys(result["oracle"]["runtimePositivePairs"]),
                    {line.removeprefix("runtime-edge=") for line in output if line.startswith("runtime-edge=")},
                )
                if variant == "profile_proxy":
                    self.assertIn("jdk-proxy=true", output)

    def test_annotation_runtime_edges_are_derived_from_executed_target_frames_after_bean_mutation(self):
        jars = self._exact_dependencies()
        with tempfile.TemporaryDirectory() as temporary:
            result = fixtures.build_fixture(Path(temporary) / "annotation", "annotation")
            source = next(Path(result["source_root"]).rglob("AnnotationMain.java"))
            source.write_text(
                source.read_text(encoding="utf-8").replace(
                    '@Qualifier("selectedPort") ServicePort port',
                    '@Qualifier("unselectedPort") ServicePort port',
                ),
                encoding="utf-8",
            )
            output = self._compile_and_run(result, Path(temporary) / "mutated-classes", jars)

        observed = {line.removeprefix("runtime-edge=") for line in output if line.startswith("runtime-edge=")}
        selected_edge = self._method_key(result["oracle"]["root"]) + "->" + self._method_key(
            result["oracle"]["runtimePositivePairs"][0]["target"]
        )
        self.assertNotIn(selected_edge, observed)
        self.assertEqual(
            {"springfixture.annotation.AnnotationMain$AnnotationApi#handle(Ljava/lang/String;)I"
             "->springfixture.annotation.AnnotationMain$UnselectedPort#apply(Ljava/lang/String;)I"},
            observed,
        )

    def _build(self, variant):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        result = fixtures.build_fixture(Path(temporary.name) / variant, variant)
        sources = "\n".join(
            path.read_text(encoding="utf-8") for path in Path(result["source_root"]).rglob("*.java")
        )
        return result, sources

    def _assert_oracle(self, result, api_suffix, implementation_suffix):
        oracle = result["oracle"]
        self.assertEqual(result["include_package"], oracle["scopePackage"])
        self.assertTrue(any(api_suffix in self._method_key(pair["caller"])
                            for pair in oracle["declaredBytecodeTargets"]
                            + oracle["runtimePositivePairs"]))
        self.assertTrue(any(implementation_suffix in self._method_key(pair["target"])
                            for pair in oracle["runtimePositivePairs"]))
        for pair in (oracle["declaredBytecodeTargets"] + oracle["staticRequiredPairs"]
                     + oracle["runtimePositivePairs"]):
            for method in (pair["caller"], pair["target"]):
                self.assertEqual({"class", "name", "descriptor"}, set(method))
                self.assertTrue(method["class"].startswith(result["include_package"]))
                self.assertTrue(method["descriptor"].startswith("("))

    @staticmethod
    def _method_key(method):
        return "%s#%s%s" % (method["class"], method["name"], method["descriptor"])

    def _exact_dependencies(self):
        jars = sorted(DEPENDENCIES.glob("*.jar"))
        if not jars:
            self.skipTest("exact Spring dependency JARs have not been extracted into .local inputs")
        self.assertTrue(JAVAC.is_file(), "Corretto 21 javac is required")
        self.assertTrue(JAVA.is_file(), "Corretto 21 java is required")
        return jars

    def _compile_and_run(self, result, classes, jars):
        classpath = os.pathsep.join(map(str, jars))
        sources = sorted(Path(result["source_root"]).rglob("*.java"))
        compiled = run(
            [str(JAVAC), "--release", "17", "-g", "-cp", classpath, "-d", str(classes), *map(str, sources)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, compiled.returncode, compiled.stderr)
        executed = run(
            [str(JAVA), "-cp", os.pathsep.join((str(classes), classpath)), result["entrypoint"]],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(0, executed.returncode, executed.stderr)
        return executed.stdout.splitlines()

    def _pair_keys(self, pairs):
        return {self._pair_key(pair) for pair in pairs}

    def _pair_key(self, pair):
        return self._method_key(pair["caller"]) + "->" + self._method_key(pair["target"])
