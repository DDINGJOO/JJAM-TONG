"""CLI for bounded local OTLP/HTTP JSON log normalization and correlation."""
import argparse
import json
from pathlib import Path

from .normalize import MAX_RECORDS, correlate, read_export


MAX_SELECTION_BYTES = 16 * 1024


def _selection_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _read_selection(path, maximum=MAX_SELECTION_BYTES):
    """Read one caller-supplied selection without exposing its raw contents."""
    try:
        with Path(path).open("rb") as selection_file:
            payload = selection_file.read(maximum + 1)
    except OSError:
        return None, "INVALID_SELECTION_JSON"
    if len(payload) > maximum:
        return None, "SELECTION_BYTE_LIMIT"
    try:
        value = json.loads(payload.decode("utf-8"), object_pairs_hook=_selection_object,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError("non-finite JSON")))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, "INVALID_SELECTION_JSON"
    if not isinstance(value, dict):
        return None, "INVALID_SELECTION_JSON"
    return value, None


def _record_limit(value):
    message = f"record limit must be an integer from 1 to {MAX_RECORDS}"
    try:
        parsed = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(message) from None
    if not 1 <= parsed <= MAX_RECORDS:
        raise argparse.ArgumentTypeError(message)
    return parsed


def main():
    parser = argparse.ArgumentParser(description="Normalize one OTLP/HTTP JSON logs export without log payloads",
                                     allow_abbrev=False)
    parser.add_argument("input")
    parser.add_argument("--max-records", type=_record_limit)
    parser.add_argument("--tenant", help="externally assigned collection tenant provenance")
    parser.add_argument("--source", help="externally assigned collection source provenance")
    parser.add_argument("--selection", help="bounded caller-supplied correlation selection JSON object")
    args = parser.parse_args()
    if (args.tenant is None) != (args.source is None):
        parser.error("--tenant and --source must be supplied together")
    options = {} if args.max_records is None else {"max_records": args.max_records}
    if args.tenant is not None:
        options["collection_scope"] = {"tenant": args.tenant, "source": args.source}
    normalized = read_export(args.input, **options)
    if args.selection is None:
        result = normalized
    else:
        selection, reason = _read_selection(args.selection)
        correlation = (correlate(normalized["records"], selection) if reason is None
                       else {"status": "UNRESOLVED", "matches": [], "reasons": [reason]})
        result = {"normalization": normalized, "correlation": correlation}
    print(json.dumps(result, separators=(",", ":"), sort_keys=True))


if __name__ == "__main__":
    main()
