"""Package a committed POM TAR for local service registration."""
import json

from jjamtong.tools.service_analysis.catalog_cli import _SafeParser
from jjamtong.tools.service_analysis.catalog_registration import prepare_export


def main(argv=None):
    parser = _SafeParser(description=__doc__, allow_abbrev=False)
    for field in ('directory', 'archive', 'archive-sha256', 'source-ref', 'repository-id',
                  'revision', 'entry-module-path', 'output'):
        parser.add_argument('--' + field, required=True)
    parser.add_argument('--module-path', dest='module_paths', required=True, action='append',
                        help='repeat for each selected module, including the entry module')
    result = prepare_export(**vars(parser.parse_args(argv)))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result['status'] == 'OK' else 2


if __name__ == '__main__':
    raise SystemExit(main())
