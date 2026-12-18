"""Strict immutable reader for pinned service/repository catalog snapshots."""
from __future__ import annotations
from datetime import datetime
import hashlib
import json
import re
from collections.abc import Mapping
from types import MappingProxyType
_SCHEMA = 'jjamtong.service-repository-catalog.v1'
_STATES = frozenset(('AVAILABLE', 'NOT_COLLECTED', 'MISSING', 'PARTIAL', 'STALE', 'UNRESOLVED', 'AUTHORIZATION_RESTRICTED'))
_TRUST = frozenset(('DECLARED', 'VERIFIED', 'UNKNOWN', 'CONFLICTING'))
(_MAX_BYTES, _MAX_DEPTH) = (4 * 1024 * 1024, 32)
_MAX_RECORDS = {'services': 2048, 'repositories': 2048, 'links': 4096}
_ID = re.compile('^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$')
_CODE = re.compile('^[A-Z][A-Z0-9_]{0,127}$')
_TIME = re.compile('^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(?:\\.\\d{1,6})?Z$')

def _fail(code):
    raise ValueError(code)

def _pairs(pairs):
    result = {}
    for (key, value) in pairs:
        if key in result:
            _fail('INVALID_CATALOG_JSON')
        result[key] = value
    return result

def _constant(_value):
    _fail('INVALID_CATALOG_JSON')

def _depth(value, level=0):
    if level > _MAX_DEPTH:
        _fail('CATALOG_JSON_TOO_DEEP')
    if isinstance(value, dict):
        for child in value.values():
            _depth(child, level + 1)
    elif isinstance(value, list):
        for child in value:
            _depth(child, level + 1)

def _freeze(value):
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(child) for (key, child) in value.items()})
    if isinstance(value, list):
        return tuple((_freeze(child) for child in value))
    return value

def _copy(value):
    if isinstance(value, Mapping):
        return {key: _copy(child) for (key, child) in value.items()}
    if isinstance(value, (list, tuple)):
        return [_copy(child) for child in value]
    return value

def _text(value, code, maximum=512, nonempty=True):
    if not isinstance(value, str) or (nonempty and (not value.strip())) or len(value) > maximum or any((ord(char) < 32 or 127 <= ord(char) <= 159 or 55296 <= ord(char) <= 57343 for char in value)):
        _fail(code)
    return value

def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        _fail('INVALID_CATALOG_ID')
    return value

def _reasons(value, required=False):
    if not isinstance(value, list) or len(value) > 32 or (required and (not value)) or any((not isinstance(code, str) or not _CODE.fullmatch(code) for code in value)):
        _fail('INVALID_CATALOG_REASONS')
    return list(value)

def _timestamp(value, null_reasons, reasons):
    if value is None:
        if isinstance(null_reasons, str):
            null_reasons = (null_reasons,)
        if not any((reason in reasons for reason in null_reasons)):
            _fail('INVALID_CATALOG_PROVENANCE')
        return
    if not isinstance(value, str) or not _TIME.fullmatch(value):
        _fail('INVALID_CATALOG_TIMESTAMP')
    try:
        return datetime.strptime(value, '%Y-%m-%dT%H:%M:%S.%fZ' if '.' in value else '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        _fail('INVALID_CATALOG_TIMESTAMP')

def _status(value):
    if not isinstance(value, dict) or set(value) != {'state', 'reasons'} or (not isinstance(value.get('state'), str)) or (value['state'] not in _STATES):
        _fail('INVALID_CATALOG_STATUS')
    return {'state': value['state'], 'reasons': _reasons(value['reasons'], value['state'] != 'AVAILABLE')}

def _provenance(value):
    keys = {'origin', 'observedAt', 'recordedAt', 'effectiveFrom', 'effectiveTo', 'knownAt', 'version', 'reasons'}
    if not isinstance(value, dict) or set(value) != keys:
        _fail('INVALID_CATALOG_PROVENANCE')
    reasons = _reasons(value['reasons'])
    _text(value['origin'], 'INVALID_CATALOG_PROVENANCE')
    _timestamp(value['observedAt'], 'OBSERVED_AT_UNKNOWN', reasons)
    _timestamp(value['recordedAt'], 'RECORDED_AT_UNKNOWN', reasons)
    _timestamp(value['knownAt'], 'KNOWN_AT_UNKNOWN', reasons)
    start = _timestamp(value['effectiveFrom'], ('EFFECTIVE_FROM_UNKNOWN', 'EFFECTIVE_INTERVAL_UNKNOWN'), reasons)
    end = _timestamp(value['effectiveTo'], ('EFFECTIVE_TO_OPEN', 'EFFECTIVE_TO_UNKNOWN', 'EFFECTIVE_INTERVAL_UNKNOWN'), reasons)
    if start is not None and end is not None and (start > end):
        _fail('INVALID_CATALOG_INTERVAL')
    version = value['version']
    if not isinstance(version, dict) or not version or len(version) > 16:
        _fail('INVALID_CATALOG_PROVENANCE')
    for (key, item) in version.items():
        _text(key, 'INVALID_CATALOG_PROVENANCE', 128)
        if item is None:
            if 'VERSION_UNKNOWN' not in reasons:
                _fail('INVALID_CATALOG_PROVENANCE')
        else:
            _text(item, 'INVALID_CATALOG_PROVENANCE')
    return {key: value[key] for key in keys}

def _path(value):
    path = _text(value, 'INVALID_CATALOG_PATH')
    if path == '.':
        return path
    if path != path.strip() or path.startswith('/') or '\\' in path or re.match('^[A-Za-z]:', path) or any((char in path for char in '?[]')):
        _fail('INVALID_CATALOG_PATH')
    segments = path.split('/')
    if any((not segment or segment in ('.', '..') or ('*' in segment and segment != '**') or (segment == '**' and i != len(segments) - 1) for (i, segment) in enumerate(segments))):
        _fail('INVALID_CATALOG_PATH')
    return path

class CatalogSnapshot:
    """Immutable digest-pinned catalog snapshot; no inferred identities or I/O."""

    def __init__(self, payload: bytes, snapshot_id: str, digest_sha256: str, tenant_id: str):
        if type(payload) is not bytes or not 0 < len(payload) <= _MAX_BYTES:
            _fail('INVALID_CATALOG_BYTES')
        (snapshot_id, tenant_id) = (_identifier(snapshot_id), _identifier(tenant_id))
        if not isinstance(digest_sha256, str) or not re.fullmatch('[0-9a-f]{64}', digest_sha256):
            _fail('INVALID_CATALOG_DIGEST')
        if hashlib.sha256(payload).hexdigest() != digest_sha256:
            _fail('CATALOG_DIGEST_MISMATCH')
        try:
            data = json.loads(payload.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=_constant)
        except (UnicodeDecodeError, ValueError, RecursionError):
            _fail('INVALID_CATALOG_JSON')
        _depth(data)
        keys = {'schema', 'snapshotId', 'tenantId', 'status', 'provenance', 'services', 'repositories', 'links'}
        if not isinstance(data, dict) or set(data) != keys or data['schema'] != _SCHEMA:
            _fail('UNSUPPORTED_CATALOG_SCHEMA')
        if _identifier(data['snapshotId']) != snapshot_id or _identifier(data['tenantId']) != tenant_id:
            _fail('CATALOG_SCOPE_MISMATCH')
        if not all((isinstance(data[key], list) and len(data[key]) <= _MAX_RECORDS[key] for key in _MAX_RECORDS)):
            _fail('INVALID_CATALOG_COLLECTION')
        (self._snapshot_id, self._digest_sha256, self._tenant_id) = (snapshot_id, digest_sha256, tenant_id)
        (self._status, self._provenance) = (_freeze(_status(data['status'])), _freeze(_provenance(data['provenance'])))
        self._services = self._index(data['services'], 'serviceId', self._service)
        self._repositories = self._index(data['repositories'], 'repositoryId', self._repository)
        self._links = self._index(data['links'], 'serviceRepositoryLinkId', self._link)
        if any((link['serviceId'] not in self._services or link['repositoryId'] not in self._repositories for link in self._links.values())):
            _fail('CATALOG_DANGLING_LINK')

    @property
    def snapshot_id(self):
        return self._snapshot_id

    @property
    def digest_sha256(self):
        return self._digest_sha256

    @property
    def tenant_id(self):
        return self._tenant_id

    @property
    def status(self):
        return self._status

    @property
    def provenance(self):
        return self._provenance

    @property
    def services(self):
        return self._services

    @property
    def repositories(self):
        return self._repositories

    @property
    def links(self):
        return self._links

    @staticmethod
    def _index(records, key, validator):
        indexed = {}
        for record in records:
            checked = validator(record)
            identity = checked[key]
            if identity in indexed:
                _fail('DUPLICATE_CATALOG_ID')
            indexed[identity] = _freeze(checked)
        return MappingProxyType(indexed)

    @staticmethod
    def _record(record, keys):
        if not isinstance(record, dict) or set(record) != keys:
            _fail('INVALID_CATALOG_RECORD')
        checked = dict(record)
        checked['displayName'] = _text(checked['displayName'], 'INVALID_CATALOG_RECORD')
        (checked['status'], checked['provenance']) = (_status(checked['status']), _provenance(checked['provenance']))
        return checked

    @classmethod
    def _service(cls, record):
        checked = cls._record(record, {'serviceId', 'displayName', 'status', 'provenance'})
        checked['serviceId'] = _identifier(checked['serviceId'])
        return checked

    @classmethod
    def _repository(cls, record):
        checked = cls._record(record, {'repositoryId', 'displayName', 'sourceKind', 'sourceScope', 'sourceRef', 'status', 'provenance'})
        checked['repositoryId'] = _identifier(checked['repositoryId'])
        checked['sourceKind'] = _text(checked['sourceKind'], 'INVALID_CATALOG_SOURCE')
        checked['sourceScope'] = _text(checked['sourceScope'], 'INVALID_CATALOG_SOURCE')
        checked['sourceRef'] = _identifier(checked['sourceRef'])
        return checked

    @classmethod
    def _link(cls, record):
        checked = cls._record(record, {'serviceRepositoryLinkId', 'serviceId', 'repositoryId', 'displayName', 'role', 'pathScope', 'trust', 'status', 'provenance'})
        for key in ('serviceRepositoryLinkId', 'serviceId', 'repositoryId'):
            checked[key] = _identifier(checked[key])
        checked['role'] = _text(checked['role'], 'INVALID_CATALOG_LINK')
        checked['pathScope'] = _path(checked['pathScope'])
        if not isinstance(checked['trust'], str) or checked['trust'] not in _TRUST:
            _fail('INVALID_CATALOG_TRUST')
        return checked

    def identity(self):
        return {'snapshotId': self._snapshot_id, 'digestSha256': self._digest_sha256, 'tenantId': self._tenant_id}

def _aggregate(statuses):
    bad = [status for status in statuses if status['state'] != 'AVAILABLE']
    if not bad:
        return {'state': 'AVAILABLE', 'reasons': []}
    (kinds, reasons) = (sorted({status['state'] for status in bad}), [])
    if len(kinds) == 1:
        state = kinds[0]
    else:
        (state, reasons) = ('PARTIAL', ['INPUT_STATE_' + kind for kind in kinds])
    for status in bad:
        for reason in status['reasons']:
            if reason not in reasons:
                reasons.append(reason)
    return {'state': state, 'reasons': sorted(reasons)}

class ServiceRepositoryReader:

    def __init__(self, snapshot):
        if not isinstance(snapshot, CatalogSnapshot):
            _fail('INVALID_CATALOG_SNAPSHOT')
        self.snapshot = snapshot

    @staticmethod
    def _limit(limit):
        if type(limit) is not int or not 1 <= limit <= 100:
            _fail('INVALID_QUERY_LIMIT')
        return limit

    @staticmethod
    def _restricted():
        return {'status': {'state': 'AUTHORIZATION_RESTRICTED', 'reasons': ['CATALOG_SCOPE_RESTRICTED']}, 'items': None}

    def _response(self, selection, items, status, source, limit, truncated, service=None):
        result = {'snapshot': self.snapshot.identity(), 'selection': selection, 'items': _copy(items), 'status': _copy(status), 'sourceStatus': _copy(source), 'collectionStatus': _copy(self.snapshot.status), 'provenance': _copy(self.snapshot.provenance), 'limits': {'limit': limit, 'maxLimit': 100}, 'truncated': truncated}
        if service is not None or 'serviceId' in selection:
            result['service'] = _copy(service)
        return result

    @staticmethod
    def _limited(items, source, limit):
        if len(items) <= limit:
            return (items, _copy(source), False)
        reasons = ['QUERY_LIMIT_REACHED'] + [reason for reason in source['reasons'] if reason != 'QUERY_LIMIT_REACHED']
        return (items[:limit], {'state': 'TRUNCATED', 'reasons': reasons}, True)

    def services(self, limit=25):
        limit = self._limit(limit)
        if self.snapshot.status['state'] == 'AUTHORIZATION_RESTRICTED' or any((item['status']['state'] == 'AUTHORIZATION_RESTRICTED' for item in self.snapshot.services.values())):
            return self._restricted()
        (header, records) = (self.snapshot.status, [self.snapshot.services[key] for key in sorted(self.snapshot.services)])
        source = _aggregate([header] if header['state'] in {'NOT_COLLECTED', 'MISSING', 'UNRESOLVED'} else [header] + [item['status'] for item in records])
        if header['state'] in {'NOT_COLLECTED', 'MISSING', 'UNRESOLVED'}:
            return self._response({}, [], source, source, limit, False)
        (items, status, truncated) = self._limited(records, source, limit)
        return self._response({}, items, status, source, limit, truncated)

    def repositories_for_service(self, service_id, limit=25):
        (service_id, limit) = (_identifier(service_id), self._limit(limit))
        if self.snapshot.status['state'] == 'AUTHORIZATION_RESTRICTED':
            return self._restricted()
        (header, service) = (self.snapshot.status, self.snapshot.services.get(service_id))
        if service is None:
            source = _aggregate([header])
            status = source if header['state'] != 'AVAILABLE' else {'state': 'MISSING', 'reasons': ['SERVICE_ID_NOT_IN_SNAPSHOT']}
            return self._response({'serviceId': service_id}, [], status, status, limit, False)
        if service['status']['state'] == 'AUTHORIZATION_RESTRICTED':
            return self._restricted()
        source = _aggregate([header, service['status']])
        if header['state'] in {'NOT_COLLECTED', 'MISSING', 'UNRESOLVED'} or service['status']['state'] in {'NOT_COLLECTED', 'MISSING', 'UNRESOLVED'}:
            return self._response({'serviceId': service_id}, [], source, source, limit, False, service)
        links = [link for link in self.snapshot.links.values() if link['serviceId'] == service_id]
        for link in links:
            if link['status']['state'] == 'AUTHORIZATION_RESTRICTED' or self.snapshot.repositories[link['repositoryId']]['status']['state'] == 'AUTHORIZATION_RESTRICTED':
                return self._restricted()
        links.sort(key=lambda link: link['serviceRepositoryLinkId'])
        if not links:
            status = {'state': 'MISSING', 'reasons': ['NO_EXPLICIT_REPOSITORY_LINK']} if source['state'] == 'AVAILABLE' else source
            return self._response({'serviceId': service_id}, [], status, status, limit, False, service)
        source = _aggregate([header, service['status']] + [link['status'] for link in links] + [self.snapshot.repositories[link['repositoryId']]['status'] for link in links])
        items = [dict(link, repository=self.snapshot.repositories[link['repositoryId']]) for link in links]
        (items, status, truncated) = self._limited(items, source, limit)
        return self._response({'serviceId': service_id}, items, status, source, limit, truncated, service)
