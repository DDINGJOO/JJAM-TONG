"""Publish an approved source-only v2 workspace at a new local pointer name."""
import argparse
from contextlib import contextmanager, suppress
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys

from .live import MAX_POINTER_BYTES, SCHEMA_V2, _Capture, _name, _pointer_bytes, _pointer_value, _v2_workspace


_SUPPORTS_PUBLICATION = (
    os.name == "posix"
    and all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
    and {os.open, os.link, os.unlink} <= os.supports_dir_fd
)


@contextmanager
def _directory(start, parts):
    search = getattr(os, "O_SEARCH", getattr(os, "O_PATH", os.O_RDONLY))
    flags = search | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags) if start is None else os.dup(start)
    try:
        for part in parts:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _publication_directory(base):
    parts = base.parts[1:]
    if sys.platform == "darwin" and parts and parts[0] in ("tmp", "var"):
        # Match the workspace reader's macOS system aliases without following custom links.
        parts = ("private", *parts)
    return _directory(None, parts)


def _read(directory, name, limit, *, absolute_path=None):
    *parents, leaf = name.split("/")
    with _directory(directory, parents) as parent:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(leaf, flags, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                raise ValueError("Expected a bounded regular file")
            if absolute_path is not None and not os.path.samestat(info, absolute_path.lstat()):
                raise ValueError("Workspace reader path differs from captured file")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise ValueError("File exceeds byte budget")
            return raw
        finally:
            os.close(fd)


def _check_existing(directory, name, raw):
    try:
        existing = _read(directory, name, MAX_POINTER_BYTES)
    except FileNotFoundError:
        return False
    if existing != raw:
        raise FileExistsError
    return True


def _publish(directory, name, raw):
    if _check_existing(directory, name, raw):
        return
    temporary = ".workspace-restore-" + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # Reopening by name checks the read permissions of the inode to be linked.
        if _read(directory, temporary, MAX_POINTER_BYTES) != raw:
            raise ValueError("Staged recovery pointer differs from expected bytes")
        try:
            # Link the complete file into an unused name without replacing a concurrent writer.
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        except FileExistsError:
            if not _check_existing(directory, name, raw):
                raise
    finally:
        # Cleanup is best effort. It must not mask a failure or remove the destination.
        with suppress(OSError):
            os.unlink(temporary, dir_fd=directory)


def _result(status, reason):
    return {"status": status, "reason": reason}


def _restore(directory, base, approved, expected_sha256, destination):
    def read_file(name, limit):
        # Validate the absolute lookup used by the server, but read via the confined FD.
        return _read(directory, name, limit, absolute_path=base / name)

    try:
        approved_bytes = _read(directory, approved, MAX_POINTER_BYTES)
    except (OSError, ValueError):
        return _result("FAILED", "APPROVED_POINTER_UNREADABLE")
    digest = hashlib.sha256(approved_bytes).hexdigest()
    if digest != expected_sha256:
        return _result("FAILED", "APPROVAL_DIGEST_MISMATCH")
    try:
        value = _pointer_value(approved_bytes)
    except (ValueError, TypeError):
        return _result("FAILED", "INVALID_APPROVED_POINTER")
    if value["schema"] != SCHEMA_V2 or value["runtime"] is not None or value["evidenceInputs"] is not None:
        return _result("UNSUPPORTED", "SOURCE_ONLY_V2_REQUIRED")
    try:
        _v2_workspace(base, value, capture=_Capture(base, read_file=read_file))
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return _result("FAILED", "DECLARED_INPUT_REJECTED")

    if any(entry is not None and entry["path"] == destination for entry in (value["current"], value["baseline"])):
        return _result("FAILED", "DESTINATION_CONFLICT")
    source_generation = value["generation"]
    generation = "restore-" + digest
    if generation == source_generation:
        generation = "restored-" + digest
    try:
        destination_path = base / destination
        # The server opens the full path. An FD-relative link could succeed even
        # if the OS rejects that lookup. A missing destination is expected.
        with suppress(FileNotFoundError):
            destination_path.lstat()
        raw = _pointer_bytes(dict(value, generation=generation))
        _publish(directory, destination, raw)
        # Recheck the reader's path at this point, including idempotent retries.
        with _publication_directory(base) as reopened:
            if not os.path.samestat(os.fstat(directory), os.fstat(reopened)):
                raise ValueError("Publication directory changed")
            if _read(reopened, destination, MAX_POINTER_BYTES, absolute_path=destination_path) != raw:
                raise ValueError("Published recovery pointer differs from expected bytes")
    except FileExistsError:
        return _result("FAILED", "DESTINATION_CONFLICT")
    except (OSError, ValueError):
        return _result("FAILED", "PUBLICATION_FAILED")
    return {"status": "RESTORED", "sourceGeneration": source_generation,
            "recoveryGeneration": generation, "approvedPointerSha256": digest,
            "inputSha256": {key: value[key]["sha256"] if value[key] is not None else None
                            for key in ("current", "baseline")}}


def restore_workspace(publication_dir=None, approved_pointer=None, approved_sha256=None, destination=None):
    """Validate explicitly named inputs and publish a deterministic, no-clobber v2 pointer."""
    if None in (publication_dir, approved_pointer, approved_sha256, destination):
        return _result("UNKNOWN", "RECOVERY_SELECTION_REQUIRED")
    try:
        base = Path(publication_dir).absolute()
        approved = _name(approved_pointer)
        destination = _name(destination)
        if (not os.fspath(publication_dir) or base.anchor != "/" or ".." in base.parts
                or "/" in destination or approved == destination
                or not isinstance(approved_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", approved_sha256)):
            raise ValueError("Invalid recovery selection")
    except (TypeError, ValueError):
        return _result("FAILED", "INVALID_RECOVERY_SELECTION")
    if not _SUPPORTS_PUBLICATION:
        return _result("UNSUPPORTED", "LOCAL_PUBLICATION_REQUIRED")
    try:
        with _publication_directory(base) as directory:
            return _restore(directory, base, approved, approved_sha256, destination)
    except (OSError, ValueError):
        return _result("FAILED", "PUBLICATION_DIRECTORY_UNAVAILABLE")


class _Parser(argparse.ArgumentParser):
    def error(self, _message):
        # argparse's default diagnostics echo supplied filenames and values.
        _emit(_result("FAILED", "INVALID_ARGUMENTS"))
        raise SystemExit(2)


def _emit(result):
    try:
        print(json.dumps(result, sort_keys=True), flush=True)
    except OSError:
        # The pointer may already be committed. Prevent a second flush at exit.
        with suppress(OSError):
            sys.stdout.close()
        return False
    return True


def main():
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--publication-dir", help="existing local publication directory under your control")
    parser.add_argument("--approved-pointer", help="saved pointer name relative to the publication directory")
    parser.add_argument("--approved-sha256", help="separately approved SHA-256 of the saved pointer bytes")
    parser.add_argument("--destination", help="new pointer filename directly in the publication directory")
    args = parser.parse_args()
    try:
        result = restore_workspace(args.publication_dir, args.approved_pointer, args.approved_sha256, args.destination)
        return 0 if _emit(result) and result["status"] == "RESTORED" else 1
    except KeyboardInterrupt:
        # An interrupt can arrive immediately after linking the complete file.
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
