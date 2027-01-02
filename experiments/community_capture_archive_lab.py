"""Verify one archived segment from an isolated synthetic capture on POSIX.

Replay archive approval from a collector checkpoint with
    python3 -B -m unittest -v experiments.test_community_capture_continuity

Pass separate, existing capture and archive roots and a lowercase SHA-256
approved from the original capture. The checkpoint supplies the pre-commit
SHA-256 and confirmed byte count. Use caller-owned temporary roots on a
filesystem that supports hard links. The experiment verifies bytes at
publication time.
"""

from contextlib import ExitStack, contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4

from experiments.community_capture import _saved_ingest_proof


_STATE_NAME = "capture-state.json"
_STATE_SCHEMA = "jjamtong.local-log-capture.v1"
_CHUNK_BYTES = 64 * 1024


class ArchiveError(ValueError):
    """A rejected archive attempt with a machine-readable reason in its message."""


@contextmanager
def _directory(root, parts=(), *, create=False):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        fd = os.open(root, flags)
        stack.callback(os.close, fd)
        for part in parts:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            fd = os.open(part, flags, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


@contextmanager
def _regular_file(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ArchiveError("UNSAFE_PATH")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def _identity(info):
    return (*_stamp(info), info.st_ctime_ns)


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ArchiveError("CAPTURE_STATE_INVALID")
    return result


def _confirmed_stamp(capture_fd, module, segment_path):
    try:
        with _regular_file(capture_fd, _STATE_NAME) as stream:
            state_identity = _identity(os.fstat(stream.fileno()))
            try:
                state = json.load(stream, object_pairs_hook=_unique_object)
            except (ValueError, RecursionError) as exc:
                raise ArchiveError("CAPTURE_STATE_INVALID") from exc
    except FileNotFoundError as exc:
        raise ArchiveError("CAPTURE_STATE_UNAVAILABLE") from exc

    if (not isinstance(state, dict) or state.get("schema") != _STATE_SCHEMA
            or not isinstance(state.get("modules"), dict)):
        raise ArchiveError("CAPTURE_STATE_INVALID")
    record = state["modules"].get(module)
    segments = record.get("segments") if isinstance(record, dict) else None
    if not isinstance(segments, list) or any(not isinstance(item, dict) for item in segments):
        raise ArchiveError("SEGMENT_NOT_CONFIRMED")
    matches = [item for item in segments if item.get("path") == segment_path]
    if len(matches) != 1:
        raise ArchiveError("SEGMENT_NOT_CONFIRMED")
    segment = matches[0]
    pending = segment.get("pendingSpans")
    stamp = segment.get("acknowledgedStat")
    proof = _saved_ingest_proof(segment)
    if (segment.get("confirmed") is not True or segment.get("acknowledged") is not True
            or type(pending) is not int or pending != 0
            or segment.get("appendPending", False) is not False or "backlog" in segment
            or not isinstance(stamp, list) or len(stamp) != 5
            or any(type(value) is not int for value in stamp)
            or proof is None or proof[0][:3] != stamp[:3]):
        raise ArchiveError("SEGMENT_NOT_CONFIRMED")
    return tuple(stamp), proof[1], state_identity


def _measure(stream, limit, overflow, copy=None):
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = stream.read(min(_CHUNK_BYTES, limit - size + 1))
        if not chunk:
            return digest.hexdigest(), size
        size += len(chunk)
        if size > limit:
            raise ArchiveError(overflow)
        digest.update(chunk)
        if copy is not None:
            copy.write(chunk)


def _current_identity(directory, name):
    try:
        return _identity(os.stat(name, dir_fd=directory, follow_symlinks=False))
    except FileNotFoundError:
        return None


@contextmanager
def _verified_temporary(archive_fd, source, expected):
    temporary = f".pending-{uuid4().hex}"
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
                 0o600, dir_fd=archive_fd)
    try:
        with os.fdopen(fd, "w+b") as copy:
            observed = _measure(source, expected[1], "SOURCE_CHANGED", copy)
            if observed != expected:
                raise ArchiveError("SOURCE_CHANGED")
            copy.flush()
            os.fsync(copy.fileno())
            copy.seek(0)
            copy_identity = _identity(os.fstat(copy.fileno()))
            verified = _measure(copy, expected[1], "ARCHIVE_VERIFICATION_FAILED")
            if verified != observed:
                raise ArchiveError("ARCHIVE_VERIFICATION_FAILED")
        yield temporary, copy_identity, observed, verified
    finally:
        os.unlink(temporary, dir_fd=archive_fd)


def _copy_segment(capture, archive, parts, module, expected_sha256, max_bytes):
    parents, name = parts[:-1], parts[-1]
    relative_path = "/".join(parts)
    with ExitStack() as stack:
        capture_fd = stack.enter_context(_directory(capture))
        stamp, original_sha256, state_identity = _confirmed_stamp(capture_fd, module, relative_path)
        if expected_sha256 != original_sha256:
            raise ArchiveError("SOURCE_CHANGED")
        expected_bytes = stamp[2]
        if expected_bytes > max_bytes:
            raise ArchiveError("ARCHIVE_LIMIT_EXCEEDED")
        source_fd = stack.enter_context(_directory(capture, parents)) if parents else capture_fd
        source = stack.enter_context(_regular_file(source_fd, name))
        source_stat = os.fstat(source.fileno())
        source_identity = _identity(source_stat)
        if source_identity[:2] == state_identity[:2]:
            raise ArchiveError("UNSAFE_PATH")
        if source_identity != stamp:
            raise ArchiveError("SOURCE_CHANGED")

        archive_fd = stack.enter_context(_directory(archive))
        temporary, copy_identity, observed, verified = stack.enter_context(
            _verified_temporary(archive_fd, source, (original_sha256, expected_bytes)))

        with _directory(archive, parents, create=True) as destination_fd:
            with _directory(capture, parents) as current_source_fd:
                if _current_identity(current_source_fd, name) != source_identity:
                    raise ArchiveError("SOURCE_CHANGED")
            if _current_identity(capture_fd, _STATE_NAME) != state_identity:
                raise ArchiveError("CAPTURE_STATE_CHANGED")
            if _current_identity(archive_fd, temporary) != copy_identity:
                raise ArchiveError("ARCHIVE_VERIFICATION_FAILED")
            # Publish the verified copy atomically without replacing a destination.
            try:
                os.link(temporary, name, src_dir_fd=archive_fd, dst_dir_fd=destination_fd,
                        follow_symlinks=False)
            except FileExistsError as exc:
                raise ArchiveError("ARCHIVE_EXISTS") from exc

    return {"status": "VERIFIED", "path": relative_path,
            "sourceSha256": observed[0], "sourceBytes": observed[1],
            "archiveSha256": verified[0], "archiveBytes": verified[1]}


def archive_segment(capture_root, archive_root, *, module, segment_path, expected_sha256, max_bytes):
    """Publish a verified copy at the same relative path or raise ArchiveError."""
    if type(max_bytes) is not int or max_bytes < 1:
        raise ArchiveError("ARCHIVE_LIMIT_INVALID")
    if not isinstance(expected_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ArchiveError("EXPECTED_SHA256_INVALID")
    if not isinstance(module, str) or not module:
        raise ArchiveError("SEGMENT_NOT_CONFIRMED")
    if not isinstance(segment_path, str) or "\0" in segment_path or segment_path == _STATE_NAME:
        raise ArchiveError("UNSAFE_PATH")
    parts = segment_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ArchiveError("UNSAFE_PATH")
    if os.name != "posix":
        raise ArchiveError("UNSUPPORTED_FILESYSTEM")
    try:
        capture, archive = Path(capture_root), Path(archive_root)
        if capture.is_symlink() or archive.is_symlink():
            raise ArchiveError("UNSAFE_PATH")
        try:
            capture, archive = capture.resolve(strict=True), archive.resolve(strict=True)
        except RuntimeError as exc:  # pathlib reports symlink loops this way on Python 3.9.
            raise ArchiveError("UNSAFE_PATH") from exc
        if (any(capture.samefile(path) for path in (archive, *archive.parents))
                or any(archive.samefile(path) for path in capture.parents)):
            raise ArchiveError("ROOTS_OVERLAP")
        return _copy_segment(capture, archive, parts, module, expected_sha256, max_bytes)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise ArchiveError("UNSAFE_PATH") from exc
        raise ArchiveError("ARCHIVE_IO_ERROR") from exc
