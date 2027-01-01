"""Register one approved Maven service from an immutable local source export."""
from __future__ import annotations

import errno
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile

from ..build_inventory import maven_archive as maven
from ..build_inventory.discovery import MAX_DESCRIPTOR_BYTES, MAX_MODULES
from ..build_inventory.inventory import ReadLimitExceeded, SafeReader
from ..build_inventory.maven_archive_export import _Interrupted, _publish
from . import catalog


APPROVAL_SCHEMA = 'jjamtong.service-registration-approval.v1'
EXPORT_SCHEMA = 'jjamtong.service-source-export.v1'
_HEADER_LIMIT = maven.MAX_APPROVAL_BYTES
_INPUT_LIMIT = _HEADER_LIMIT + 1 + maven.MAX_ARCHIVE_BYTES
_SOURCE_FIELDS = ('sourceRef', 'repositoryId', 'revision')
_EXPORT_FIELDS = {*_SOURCE_FIELDS, 'schema', 'entryModulePath', 'modulePaths'}
_APPROVAL_FIELDS = {*_SOURCE_FIELDS, 'schema', 'tenantId', 'serviceId', 'modulePath',
                    'pomSha256', 'declarationRef', 'readAccess', 'writeAccess'}


class _Rejected(Exception):
    def __init__(self, status, reason):
        self.result = {'status': status, 'reason': reason}


def _json(raw):
    return json.loads(raw.decode('utf-8'), object_pairs_hook=catalog._pairs,
                      parse_constant=catalog._constant)


def _encode(document):
    return json.dumps(document, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii')


def _filename(value):
    if not isinstance(value, str) or not value or '/' in value or value in ('.', '..'):
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'PATH_OUTSIDE_SCOPE')
    try:
        maven._safe_path(value)
    except ValueError:
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'PATH_OUTSIDE_SCOPE') from None


def _reader(directory):
    if os.name != 'posix' or not all(hasattr(os, flag) for flag in ('O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK')):
        raise _Rejected('UNSUPPORTED', 'LOCAL_FILE_IO')
    return SafeReader(directory, reject_parent_components=True, total_limit=_INPUT_LIMIT + _HEADER_LIMIT,
                      file_limit=_INPUT_LIMIT)


def _private_directory(reader):
    info = os.stat(reader.root, follow_symlinks=False)
    if info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'PRIVATE_DIRECTORY_REQUIRED')


def _read(reader, name, limit):
    info = os.stat(Path(reader.root) / name, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o444:
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'INPUT_READ_DENIED')
    try:
        return reader.read_bytes(name, max_bytes=limit)
    except ReadLimitExceeded:
        raise _Rejected('PARTIAL', 'INPUT_BYTE_LIMIT') from None
    except ValueError as error:
        if isinstance(error.__cause__, OSError):
            raise error.__cause__ from None
        raise _Rejected('UNKNOWN', 'INPUT_READ_FAILED') from None


def _write(reader, name, data):
    directory = Path(reader.root)
    if not directory.stat().st_mode & 0o200 or not os.access(directory, os.W_OK | os.X_OK):
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'OUTPUT_WRITE_DENIED')
    try:
        _publish(directory / name, data)
    except _Interrupted:
        raise _Rejected('PARTIAL', 'PUBLICATION_INTERRUPTED') from None
    except FileExistsError:
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'OUTPUT_ALREADY_EXISTS') from None
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise _Rejected('AUTHORIZATION_RESTRICTED', 'OUTPUT_WRITE_DENIED') from None
        if error.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
            raise _Rejected('UNSUPPORTED', 'ATOMIC_PUBLICATION_UNAVAILABLE') from None
        raise _Rejected('PARTIAL', 'PUBLICATION_INTERRUPTED') from None


def _module_pom(module):
    if '*' in catalog._path(module) or '.git' in PurePosixPath(module).parts:
        raise ValueError('invalid module path')
    return maven._pom_path(str(PurePosixPath(module) / 'pom.xml'))


def _source_fields(document):
    catalog._identifier(document['sourceRef'])
    catalog._identifier(document['repositoryId'])
    maven._match(maven._COMMIT, document['revision'])


def _approval(raw, tenant_id):
    document = _json(raw)
    if not isinstance(document, dict) or not document.get('schema'):
        raise _Rejected('UNKNOWN', 'APPROVAL_UNVERIFIED')
    if document['schema'] != APPROVAL_SCHEMA:
        raise _Rejected('UNSUPPORTED', 'APPROVAL_SCHEMA')
    if (document.get('readAccess') != 'granted' or document.get('writeAccess') != 'granted'
            or document.get('tenantId') != tenant_id):
        raise _Rejected('AUTHORIZATION_RESTRICTED', 'APPROVAL_SCOPE_RESTRICTED')
    if any(document.get(key) in (None, '') for key in _APPROVAL_FIELDS):
        raise _Rejected('UNKNOWN', 'APPROVAL_EVIDENCE_MISSING')
    if document.keys() != _APPROVAL_FIELDS:
        raise ValueError('unexpected approval fields')
    _source_fields(document)
    for key in ('serviceId', 'declarationRef'):
        catalog._identifier(document[key])
    _module_pom(document['modulePath'])
    maven._match(maven._DIGEST, document['pomSha256'])
    return document


def _selection(header):
    if any(header.get(key) in (None, '') for key in _EXPORT_FIELDS):
        raise _Rejected('UNKNOWN', 'EXPORT_PROVENANCE_MISSING')
    if header.keys() != _EXPORT_FIELDS:
        raise ValueError('unexpected export fields')
    _source_fields(header)
    modules = header['modulePaths']
    if not isinstance(modules, list):
        raise ValueError('invalid module list')
    if len(modules) > MAX_MODULES:
        raise _Rejected('PARTIAL', 'MODULE_LIMIT')
    allowed = frozenset(_module_pom(module) for module in modules)
    entry = _module_pom(header['entryModulePath'])
    if len(allowed) != len(modules):
        raise ValueError('duplicate module path')
    if entry not in allowed:
        raise _Rejected('PARTIAL', 'ENTRY_MODULE_MISSING')
    return entry, allowed


def _unpack(raw):
    end = raw.find(b'\n', 0, _HEADER_LIMIT + 1)
    if end < 0:
        if raw.startswith(b'{') and len(raw) > _HEADER_LIMIT:
            raise _Rejected('PARTIAL', 'EXPORT_HEADER_LIMIT')
        raise _Rejected('UNSUPPORTED', 'SOURCE_EXPORT_FORMAT')
    try:
        header = _json(raw[:end])
    except (ValueError, RecursionError):
        raise _Rejected('UNSUPPORTED', 'SOURCE_EXPORT_FORMAT') from None
    if not isinstance(header, dict) or header.get('schema') != EXPORT_SCHEMA:
        raise _Rejected('UNSUPPORTED', 'SOURCE_EXPORT_FORMAT')
    return header, raw[end + 1:]


def _archive(raw, revision, allowed):
    if not raw:
        raise _Rejected('PARTIAL', 'SOURCE_ARCHIVE_MISSING')
    if len(raw) > maven.MAX_ARCHIVE_BYTES:
        raise _Rejected('PARTIAL', 'ARCHIVE_BYTE_LIMIT')
    try:
        maven._check_archive_format(raw[:tarfile.BLOCKSIZE], len(raw))
        claimed_revision, poms, directories, names = maven._scan_archive(raw, maven._ExportScope(revision, allowed))
    except maven._LimitExceeded:
        raise _Rejected('PARTIAL', 'ARCHIVE_METADATA_LIMIT') from None
    except maven._UnsupportedArchiveFormat:
        raise _Rejected('UNSUPPORTED', 'SOURCE_ARCHIVE_FORMAT') from None
    except maven._ArchiveMismatch as error:
        reason = 'REVISION_MISMATCH' if str(error) == 'COMMIT_MISMATCH' else 'SOURCE_MODULE_SCOPE_MISMATCH'
        raise _Rejected('MISMATCH', reason) from None
    except (tarfile.HeaderError, ValueError):
        raise _Rejected('INVALID', 'ARCHIVE_ENTRIES_INVALID') from None
    if set(names) != directories | poms.keys():
        raise _Rejected('INVALID', 'ARCHIVE_CONTAINS_NON_POM_FILES')
    if claimed_revision is None:
        raise _Rejected('UNKNOWN', 'ARCHIVE_REVISION_MISSING')
    if poms.keys() != allowed:
        raise _Rejected('PARTIAL', 'MODULE_POM_MISSING')
    if any(size > MAX_DESCRIPTOR_BYTES for _, size in poms.values()):
        raise _Rejected('PARTIAL', 'POM_BYTE_LIMIT')
    return poms, directories, names


def _snapshot(snapshot_id, approved, approval_digest, export_digest):
    status = {'state': 'AVAILABLE', 'reasons': []}
    provenance = {
        'origin': approved['declarationRef'],
        'observedAt': None, 'recordedAt': None, 'effectiveFrom': None, 'effectiveTo': None, 'knownAt': None,
        'version': {**{key: approved[key] for key in ('revision', 'modulePath', 'pomSha256')},
                    'declarationSha256': approval_digest, 'sourceExportSha256': export_digest},
        'reasons': ['OBSERVED_AT_UNKNOWN', 'RECORDED_AT_UNKNOWN', 'EFFECTIVE_INTERVAL_UNKNOWN', 'KNOWN_AT_UNKNOWN'],
    }
    common = {'status': status, 'provenance': provenance}
    tenant, service, repo, source = (approved[k] for k in ('tenantId', 'serviceId', 'repositoryId', 'sourceRef'))
    link_digest = sha256(_encode([tenant, service, repo, source])).hexdigest()
    return _encode({
        'schema': catalog._SCHEMA, 'snapshotId': snapshot_id, 'tenantId': tenant, **common,
        'services': [{'serviceId': service, 'displayName': service, **common}],
        'repositories': [{'repositoryId': repo, 'displayName': repo, 'sourceKind': 'git',
                          'sourceScope': 'local-approved-export', 'sourceRef': source, **common}],
        'links': [{'serviceRepositoryLinkId': 'registration-' + link_digest, 'serviceId': service,
                   'repositoryId': repo, 'displayName': service, 'role': 'source',
                   'pathScope': approved['modulePath'], 'trust': 'DECLARED', **common}],
    }) + b'\n'


def _candidates(raw, header, entry, allowed, tenant_id):
    poms, directories, names = _archive(raw, header['revision'], allowed)
    scope = maven._Approval(tenant_id, header['sourceRef'], header['revision'], sha256(raw).hexdigest(), entry, allowed)
    discovered = maven._discover(raw, poms, directories, names, scope)
    if discovered['status'] == 'INVALID':
        raise _Rejected('INVALID', 'MAVEN_DESCRIPTOR_INVALID')
    if discovered['status'] != 'OK' or {row['pomPath'] for row in discovered['candidates']} != allowed:
        raise _Rejected('PARTIAL', 'MAVEN_DISCOVERY_INCOMPLETE')
    return discovered['candidates']


def _filesystem_failure(error):
    if isinstance(error, PermissionError) or error.errno in (errno.ELOOP, errno.ENOTDIR):
        return {'status': 'AUTHORIZATION_RESTRICTED', 'reason': 'LOCAL_ACCESS_RESTRICTED'}
    return {'status': 'UNKNOWN', 'reason': 'LOCAL_INPUT_UNAVAILABLE'}


def register(*, directory, approval, source_export, export_sha256, tenant_id, snapshot_id, output):
    """Publish only the service approved for this pinned export; leave other modules pending."""
    try:
        for filename in (approval, source_export, output):
            _filename(filename)
        catalog._identifier(tenant_id)
        catalog._identifier(snapshot_id)
        maven._match(maven._DIGEST, export_sha256)
        with _reader(directory) as reader:
            _private_directory(reader)
            approval_raw = _read(reader, approval, _HEADER_LIMIT)
            approved = _approval(approval_raw, tenant_id)
            export_raw = _read(reader, source_export, _INPUT_LIMIT)
            if sha256(export_raw).hexdigest() != export_sha256:
                raise _Rejected('MISMATCH', 'EXPORT_DIGEST_MISMATCH')
            header, raw = _unpack(export_raw)
            entry, allowed = _selection(header)
            for key, reason in zip(_SOURCE_FIELDS, ('SOURCE_MISMATCH', 'REPOSITORY_MISMATCH', 'REVISION_MISMATCH')):
                if header[key] != approved[key]:
                    raise _Rejected('MISMATCH', reason)
            if _module_pom(approved['modulePath']) not in allowed:
                raise _Rejected('PARTIAL', 'APPROVED_MODULE_MISSING')
            candidates = _candidates(raw, header, entry, allowed, tenant_id)
            selected = next(row for row in candidates if row['modulePath'] == approved['modulePath'])
            if selected['pomSha256'] != approved['pomSha256']:
                raise _Rejected('MISMATCH', 'POM_DIGEST_MISMATCH')
            payload = _snapshot(snapshot_id, approved, sha256(approval_raw).hexdigest(), export_sha256)
            snapshot = catalog.CatalogSnapshot(payload, snapshot_id, sha256(payload).hexdigest(), tenant_id)
            _write(reader, output, payload)
            return {'status': 'REGISTERED', 'snapshot': snapshot.identity(), 'candidates': [
                row for row in candidates if row['modulePath'] != approved['modulePath']
            ]}
    except _Rejected as error:
        return error.result
    except OSError as error:
        return _filesystem_failure(error)
    except (ValueError, RecursionError):
        return {'status': 'INVALID', 'reason': 'REGISTRATION_INPUT_INVALID'}


def prepare_export(*, directory, archive, archive_sha256, source_ref, repository_id, revision,
                   entry_module_path, module_paths, output):
    """Bind source-manager identity to a selected committed POM TAR."""
    try:
        for filename in (archive, output):
            _filename(filename)
        maven._match(maven._DIGEST, archive_sha256)
        header = {'schema': EXPORT_SCHEMA, 'sourceRef': source_ref, 'repositoryId': repository_id,
                  'revision': revision, 'entryModulePath': entry_module_path, 'modulePaths': module_paths}
        _, allowed = _selection(header)
        prefix = _encode(header)
        if len(prefix) > _HEADER_LIMIT:
            raise _Rejected('PARTIAL', 'EXPORT_HEADER_LIMIT')
        with _reader(directory) as reader:
            _private_directory(reader)
            raw = _read(reader, archive, maven.MAX_ARCHIVE_BYTES)
            if sha256(raw).hexdigest() != archive_sha256:
                raise _Rejected('MISMATCH', 'ARCHIVE_DIGEST_MISMATCH')
            _archive(raw, revision, allowed)
            payload = prefix + b'\n' + raw
            _write(reader, output, payload)
            return {'status': 'OK', **header, 'exportSha256': sha256(payload).hexdigest()}
    except _Rejected as error:
        return error.result
    except OSError as error:
        return _filesystem_failure(error)
    except (ValueError, RecursionError):
        return {'status': 'INVALID', 'reason': 'EXPORT_INPUT_INVALID'}
