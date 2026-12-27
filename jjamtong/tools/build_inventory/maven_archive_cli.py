"""Show registration candidates from a locally approved Git TAR."""

from __future__ import annotations

import argparse
import json
import sys
from typing import NoReturn

from .maven_archive import discover_maven_archive


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse's default error text can include values passed by the caller.
        self.exit(2, "Invalid arguments. Use --help for the input options.\n")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["export"]:
        from .maven_archive_export import export_archive
        parser = _Parser(description="Export exact committed POMs without granting read access.", allow_abbrev=False)
        for field in ("repository", "revision", "entry-pom", "output"):
            parser.add_argument("--" + field, action="append")
        parser.add_argument("--allow-pom", action="append", help="repeat for each exact path, including entry")
        args = parser.parse_args(argv[1:])
        values = (args.repository, args.revision, args.entry_pom, args.output)
        if any(value and len(value) > 1 for value in values):
            parser.error("ambiguous selection")
        result = export_archive(*(value[0] if value else None for value in values), allowed=args.allow_pom)
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "OK" else 1
    parser = _Parser(description=__doc__, allow_abbrev=False, epilog="Use export --help for committed POM export.")
    parser.add_argument("--archive", required=True, help="local uncompressed Git TAR")
    parser.add_argument("--approval", help="separate current read approval JSON")
    args = parser.parse_args(argv)
    result = discover_maven_archive(args.archive, args.approval)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] in ("OK", "PARTIAL") else 1


if __name__ == "__main__":
    raise SystemExit(main())
