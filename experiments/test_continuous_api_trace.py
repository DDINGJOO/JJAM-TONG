"""Regression tests for the bounded continuous trace controller.

All files and command doubles live in TemporaryDirectory; Docker is never invoked.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from experiments import continuous_api_trace as trace


REVISION = 'a' * 40
SHA256 = 'b' * 64


def receipt_tree(root):
    generation = 'git-' + REVISION[:16] + '-1'
    directory = root / generation
    target = directory / 'target'
    index = directory / 'index'
    artifact = target / '.local' / 'artifacts' / generation / 'board-api.jar'
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b'jar')
    index.mkdir(parents=True)
    (index / (generation + '.json')).write_text('{}')
    (index / 'build-manifest.json').write_text('{}')
    (directory / 'board-private.log').write_bytes(b'')
    (directory / 'compose.json').write_text(json.dumps({
        'name': trace.PROJECT, 'services': {'board-api': {}, 'activity-worker': {}}
    }))
    binding = {
        'version': 'current', 'sourceRoot': str(target), 'repository': trace.REPOSITORY,
        'revision': REVISION, 'module': 'board-api', 'index': str(index / (generation + '.json')),
        'manifest': str(index / 'build-manifest.json'), 'artifact': str(artifact),
        'tenant': 'synthetic', 'sourceId': generation,
        'ref': {'runId': 'run-1', 'indexSha256': SHA256},
    }
    receipt = {'revision': REVISION, 'generation': generation, 'binding': binding,
               'configSha256': SHA256, 'rawLog': str(directory / 'board-private.log'),
               'httpPort': trace.PORT, 'publishedAt': 1.0}
    return directory, receipt


class ContinuousTraceControllerTests(unittest.TestCase):
    def test_deployment_validation_failure_downs_only_canonical_project(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory = root / 'generation'; directory.mkdir()
            target = root / 'target'; (target / '.local/artifacts/build').mkdir(parents=True)
            agent = root / 'agent.jar'; agent.write_bytes(b'agent')
            (target / '.local/artifacts/build/board-api.jar').write_bytes(b'jar')
            model = {'services': {
                'board-api': {'build': {'args': {}}, 'environment': {}, 'volumes': []},
                'activity-worker': {'build': {'args': {}}, 'environment': {}, 'volumes': []},
            }, 'volumes': {}}
            calls = []
            def fake_command(argv, **kwargs):
                calls.append([str(part) for part in argv])
                if argv[-1] == 'json':
                    return SimpleNamespace(stdout=json.dumps(model))
                return SimpleNamespace(stdout='')
            identity = {'repository': 'repo', 'revision': REVISION, 'build': 'build',
                        'module': 'board-api', 'artifactSha256': 'artifact'}
            with patch.object(trace, 'command', side_effect=fake_command), \
                 patch.object(trace, 'file_digest', side_effect=lambda path: trace.AGENT_SHA if Path(path) == agent else 'artifact'), \
                 patch.object(trace, 'wait_for', return_value={'build': {}}):
                with self.assertRaises(ValueError):
                    trace.deploy(target, identity, agent, directory)
            down = [call for call in calls if call[-1] == 'down']
            self.assertEqual(len(down), 1)
            self.assertEqual(down[0][:5], ['docker', 'compose', '-p', trace.PROJECT, '-f'])
            self.assertEqual(down[0][5], str((directory / 'compose.json').resolve()))

    def test_receipt_path_mismatch_is_rejected_and_stored_command_is_ignored(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            directory, receipt = receipt_tree(root)
            receipt['compose'] = ['not-docker', 'delete-everything']  # legacy field is never executed.
            self.assertIs(trace._validate_receipt(receipt, directory, root), receipt)
            self.assertEqual(trace._compose(directory)[:4], ['docker', 'compose', '-p', trace.PROJECT])
            forged = json.loads(json.dumps(receipt))
            forged['rawLog'] = str(root / 'outside.log')
            with self.assertRaisesRegex(ValueError, 'log path'):
                trace._validate_receipt(forged, directory, root)

    def test_capacity_is_checked_before_new_generation_work(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            for number in range(trace.MAX_GENERATIONS):
                (root / ('git-' + str(number))).mkdir()
            with self.assertRaisesRegex(ValueError, 'generation budget'):
                trace._check_capacity(root)
            for directory in root.iterdir():
                directory.rmdir()
            with patch.object(trace, 'MAX_OUTPUT_BYTES', 4):
                (root / 'retained.log').write_bytes(b'1234')
                with self.assertRaisesRegex(ValueError, 'aggregate byte budget'):
                    trace._check_capacity(root)

    def test_owner_claim_is_written_before_clone(self):
        with TemporaryDirectory() as temporary:
            output = Path(temporary)
            observed = []
            def fake_command(argv, **kwargs):
                observed.append((argv, list(output.glob('git-*/owner-claim.json'))))
                raise RuntimeError('stop before clone')
            manifest = {'localSeed': 'synthetic', 'branch': 'validation/demo'}
            with patch.object(trace, 'command', side_effect=fake_command):
                with self.assertRaisesRegex(RuntimeError, 'stop'):
                    trace.prepare(manifest, output, REVISION)
            self.assertTrue(observed[0][1], 'clone begins only after an owner claim is durable')


if __name__ == '__main__':
    unittest.main()
