"""Independent checks for runtime evidence and input identity boundaries."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from experiments.callgraph_spring import run
from experiments.callgraph_strategy.run import compile_probe, deterministic_jar
from experiments.callgraph_strategy.run import valid_probe
from experiments.callgraph_strategy.test_context_policy import probe_payload

JDK = Path('/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home')


class RuntimeEvidenceBoundaryTest(unittest.TestCase):
    def test_changed_input_cannot_keep_the_old_hash(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'input.jar'
            path.write_bytes(b'first')
            expected = {str(path): run.sha256(path)}
            run.assert_unchanged(expected)
            path.write_bytes(b'second')
            with self.assertRaises(ValueError):
                run.assert_unchanged(expected)

    def test_runtime_positives_do_not_invent_a_precision_denominator(self):
        a = {'class': 'sample.Api', 'name': 'handle', 'descriptor': '()I'}
        b = {'class': 'sample.Port', 'name': 'apply', 'descriptor': '()I'}
        pair = {'caller': a, 'target': b}
        scored = run.score_pairs({'status': 'complete', 'calls': [pair]}, {
            'scoredCallers': [a], 'requiredPairs': [pair], 'forbiddenPairs': [],
            'runtimePositivePairs': [pair]})
        self.assertEqual(1, scored['runtimePositive']['tp'])
        self.assertIsNone(scored['staticRequired']['knownUniversePrecision'])
        self.assertIsNone(scored['runtimePositive']['knownUniversePrecision'])

    def test_unrelated_labels_of_the_right_count_are_not_runtime_proof(self):
        oracle = {'runtimePositivePairs': [
            {'caller': {'class': 'alpha.Api', 'name': 'handle', 'descriptor': '()I'},
             'target': {'class': 'alpha.Impl', 'name': 'apply', 'descriptor': '()I'}}],
            'runtimeFacts': {'jdkProxy': False}}
        output = subprocess.CompletedProcess([], 0,
            'result=1\njdk-proxy=false\nruntime-positive=unrelated\n', '')
        with patch.object(run.subprocess, 'run', return_value=output):
            with self.assertRaises(ValueError):
                run.run_runtime(JDK, Path('classes'), [], 'alpha.Main', oracle)

    def test_empty_calls_need_explicit_concrete_reachable_root(self):
        payload = probe_payload('0-1-CFA')
        root = {'class': 'example.Main', 'name': 'handle', 'descriptor': '()I'}
        payload.update(calls=[], methods=[dict(root, reachable=True, abstract=False, native=False)],
                       wholeGraph={'contextNodeCount': 3}, entrypointPolicy={
                           'kind': 'exact-method', 'frameworkModel': 'NONE',
                           'requestedClass': root['class'], 'requestedSelector': 'handle()I',
                           'resolvedMethods': [root]})
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'raw.json'
            path.write_text(json.dumps(payload))
            with self.assertRaises(ValueError):
                valid_probe(path)
            self.assertEqual([], valid_probe(path, allow_empty_calls=True)['calls'])
            for field, value in (('reachable', False), ('abstract', True), ('native', True)):
                changed = json.loads(json.dumps(payload))
                changed['methods'][0][field] = value
                path.write_text(json.dumps(changed))
                with self.assertRaises(ValueError):
                    valid_probe(path, allow_empty_calls=True)


class ExactRootInputBoundaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        compile_probe(JDK, cls.root / 'probe')
        cls.artifacts = []
        for package in ('north', 'south'):
            folder = cls.root / package
            folder.mkdir()
            source = folder / 'Entry.java'
            source.write_text('package ' + package + '; public class Entry { '
                              'public int handle() { return helper(); } '
                              'private int helper() { return 1; } }')
            classes = folder / 'classes'
            classes.mkdir()
            subprocess.run([str(JDK / 'bin/javac'), '--release', '17', '-d', str(classes),
                            str(source)], check=True, capture_output=True)
            artifact = folder / 'input.jar'
            deterministic_jar(classes, artifact)
            cls.artifacts.append(artifact)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def probe(self, artifact, owner, scope, *extra):
        return subprocess.run([str(JDK / 'bin/java'), '-Xmx1g', '-cp', os.pathsep.join((
            str(self.root / 'probe'), str(run.WALA_DEPS / '*'))), 'StrategyProbe',
            '--algorithm', 'CHA', '--artifact', str(artifact), '--entrypoint', owner,
            '--include-package', scope, '--entrypoint-method', 'handle()I', *extra],
            capture_output=True, text=True, timeout=30)

    def test_classpath_cannot_replace_the_declared_artifact(self):
        completed = self.probe(self.artifacts[0], 'south.Entry', 'south',
                               '--classpath', str(self.artifacts[1]))
        self.assertNotEqual(0, completed.returncode)
        self.assertEqual('', completed.stdout)

    def test_exact_root_outside_included_package_is_rejected(self):
        completed = self.probe(self.artifacts[0], 'north.Entry', 'north.other')
        self.assertNotEqual(0, completed.returncode)

    def test_instance_roots_work_after_class_and_artifact_layout_changes(self):
        for artifact, package in zip(self.artifacts, ('north', 'south')):
            completed = self.probe(artifact, package + '.Entry', package)
            self.assertEqual(0, completed.returncode, completed.stderr)
            payload = json.loads(completed.stdout)
            self.assertNotIn('from main', payload['reflectionPolicyNote'])
            self.assertTrue(any(call['caller']['name'] == 'handle'
                                and call['target']['name'] == 'helper'
                                for call in payload['calls']))


if __name__ == '__main__':
    unittest.main()
