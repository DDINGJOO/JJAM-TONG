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
    parser = _SafeParser(epilog='Use register --help to publish an approved local source export.')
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
            provenance = link['provenance']
            version = provenance['version']
            if 'modulePath' in version and 'revision' in version:
                lines.append(f"module={version['modulePath']} revision={version['revision']} declaration={provenance['origin']}")
    return '\n'.join(lines) + '\n'

def _register(argv):
    from .catalog_registration import register

    parser = _SafeParser(description='Publish one locally approved source registration.', allow_abbrev=False)
    parser.add_argument('--directory', required=True, help='trusted private directory for all files')
    parser.add_argument('--approval', required=True, help='approval filename in that directory')
    parser.add_argument('--source-export', required=True, help='source export filename in that directory')
    parser.add_argument('--export-sha256', required=True, help='independently supplied whole-export digest')
    parser.add_argument('--tenant-id', required=True)
    parser.add_argument('--snapshot-id', required=True)
    parser.add_argument('--output', required=True, help='unused snapshot filename in that directory')
    result = register(**vars(parser.parse_args(argv)))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result['status'] == 'REGISTERED' else 2

def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ['register']:
        return _register(argv[1:])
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
