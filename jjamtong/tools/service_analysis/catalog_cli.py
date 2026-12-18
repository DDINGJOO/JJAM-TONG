"""Bounded local CLI for a pinned service/repository catalog snapshot."""
from __future__ import annotations
import argparse
import json
import sys
from .catalog import CatalogSnapshot, ServiceRepositoryReader, _MAX_BYTES

class _SafeParser(argparse.ArgumentParser):

    def error(self, _message):
        self.exit(2, 'catalog input rejected\n')

def _args(argv=None):
    parser = _SafeParser()
    parser.add_argument('snapshot')
    parser.add_argument('--snapshot-id', required=True)
    parser.add_argument('--sha256', required=True)
    parser.add_argument('--tenant-id', required=True)
    parser.add_argument('--service-id')
    parser.add_argument('--limit', type=int, default=25)
    parser.add_argument('--format', choices=('json', 'text'), default='json')
    return parser.parse_args(argv)

def _read(path):
    try:
        with open(path, 'rb') as handle:
            value = handle.read(_MAX_BYTES + 1)
    except OSError as error:
        raise ValueError('CATALOG_READ_FAILED') from error
    if len(value) > _MAX_BYTES:
        raise ValueError('INVALID_CATALOG_BYTES')
    return value

def _text(result):
    status = result['status']
    if status['state'] == 'AUTHORIZATION_RESTRICTED':
        return 'AUTHORIZATION_RESTRICTED CATALOG_SCOPE_RESTRICTED\n'
    snapshot = result['snapshot']
    lines = [f"snapshot={snapshot['snapshotId']} tenant={snapshot['tenantId']}", f"status={status['state']} reasons={','.join(status['reasons']) or '-'}", f"limit={result['limits']['limit']} truncated={str(result['truncated']).lower()}"]
    service = result.get('service')
    if service is not None:
        lines.append(f"selected service {service['serviceId']} {service['displayName']} state={service['status']['state']}")
    for item in result['items']:
        if 'repository' not in item:
            lines.append(f"service {item['serviceId']} {item['displayName']} state={item['status']['state']}")
        else:
            (link, repository) = (item, item['repository'])
            lines.append(f"repository {repository['repositoryId']} {repository['displayName']} link={link['serviceRepositoryLinkId']} role={link['role']} path={link['pathScope']} trust={link['trust']} linkState={link['status']['state']} repositoryState={repository['status']['state']}")
    return '\n'.join(lines) + '\n'

def main(argv=None):
    try:
        args = _args(argv)
        snapshot = CatalogSnapshot(_read(args.snapshot), args.snapshot_id, args.sha256, args.tenant_id)
        reader = ServiceRepositoryReader(snapshot)
        result = reader.repositories_for_service(args.service_id, args.limit) if args.service_id is not None else reader.services(args.limit)
    except (ValueError, OSError):
        sys.stderr.write('catalog input rejected\n')
        return 2
    sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + '\n' if args.format == 'json' else _text(result))
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
