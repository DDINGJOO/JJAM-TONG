"""Discover declared Maven modules from an independently approved Git TAR."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Container
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import PurePosixPath
import re
import stat
import tarfile
from typing import Any, Union

from .discovery import MavenDescriptorUnavailable, discover_maven
from .inventory import _json_no_duplicates, canonical_path


APPROVAL_SCHEMA = "jjamtong.maven-archive-read.v1"
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
MAX_APPROVAL_BYTES = 1024 * 1024
_MAX_PAX_BYTES = 64 * 1024
_COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_OPAQUE_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_BLOCK = tarfile.BLOCKSIZE
_END = bytes(_BLOCK)
_TAR_END_SIZE = 2 * _BLOCK
_PAX_TYPES = (tarfile.XGLTYPE, tarfile.XHDTYPE)
_UNSUPPORTED_ARCHIVE_PREFIXES = (
    b"\x1f\x8b\x08", b"\xfd7zXZ\x00", b"\x28\xb5\x2f\xfd",  # gzip, xz, zstd
    b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08",  # ZIP
)
_LocalPath = Union[str, os.PathLike[str]]


class _LimitExceeded(Exception):
    pass


class _UnsupportedArchiveFormat(Exception):
    pass


class _ArchiveMismatch(Exception):
    """Validated archive metadata contradicts the read approval."""


@dataclass(frozen=True)
class _ExportScope:
    revision: str
    allowed: frozenset[str]


@dataclass(frozen=True)
class _Approval:
    tenant: str
    source_ref: str
    revision: str
    digest: str
    entry: str
    allowed: frozenset[str]

    @classmethod
    def parse(cls, body: dict[str, Any]) -> _Approval:
        fields = {"schema", "readAccess", "tenant", "sourceRef", "revision", "archiveSha256",
                  "entryPom", "allowedPoms"}
        if set(body) != fields:
            raise ValueError("approval fields")
        tenant = _match(_OPAQUE_REF, body["tenant"])
        source_ref = _match(_OPAQUE_REF, body["sourceRef"])
        revision = _match(_COMMIT, body["revision"])
        digest = _match(_DIGEST, body["archiveSha256"])
        entry = _pom_path(body["entryPom"])
        paths = body["allowedPoms"]
        if not isinstance(paths, list):
            raise ValueError("approved POMs")
        allowed = frozenset(_pom_path(path) for path in paths)
        if entry not in allowed or len(paths) != len(allowed):
            raise ValueError("approved POM scope")
        return cls(tenant, source_ref, revision, digest, entry, allowed)


def _match(pattern: re.Pattern[str], value: Any) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise ValueError("invalid token")
    return value


def _safe_path(name: str) -> str:
    path = canonical_path(name)
    if re.match(r"[A-Za-z]:", path) or any(ord(char) < 32 or ord(char) == 127 for char in path):
        raise ValueError("unsafe archive path")
    return path


def _pom_path(name: Any) -> str:
    path = _safe_path(name)
    if PurePosixPath(path).name != "pom.xml":
        raise ValueError("unsupported POM path")
    return path


def _parse_posix_header(block: bytes) -> tarfile.TarInfo:
    if block[257:265] != tarfile.POSIX_MAGIC:
        raise tarfile.HeaderError("non-POSIX header")
    member = tarfile.TarInfo.frombuf(block, "utf-8", "surrogateescape")
    if member.size < 0:
        raise tarfile.HeaderError("invalid TAR size")
    return member


def _check_archive_format(header: bytes, archive_size: int) -> tarfile.TarInfo | None:
    """Check the format and TAR layout constraints visible from the first block."""
    # Foreign format metadata can contain a complete, checksummed POSIX header layout.
    if header.startswith(_UNSUPPORTED_ARCHIVE_PREFIXES):
        raise _UnsupportedArchiveFormat
    member = None
    if header != _END:
        if header[257:265] != tarfile.POSIX_MAGIC:
            raise _UnsupportedArchiveFormat
        # The bzip2 block signature is printable and can be part of a TAR name.
        member = _parse_posix_header(header)
        _tar_member_end(member, _BLOCK, archive_size)
    if archive_size < _TAR_END_SIZE or archive_size % _BLOCK:
        raise tarfile.HeaderError("invalid TAR length")
    return member


def _tar_member_end(member: tarfile.TarInfo, start: int, archive_size: int) -> int:
    if member.type in _PAX_TYPES and not member.size:
        raise tarfile.HeaderError("invalid PAX size")
    following = start + (member.size + _BLOCK - 1) // _BLOCK * _BLOCK
    # A local PAX header applies to the next entry and needs space for its header.
    minimum_tail = _TAR_END_SIZE + (_BLOCK if member.type == tarfile.XHDTYPE else 0)
    if following + minimum_tail > archive_size:
        raise tarfile.HeaderError("invalid TAR size")
    return following


def _read_local(path: _LocalPath, maximum: int, *, archive: bool = False) -> tuple[bytes, int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise OSError("regular input file required")
        oversized = before.st_size > maximum
        if oversized and (not archive or maximum < _BLOCK):
            raise _LimitExceeded
        length = _BLOCK if oversized else before.st_size
        # Use a single unbuffered header read when the body is over budget.
        raw = os.read(stream.fileno(), length) if oversized else stream.read(length)
        after = os.fstat(stream.fileno())
        if (len(raw), after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
            length, before.st_size, before.st_mtime_ns, before.st_ctime_ns,
        ):
            raise OSError("input changed during read")
        return raw, before.st_size


def _tar_header(raw: bytes, offset: int) -> tuple[tarfile.TarInfo, int, int]:
    member = _parse_posix_header(raw[offset:offset + _BLOCK])
    start = offset + _BLOCK
    return member, start, _tar_member_end(member, start, len(raw))


def _pax_fields(raw: bytes, start: int, size: int, allowed: set[bytes]) -> dict[bytes, bytes]:
    """Read the length-prefixed PAX metadata used by Git's TAR writer."""
    data = raw[start:start + size]
    fields: dict[bytes, bytes] = {}
    offset = 0
    while offset < size:
        space = data.find(b" ", offset, offset + 8)
        length = data[offset:space] if space >= 0 else b""
        if not length.isdigit():
            raise ValueError("invalid PAX length")
        end = offset + int(length)
        if not space + 1 < end <= size or data[end - 1:end] != b"\n":
            raise ValueError("invalid PAX record")
        key, separator, value = data[space + 1:end - 1].partition(b"=")
        if not separator or key not in allowed or key in fields:
            raise ValueError("unsupported or duplicate PAX field")
        fields[key] = value
        offset = end
    return fields


def _check_tar_end(raw: bytes, offset: int) -> None:
    if len(raw) - offset < _TAR_END_SIZE or raw[offset:].strip(b"\x00"):
        raise ValueError("invalid TAR end")


def _has_descendants(names: list[str], path: str) -> bool:
    prefix = path + "/"
    index = bisect_left(names, prefix)
    return index < len(names) and names[index].startswith(prefix)


def _tree_names(seen: set[str], directories: set[str]) -> list[str]:
    """Index canonical member names without storing every implied directory."""
    names = sorted(seen)
    for path in names:
        if path not in directories and _has_descendants(names, path):
            raise ValueError("regular TAR entry is also a parent directory")
    return names


def _check_entry_header(member: tarfile.TarInfo) -> None:
    if member.type not in {tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE} or member.linkname:
        raise ValueError("unsupported TAR entry")
    if member.isdir() and member.size:
        raise ValueError("directory payload")


def _checked_entry_path(
    member: tarfile.TarInfo, approval: Union[_Approval, _ExportScope], *,
    extended_path: str | None = None, seen: Container[str] = (),
) -> str:
    name = extended_path if extended_path is not None else member.name
    directory = member.isdir()
    if directory:
        name = name.removesuffix("/")
    name = _safe_path(name)
    if name in seen:
        raise ValueError("duplicate TAR entry")
    if not directory and PurePosixPath(name).name == "pom.xml" and name not in approval.allowed:
        raise _ArchiveMismatch("POM_OUTSIDE_APPROVAL")
    return name


def _scan_archive(
    raw: bytes, approval: Union[_Approval, _ExportScope],
) -> tuple[str | None, dict[str, tuple[int, int]], set[str], list[str]]:
    """Verify archive metadata and collect approved POM offsets and directory paths."""
    offset = 0
    revision = None
    seen: set[str] = set()
    poms: dict[str, tuple[int, int]] = {}
    directories: set[str] = set()
    while raw[offset:offset + _BLOCK] != _END:
        first = offset == 0
        member, start, offset = _tar_header(raw, offset)
        global_header = first and member.type == tarfile.XGLTYPE
        path_header = member.type == tarfile.XHDTYPE
        pax_start, pax_size = start, member.size
        if path_header:
            # A local PAX record needs a valid target header at the next block.
            member, start, offset = _tar_header(raw, offset)
        if not global_header:
            _check_entry_header(member)
        if (global_header or path_header) and pax_size > _MAX_PAX_BYTES:
            _tree_names(seen, directories)
            raise _LimitExceeded
        if global_header:
            fields = _pax_fields(raw, pax_start, pax_size, {b"comment", b"mtime"})
            comment = fields.get(b"comment", b"").decode("ascii", errors="replace")
            if _COMMIT.fullmatch(comment):
                if comment != approval.revision:
                    raise _ArchiveMismatch("COMMIT_MISMATCH")
                revision = comment
            continue
        extended_path = None
        if path_header:
            fields = _pax_fields(raw, pax_start, pax_size, {b"path"})
            extended_path = fields[b"path"].decode("utf-8")
        name = _checked_entry_path(member, approval, extended_path=extended_path, seen=seen)
        seen.add(name)
        if member.isdir():
            directories.add(name)
        elif name in approval.allowed:
            poms[name] = start, member.size
    _check_tar_end(raw, offset)
    return revision, poms, directories, _tree_names(seen, directories)


def _source(declared_by: str | None) -> dict[str, str]:
    if declared_by is None:
        return {"kind": "read-approval"}
    return {"kind": "pom-module", "pomPath": declared_by}


def _discover(
    raw: bytes, poms: dict[str, tuple[int, int]], directories: set[str], names: list[str],
    approval: _Approval,
) -> dict[str, Any]:
    def read_pom(path: str, maximum: int) -> bytes:
        if path not in approval.allowed:
            raise MavenDescriptorUnavailable("module descriptor outside approval")
        if path not in poms:
            raise FileNotFoundError
        offset, size = poms[path]
        if size > maximum:
            raise MavenDescriptorUnavailable("descriptor byte limit reached")
        return raw[offset:offset + size]

    def resolve_pom_reference(target: str, directory_pom: str) -> str | None:
        if target in directories or _has_descendants(names, target):
            return directory_pom
        if target in poms:
            return target
        # A selective export may omit the target itself. Approval can identify
        # which missing descriptor is in scope without establishing entry type.
        if directory_pom in approval.allowed:
            return None if target in approval.allowed else directory_pom
        return target

    declared = discover_maven(entry=approval.entry, read_descriptor=read_pom,
                              resolve_pom_reference=resolve_pom_reference)
    provenance = {
        "kind": "git-archive", "tenant": approval.tenant, "sourceRef": approval.source_ref,
        "revision": approval.revision, "archiveSha256": approval.digest, "entryPom": approval.entry,
    }
    invalid = declared["status"] == "INVALID"
    gaps = []
    reported_missing = set()
    for gap in declared["gaps"]:
        reason = "invalid Maven descriptor" if invalid else gap["reason"]
        item = {
            "source": _source(gap["declaredBy"]),
            "reason": reason,
        }
        if gap["path"] in approval.allowed and reason not in (
            "module property expression is unresolved", "module path escapes root or is invalid",
        ):
            item["pomPath"] = gap["path"]
        if reason in ("descriptor missing", "declared module descriptor missing"):
            reported_missing.add(gap["path"])
        gaps.append(item)
    if not invalid:
        for path in sorted(approval.allowed.difference(poms, reported_missing)):
            gaps.append({"source": _source(None), "reason": "approved POM missing from archive",
                         "pomPath": path})
    return {
        "status": "INVALID" if invalid else ("PARTIAL" if gaps else "OK"),
        "mode": declared["mode"],
        "provenance": provenance,
        "candidates": [
            {
                "pomPath": item["descriptorPath"],
                "modulePath": str(PurePosixPath(item["descriptorPath"]).parent),
                "pomSha256": item["descriptorSha256"],
                "revision": approval.revision,
                "declaration": _source(item["declaredBy"]),
                "registrationStatus": "REGISTRATION_PENDING",
            }
            for item in declared["candidates"] if "descriptorSha256" in item
        ],
        "gaps": gaps,
        "limitations": declared["limitations"],
    }


def _archive_limit(reason: str) -> dict[str, Any]:
    return {"status": "PARTIAL", "gaps": [{"source": {"kind": "git-archive"}, "reason": reason}]}


def discover_maven_archive(archive: _LocalPath, approval_path: _LocalPath | None) -> dict[str, Any]:
    """Read a trusted current approval first, then discover from the pinned local TAR."""
    if approval_path is None:
        return {"status": "UNKNOWN", "reason": "APPROVAL_MISSING"}
    if os.name != "posix" or not all(hasattr(os, flag) for flag in ("O_NOFOLLOW", "O_NONBLOCK")):
        return {"status": "UNSUPPORTED", "reason": "LOCAL_FILE_READ_UNSUPPORTED"}
    try:
        approval_bytes, _ = _read_local(approval_path, MAX_APPROVAL_BYTES)
        document = _json_no_duplicates(approval_bytes)
    except FileNotFoundError:
        return {"status": "UNKNOWN", "reason": "APPROVAL_MISSING"}
    except (OSError, ValueError, RecursionError, _LimitExceeded):
        return {"status": "UNKNOWN", "reason": "APPROVAL_UNREADABLE"}
    if not isinstance(document, dict) or document.get("schema") != APPROVAL_SCHEMA:
        return {"status": "UNKNOWN", "reason": "APPROVAL_UNVERIFIED"}
    if document.get("readAccess") in ("revoked", "denied"):
        return {"status": "RESTRICTED"}
    try:
        if document.get("readAccess") != "granted":
            raise ValueError("no current grant")
        approval = _Approval.parse(document)
    except ValueError:
        return {"status": "UNKNOWN", "reason": "APPROVAL_UNVERIFIED"}

    try:
        raw, archive_size = _read_local(archive, MAX_ARCHIVE_BYTES, archive=True)
    except _LimitExceeded:
        return _archive_limit("archive byte limit reached")
    except (OSError, ValueError):
        return {"status": "UNKNOWN", "reason": "ARCHIVE_UNREADABLE"}
    prefix_only = len(raw) < archive_size
    if not prefix_only and sha256(raw).hexdigest() != approval.digest:
        return {"status": "INVALID", "reason": "ARCHIVE_DIGEST_MISMATCH"}
    try:
        first = _check_archive_format(raw[:_BLOCK], archive_size)
        if prefix_only:
            # PAX metadata needs its payload before it can establish a revision or entry path.
            if first is not None and first.type not in _PAX_TYPES:
                _check_entry_header(first)
                _checked_entry_path(first, approval)
            return _archive_limit("archive byte limit reached")
        revision, poms, directories, names = _scan_archive(raw, approval)
    except _ArchiveMismatch as error:
        return {"status": "INVALID", "reason": str(error)}
    except _LimitExceeded:
        return _archive_limit("TAR metadata byte limit reached")
    except _UnsupportedArchiveFormat:
        return {"status": "UNSUPPORTED", "reason": "UNSUPPORTED_ARCHIVE_FORMAT"}
    except (tarfile.HeaderError, ValueError):
        return {"status": "INVALID", "reason": "INVALID_ARCHIVE_ENTRIES"}
    if revision is None:
        return {"status": "UNKNOWN", "reason": "COMMIT_EVIDENCE_MISSING"}
    return _discover(raw, poms, directories, names, approval)
