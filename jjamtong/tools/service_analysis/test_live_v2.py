"""Discriminating v2 publication regressions with local, synthetic build evidence."""
import copy
import hashlib
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen

from jjamtong.tools.sbom_evidence import import_bytes
from . import live as module
from .live import LiveSourceWorkspace, publish_workspace, SCHEMA, SCHEMA_V2
from . import test_evidence_inputs


class LiveV2Test(unittest.TestCase):
    def setUp(self):
        self.fixture = test_evidence_inputs.EvidenceInputsWorkspaceTest()
        self.fixture.setUp()
        self.base = Path(self.fixture.base).resolve()
        self.pointer = self.base / 'workspace.json'

    def tearDown(self):
        self.fixture.tearDown()

    def bundle(self, name, *, nested=False, shared=False):
        directory = self.base / name
        directory.mkdir()
        source = directory / 'source.json'
        source.write_bytes((self.base / 'snapshot.json').read_bytes())
        runtime = directory / 'runtime.json'
        runtime.write_bytes(self.fixture.fixture.config.read_bytes())
        config_dir = directory / 'inputs' if nested else directory
        config_dir.mkdir(exist_ok=True)
        log = config_dir / 'telemetry.json'
        log.write_text(json.dumps(self.fixture._log()))
        document = {'bomFormat': 'CycloneDX', 'specVersion': '1.6',
                    'components': [{'type': 'library', 'name': name, 'bom-ref': 'item'}], 'dependencies': []}
        payload = json.dumps(document).encode()
        imported = import_bytes(payload, declared_binding={'subjects': ['artifact'],
                                'artifactSha256': self.fixture.identity['artifactSha256']},
                                artifact_path=self.fixture.fixture.artifact)
        sbom = config_dir / 'inventory.json'
        sbom.write_text(json.dumps(imported))
        ref = {'runId': 'run', 'indexSha256': json.loads(self.fixture.fixture.index.read_text())['indexSha256']}
        binding = {'version': 'current', 'ref': ref,
                   'logs': {'input': log.name, 'tenant': 'tenant', 'source': 'source-a', 'telemetryConfigSha256': 'c' * 64},
                   'sbom': {'input': sbom.name, 'documentSha256': imported['provenance']['inputSha256'],
                            'artifactSha256': self.fixture.identity['artifactSha256']}}
        bindings = [binding]
        if shared:
            bindings.append(dict(copy.deepcopy(binding), version='baseline'))
            config = json.loads(runtime.read_text())
            config['bindings'].append(dict(copy.deepcopy(config['bindings'][0]), version='baseline'))
            runtime.write_text(json.dumps(config))
        config = config_dir / 'bindings.json'
        config.write_text(json.dumps({'schema': 'jjamtong.service-evidence-inputs.v1', 'bindings': bindings}))
        return {'current': source, 'baseline': source if shared else None, 'runtime': runtime,
                'evidence_inputs': config, 'log': log, 'sbom': sbom}

    def publish(self, generation, bundle):
        return publish_workspace(self.pointer, generation=generation, schema=SCHEMA_V2,
                                 **{key: bundle[key] for key in ('current', 'baseline', 'runtime', 'evidence_inputs')})

    def result(self, workspace, **params):
        return workspace.evidence_inputs(dict(method_id='handler', **params))

    def test_two_complete_bundles_switch_and_old_pin_is_http_409(self):
        a, b = self.bundle('alpha'), self.bundle('bravo', nested=True)
        self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        self.assertEqual('alpha', self.result(workspace)['sbom']['components'][0]['name'])
        self.publish('bravo', b)
        result = self.result(workspace)
        self.assertEqual(('bravo', 'bravo', 'MATCHED'),
                         (result['workspaceGeneration'], result['sbom']['components'][0]['name'], result['logs']['status']))
        from jjamtong.tools.evidence_web.server import WorkspaceServer
        from .__main__ import SERVICE_ROUTES
        with WorkspaceServer(workspace, 0, assets={}, routes=SERVICE_ROUTES) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with self.assertRaises(HTTPError) as error:
                    urlopen(f'http://127.0.0.1:{server.server_port}/api/service/evidence-inputs?method_id=handler&workspace_generation=alpha', timeout=5)
                self.assertEqual(409, error.exception.code)
            finally:
                server.shutdown(); thread.join(timeout=5)

    def test_unchanged_pointer_rehashes_each_role_and_keeps_whole_last_bundle(self):
        a = self.bundle('alpha')
        self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        for key in ('current', 'runtime', 'evidence_inputs', 'log', 'sbom'):
            original = a[key].read_bytes()
            a[key].write_bytes(b'{changed')
            result = self.result(workspace)
            self.assertEqual(('alpha', 'STALE', 'alpha'),
                             (result['workspaceGeneration'], result['workspaceStatus']['status'], result['sbom']['components'][0]['name']))
            a[key].write_bytes(original)
            self.assertEqual('CURRENT', workspace.pipeline_status({})['status'])
        a['log'].unlink()
        self.assertEqual('STALE', workspace.pipeline_status({})['status'])

    def test_unique_shared_inputs_are_read_once_per_validation(self):
        a = self.bundle('alpha', shared=True, nested=True)
        self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        counts = {}
        original = module._read
        def capture(path, limit):
            key = Path(path).resolve()
            counts[key] = counts.get(key, 0) + 1
            return original(path, limit)
        with patch.object(module, '_read', capture):
            result = self.result(workspace, version='baseline')
        self.assertEqual(('MATCHED', 'alpha'), (result['logs']['status'], result['sbom']['components'][0]['name']))
        self.assertTrue(counts)
        self.assertTrue(all(count == 1 for count in counts.values()), counts)
        self.assertEqual(6, len(counts))  # pointer + source(shared) + runtime + config + two raw inputs

    def test_hash_then_mutate_uses_captured_bytes_and_next_read_rejects(self):
        a = self.bundle('alpha')
        self.publish('alpha', a)
        original = module._read
        targets = {a[key].resolve() for key in ('current', 'runtime', 'evidence_inputs', 'log', 'sbom')}
        seen = set()
        def capture(path, limit):
            value = original(path, limit)
            if Path(path).resolve() in targets:
                self.assertNotIn(Path(path).resolve(), seen)
                seen.add(Path(path).resolve())
                Path(path).write_bytes(b'{changed-after-capture')
            return value
        with patch.object(module, '_read', capture):
            workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        self.assertEqual(targets, seen)
        result = self.result(workspace)
        self.assertEqual(('alpha', 'STALE', 'alpha'),
                         (result['workspaceGeneration'], result['workspaceStatus']['status'], result['sbom']['components'][0]['name']))

    def test_manifest_shape_paths_dependencies_and_hashes_fail_closed(self):
        a = self.bundle('alpha')
        original = self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        variants = []
        for name in ('/absolute', '../escape', 'alpha//source.json', './alpha/source.json', 'alpha/./source.json', 'alpha/../source.json', 'alpha\\source.json'):
            bad = copy.deepcopy(original); bad['current']['path'] = name; variants.append(bad)
        bad = copy.deepcopy(original); bad['evidenceInputs']['dependencies'].append(bad['evidenceInputs']['dependencies'][0]); variants.append(bad)
        bad = copy.deepcopy(original); bad['evidenceInputs']['dependencies'] = []; variants.append(bad)
        bad = copy.deepcopy(original); bad['evidenceInputs']['dependencies'].append(bad['current']); variants.append(bad)
        bad = copy.deepcopy(original); bad['evidenceInputs']['config']['sha256'] = '0' * 64; variants.append(bad)
        bad = copy.deepcopy(original); bad['evidenceInputs']['extra'] = True; variants.append(bad)
        for number, value in enumerate(variants):
            value['generation'] = 'bad-' + str(number)
            self.pointer.write_text(json.dumps(value))
            self.assertEqual('STALE', workspace.pipeline_status({})['status'], value)
        self.pointer.write_text(json.dumps(original))
        self.assertEqual('CURRENT', workspace.pipeline_status({})['status'])

    def test_symlink_ancestry_rejects_candidate_and_publisher_leaves_pointer(self):
        a = self.bundle('alpha'); original = self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        link = self.base / 'alias'; link.symlink_to(a['current'].parent, target_is_directory=True)
        bad = dict(original, generation='linked', current=dict(original['current'], path='alias/source.json'))
        self.pointer.write_text(json.dumps(bad))
        self.assertEqual('STALE', workspace.pipeline_status({})['status'])
        self.pointer.write_text(json.dumps(original))
        with self.assertRaises(ValueError):
            self.publish('linked', dict(a, current=link / 'source.json'))
        self.assertEqual(original, json.loads(self.pointer.read_text()))

    def test_duplicate_nonfinite_deep_json_and_initial_invalid_do_not_succeed(self):
        a = self.bundle('alpha'); original = self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        for raw in (b'{"schema":1,"schema":2}', b'{"schema":NaN}', b'[' * 1000 + b'0' + b']' * 1000):
            self.pointer.write_bytes(raw)
            self.assertEqual('STALE', workspace.pipeline_status({})['status'])
            with self.assertRaisesRegex(ValueError, 'No valid'):
                LiveSourceWorkspace(self.pointer)
        self.pointer.write_text(json.dumps(original))

    def test_generation_reuse_covers_evidence_changes_and_v1_does_not_ignore_input(self):
        a = self.bundle('alpha'); b = self.bundle('bravo')
        self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        with self.assertRaisesRegex(ValueError, 'cannot be reused'):
            self.publish('alpha', b)
        self.publish('bravo', b)
        self.assertEqual('bravo', workspace.pipeline_status({})['generation'])
        self.pointer.unlink()
        self.publish('alpha', b)
        self.assertEqual('STALE', workspace.pipeline_status({})['status'])
        with self.assertRaisesRegex(ValueError, 'v1'):
            publish_workspace(self.pointer, generation='v1', current=a['current'], evidence_inputs=a['evidence_inputs'], schema=SCHEMA)

    def test_role_budgets_and_declaration_count_reject_without_replacing_pointer(self):
        a = self.bundle('alpha'); original = self.publish('alpha', a)
        for constant, amount in (("MAX_INPUT_BYTES", 16), ("MAX_CONFIG_BYTES", 16),
                                 ("MAX_EVIDENCE_BYTES", 16), ("MAX_CAPTURED_INPUT_BYTES", 16)):
            with patch.object(module, constant, amount), self.assertRaises(ValueError):
                self.publish('oversized', a)
            self.assertEqual(original, json.loads(self.pointer.read_text()))
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        bad = copy.deepcopy(original)
        bad['generation'] = 'too-many'
        bad['evidenceInputs']['dependencies'] *= 3
        self.pointer.write_text(json.dumps(bad))
        with patch.object(module, '_read', wraps=module._read) as reads:
            self.assertEqual('STALE', workspace.pipeline_status({})['status'])
        self.assertEqual(1, reads.call_count)  # reject shape/count before opening inputs
        self.pointer.write_text(json.dumps(original))
        with patch.object(module, 'MAX_POINTER_BYTES', 16):
            self.assertEqual('STALE', workspace.pipeline_status({})['status'])

    def test_strict_input_json_and_bad_candidate_preserve_all_prior_evidence(self):
        a, b = self.bundle('alpha'), self.bundle('bravo', nested=True)
        self.publish('alpha', a)
        workspace = LiveSourceWorkspace(self.pointer, self.fixture.fixture.store)
        for key in ('current', 'runtime', 'evidence_inputs'):
            saved = b[key].read_bytes()
            b[key].write_bytes(b'{"schema":"first","schema":"last"}')
            with self.assertRaises(ValueError):
                self.publish('invalid', b)
            self.assertEqual('alpha', self.result(workspace)['sbom']['components'][0]['name'])
            b[key].write_bytes(saved)
        valid = self.publish('bravo', b)
        b['log'].write_bytes(b'changed')
        self.assertEqual('alpha', self.result(workspace)['workspaceGeneration'])
        self.assertEqual('alpha', self.result(workspace)['sbom']['components'][0]['name'])
        self.assertEqual('STALE', workspace.pipeline_status({})['status'])
        # Merely restoring the same pointer is insufficient while a dependency differs.
        self.pointer.write_text(json.dumps(valid))
        self.assertEqual('STALE', workspace.pipeline_status({})['status'])

    def test_v2_rejects_external_startup_input_and_null_evidence_is_supported(self):
        a = self.bundle('alpha'); self.publish('alpha', a)
        with self.assertRaisesRegex(ValueError, 'No valid'):
            LiveSourceWorkspace(self.pointer, evidence_inputs_config=a['evidence_inputs'])
        publish_workspace(self.pointer, generation='empty-inputs', current=a['current'], schema=SCHEMA_V2)
        workspace = LiveSourceWorkspace(self.pointer)
        self.assertEqual('NOT_CONFIGURED', self.result(workspace)['logs']['status'])


if __name__ == '__main__':
    unittest.main()
