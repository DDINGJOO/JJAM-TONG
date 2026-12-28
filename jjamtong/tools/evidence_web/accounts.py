"""Manage named local users for a single tenant's HTTPS workspace."""
import argparse
import base64
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import warnings

from jjamtong.platform.evidence.contracts import identifier


_FORMAT = "jjamtong.local-users.pbkdf2-sha256-600000.v1"
_MAX_FILE = 256 * 1024
_NAME = re.compile(r"[a-z][a-z0-9._-]{0,63}")
_ROOT = Path(__file__).resolve().parents[3]


def _registry_path(path):
    path = Path(path)
    parent = path.parent.resolve(strict=True)
    if parent == _ROOT or _ROOT in parent.parents or path.name in {"", ".", ".."}:
        raise ValueError("Keep the user registry outside the project")
    info = parent.stat()
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise ValueError("Use a private directory owned by the current user (0700)")
    return parent / path.name


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate registry field")
    return result


def _load(path, tenant):
    # Never follow a replacement link or wait on a named pipe.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        return _read_registry(stream, tenant)


def _read_registry(stream, tenant):
    info = os.fstat(stream.fileno())
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError("Expected a private registry file (0600)")
    raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ValueError("User registry too large")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError:
        raise ValueError("Invalid registry nesting") from None
    if (not isinstance(document, dict) or set(document) != {"format", "tenant", "users"}
            or document["format"] != _FORMAT or document["tenant"] != tenant
            or not isinstance(document["users"], dict)):
        raise ValueError("Unexpected user registry format or tenant")
    for name, row in document["users"].items():
        if not _NAME.fullmatch(name):
            raise ValueError("Invalid account name")
        if row is None:  # Disabled accounts retain no password verifier.
            continue
        if (not isinstance(row, dict) or set(row) != {"salt", "verifier"}
                or not isinstance(row["salt"], str) or not re.fullmatch("[0-9a-f]{32}", row["salt"])
                or not isinstance(row["verifier"], str) or not re.fullmatch("[0-9a-f]{64}", row["verifier"])):
            raise ValueError("Invalid account record")
    return document["users"]


def _derive(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 600_000)


class Accounts:
    """Validate on startup and read one atomic registry snapshot per request."""

    def __init__(self, path, tenant):
        self.path = _registry_path(path)
        self.tenant = identifier(tenant)
        self._snapshot()

    def _snapshot(self):
        return _load(_registry_path(self.path), self.tenant)

    def authenticate(self, authorization_header):
        if not isinstance(authorization_header, str) or len(authorization_header) > 2048:
            return None
        scheme, _, encoded = authorization_header.partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            credentials = base64.b64decode(encoded, validate=True).decode("utf-8")
            name, separator, password = credentials.partition(":")
            if not separator or not _NAME.fullmatch(name):
                return None
            row = self._snapshot().get(name)
            # Use the same derivation for a validly formed unknown or disabled name.
            salt = bytes.fromhex(row["salt"]) if row else bytes(16)
            expected = bytes.fromhex(row["verifier"]) if row else bytes(32)
            matches = hmac.compare_digest(_derive(password, salt), expected)
            return name if matches and row else None
        except (ValueError, OSError, RuntimeError):
            return None


def _change(path, tenant, username, row):
    import fcntl

    path = _registry_path(path)
    identifier(tenant)
    if not isinstance(username, str) or not _NAME.fullmatch(username):
        raise ValueError("Invalid account name")
    # Serialize concurrent local editors across the entire read/replace operation.
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            users = _load(path, tenant)
        except FileNotFoundError:
            users = {}
        if row is None and username not in users:
            raise ValueError("No such local account")
        users[username] = row
        data = json.dumps({"format": _FORMAT, "tenant": tenant, "users": users}).encode("ascii")
        if len(data) > _MAX_FILE:
            raise ValueError("User registry too large")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
            try:
                os.fchmod(temporary.fileno(), 0o600)
                temporary.write(data)
                temporary.flush()
                os.fsync(temporary.fileno())
                os.replace(temporary.name, path)
            except BaseException:
                Path(temporary.name).unlink(missing_ok=True)
                raise
    finally:
        os.close(directory)


def set_password(path, tenant, username, password):
    """Create, rotate or re-enable one account with a newly salted verifier."""
    if (not isinstance(password, str) or len(password) < 15 or len(password.encode()) > 1024
            or re.search(r"[\x00-\x1f\x7f]", password)):
        raise ValueError("Expected at least 15 characters, up to 1024 UTF-8 bytes, without control characters")
    salt = secrets.token_bytes(16)
    _change(path, tenant, username, {"salt": salt.hex(), "verifier": _derive(password, salt).hex()})


def disable(path, tenant, username):
    _change(path, tenant, username, None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="Registry file in a private directory outside the project")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--user", required=True, help="Lowercase account name, 1 to 64 characters")
    parser.add_argument("--disable", action="store_true", help="Disable this account and remove its verifier")
    args = parser.parse_args()
    try:
        if args.disable:
            disable(args.path, args.tenant, args.user)
            return
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("New password (at least 15 characters): ")
            if password != getpass.getpass("Confirm password: "):
                parser.error("Passwords do not match")
        set_password(args.path, args.tenant, args.user, password)
    except (ValueError, OSError, EOFError, RuntimeError, getpass.GetPassWarning):
        parser.error("Could not update the account. Check the terminal, directory, tenant and user settings.")


if __name__ == "__main__":
    main()
