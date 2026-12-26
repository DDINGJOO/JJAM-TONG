"""Show registration candidates from a locally approved Git TAR."""

from __future__ import annotations

import argparse
import json
from typing import NoReturn

from .maven_archive import discover_maven_archive


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse's default error text can include values passed by the caller.
        self.exit(2, "Invalid arguments. Use --help for the input options.\n")


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", required=True, help="local uncompressed Git TAR")
    parser.add_argument("--approval", help="separate current read approval JSON")
    args = parser.parse_args(argv)
    result = discover_maven_archive(args.archive, args.approval)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in ("OK", "PARTIAL") else 1


if __name__ == "__main__":
    raise SystemExit(main())
