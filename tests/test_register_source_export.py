import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


CATALOG_CLI = 'jjamtong.tools.service_analysis.catalog_cli'
EXPORT_CLI = 'experiments.catalog_registration.prepare_exports'
REVISION = '13' * 20
NEW_REVISION = '59' * 20
REPOSITORY = 'repo-linden'
SOURCE = 'git-provider-sea'
TENANT = 'tenant-copper'
SERVICE = 'svc-archivist'
DECLARATION = 'local-approval-598'


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def pom(*modules):
    elements = ''.join(f'<module>{child}</module>' for child in modules)
    return ('<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>'
            '<groupId>example.local</groupId><artifactId>fixture</artifactId><version>1</version>'
            f'<modules>{elements}</modules></project>').encode()


def git_tar(poms, revision=REVISION):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w', format=tarfile.PAX_FORMAT,
                      pax_headers={'comment': revision} if revision else {}) as archive:
        for path, value in poms.items():
            member = tarfile.TarInfo(path)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return stream.getvalue()


@unittest.skipUnless(os.name == 'posix', 'requires POSIX local file I/O')
class SourceExportRegistrationTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name).resolve()
        self.write_approval()

    def invoke(self, module, *arguments):
        return subprocess.run([sys.executable, '-B', '-m', module, *map(str, arguments)],
                              capture_output=True, text=True, timeout=10)

    def write_approval(self, **overrides):
        approval = {'schema': 'jjamtong.service-registration-approval.v1', 'tenantId': TENANT,
                    'serviceId': SERVICE, 'repositoryId': REPOSITORY, 'sourceRef': SOURCE,
                    'revision': REVISION, 'modulePath': '.', 'pomSha256': digest(pom()),
                    'declarationRef': DECLARATION, 'readAccess': 'granted', 'writeAccess': 'granted'}
        approval.update(overrides)
        (self.root / 'approval.json').write_text(json.dumps(approval), encoding='utf-8')

    def pack(self, archive, *modules, revision=REVISION, repository=REPOSITORY, source=SOURCE):
        (self.root / 'poms.tar').write_bytes(archive)
        options = [value for path in modules for value in ('--module-path', path)]
        run = self.invoke(EXPORT_CLI, '--directory', self.root, '--archive', 'poms.tar',
                          '--archive-sha256', digest(archive), '--source-ref', source, '--repository-id', repository,
                          '--revision', revision, '--entry-module-path', modules[0], *options, '--output', 'export.bin')
        self.assertEqual(0, run.returncode, run.stderr + run.stdout)
        receipt = json.loads(run.stdout)
        self.assertEqual('OK', receipt['status'])
        self.assertEqual(digest((self.root / 'export.bin').read_bytes()), receipt['exportSha256'])
        return receipt['exportSha256']

    def forge(self, archive, *, modules=None, **header_overrides):
        header = {'schema': 'jjamtong.service-source-export.v1', 'sourceRef': SOURCE, 'repositoryId': REPOSITORY,
                  'revision': REVISION, 'entryModulePath': '.', 'modulePaths': ['.'] if modules is None else modules}
        header.update(header_overrides)
        raw = json.dumps(header).encode() + b'\n' + archive
        (self.root / 'export.bin').write_bytes(raw)
        return digest(raw)

    def register(self, export_digest, **overrides):
        options = {'directory': self.root, 'approval': 'approval.json', 'source-export': 'export.bin',
                   'export-sha256': export_digest, 'tenant-id': TENANT, 'snapshot-id': 'snapshot-one',
                   'output': 'catalog.json'}
        options.update(overrides)
        args = [argument for flag, value in options.items() for argument in ('--' + flag, value)]
        run = self.invoke(CATALOG_CLI, 'register', *args)
        self.assertEqual('', run.stderr)
        return run.returncode, json.loads(run.stdout)

    def read_snapshot(self, receipt, *options):
        snapshot = receipt['snapshot']
        run = self.invoke(CATALOG_CLI, self.root / 'catalog.json', '--snapshot-id', snapshot['snapshotId'],
                          '--sha256', snapshot['digestSha256'], '--tenant-id', snapshot['tenantId'], *options)
        self.assertEqual(0, run.returncode, run.stderr)
        return run.stdout

    def assert_registered(self, result, module):
        code, receipt = result
        self.assertEqual(0, code, receipt)
        self.assertEqual('REGISTERED', receipt['status'])
        listed = json.loads(self.read_snapshot(receipt))
        self.assertEqual([SERVICE], [row['serviceId'] for row in listed['items']])
        lookup = json.loads(self.read_snapshot(receipt, '--service-id', SERVICE))
        self.assertEqual('AVAILABLE', lookup['status']['state'])
        link, = lookup['items']
        self.assertEqual(REPOSITORY, link['repository']['repositoryId'])
        self.assertEqual(SOURCE, link['repository']['sourceRef'])
        self.assertEqual(SERVICE, link['serviceId'])
        self.assertEqual(module, link['pathScope'])
        self.assertEqual('DECLARED', link['trust'])
        self.assertEqual(DECLARATION, link['provenance']['origin'])
        version = link['provenance']['version']
        self.assertEqual(REVISION, version['revision'])
        self.assertEqual(module, version['modulePath'])
        self.assertEqual(digest(pom()), version['pomSha256'])
        self.assertEqual(digest((self.root / 'approval.json').read_bytes()), version['declarationSha256'])
        self.assertEqual(digest((self.root / 'export.bin').read_bytes()), version['sourceExportSha256'])
        rendered = self.read_snapshot(receipt, '--service-id', SERVICE, '--format', 'text')
        for expected in (SERVICE, REPOSITORY, f'module={module}', REVISION, DECLARATION):
            self.assertIn(expected, rendered)
        return receipt

    def assert_rejected(self, result, status, reason):
        self.assertEqual((2, {'status': status, 'reason': reason}), result)

    def test_root_registration_and_read_only_lookup_in_separate_process(self):
        fingerprint = self.pack(git_tar({'pom.xml': pom()}), '.')
        receipt = self.assert_registered(self.register(fingerprint), '.')
        self.assertEqual([], receipt['candidates'])
        (self.root / 'catalog.json').chmod(0o400)
        self.root.chmod(0o500)
        try:
            lookup = json.loads(self.read_snapshot(receipt, '--service-id', SERVICE))
            self.assertEqual('AVAILABLE', lookup['status']['state'])
        finally:
            self.root.chmod(0o700)
        self.assertEqual({'approval.json', 'poms.tar', 'catalog.json', 'export.bin'},
                         {item.name for item in self.root.iterdir()})

    def test_nested_entry_and_nonselected_modules_remain_candidates(self):
        entry = 'product/blue ocean'
        selected = f'{entry}/services/intake'
        other = f'{entry}/shared/common'
        paths = {f'{entry}/pom.xml': pom('services/intake', 'shared/common'),
                 f'{selected}/pom.xml': pom(), f'{other}/pom.xml': pom()}
        fingerprint = self.pack(git_tar(paths), entry, selected, other)
        self.write_approval(modulePath=selected)
        receipt = self.assert_registered(self.register(fingerprint), selected)
        self.assertEqual([entry, other], [row['modulePath'] for row in receipt['candidates']])
        self.assertTrue(all(row['registrationStatus'] == 'REGISTRATION_PENDING' and 'serviceId' not in row
                            for row in receipt['candidates']))
        self.assertEqual({'kind': 'pom-module', 'pomPath': f'{entry}/pom.xml'},
                         receipt['candidates'][1]['declaration'])

    def test_valid_export_digests_cannot_substitute_identity_or_pom_bytes(self):
        archive = git_tar({'pom.xml': pom()})
        good_digest = self.pack(archive, '.')
        self.assert_registered(self.register(good_digest), '.')
        previous = (self.root / 'catalog.json').read_bytes()
        for content, options, reason in [
            (archive, {'repository': 'repo-spruce'}, 'REPOSITORY_MISMATCH'),
            (git_tar({'pom.xml': pom()}, NEW_REVISION), {'revision': NEW_REVISION}, 'REVISION_MISMATCH'),
            (archive, {'source': 'other-provider'}, 'SOURCE_MISMATCH'),
            (git_tar({'pom.xml': pom() + b'\n'}), {}, 'POM_DIGEST_MISMATCH'),
        ]:
            with self.subTest(reason=reason):
                (self.root / 'export.bin').unlink()
                fingerprint = self.pack(content, '.', **options)
                self.assert_rejected(self.register(fingerprint), 'MISMATCH', reason)
                self.assert_rejected(self.register(fingerprint, output='other.json'), 'MISMATCH', reason)
                self.assertEqual(previous, (self.root / 'catalog.json').read_bytes())
                self.assertFalse((self.root / 'other.json').exists())

    def test_digest_is_checked_and_publication_never_replaces_output(self):
        fingerprint = self.pack(git_tar({'pom.xml': pom()}), '.')
        self.assert_rejected(self.register('0' * 64), 'MISMATCH', 'EXPORT_DIGEST_MISMATCH')
        self.assertFalse((self.root / 'catalog.json').exists())
        previous = b'prior catalog content'
        (self.root / 'catalog.json').write_bytes(previous)
        self.assert_rejected(self.register(fingerprint), 'AUTHORIZATION_RESTRICTED', 'OUTPUT_ALREADY_EXISTS')
        self.assertEqual(previous, (self.root / 'catalog.json').read_bytes())
        (self.root / 'linked.json').symlink_to(self.root / 'catalog.json')
        self.assert_rejected(self.register(fingerprint, output='linked.json'),
                             'AUTHORIZATION_RESTRICTED', 'OUTPUT_ALREADY_EXISTS')
        self.assertEqual(previous, (self.root / 'catalog.json').read_bytes())

    def test_missing_provenance_unsupported_format_and_partial_inputs(self):
        archive = git_tar({'pom.xml': pom()})
        cases = [
            (archive, {'sourceRef': None}, 'UNKNOWN', 'EXPORT_PROVENANCE_MISSING'),
            (git_tar({'pom.xml': pom()}, None), {}, 'UNKNOWN', 'ARCHIVE_REVISION_MISSING'),
            (archive, {'schema': 'future-format'}, 'UNSUPPORTED', 'SOURCE_EXPORT_FORMAT'),
            (b'PK\x03\x04', {}, 'UNSUPPORTED', 'SOURCE_ARCHIVE_FORMAT'),
            (git_tar({'pom.xml': pom('wings')}), {'modules': ['.', 'wings']}, 'PARTIAL', 'MODULE_POM_MISSING'),
            (git_tar({'pom.xml': pom('wings')}), {}, 'PARTIAL', 'MAVEN_DISCOVERY_INCOMPLETE'),
            (git_tar({'pom.xml': pom('../wings')}), {}, 'PARTIAL', 'MAVEN_DISCOVERY_INCOMPLETE'),
            (git_tar({'pom.xml': b' ' * (1024 * 1024 + 1)}), {}, 'PARTIAL', 'POM_BYTE_LIMIT'),
            (archive, {'modules': ['.'] + [f'unit-{i}' for i in range(1000)]}, 'PARTIAL', 'MODULE_LIMIT'),
            (git_tar({'../pom.xml': pom()}), {}, 'INVALID', 'ARCHIVE_ENTRIES_INVALID'),
            (git_tar({'pom.xml': pom(), 'notes.txt': b'private text'}), {},
             'INVALID', 'ARCHIVE_CONTAINS_NON_POM_FILES'),
            (git_tar({'pom.xml': pom()}, NEW_REVISION), {}, 'MISMATCH', 'REVISION_MISMATCH'),
        ]
        previous = self.root / 'prior.json'
        previous.write_bytes(b'pinned prior evidence')
        for content, options, status, reason in cases:
            with self.subTest(reason=reason):
                fingerprint = self.forge(content, **options)
                self.assert_rejected(self.register(fingerprint), status, reason)
                self.assertEqual(b'pinned prior evidence', previous.read_bytes())
                self.assertFalse((self.root / 'catalog.json').exists())
        self.write_approval(modulePath='not-in-export')
        self.assert_rejected(self.register(self.forge(archive)), 'PARTIAL', 'APPROVED_MODULE_MISSING')
        self.write_approval(declarationRef=None)
        self.assert_rejected(self.register(self.forge(archive)), 'UNKNOWN', 'APPROVAL_EVIDENCE_MISSING')

    def test_denied_grants_fs_permissions_and_out_of_scope_paths(self):
        fingerprint = self.pack(git_tar({'pom.xml': pom()}), '.')
        previous = self.root / 'prior.json'
        previous.write_bytes(b'prior bytes')
        for grant in ({'readAccess': 'denied'}, {'writeAccess': 'revoked'}, {'tenantId': 'foreign'}):
            with self.subTest(grant=grant):
                self.write_approval(**grant)
                self.assert_rejected(self.register(fingerprint, **{'source-export': 'absent.bin'}),
                                     'AUTHORIZATION_RESTRICTED', 'APPROVAL_SCOPE_RESTRICTED')
        self.write_approval()
        for flag, name in [('approval', '../approval.json'), ('source-export', '/outside/export.bin'),
                           ('output', 'nested/../prior.json')]:
            self.assert_rejected(self.register(fingerprint, **{flag: name}),
                                 'AUTHORIZATION_RESTRICTED', 'PATH_OUTSIDE_SCOPE')
        (self.root / 'linked.bin').symlink_to(self.root / 'export.bin')
        self.assert_rejected(self.register(fingerprint, **{'source-export': 'linked.bin'}),
                             'AUTHORIZATION_RESTRICTED', 'INPUT_READ_DENIED')
        (self.root / 'export.bin').chmod(0)
        self.assert_rejected(self.register(fingerprint), 'AUTHORIZATION_RESTRICTED', 'INPUT_READ_DENIED')
        (self.root / 'export.bin').chmod(0o600)
        self.root.chmod(0o500)
        try:
            self.assert_rejected(self.register(fingerprint), 'AUTHORIZATION_RESTRICTED', 'OUTPUT_WRITE_DENIED')
        finally:
            self.root.chmod(0o700)
        self.assertFalse((self.root / 'catalog.json').exists())
        self.assertEqual(b'prior bytes', previous.read_bytes())


if __name__ == '__main__':
    unittest.main()
