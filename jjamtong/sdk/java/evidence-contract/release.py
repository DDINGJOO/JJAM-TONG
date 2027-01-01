"""Describe or verify a fixed, offline Java SDK delivery in the current directory."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat
import sys


FORMAT = "jjamtong-sdk-v1"
JDKS = [17, 21]
FILES = ("evidence-contract.jar", "sdk_artifact_receipt.py")
SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class Rejected(Exception):
    def __init__(self, status, reason):
        self.result = {"status": status, "reason": reason}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Rejected("INVALID", "arguments")


def read(name, limit):
    # The operator supplies a stable, trusted directory. Never follow manifest paths.
    path = Path(name)
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise Rejected("INVALID", "file-type")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
    except OSError:
        raise Rejected("UNKNOWN", "file-unavailable") from None
    if not data or len(data) > limit:
        raise Rejected("INVALID", "file-size")
    return data


def digest(data):
    return hashlib.sha256(data).hexdigest()


def describe(release, revision):
    if not release or not revision:
        raise Rejected("UNKNOWN", "provenance-missing")
    if not isinstance(release, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+@-]{0,127}", release):
        raise Rejected("INVALID", "release-id")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", revision):
        raise Rejected("INVALID", "source-revision")
    return {"format": FORMAT, "releaseId": release, "revision": revision, "jdks": JDKS,
            "files": {name: digest(read(name, 16 * 1024 * 1024)) for name in FILES}}


def encode(record):
    return (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def verify(args):
    if not args.sha256 or not args.release_id:
        raise Rejected("UNKNOWN", "approval-missing")
    if not SHA256.fullmatch(args.sha256):
        raise Rejected("INVALID", "approval")
    if args.jdk not in ("17", "21"):
        raise Rejected("UNSUPPORTED", "jdk")
    raw = read("release.json", 4096)
    if digest(raw) != args.sha256.lower():
        raise Rejected("MISMATCH", "manifest")
    try:
        record = json.loads(raw.decode("ascii"))
    except (ValueError, RecursionError):
        raise Rejected("INVALID", "manifest") from None
    if not isinstance(record, dict):
        raise Rejected("INVALID", "manifest")
    if record.get("format") != FORMAT:
        raise Rejected("UNSUPPORTED", "format")
    if record.get("jdks") != JDKS:
        raise Rejected("UNSUPPORTED", "jdk-list")
    if record.get("releaseId") != args.release_id:
        raise Rejected("MISMATCH", "release-id")
    expected = describe(args.release_id, record.get("revision"))
    # Exact bytes also exclude duplicate keys, alternate number types and extra fields.
    if raw != encode(expected):
        raise Rejected("MISMATCH", "delivery")
    return dict(expected, status="MATCHED", manifestSha256=digest(raw), targetJdk=int(args.jdk))


def main():
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    make = commands.add_parser("describe", allow_abbrev=False)
    make.add_argument("--release-id")
    make.add_argument("--revision")
    check = commands.add_parser("verify", allow_abbrev=False)
    check.add_argument("--release-id")
    check.add_argument("--sha256")
    check.add_argument("--jdk")
    try:
        args = parser.parse_args()
        if args.command == "describe":
            sys.stdout.buffer.write(encode(describe(args.release_id, args.revision)))
        else:
            print(json.dumps(verify(args)))
    except Rejected as exc:
        print(json.dumps(exc.result), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
