"""Import one bounded SBOM JSON document as local evidence."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from .importer import _parse_json, import_file


def _write_atomic(path: Path, value: dict) -> None:
    payload = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output")
    parser.add_argument("--binding-json", help="caller-declared artifact/build binding JSON object")
    parser.add_argument("--artifact-file", help="local bytes to compare only with declared artifactSha256")
    args = parser.parse_args(argv)
    try:
        binding = _parse_json(args.binding_json) if args.binding_json else None
        result = import_file(args.input, declared_binding=binding, artifact_path=args.artifact_file)
        if args.output:
            _write_atomic(Path(args.output), result)
        else:
            print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (ValueError, OSError, NotImplementedError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": "ERROR", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
