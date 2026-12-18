"""Independent contract examples for the local, caller-scoped catalogue reader."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from jjamtong.tools.service_analysis.catalog import CatalogSnapshot, ServiceRepositoryReader

EXAMPLES = Path(__file__).resolve().parents[3] / 'specs' / 'examples'
RESTRICTED = {'status': {'state': 'AUTHORIZATION_RESTRICTED', 'reasons': ['CATALOG_SCOPE_RESTRICTED']}, 'items': None}


def facts():
    return json.loads((EXAMPLES / 'service-repository-catalog-v1.json').read_text())


def payload(data):
    return json.dumps(data, separators=(',', ':'), ensure_ascii=False).encode()


def snapshot(data=None, raw=None, **overrides):
    data = facts() if data is None else data
    raw = payload(data) if raw is None else raw
    args = {'snapshot_id': data['snapshotId'], 'digest_sha256': hashlib.sha256(raw).hexdigest(), 'tenant_id': data['tenantId']}
    args.update(overrides)
    return CatalogSnapshot(raw, **args)


def reader(data=None):
    return ServiceRepositoryReader(snapshot(data))


def state(record, value, reason='DECLARED_INPUT_INCOMPLETE'):
    record['status'] = {'state': value, 'reasons': [reason] if value != 'AVAILABLE' else []}


class ServiceRepositoryReaderTest(unittest.TestCase):
    def test_explicit_many_to_many_links_ignore_same_display_name(self):
        expected = json.loads((EXAMPLES / 'service-repository-catalog-expected-v1.json').read_text())
        r = reader()
        for query in expected['queries']:
            with self.subTest(service=query['serviceId']):
                result = r.repositories_for_service(query['serviceId'])
                self.assertEqual(query['expectedLinkIds'], [x['serviceRepositoryLinkId'] for x in result['items']])
                self.assertEqual(query['expectedRepositoryIds'], [x['repositoryId'] for x in result['items']])
                self.assertEqual(query['expectedPathScopes'], [x['pathScope'] for x in result['items']])
                self.assertEqual(query['status'], result['status']['state'])

    def test_unknown_id_and_no_link_are_not_successful_empty_results(self):
        data = facts(); data['links'] = []
        r = reader(data)
        self.assertEqual('MISSING', r.repositories_for_service('unknown')['status']['state'])
        empty = r.repositories_for_service('svc-checkout')
        self.assertEqual('MISSING', empty['status']['state'])
        self.assertIn('NO_EXPLICIT_REPOSITORY_LINK', empty['status']['reasons'])

    def test_restricted_link_does_not_leak_its_identity(self):
        data = facts(); state(data['links'][1], 'AUTHORIZATION_RESTRICTED', 'HIDDEN_CANARY')
        result = reader(data).repositories_for_service('svc-checkout')
        self.assertEqual(RESTRICTED, result)

    def test_digest_and_dangling_identity_are_rejected(self):
        with self.assertRaises(ValueError):
            snapshot(digest_sha256='0' * 64)
        data = facts(); data['links'][0]['repositoryId'] = 'missing-foreign-repository'
        with self.assertRaises(ValueError):
            snapshot(data)

    def test_snapshot_id_and_tenant_scope_are_pinned(self):
        for overrides in [{'snapshot_id': 'other-snapshot'}, {'tenant_id': 'other-tenant'}, {'digest_sha256': 'invalid'}]:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                snapshot(**overrides)

    def test_every_record_retains_provenance_status_and_trust(self):
        result = reader().repositories_for_service('svc-checkout')
        self.assertEqual(facts()['provenance'], result['provenance'])
        self.assertEqual(facts()['services'][0], result['service'])
        item = result['items'][0]
        for key, value in facts()['links'][0].items():
            self.assertEqual(value, item[key])
        self.assertEqual(facts()['repositories'][0], item['repository'])
        self.assertEqual('DECLARED', item['trust'])
        self.assertEqual({'snapshotId': 'catalog-layout-a', 'digestSha256': hashlib.sha256(payload(facts())).hexdigest(), 'tenantId': 'tenant-alpha'}, result['snapshot'])

    def test_query_result_cannot_poison_next_query(self):
        r = reader(); before = r.repositories_for_service('svc-checkout')
        changed = r.repositories_for_service('svc-checkout')
        changed['items'][0]['status']['reasons'].append('POISON')
        changed['items'][0]['repository']['provenance']['version']['catalogRevision'] = 'POISON'
        changed['service']['displayName'] = 'POISON'
        changed['snapshot']['snapshotId'] = 'POISON'
        self.assertEqual(before, r.repositories_for_service('svc-checkout'))

    def test_exposed_snapshot_mapping_and_identity_are_immutable(self):
        s = snapshot()
        with self.assertRaises(TypeError):
            s.services['svc-checkout']['displayName'] = 'changed'
        with self.assertRaises(TypeError):
            s.links['map-checkout-core']['provenance']['version']['catalogRevision'] = 'changed'
        with self.assertRaises((AttributeError, TypeError)):
            s.snapshot_id = 'changed'
        identity = s.identity(); identity['snapshotId'] = 'changed'
        self.assertEqual('catalog-layout-a', s.identity()['snapshotId'])

    def test_status_cannot_be_upgraded_from_link_or_repository(self):
        for collection in ['links', 'repositories']:
            for value in ['PARTIAL', 'STALE', 'UNRESOLVED', 'MISSING', 'NOT_COLLECTED']:
                with self.subTest(collection=collection, value=value):
                    data = facts(); state(data[collection][0], value)
                    result = reader(data).repositories_for_service('svc-checkout')
                    self.assertNotEqual('AVAILABLE', result['status']['state'])
                    self.assertIn('DECLARED_INPUT_INCOMPLETE', result['status']['reasons'])
                    record = result['items'][0] if collection == 'links' else result['items'][0]['repository']
                    self.assertEqual(value, record['status']['state'])

    def test_unavailable_snapshot_does_not_return_available_items(self):
        for value in ['NOT_COLLECTED', 'MISSING', 'UNRESOLVED']:
            with self.subTest(value=value):
                data = facts(); state(data, value)
                for result in [reader(data).services(), reader(data).repositories_for_service('svc-checkout')]:
                    self.assertEqual(value, result['status']['state'])
                    self.assertEqual([], result['items'])

    def test_unavailable_service_does_not_return_available_links(self):
        data = facts(); state(data['services'][0], 'NOT_COLLECTED')
        result = reader(data).repositories_for_service('svc-checkout')
        self.assertEqual('NOT_COLLECTED', result['status']['state'])
        self.assertEqual([], result['items'])

    def test_distinct_non_successes_remain_observable(self):
        data = facts(); state(data, 'STALE', 'SNAPSHOT_OLD'); state(data['links'][0], 'PARTIAL', 'LINK_INCOMPLETE')
        result = reader(data).repositories_for_service('svc-checkout')
        self.assertEqual('PARTIAL', result['status']['state'])
        self.assertEqual('STALE', result['collectionStatus']['state'])
        self.assertEqual('PARTIAL', result['items'][0]['status']['state'])
        self.assertTrue({'SNAPSHOT_OLD', 'LINK_INCOMPLETE'} <= set(result['status']['reasons']))

    def test_complete_empty_service_list_is_normal_empty(self):
        data = facts(); data.update(services=[], repositories=[], links=[])
        result = reader(data).services()
        self.assertEqual([], result['items'])
        self.assertEqual('AVAILABLE', result['status']['state'])

    def test_restrictions_are_constant_across_identity_reason_and_count(self):
        for where in ['snapshot', 'service', 'link', 'repository']:
            with self.subTest(where=where):
                data = facts()
                target = {'snapshot': data, 'service': data['services'][0], 'link': data['links'][0], 'repository': data['repositories'][0]}[where]
                state(target, 'AUTHORIZATION_RESTRICTED', 'HIDDEN_CANARY_DETAILS')
                self.assertEqual(RESTRICTED, reader(data).repositories_for_service('svc-checkout'))
        data = facts(); state(data['services'][1], 'AUTHORIZATION_RESTRICTED', 'OTHER_HIDDEN_CANARY')
        self.assertEqual(RESTRICTED, reader(data).services())
        data = facts(); state(data['links'][1], 'AUTHORIZATION_RESTRICTED')
        data['links'].append(copy.deepcopy(data['links'][1])); data['links'][-1]['serviceRepositoryLinkId'] = 'another-hidden-link'
        self.assertEqual(RESTRICTED, reader(data).repositories_for_service('svc-checkout'))

    def test_restriction_beyond_output_cap_is_not_exposed_as_truncated(self):
        data = facts(); state(data['links'][1], 'AUTHORIZATION_RESTRICTED')
        self.assertEqual(RESTRICTED, reader(data).repositories_for_service('svc-checkout', limit=1))

    def test_unrelated_restricted_mapping_does_not_block_service_list(self):
        data = facts(); state(data['links'][2], 'AUTHORIZATION_RESTRICTED')
        result = reader(data).services()
        self.assertEqual('AVAILABLE', result['status']['state'])
        self.assertEqual(2, len(result['items']))
        self.assertEqual('AVAILABLE', reader(data).repositories_for_service('svc-checkout')['status']['state'])

    def test_output_cap_and_prior_non_success_both_survive(self):
        data = facts(); state(data['links'][0], 'STALE', 'DECLARED_MAPPING_OLD')
        result = reader(data).repositories_for_service('svc-checkout', limit=1)
        self.assertEqual(1, len(result['items']))
        self.assertEqual('TRUNCATED', result['status']['state'])
        self.assertTrue(result['truncated'])
        self.assertEqual('STALE', result['sourceStatus']['state'])
        self.assertEqual({'limit': 1, 'maxLimit': 100}, result['limits'])
        self.assertIn('QUERY_LIMIT_REACHED', result['status']['reasons'])
        self.assertIn('DECLARED_MAPPING_OLD', result['status']['reasons'])

    def test_invalid_query_limits_and_ids_are_controlled_failures(self):
        for value in [0, 101, True, None, '1', 1.5]:
            with self.subTest(limit=value), self.assertRaises(ValueError):
                reader().services(limit=value)
        for value in ['', ' a', 'a/b', None, 1]:
            with self.subTest(service_id=value), self.assertRaises(ValueError):
                reader().repositories_for_service(value)

    def test_input_order_cannot_change_relationship_results(self):
        data = facts()
        for collection in ['services', 'repositories', 'links']:
            data[collection].reverse()
        a, b = reader(), reader(data)
        self.assertEqual(a.services()['items'], b.services()['items'])
        self.assertEqual(a.repositories_for_service('svc-checkout')['items'], b.repositories_for_service('svc-checkout')['items'])

    def test_rename_move_and_split_layout_do_not_rewrite_past_snapshot(self):
        before = facts(); after = facts(); after['snapshotId'] = 'catalog-layout-b'
        after['services'][0]['displayName'] = 'Renamed Enterprise Portal'
        after['links'][0]['pathScope'] = 'new/arbitrary/gradle/module/**'
        after['links'][1]['pathScope'] = 'detached/maven/contracts/**'
        after['repositories'][0]['displayName'] = 'Different repository display name'
        a, b = reader(before), reader(after)
        qa, qb = a.repositories_for_service('svc-checkout'), b.repositories_for_service('svc-checkout')
        self.assertEqual(['repo-core', 'repo-shared'], [x['repositoryId'] for x in qb['items']])
        self.assertEqual('applications/payments/src/**', qa['items'][0]['pathScope'])
        self.assertEqual('new/arbitrary/gradle/module/**', qb['items'][0]['pathScope'])
        self.assertNotEqual(qa['snapshot'], qb['snapshot'])
        self.assertEqual(qa, a.repositories_for_service('svc-checkout'))


class CatalogInputContractTest(unittest.TestCase):
    def test_payload_must_be_immutable_bytes(self):
        for raw in [bytearray(payload(facts())), '', None, b'']:
            with self.subTest(kind=type(raw).__name__), self.assertRaises(ValueError):
                CatalogSnapshot(raw, 'catalog-layout-a', '0' * 64, 'tenant-alpha')

    def test_duplicate_json_keys_are_rejected(self):
        raw = payload(facts()).replace(b'"schema":', b'"schema":"ignored-duplicate","schema":', 1)
        with self.assertRaises(ValueError):
            snapshot(raw=raw)

    def test_nonfinite_constants_are_rejected(self):
        for token in [b'NaN', b'Infinity', b'-Infinity']:
            raw = payload(facts()).replace(b'"declaration-a"', token, 1)
            with self.subTest(token=token), self.assertRaises(ValueError):
                snapshot(raw=raw)

    def test_bad_encoding_and_deep_json_are_controlled(self):
        for raw in [b'\xff', b'{}x', b'[' * 1500 + b']' * 1500]:
            with self.subTest(raw_size=len(raw)), self.assertRaises(ValueError):
                snapshot(raw=raw)

    def test_exact_and_plus_one_byte_budget(self):
        raw = payload(facts()); maximum = 4 * 1024 * 1024
        snapshot(raw=raw + b' ' * (maximum - len(raw)))
        with self.assertRaises(ValueError):
            snapshot(raw=raw + b' ' * (maximum + 1 - len(raw)))

    def test_exact_and_plus_one_service_record_budget(self):
        data = facts(); data['links'] = []
        template = data['services'][0]
        data['services'] = [dict(copy.deepcopy(template), serviceId=f'unit-{n:04d}') for n in range(2048)]
        snapshot(data)
        data['services'].append(dict(copy.deepcopy(template), serviceId='overflow-unit'))
        with self.assertRaises(ValueError):
            snapshot(data)

    def test_duplicate_identity_and_dangling_service_rejected(self):
        data = facts(); data['services'].append(copy.deepcopy(data['services'][0]))
        with self.assertRaises(ValueError):
            snapshot(data)
        data = facts(); data['links'][0]['serviceId'] = 'external-service'
        with self.assertRaises(ValueError):
            snapshot(data)

    def test_unknown_fields_and_missing_full_envelope_are_rejected(self):
        changes = [('root', 'unexpected'), ('service', 'provenance'), ('repository', 'sourceRef'), ('link', 'trust')]
        for kind, field in changes:
            with self.subTest(kind=kind):
                data = facts()
                target = {'root': data, 'service': data['services'][0], 'repository': data['repositories'][0], 'link': data['links'][0]}[kind]
                if kind == 'root': target[field] = 'not-supported'
                else: del target[field]
                with self.assertRaises(ValueError): snapshot(data)

    def test_null_times_need_explicit_reasons(self):
        data = facts(); data['services'][0]['provenance']['observedAt'] = None
        with self.assertRaises(ValueError): snapshot(data)
        data['services'][0]['provenance']['reasons'].append('OBSERVED_AT_UNKNOWN')
        snapshot(data)  # Both times unknown is honest when both reasons exist.
        data['services'][0]['provenance']['knownAt'] = None
        with self.assertRaises(ValueError): snapshot(data)
        data['services'][0]['provenance']['reasons'].append('KNOWN_AT_UNKNOWN')
        snapshot(data)

    def test_timestamps_and_effective_order_are_validated(self):
        for value in ['yesterday', '2026-02-30T00:00:00Z', '2026-11-19T00:00:00', '2026-11-19T00:00:00+09:00']:
            data = facts(); data['provenance']['knownAt'] = value
            with self.subTest(timestamp=value), self.assertRaises(ValueError): snapshot(data)
        data = facts(); data['links'][0]['provenance']['effectiveTo'] = '2020-01-01T00:00:00Z'
        with self.assertRaises(ValueError): snapshot(data)

    def test_malformed_container_values_do_not_escape_as_type_errors(self):
        for collection, field in [('services', 'status'), ('links', 'trust')]:
            data = facts()
            if field == 'status': data[collection][0][field]['state'] = []
            else: data[collection][0][field] = []
            with self.subTest(collection=collection), self.assertRaises(ValueError):
                snapshot(data)

    def test_effective_order_compares_instants_not_timestamp_text(self):
        data = facts(); p = data['links'][0]['provenance']
        p['effectiveFrom'] = '2026-11-01T00:00:00.1Z'
        p['effectiveTo'] = '2026-11-01T00:00:00Z'
        with self.assertRaises(ValueError): snapshot(data)
        p['effectiveTo'] = '2026-11-01T00:00:00.2Z'
        snapshot(data)

    def test_version_unknown_has_reason_and_is_not_invented(self):
        data = facts(); data['repositories'][0]['provenance']['version'] = {'catalogRevision': None}
        with self.assertRaises(ValueError): snapshot(data)
        data['repositories'][0]['provenance']['reasons'].append('VERSION_UNKNOWN')
        result = reader(data).repositories_for_service('svc-checkout')
        self.assertIsNone(result['items'][0]['repository']['provenance']['version']['catalogRevision'])

    def test_path_scope_is_lexical_not_layout_or_identity_inference(self):
        for value in ['.', '**', 'one/two', 'with space/java/**']:
            data = facts(); data['links'][0]['pathScope'] = value
            with self.subTest(valid=value): snapshot(data)
        for value in ['/etc', 'C:/external', r'a\b', 'a//b', 'a/../b', 'a/./b', 'a/*/b', 'a/**/b', 'a?b', 'a[0]', ' a', 'a ', 'a/\n']:
            data = facts(); data['links'][0]['pathScope'] = value
            with self.subTest(invalid=value), self.assertRaises(ValueError): snapshot(data)

    def test_scalar_and_opaque_source_ref_boundaries(self):
        data = facts(); data['services'][0]['displayName'] = 'x' * 512; snapshot(data)
        data['services'][0]['displayName'] += 'x'
        with self.assertRaises(ValueError): snapshot(data)
        for value in ['https://user:password@example.invalid/repo', 'x/y', 'x\ny']:
            data = facts(); data['repositories'][0]['sourceRef'] = value
            with self.subTest(value=value), self.assertRaises(ValueError): snapshot(data)

    def test_unavailable_state_needs_reason_and_unknown_trust_rejected(self):
        data = facts(); data['services'][0]['status'] = {'state': 'PARTIAL', 'reasons': []}
        with self.assertRaises(ValueError): snapshot(data)
        data = facts(); data['links'][0]['trust'] = 'INFERRED_FROM_NAME'
        with self.assertRaises(ValueError): snapshot(data)


class CatalogCliTest(unittest.TestCase):
    def run_cli(self, data=None, *options, missing=False):
        data = facts() if data is None else data; raw = payload(data)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'PATH_CANARY.json'
            if not missing: path.write_bytes(raw)
            return subprocess.run([sys.executable, '-m', 'jjamtong.tools.service_analysis.catalog_cli', str(path), '--snapshot-id', data['snapshotId'], '--sha256', hashlib.sha256(raw).hexdigest(), '--tenant-id', data['tenantId'], *options], capture_output=True, text=True, timeout=10)

    def test_actual_json_cli_exact_mapping_and_envelope(self):
        p = self.run_cli(None, '--service-id', 'svc-checkout', '--format', 'json')
        self.assertEqual(0, p.returncode, p.stderr)
        result = json.loads(p.stdout)
        self.assertEqual(['repo-core', 'repo-shared'], [x['repositoryId'] for x in result['items']])
        self.assertEqual('tenant-alpha', result['snapshot']['tenantId'])
        self.assertEqual('DECLARED', result['items'][0]['trust'])

    def test_actual_human_cli_shows_state_scope_and_mapping(self):
        p = self.run_cli(None, '--service-id', 'svc-checkout', '--format', 'text')
        self.assertEqual(0, p.returncode, p.stderr)
        for token in ['catalog-layout-a', 'tenant-alpha', 'AVAILABLE', 'repo-core', 'applications/payments/src/**', 'DECLARED']:
            self.assertIn(token, p.stdout)

    def test_cli_service_list_has_duplicate_names_but_distinct_ids(self):
        p = self.run_cli(None, '--format', 'json')
        self.assertEqual(0, p.returncode, p.stderr)
        result = json.loads(p.stdout)
        self.assertEqual(['svc-checkout', 'svc-warehouse'], [x['serviceId'] for x in result['items']])

    def test_cli_restricted_output_never_echoes_input_arguments(self):
        data = facts(); state(data['links'][0], 'AUTHORIZATION_RESTRICTED', 'SECRET_REASON_CANARY')
        for mode in ['json', 'text']:
            p = self.run_cli(data, '--service-id', 'svc-checkout', '--format', mode)
            self.assertEqual(0, p.returncode, p.stderr)
            for token in ['svc-checkout', 'repo-core', 'catalog-layout-a', 'tenant-alpha', 'PATH_CANARY', 'SECRET_REASON_CANARY']:
                self.assertNotIn(token, p.stdout + p.stderr)
            self.assertIn('AUTHORIZATION_RESTRICTED', p.stdout)
            if mode == 'json': self.assertEqual(RESTRICTED, json.loads(p.stdout))

    def test_cli_invalid_container_and_unicode_are_sanitized(self):
        for kind in ['status', 'trust', 'unicode']:
            data = facts()
            if kind == 'status': data['status']['state'] = []
            elif kind == 'trust': data['links'][0]['trust'] = []
            else: data['services'][0]['displayName'] = 'bad' + chr(0xD800)
            # JSON escapes can carry a lone surrogate even though UTF-8 text cannot.
            raw = json.dumps(data).encode()
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'PATH_CANARY.json'; path.write_bytes(raw)
                p = subprocess.run([sys.executable, '-m', 'jjamtong.tools.service_analysis.catalog_cli', str(path), '--snapshot-id', data['snapshotId'], '--sha256', hashlib.sha256(raw).hexdigest(), '--tenant-id', data['tenantId'], '--format', 'text'], capture_output=True, text=True, timeout=10)
            with self.subTest(kind=kind):
                self.assertEqual(2, p.returncode)
                self.assertNotIn('Traceback', p.stderr)
                self.assertNotIn('PATH_CANARY', p.stderr)
                self.assertEqual('', p.stdout)

    def test_cli_missing_input_is_sanitized_controlled_failure(self):
        p = self.run_cli(missing=True)
        self.assertEqual(2, p.returncode)
        self.assertEqual('', p.stdout)
        self.assertNotIn('PATH_CANARY', p.stderr)
        self.assertNotIn('Traceback', p.stderr)


if __name__ == '__main__':
    unittest.main()
