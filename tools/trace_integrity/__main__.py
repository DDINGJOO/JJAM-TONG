"""Command line entry point for the bounded trace comparison."""
from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path

from .compare import (DEFAULT_MAX_BYTES, DEFAULT_MAX_LINE_BYTES, DEFAULT_MAX_SPANS,
                      DEFAULT_TIMEOUT_SECONDS, VERSION, VERSION_V2, _safe_limits,
                      _trace_selection, _unique_object, compare)

DESCRIPTOR_MAX_BYTES = 64 * 1024


def _same_file(left, right):
    return (left.st_dev, left.st_ino, left.st_size, left.st_mtime_ns) == (
        right.st_dev, right.st_ino, right.st_size, right.st_mtime_ns)


def _load_descriptor(path):
    """Read an operator descriptor without following links or opening special files."""
    try:
        initial = os.lstat(path)
        if stat.S_ISLNK(initial.st_mode) or not stat.S_ISREG(initial.st_mode) or initial.st_size > DESCRIPTOR_MAX_BYTES:
            raise ValueError("invalid descriptor file")
        fd = os.open(Path(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb", closefd=True) as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not _same_file(initial, opened):
                raise ValueError("invalid descriptor file")
            data = stream.read(DESCRIPTOR_MAX_BYTES + 1)
        final = os.lstat(path)
        if len(data) > DESCRIPTOR_MAX_BYTES or not _same_file(opened, final):
            raise ValueError("invalid descriptor file")
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (OSError, TypeError, UnicodeDecodeError, ValueError, json.JSONDecodeError):
        raise ValueError("invalid descriptor file") from None


def _invalid_descriptor_report(args):
    report = {"version": VERSION if args.trace_id is None else VERSION_V2, "result": "INVALID_COMPARISON",
            "limits": _safe_limits(args.max_bytes, args.max_line_bytes, args.max_spans, args.timeout_seconds),
            "reasons": ["INVALID_DESCRIPTOR_FILE"], "provenance": {}, "inputs": {}, "differences": {}}
    selection, _ = _trace_selection(args.trace_id) if args.trace_id is not None else (None, None)
    if selection is not None:
        report["selection"] = selection
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only logging-otlp capture comparison")
    parser.add_argument("--original", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--original-descriptor", required=True)
    parser.add_argument("--candidate-descriptor", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    parser.add_argument("--max-line-bytes", type=int, default=DEFAULT_MAX_LINE_BYTES)
    parser.add_argument("--max-spans", type=int, default=DEFAULT_MAX_SPANS)
    parser.add_argument("--timeout-seconds", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--trace-id", help="exact lowercase nonzero 32-hex trace ID for a v2 report")
    args = parser.parse_args(argv)
    try:
        original_descriptor = _load_descriptor(args.original_descriptor)
        candidate_descriptor = _load_descriptor(args.candidate_descriptor)
        report = compare(args.original, args.candidate, original_descriptor, candidate_descriptor,
                         max_bytes=args.max_bytes, max_line_bytes=args.max_line_bytes,
                         max_spans=args.max_spans, timeout_seconds=args.timeout_seconds,
                         trace_id=args.trace_id)
    except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError):
        report = _invalid_descriptor_report(args)
    payload = json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False).encode("utf-8") + b"\n"
    try:
        fd = os.open(Path(args.output), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
    except FileExistsError:
        parser.error("--output must name a new report file")
    return 0 if report["result"] == "MATCHED_INPUTS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
