"""설치 전에 SDK(소프트웨어 개발 도구 모음)의 자바 아카이브(JAR)를 대조한다."""

import argparse
from bisect import bisect_left
from contextlib import contextmanager, suppress
import ctypes
import errno
from hashlib import sha256
from io import BytesIO
import json
import os
import re
import signal
import stat
from struct import Struct, error as StructError
import sys
from typing import Iterator, Optional, TypedDict
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo, is_zipfile
from zlib import crc32, decompressobj, error as ZlibError


__all__ = ["verify_sdk_artifact_receipt"]

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_JAR_NAME = "evidence-contract.jar"
_MAX_BYTES = 16 * 1024 * 1024
_MAX_EXPANDED_BYTES = 64 * 1024 * 1024
_ATTACH_SIGNALS = {signal.SIGINT, signal.SIGTERM}
_NESTED_LIBRARY_DIRS = ("BOOT-INF/lib/", "WEB-INF/lib/", "WEB-INF/lib-provided/")
_ZIP_HEADER = b"PK\x03\x04"
_ZIP_LOCAL_FIELDS = Struct("<4s2xHH4xIIIHH")
_ZIP_DESCRIPTOR_FLAG = 0x08
_ZIP_DESCRIPTOR_SIGNATURE = b"PK\x07\x08"
_ZIP_DESCRIPTOR_FIELDS = Struct("<III")
_ZIP_DIRECTORY_ENTRY = b"PK\x01\x02"
_ZIP_DIRECTORY_FIELDS = Struct("<20xII3H8xI")
_ZIP_DIRECTORY_HEADER_SIZE = _ZIP_DIRECTORY_FIELDS.size
_ZIP_UNSUPPORTED_FLAGS = 0x61  # Encrypted, patched data, or strong encryption.
_ZIP_END = b"PK\x05\x06"
_ZIP_END_FIELDS = Struct("<4s4H2IH")
_ZIP64_LOCATOR = Struct("<4sIQI")
_ZIP64_END_FIELDS = Struct("<4sQ2H2I4Q")
_ZIP_EXTRA_HEADER = Struct("<HH")
_ZIP64_LOCAL_SIZES = Struct("<QQ")
_MANIFEST_NAME = "META-INF/MANIFEST.MF"
_SIGNATURE_ENTRY = re.compile(r"META-INF/[^/]*\.(?:SF|RSA|DSA|EC)", re.ASCII | re.IGNORECASE)
_MANIFEST_LINE = re.compile(rb"([^\r\n]{0,511})(?:\r\n|\r|\n)")
_MANIFEST_ATTRIBUTE = re.compile(rb"[A-Za-z0-9_-]{1,70}")
_MANIFEST_PATH_TOKEN = re.compile(r"[^ \t\r\n\f]+")
_RELATIVE_URL_DOT_SLASHES = re.compile(r"(?:^|/)\.{1,2}//")
_INVALID_FILE_URL_PATH = re.compile(
    r"[^A-Za-z0-9._~!$&'()*+,;=:@/%\x80-\U0010ffff]|\s|[\x80-\x9f]"
    r"|%00|%(?![0-9A-Fa-f]{2})"
)
_CLASS_HEADER = Struct(">4sHHH")
_CLASS_DECLARATION = Struct(">3H")
_U2 = Struct(">H")
# Fixed-width constant-pool payloads, excluding Class and Utf8.
_CONSTANT_SIZES = {3: 4, 4: 4, 5: 8, 6: 8, 8: 2, 9: 4, 10: 4, 11: 4,
                   12: 4, 15: 3, 16: 2, 17: 4, 18: 4, 19: 2, 20: 2}


class _ReceiptResult(TypedDict):
    status: str
    matched: bool
    sha256: Optional[str]


def verify_sdk_artifact_receipt(
    approved_release_id: Optional[str],
    approved_sha256: Optional[str],
    selected_release_id: str,
    jar_bytes: Optional[bytes],
) -> _ReceiptResult:
    """선택한 릴리스 ID와 메모리의 JAR 바이트를 별도로 승인한 쌍과 대조한다.

    호출자는 신뢰하는 출처에서 승인된 릴리스 ID와 SHA-256 지문을 얻어 전달한다.
    ID는 공백만으로 이루어지지 않은 ``str``이며 대소문자와 공백을 그대로 비교한다.
    승인 지문은 ASCII 16진수 64자리의 ``str``이며 영문 대소문자를 모두 허용한다.
    승인 쌍의 어느 한 값이 ``None``이면 ``approval-missing``이다.

    ``jar_bytes``는 호출자가 확보한 ``bytes``다. 대조에는 전달된 바이트만 사용한다.
    ``str``과 ``bytes``는 실제 하위 타입까지 허용하며 객체에 저장된 값을 대조한다.
    ``None``이면 ``artifact-missing``, 경로·파일 객체 등 다른 타입이면
    ``unsupported-artifact-input``이다. 두 경우 모두 지문은 ``None``이다.
    빈 바이트열도 그대로 해시하고, 다른 입력의 오류와 관계없이 계산한 소문자 지문을
    ``sha256``으로 반환한다.

    바이트 입력을 확인한 뒤 선택 ID, 승인 누락, 승인 ID, 승인 지문 순으로 확인한다.
    형식 오류는 ``invalid-selected-release-id``, ``invalid-approved-release-id``,
    ``invalid-approved-sha256``으로 구분한다. 입력 형식이 유효하면 ID 불일치
    (``release-id-mismatch``), 지문 불일치(``sha256-mismatch``) 순으로 판단한다.
    두 값이 모두 일치할 때만 ``status``가 ``matched``이고 ``matched``가 ``True``다.

        >>> verify_sdk_artifact_receipt(
        ...     "demo/v1",
        ...     "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        ...     "demo/v1",
        ...     b"abc",
        ... )["matched"]
        True
    """
    if jar_bytes is None:
        return {"status": "artifact-missing", "matched": False, "sha256": None}
    if not issubclass(type(jar_bytes), bytes):
        return {"status": "unsupported-artifact-input", "matched": False, "sha256": None}

    # The base slice reads the stored bytes before hashlib requests a buffer.
    stored_bytes = bytes.__getitem__(jar_bytes, slice(None))
    actual_sha256 = sha256(stored_bytes).hexdigest()
    # Use the string contents even when a subclass overrides these operations.
    if not issubclass(type(selected_release_id), str) or not str.strip(selected_release_id):
        status = "invalid-selected-release-id"
    elif approved_release_id is None or approved_sha256 is None:
        status = "approval-missing"
    elif not issubclass(type(approved_release_id), str) or not str.strip(approved_release_id):
        status = "invalid-approved-release-id"
    elif not issubclass(type(approved_sha256), str) or not _SHA256.fullmatch(approved_sha256):
        status = "invalid-approved-sha256"
    elif not str.__eq__(selected_release_id, approved_release_id):
        status = "release-id-mismatch"
    elif actual_sha256 != str.lower(approved_sha256):
        status = "sha256-mismatch"
    else:
        status = "matched"

    return {"status": status, "matched": status == "matched", "sha256": actual_sha256}


class _AttachFailure(Exception):
    def __init__(self, status: str, reason: str):
        self.status = status
        self.reason = reason


class _DarwinAttrList(ctypes.Structure):
    # Darwin sys/attr.h, struct attrlist.
    _fields_ = [("count", ctypes.c_uint16), ("reserved", ctypes.c_uint16),
                ("common", ctypes.c_uint32), ("volume", ctypes.c_uint32),
                ("directory", ctypes.c_uint32), ("file", ctypes.c_uint32),
                ("fork", ctypes.c_uint32)]


def _check_local_apfs(fd: int) -> None:
    """Identify the volume from an open descriptor, without walking path ancestors."""
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        attributes = libc.fgetattrlist
    except AttributeError:
        raise _AttachFailure("UNSUPPORTED", "output-filesystem") from None
    attributes.argtypes = (ctypes.c_int, ctypes.POINTER(_DarwinAttrList), ctypes.c_void_p,
                           ctypes.c_size_t, ctypes.c_ulong)
    attributes.restype = ctypes.c_int
    # ATTR_VOL_INFO | ATTR_VOL_MOUNTFLAGS | ATTR_VOL_FSTYPENAME.
    request = _DarwinAttrList(count=5, volume=0x80104000)
    result = ctypes.create_string_buffer(128)
    if attributes(fd, ctypes.byref(request), result, len(result), 0) != 0:
        if ctypes.get_errno() in (errno.EACCES, errno.EPERM):
            raise _AttachFailure("RESTRICTED", "output-denied")
        raise _AttachFailure("UNSUPPORTED", "output-filesystem")
    # The type string offset is relative to attrreference_t at byte 8.
    length, flags, offset, name_length = Struct("=IIiI").unpack_from(result)
    name_start = 8 + offset
    name_end = name_start + name_length
    # MNT_LOCAL and MNT_IGNORE_OWNERSHIP from Darwin sys/mount.h.
    if (not 16 <= name_start < name_end <= length <= len(result)
            or result[name_start:name_end] != b"apfs\0"
            or not flags & 0x00001000 or flags & 0x00200000):
        raise _AttachFailure("UNSUPPORTED", "output-filesystem")


def _require_no_acl(fd: int) -> None:
    if sys.platform == "linux":
        if {"system.posix_acl_access", "system.posix_acl_default"}.intersection(os.listxattr(fd)):
            raise _AttachFailure("RESTRICTED", "output-acl")
        return
    # A new file and its clone can both inherit an ACL from lib. A mode of
    # 0600 alone does not exclude another principal with inherited rights.
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        get_acl = libc.acl_get_fd_np
        free_acl = libc.acl_free
    except AttributeError:
        raise _AttachFailure("UNSUPPORTED", "output-filesystem") from None
    get_acl.argtypes = (ctypes.c_int, ctypes.c_int)
    get_acl.restype = ctypes.c_void_p
    free_acl.argtypes = (ctypes.c_void_p,)
    free_acl.restype = ctypes.c_int
    acl = get_acl(fd, 0x100)  # ACL_TYPE_EXTENDED
    if acl:
        free_acl(acl)
        raise _AttachFailure("RESTRICTED", "output-acl")
    # On Darwin ENOENT denotes an absent ACL on a descriptor.
    error = ctypes.get_errno()
    if error != errno.ENOENT:
        raise _output_error(OSError(error, "ACL check"))


def _confirm_directories(
    project_path: str, project_fd: int, lib_fd: int, *, require_append: bool = False,
) -> os.stat_result:
    root = os.fstat(project_fd)
    lib = os.fstat(lib_fd)
    if root.st_dev != lib.st_dev:
        raise _AttachFailure("UNSUPPORTED", "output-filesystem")
    for fd, directory in ((lib_fd, lib), (project_fd, root)):
        if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
            raise _AttachFailure("RESTRICTED", "output-directory-permissions")
        _require_no_acl(fd)
    if lib.st_mode & 0o300 != 0o300:
        raise _AttachFailure("RESTRICTED", "output-denied")
    changed = _AttachFailure("RESTRICTED", "output-directory-changed")
    try:
        # The process follows its cwd if it is renamed. Resolve the original
        # path and check the physical cwd to also catch an ancestor symlink.
        if os.getcwd() != project_path:
            raise changed
        entry = os.stat(project_path, follow_symlinks=False)
        lib_entry = os.stat("lib", dir_fd=project_fd, follow_symlinks=False)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            raise changed from None
        raise
    if not os.path.samestat(root, entry) or not os.path.samestat(lib, lib_entry):
        raise changed
    if require_append and not lib.st_flags & stat.UF_APPEND:
        raise _AttachFailure("RESTRICTED", "output-directory-unprotected")
    return lib


@contextmanager
def _owned_fd(fd: int) -> Iterator[int]:
    """Report close errors on success, preserving the original failure otherwise."""
    try:
        yield fd
    except BaseException:
        with suppress(OSError, KeyboardInterrupt):
            os.close(fd)
        raise
    else:
        os.close(fd)


@contextmanager
def _open_lib() -> Iterator[tuple[str, int, int]]:
    flags = (os.O_RDONLY if sys.platform == "linux" else os.O_SEARCH) | os.O_DIRECTORY | os.O_NOFOLLOW
    project_path = os.getcwd()
    with _owned_fd(os.open(".", flags)) as project_fd:
        with _owned_fd(os.open("lib", flags, dir_fd=project_fd)) as lib_fd:
            if sys.platform == "darwin":
                _check_local_apfs(lib_fd)
            _confirm_directories(project_path, project_fd, lib_fd)
            yield project_path, project_fd, lib_fd


def _read_jar(limit: int) -> bytes:
    data = bytearray()
    try:
        # Use the stdin descriptor so would-block and EOF remain distinct.
        while len(data) <= limit:
            chunk = os.read(0, min(64 * 1024, limit - len(data) + 1))
            if not chunk:
                break
            data.extend(chunk)
    except OSError as exc:
        if exc.errno in (errno.EACCES, errno.EPERM, errno.EBADF):
            raise _AttachFailure("RESTRICTED", "input-denied") from None
        raise _AttachFailure("PARTIAL", "read-incomplete") from None
    except KeyboardInterrupt:
        raise _AttachFailure("PARTIAL", "read-incomplete") from None
    if len(data) > limit:
        raise _AttachFailure("PARTIAL", "byte-limit")
    if not data:
        raise _AttachFailure("PARTIAL", "read-incomplete")
    return bytes(data)


def _central_member_span(data: bytes, offset: int) -> Optional[tuple[int, int, int]]:
    compressed, expanded, name_size, extra_size, comment_size, local = (
        _ZIP_DIRECTORY_FIELDS.unpack_from(data, offset)
    )
    name_start = offset + _ZIP_DIRECTORY_HEADER_SIZE
    extra_start = name_start + name_size
    extra_end = extra_start + extra_size
    next_entry = extra_end + comment_size
    if next_entry > len(data):
        return None
    if 0xffffffff in (expanded, compressed, local):
        # Sizes and the local offset appear in this order when their fixed
        # fields are saturated. Only framing is needed here, not expansion.
        values = [expanded, compressed, local]
        position = extra_start
        while position + _ZIP_EXTRA_HEADER.size <= extra_end:
            tag, length = _ZIP_EXTRA_HEADER.unpack_from(data, position)
            field = position + _ZIP_EXTRA_HEADER.size
            position = field + length
            if position > extra_end:
                return None
            if tag == 1:
                for index, value in enumerate(values):
                    if value == 0xffffffff:
                        if field + 8 > position:
                            return None
                        values[index] = int.from_bytes(data[field:field + 8], "little")
                        field += 8
                break
        else:
            return None
        _, compressed, local = values
    if local + _ZIP_LOCAL_FIELDS.size > offset or not data.startswith(_ZIP_HEADER, local):
        return None
    _, flags, _, _, _, _, local_name_size, local_extra_size = _ZIP_LOCAL_FIELDS.unpack_from(data, local)
    local_name = local + _ZIP_LOCAL_FIELDS.size
    if (local_name_size != name_size
            or data[local_name:local_name + name_size] != data[name_start:extra_start]):
        return None
    local_end = local_name + name_size + local_extra_size + compressed
    if flags & _ZIP_DESCRIPTOR_FLAG:
        if data.startswith(_ZIP_DESCRIPTOR_SIGNATURE, local_end):
            local_end += len(_ZIP_DESCRIPTOR_SIGNATURE)
        local_end += _ZIP_DESCRIPTOR_FIELDS.size
    return next_entry, local, local_end


def _has_outer_directory(data: bytes, ends: set[int], starts: set[int]) -> bool:
    # Recover framing from consecutive central entries, independently of both
    # end-record coordinates. Their absolute local spans must account for the
    # outer prefix. A ZIP stored in a resource has a separate, relative prefix.
    suffixes = {end: (end, 0, 0) for end in ends}

    def extend(offset: int) -> bool:
        member = _central_member_span(data, offset)
        if member is None:
            return False
        next_entry, local, local_end = member
        suffix = suffixes.get(next_entry)
        if suffix is None:
            return False
        first, last, covered = suffix
        first = min(first, local)
        last = max(last, local_end)
        covered += local_end - local
        if last > offset or covered > offset:
            return False
        suffixes[offset] = first, last, covered
        return first == 0 and last == covered == offset

    limit = max(ends)
    offset = limit
    while (offset := data.rfind(_ZIP_DIRECTORY_ENTRY, 0, offset)) >= 0:
        if offset + _ZIP_DIRECTORY_HEADER_SIZE <= limit and extend(offset):
            return True
    # Agreeing coordinates can locate a first entry with a damaged signature.
    # Its fields and the remaining entries still have to establish the prefix.
    return any(extend(start) for start in starts)


def _zip_directory(data: bytes) -> tuple[int, int, int]:
    # A complete end record anchored to the outer archive can report a format
    # error even when its central directory fields cannot be used to read it.
    start = max(0, len(data) - (65535 + _ZIP_END_FIELDS.size))
    end = len(data)
    malformed_ends = set()
    malformed_starts = set()
    while (offset := data.rfind(_ZIP_END, start, end)) >= 0:
        end = offset
        record_end = offset + _ZIP_END_FIELDS.size
        if record_end > len(data):
            continue
        (_, disk, directory_disk, disk_count, count, directory_size, directory_start,
         comment_size) = _ZIP_END_FIELDS.unpack_from(data, offset)
        declared_end = record_end + comment_size
        directory_end = offset
        unsupported = disk != 0 or directory_disk != 0 or disk_count != count
        locator_start = offset - _ZIP64_LOCATOR.size
        if locator_start >= 0 and data.startswith(b"PK\x06\x07", locator_start):
            _, end_disk, zip64_start, disks = _ZIP64_LOCATOR.unpack_from(data, locator_start)
            fixed_start = locator_start - _ZIP64_END_FIELDS.size
            if fixed_start >= 0 and data.startswith(b"PK\x06\x06", fixed_start):
                # A damaged locator may point to an earlier signature in the archive.
                unsupported |= zip64_start != fixed_start
                zip64_start = fixed_start
            elif (zip64_start + _ZIP64_END_FIELDS.size > locator_start
                  or not data.startswith(b"PK\x06\x06", zip64_start)):
                if declared_end <= len(data) and fixed_start >= 0:
                    malformed_ends.add(fixed_start)
                continue
            _, size, _, _, disk64, directory_disk64, disk_count64, count64, size64, start64 = (
                _ZIP64_END_FIELDS.unpack_from(data, zip64_start)
            )
            unsupported |= (
                size != 44 or zip64_start + _ZIP64_END_FIELDS.size != locator_start
                or end_disk != 0 or disks != 1 or disk64 != 0 or directory_disk64 != 0
                or disk_count64 != count64 or disk_count not in (count64, 0xffff)
                or count not in (count64, 0xffff) or directory_size not in (size64, 0xffffffff)
                or directory_start not in (start64, 0xffffffff)
            )
            directory_size, directory_start, count = size64, start64, count64
            directory_end = zip64_start
        elif (declared_end <= len(data)
              and (fixed_start := locator_start - _ZIP64_END_FIELDS.size) >= 0
              and data.startswith(b"PK\x06\x06", fixed_start)):
            malformed_ends.add(fixed_start)
        # An embedded ZIP can have a complete end record. Its directory offsets
        # are relative to that resource, so they cannot establish the outer end.
        if (directory_size < _ZIP_DIRECTORY_HEADER_SIZE
                or directory_start + directory_size != directory_end
                or not data.startswith(_ZIP_DIRECTORY_ENTRY, directory_start)):
            if declared_end <= len(data):
                malformed_ends.add(directory_end)
                if (directory_size >= _ZIP_DIRECTORY_HEADER_SIZE
                        and directory_start + directory_size == directory_end):
                    malformed_starts.add(directory_start)
            continue
        if declared_end > len(data):
            raise _AttachFailure("PARTIAL", "read-incomplete")
        # Another end signature can hide the actual directory from javac or
        # zipfile, even when the referenced directory above is valid.
        if unsupported or declared_end < len(data) or data.find(_ZIP_END, offset + 1) != -1:
            raise _AttachFailure("UNSUPPORTED", "jar-format")
        return directory_start, directory_size, count
    if malformed_ends and _has_outer_directory(data, malformed_ends, malformed_starts):
        raise _AttachFailure("UNSUPPORTED", "jar-format")
    raise _AttachFailure("PARTIAL", "read-incomplete")


def _class_path_matches(path: str, data: bytes) -> bool:
    name = path[:-len(".class")]
    if not all(name.split("/")) or any(character in name for character in ".;[\\"):
        return False

    # Follow the class declaration's this_class index to Class and then Utf8.
    try:
        magic, _, _, pool_count = _CLASS_HEADER.unpack_from(data)
        if magic != b"\xca\xfe\xba\xbe":
            return False
        offset = _CLASS_HEADER.size
        index = 1  # Constant-pool indices start at one.
        classes = {}
        names = {}
        while index < pool_count:
            tag = data[offset]
            offset += 1
            if tag == 1:  # CONSTANT_Utf8
                length, = _U2.unpack_from(data, offset)
                offset += _U2.size
                names[index] = (offset, length)
                offset += length
            elif tag == 7:  # CONSTANT_Class
                classes[index], = _U2.unpack_from(data, offset)
                offset += _U2.size
            else:
                offset += _CONSTANT_SIZES[tag]
            index += 2 if tag in (5, 6) else 1  # Long and Double take two slots.
        if index != pool_count:
            return False
        _, this_class, _ = _CLASS_DECLARATION.unpack_from(data, offset)
        start, length = names[classes[this_class]]
    except (IndexError, KeyError, StructError):
        return False

    # Class strings use modified UTF-8, with supplementary characters encoded
    # as UTF-16 surrogate pairs. NUL is already excluded by the ZIP name check.
    name = re.sub(r"[\U00010000-\U0010ffff]", _class_name_surrogates, name)
    return data[start:start + length] == name.encode("utf-8", "surrogatepass")


def _class_name_surrogates(match: re.Match) -> str:
    code = ord(match[0]) - 0x10000
    return chr(0xD800 + (code >> 10)) + chr(0xDC00 + (code & 0x3FF))


def _check_manifest_class_path(value: str) -> None:
    # javac splits this value with StringTokenizer, then resolves local URLs
    # through URL.toURI() and Path.of(). Check syntax without opening any references.
    for match in _MANIFEST_PATH_TOKEN.finditer(value):
        path = match[0]
        if path[:4].lower() == "url:":  # java.net.URL's optional prefix.
            path = path[4:]
        if path[:5].lower() == "file:":
            path = path[5:]
        elif ":" in path.partition("/")[0]:
            raise ValueError("non-local JAR manifest class path")
        # A nonempty authority, query, or fragment cannot become a local Path.
        # Removing relative dot segments can also expose a leading double slash.
        if ((path.startswith("//") and path[2:3] not in ("", "/"))
                or _INVALID_FILE_URL_PATH.search(path)
                or (not path.startswith("/") and _RELATIVE_URL_DOT_SLASHES.search(path))):
            raise ValueError("invalid JAR manifest class path")


def _check_manifest(data: bytes, *, check_class_path: bool) -> None:
    offset = 0
    expects_entry_name = False
    in_main = True
    value = None
    class_path = None
    while offset < len(data):
        # JDK 21 reads each physical line into a 512-byte buffer.
        match = _MANIFEST_LINE.match(data, offset)
        if match is None or match.end() - offset > 512:
            raise ValueError("invalid JAR manifest line")
        offset = match.end()
        line = match[1]
        if b"\0" in line:
            raise ValueError("NUL in JAR manifest")
        if line.startswith(b" "):
            if value is None:
                raise ValueError("orphan JAR manifest continuation")
            value.extend(line[1:])
            continue

        # A continuation can split a multibyte UTF-8 character.
        if value is not None:
            value.decode("utf-8")
        if not line:
            expects_entry_name = True
            in_main = False
            value = None
            continue

        name, separator, fragment = line.partition(b": ")
        if not separator or not _MANIFEST_ATTRIBUTE.fullmatch(name):
            raise ValueError("invalid JAR manifest attribute")
        if expects_entry_name and name.lower() != b"name":
            raise ValueError("missing JAR manifest entry name")
        expects_entry_name = False
        value = bytearray(fragment)
        if check_class_path and in_main and name.lower() == b"class-path":
            # Continuations extend this value in place. A later header replaces it.
            class_path = value
    if value is not None:
        value.decode("utf-8")
    if class_path is not None:
        _check_manifest_class_path(class_path.decode("utf-8"))


def _supported_central_extras(extra: bytes) -> bool:
    offset = 0
    while offset + _ZIP_EXTRA_HEADER.size <= len(extra):
        tag, size = _ZIP_EXTRA_HEADER.unpack_from(extra, offset)
        offset += _ZIP_EXTRA_HEADER.size + size
        if offset > len(extra):
            return False
        # ZIP64 has up to three 8-byte values and a 4-byte disk number.
        # JDK 21 also accepts the legacy empty block if no ZIP64 values are needed.
        if tag == 0x0001 and size not in (0, 8, 16, 24, 28):
            return False
    return True


def _local_zip64_sizes(extra: memoryview) -> tuple[int, int]:
    offset = 0
    sizes = None
    while offset + _ZIP_EXTRA_HEADER.size <= len(extra):
        tag, length = _ZIP_EXTRA_HEADER.unpack_from(extra, offset)
        start = offset + _ZIP_EXTRA_HEADER.size
        offset = start + length
        if offset > len(extra):
            break
        # JDK 21 reads both sizes from the local ZIP64 extra field.
        if tag == 0x0001 and length >= _ZIP64_LOCAL_SIZES.size:
            sizes = _ZIP64_LOCAL_SIZES.unpack_from(extra, start)
    if sizes is None:
        raise ValueError("missing local ZIP64 sizes")
    return sizes


def _entry_contents(
    data: bytes, entries: list[ZipInfo], directory_start: int,
) -> Iterator[tuple[ZipInfo, bytes]]:
    source = memoryview(data)
    boundary = directory_start
    for entry in sorted(entries, key=lambda item: item.header_offset, reverse=True):
        offset = entry.header_offset
        if not 0 <= offset <= boundary - _ZIP_LOCAL_FIELDS.size:
            raise ValueError("overlapping local ZIP entry")
        signature, flags, method, crc, compressed, expanded, name_size, extra_size = (
            _ZIP_LOCAL_FIELDS.unpack_from(data, offset)
        )
        name_start = offset + _ZIP_LOCAL_FIELDS.size
        extra_start = name_start + name_size
        payload_start = extra_start + extra_size
        payload_end = payload_start + entry.compress_size
        if (signature != _ZIP_HEADER or flags & _ZIP_UNSUPPORTED_FLAGS
                or (flags ^ entry.flag_bits) & _ZIP_DESCRIPTOR_FLAG or method != entry.compress_type
                or payload_end > boundary
                or source[name_start:extra_start] != entry.filename.encode("utf-8")):
            raise ValueError("invalid local ZIP entry")
        # ZipInputStream walks these records sequentially and validates the
        # local sizes and CRC, or the trailing descriptor for streamed data.
        if flags & _ZIP_DESCRIPTOR_FLAG:
            descriptor = payload_end
            if data.startswith(_ZIP_DESCRIPTOR_SIGNATURE, descriptor):
                descriptor += len(_ZIP_DESCRIPTOR_SIGNATURE)
            # The byte limits keep both sizes below JDK 21's ZIP64 descriptor threshold.
            if method != ZIP_DEFLATED or descriptor + _ZIP_DESCRIPTOR_FIELDS.size != boundary:
                raise ValueError("invalid ZIP data descriptor")
            crc, compressed, expanded = _ZIP_DESCRIPTOR_FIELDS.unpack_from(data, descriptor)
        else:
            if payload_end != boundary:
                raise ValueError("unexpected data between ZIP entries")
            if 0xffffffff in (compressed, expanded):
                expanded, compressed = _local_zip64_sizes(source[extra_start:payload_start])
        if (crc, compressed, expanded) != (entry.CRC, entry.compress_size, entry.file_size):
            raise ValueError("inconsistent local ZIP entry metadata")
        boundary = offset
        payload = source[payload_start:payload_end]
        if method == ZIP_DEFLATED:
            # zipfile stops at the declared uncompressed size. Java reads the
            # stream itself, so verify its true size without expanding past the limit.
            inflater = decompressobj(-15)
            content = inflater.decompress(payload, entry.file_size + 1)
            if not inflater.eof or inflater.unused_data:
                raise ValueError("invalid deflated ZIP entry")
        else:
            content = bytes(payload)
        if len(content) != entry.file_size or crc32(content) != entry.CRC:
            raise ValueError("ZIP entry size or CRC mismatch")
        yield entry, content
    if boundary != 0:
        raise ValueError("unexpected data before the first ZIP entry")


def _check_jar(data: bytes) -> None:
    unsupported = _AttachFailure("UNSUPPORTED", "jar-format")
    if _ZIP_HEADER.startswith(data):
        raise _AttachFailure("PARTIAL", "read-incomplete")
    if not data.startswith(_ZIP_HEADER):
        raise unsupported
    directory_start, directory_size, count = _zip_directory(data)
    try:
        jar = ZipFile(BytesIO(data))
    except (BadZipFile, NotImplementedError, ValueError):
        raise unsupported from None

    with jar:
        entries = jar.infolist()
        if (jar.start_dir != directory_start or len(entries) != count
                or len({entry.filename for entry in entries}) != count):
            raise unsupported
        classes = set()
        class_paths = set()
        file_paths = set()
        zipfs_manifest = None
        jar_manifest = None
        parsed_directory_size = 0
        for entry in entries:
            name = entry.filename
            if (entry.flag_bits & _ZIP_UNSUPPORTED_FLAGS
                    or entry.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    or not name or name != entry.orig_filename or entry.volume != 0
                    or (not entry.flag_bits & 0x800 and not name.isascii())
                    or not _supported_central_extras(entry.extra)):
                raise unsupported
            # The ZIP filesystem javac uses rejects these components in any entry.
            parts = name.split("/")
            if "." in parts or ".." in parts:
                raise unsupported
            # ZipFS normalizes slashes and uses the last entry at a given path.
            normalized_name = "/".join(filter(None, parts))
            if entry.is_dir():
                file_paths.discard(normalized_name)
            else:
                file_paths.add(normalized_name)
            # A directory or alias can shadow a class with a distinct ZIP name.
            if normalized_name.endswith(".class"):
                if normalized_name in class_paths:
                    raise unsupported
                class_paths.add(normalized_name)
            # For manifests, ZipFS keeps the last matching node. JarFile uses
            # the original name and ignores ASCII case, also keeping the last match.
            if normalized_name == _MANIFEST_NAME:
                zipfs_manifest = entry
            if name.isascii() and name.upper() == _MANIFEST_NAME:
                jar_manifest = entry
            if _SIGNATURE_ENTRY.fullmatch(name):
                raise unsupported
            try:
                entry.comment.decode("utf-8")  # JDK ZipFile also validates entry comments.
            except UnicodeDecodeError:
                raise unsupported from None
            if (name.endswith(".class") and not name.startswith("META-INF/")
                    and name.rsplit("/", 1)[-1] not in ("module-info.class", "package-info.class")):
                classes.add(entry)
            parsed_directory_size += (_ZIP_DIRECTORY_HEADER_SIZE + len(name.encode("utf-8"))
                                      + len(entry.extra) + len(entry.comment))
        if (not classes or parsed_directory_size != directory_size
                or sum(entry.compress_size for entry in entries) > directory_start):
            raise unsupported
        # ZipFS synthesizes missing directories but cannot traverse a file as a
        # directory. Find any class below a file by its slash-delimited prefix.
        sorted_class_paths = sorted(class_paths)
        for path in file_paths:
            prefix = path + "/"
            index = bisect_left(sorted_class_paths, prefix)
            if index < len(sorted_class_paths) and sorted_class_paths[index].startswith(prefix):
                raise unsupported
        if sum(entry.file_size for entry in entries) > _MAX_EXPANDED_BYTES:
            raise _AttachFailure("PARTIAL", "expanded-byte-limit")
        try:
            has_base_class = False
            for entry, contents in _entry_contents(data, entries, directory_start):
                if not has_base_class and entry in classes:
                    has_base_class = _class_path_matches(entry.filename, contents)
                if entry is zipfs_manifest or entry is jar_manifest:
                    if entry.is_dir():
                        raise unsupported
                    _check_manifest(contents, check_class_path=entry is jar_manifest)
                # Executable/web archives load embedded JARs from these directories.
                # A normal classpath JAR may carry resources at the same paths.
                if (entry.filename.startswith(_NESTED_LIBRARY_DIRS)
                        and entry.filename.endswith(".jar")
                        and is_zipfile(BytesIO(contents))):
                    raise unsupported
            if not has_base_class:
                raise unsupported
        except (BadZipFile, EOFError, OSError, StructError, ValueError, ZlibError):
            raise unsupported from None


def _output_error(exc: OSError) -> _AttachFailure:
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
        return _AttachFailure("RESTRICTED", "output-denied")
    if exc.errno in (errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS):
        return _AttachFailure("UNSUPPORTED", "output-filesystem")
    return _AttachFailure("PARTIAL", "output-incomplete")


def _require_output_absent(lib_fd: int) -> None:
    try:
        entry = os.stat(_JAR_NAME, dir_fd=lib_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    reason = "output-symlink" if stat.S_ISLNK(entry.st_mode) else "output-exists"
    raise _AttachFailure("RESTRICTED", reason)


def _lock_lib(lib_fd: int) -> None:
    import fcntl  # Load only on POSIX publication paths.

    try:
        # Keep the lock until _open_lib closes the descriptor.
        fcntl.flock(lib_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise _AttachFailure("RESTRICTED", "output-busy") from None


def _restore_lib_flags(lib_fd: int) -> None:
    failure = _AttachFailure("PARTIAL", "lib-protection-restore-failed")
    try:
        flags = os.fstat(lib_fd).st_flags
        if flags & stat.UF_APPEND:
            _set_flags(lib_fd, flags & ~stat.UF_APPEND)
        restored = not os.fstat(lib_fd).st_flags & stat.UF_APPEND
    except (_AttachFailure, OSError, KeyboardInterrupt):
        raise failure from None
    if not restored:
        raise failure


def _stage_receipt(lib_fd: int, name: str, data: bytes) -> os.stat_result:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        fd = os.open(name, flags, 0o600, dir_fd=lib_fd)
    except FileExistsError:
        raise _AttachFailure("RESTRICTED", "receipt-exists") from None
    except FileNotFoundError:
        # APFS refuses creation when the open directory has been removed.
        raise _AttachFailure("RESTRICTED", "output-directory-changed") from None

    try:
        return _write_receipt(fd, data)
    finally:
        os.close(fd)


def _write_receipt(fd: int, data: bytes) -> os.stat_result:
    _require_no_acl(fd)
    remaining = memoryview(data)
    while remaining:
        written = os.write(fd, remaining)
        if written == 0:
            raise _AttachFailure("PARTIAL", "output-incomplete")
        remaining = remaining[written:]
    os.fsync(fd)
    return os.fstat(fd)


def _file_metadata(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, getattr(info, "st_flags", 0), info.st_mtime_ns, info.st_ctime_ns)


def _confirm_entry(lib_fd: int, name: str, opened: os.stat_result, failure: _AttachFailure) -> None:
    try:
        entry = os.stat(name, dir_fd=lib_fd, follow_symlinks=False)
    except FileNotFoundError:
        raise failure from None
    if _file_metadata(entry) != _file_metadata(opened):
        raise failure


def _verify_bytes(fd: int, data: bytes, opened: os.stat_result, failure: _AttachFailure) -> None:
    if not stat.S_ISREG(opened.st_mode) or opened.st_size != len(data):
        raise failure
    if opened.st_uid != os.geteuid() or stat.S_IMODE(opened.st_mode) != 0o600:
        raise _AttachFailure("RESTRICTED", "output-file-permissions")
    _require_no_acl(fd)
    expected = memoryview(data)
    offset = 0
    while offset < len(expected):
        chunk = os.pread(fd, min(len(expected) - offset, 64 * 1024), offset)
        if not chunk or chunk != expected[offset:offset + len(chunk)]:
            raise failure
        offset += len(chunk)
    if _file_metadata(os.fstat(fd)) != _file_metadata(opened):
        raise failure


@contextmanager
def _verified_file(
    lib_fd: int, name: str, data: bytes, created: Optional[os.stat_result] = None,
    *, immutable: bool = False,
) -> Iterator[tuple[int, os.stat_result]]:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=lib_fd)
    try:
        failure = _AttachFailure("PARTIAL", "receipt-unconfirmed")
        opened = os.fstat(fd)
        if (opened.st_nlink != 1
                or (immutable and not opened.st_flags & stat.UF_IMMUTABLE)
                or (created is not None and _file_metadata(opened) != _file_metadata(created))):
            raise failure
        _verify_bytes(fd, data, opened, failure)
        _confirm_entry(lib_fd, name, opened, failure)
        yield fd, opened
    finally:
        os.close(fd)


def _set_flags(fd: int, flags: int) -> None:
    try:
        set_flags = ctypes.CDLL(None, use_errno=True).fchflags
    except AttributeError:
        raise _AttachFailure("UNSUPPORTED", "output-filesystem") from None
    set_flags.argtypes = (ctypes.c_int, ctypes.c_uint)
    set_flags.restype = ctypes.c_int
    if set_flags(fd, flags) != 0:
        raise _output_error(OSError(ctypes.get_errno(), "set file flags"))


def _clone_jar(source_fd: int, lib_fd: int, name: str) -> None:
    try:
        clone = ctypes.CDLL(None, use_errno=True).fclonefileat
    except AttributeError:
        raise _AttachFailure("UNSUPPORTED", "output-filesystem") from None
    clone.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
    clone.restype = ctypes.c_int
    # CLONE_NOFOLLOW | CLONE_NOOWNERCOPY. APFS copies the immutable flag and
    # creates the new entry atomically, refusing any existing destination.
    if clone(source_fd, lib_fd, os.fsencode(name), 0x3) != 0:
        error = ctypes.get_errno()
        if name == _JAR_NAME and error == errno.EINTR:
            raise _AttachFailure("PARTIAL", "output-unconfirmed-after-clone")
        if error == errno.EEXIST:
            if name == _JAR_NAME:
                _require_output_absent(lib_fd)
                raise _AttachFailure("RESTRICTED", "output-exists")
            raise _AttachFailure("RESTRICTED", "candidate-exists")
        raise _output_error(OSError(error, "clone"))


def _publish_jar(
    project_path: str, project_fd: int, lib_fd: int, data: bytes, digest: str, *, keep_protected: bool,
) -> None:
    _lock_lib(lib_fd)
    lib = _confirm_directories(project_path, project_fd, lib_fd)
    _require_output_absent(lib_fd)
    needs_protection = not lib.st_flags & stat.UF_APPEND
    if needs_protection and not keep_protected:
        raise _AttachFailure("RESTRICTED", "output-directory-unprotected")

    name = f".sdk-{digest}.verified"
    candidate = f".sdk-{digest}.candidate"
    failure = _AttachFailure("PARTIAL", "receipt-unconfirmed")
    unconfirmed = _AttachFailure("PARTIAL", "output-unconfirmed-after-clone")
    added_protection = False
    staging_started = False
    final_may_exist = False
    try:
        if needs_protection:
            # Record ownership of the flag before a pending interruption can run.
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, _ATTACH_SIGNALS)
            try:
                _set_flags(lib_fd, lib.st_flags | stat.UF_APPEND)
                added_protection = True
            finally:
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
        _confirm_directories(project_path, project_fd, lib_fd, require_append=True)
        staging_started = True
        created = _stage_receipt(lib_fd, name, data)
        os.fsync(lib_fd)
        with _verified_file(lib_fd, name, data, created) as (source_fd, receipt_info):
            # The retained receipt makes an initially empty lib nonempty.
            # APFS now prevents displacement while lib remains append-only.
            _confirm_entry(lib_fd, name, receipt_info, failure)
            _confirm_directories(project_path, project_fd, lib_fd, require_append=True)
            _set_flags(source_fd, os.fstat(source_fd).st_flags | stat.UF_IMMUTABLE)
            _clone_jar(source_fd, lib_fd, candidate)

        # An already open writer can still change the receipt after it is
        # frozen. The copy-on-write candidate is immutable from creation, so
        # it never has a writable handle and can be verified before publication.
        with _verified_file(lib_fd, candidate, data, immutable=True) as (candidate_fd, candidate_info):
            if os.path.samestat(created, candidate_info):
                raise failure
            os.fsync(candidate_fd)
            _confirm_entry(lib_fd, candidate, candidate_info, failure)
            _confirm_directories(project_path, project_fd, lib_fd, require_append=True)
            # An interrupt at the native return can leave the final JAR in place.
            # Once it may exist, keep lib protected through reporting and exit.
            final_may_exist = True
            try:
                _clone_jar(candidate_fd, lib_fd, _JAR_NAME)
            except _AttachFailure as exc:
                final_may_exist = exc.reason == unconfirmed.reason
                raise

        with _verified_file(lib_fd, _JAR_NAME, data, immutable=True) as (final_fd, published):
            if os.path.samestat(candidate_info, published):
                raise unconfirmed
            os.fsync(final_fd)
            os.fsync(lib_fd)
            _confirm_entry(lib_fd, _JAR_NAME, published, unconfirmed)
            if _file_metadata(os.fstat(final_fd)) != _file_metadata(published):
                raise unconfirmed
    except KeyboardInterrupt:
        if final_may_exist:
            raise unconfirmed from None
        if staging_started:
            raise _AttachFailure("PARTIAL", "output-incomplete") from None
        raise
    except (_AttachFailure, OSError):
        if final_may_exist:
            raise unconfirmed from None
        raise
    else:
        # The approved bytes are durable in the originally opened lib. Its
        # pathname is a separate observation, never a new target for writes.
        try:
            _confirm_directories(project_path, project_fd, lib_fd, require_append=True)
        except (_AttachFailure, OSError, KeyboardInterrupt):
            raise _AttachFailure("PARTIAL", "published-path-unconfirmed") from None
    finally:
        if added_protection and not final_may_exist:
            _restore_lib_flags(lib_fd)


@contextmanager
def _proc_source(fd: int) -> Iterator[tuple[int, str]]:
    """Pin the process descriptor directory and verify its entry before linking."""
    unsupported = _AttachFailure("UNSUPPORTED", "output-filesystem")
    try:
        directory = os.open("/proc/self/fd", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except (FileNotFoundError, NotADirectoryError):
        raise unsupported from None
    with _owned_fd(directory):
        # Linux struct statfs starts with a native word (f_type). Reserve
        # more than the full structure, including the kernel's spare fields.
        info = (ctypes.c_long * 64)()
        try:
            statfs = ctypes.CDLL(None, use_errno=True).fstatfs
        except AttributeError:
            raise unsupported from None
        statfs.argtypes = (ctypes.c_int, ctypes.c_void_p)
        statfs.restype = ctypes.c_int
        if statfs(directory, info) != 0:
            raise _output_error(OSError(ctypes.get_errno(), "procfs check"))
        if info[0] != 0x9FA0:  # PROC_SUPER_MAGIC
            raise unsupported
        name = str(fd)
        try:
            source = os.stat(name, dir_fd=directory)
        except FileNotFoundError:
            raise unsupported from None
        if not os.path.samestat(source, os.fstat(fd)):
            raise unsupported
        yield directory, name


class _PrivatePublication:
    # Retain the link outcome through closure of both directory descriptors.
    may_exist = False

    def publish(self, project_path: str, project_fd: int, lib_fd: int, data: bytes) -> None:
        """Publish a verified unnamed inode in a caller-controlled Linux workspace."""
        _lock_lib(lib_fd)
        _require_output_absent(lib_fd)
        unsupported = _AttachFailure("UNSUPPORTED", "output-filesystem")
        try:
            fd = os.open(".", os.O_TMPFILE | os.O_RDWR, 0o600, dir_fd=lib_fd)
        except OSError as exc:
            if exc.errno in (errno.EINVAL, errno.EISDIR, errno.ENOENT):
                raise unsupported from None
            raise
        uncertain = _AttachFailure("PARTIAL", "output-unconfirmed")
        try:
            with _owned_fd(fd):
                staged = _write_receipt(fd, data)
                if staged.st_nlink != 0:
                    raise uncertain
                _verify_bytes(fd, data, staged, uncertain)
                with _proc_source(fd) as (directory, name):
                    _confirm_directories(project_path, project_fd, lib_fd)
                    try:
                        self.may_exist = True
                        os.link(name, _JAR_NAME, src_dir_fd=directory, dst_dir_fd=lib_fd, follow_symlinks=True)
                    except FileExistsError:
                        self.may_exist = False
                        raise _AttachFailure("RESTRICTED", "output-exists") from None
                    except FileNotFoundError:
                        self.may_exist = False
                        _confirm_directories(project_path, project_fd, lib_fd)
                        raise unsupported from None
                    except OSError as exc:
                        self.may_exist = False
                        raise _output_error(exc) from None
                try:
                    os.fsync(fd)
                    os.fsync(lib_fd)
                    published = os.fstat(fd)
                    if published.st_nlink != 1:
                        raise uncertain
                    _verify_bytes(fd, data, published, uncertain)
                    _confirm_entry(lib_fd, _JAR_NAME, published, uncertain)
                except (_AttachFailure, OSError, KeyboardInterrupt):
                    raise uncertain from None
                try:
                    _confirm_directories(project_path, project_fd, lib_fd)
                except (_AttachFailure, OSError, KeyboardInterrupt):
                    raise _AttachFailure("PARTIAL", "published-path-unconfirmed") from None
        except (KeyboardInterrupt, OSError):
            if self.may_exist:
                raise uncertain from None
            raise


def _attach(args: argparse.Namespace) -> dict:
    if args.approved_release_id is None or args.approved_sha256 is None:
        raise _AttachFailure("UNKNOWN", "approval-missing")
    if not 0 < args.max_bytes <= _MAX_BYTES:
        raise _AttachFailure("INVALID", "invalid-byte-limit")
    if args.lib_dir != "lib":
        raise _AttachFailure("RESTRICTED", "unsafe-output-directory")
    if args.private_lib:
        supported = (sys.platform == "linux" and hasattr(os, "O_TMPFILE")
                     and hasattr(os, "listxattr") and os.link in os.supports_dir_fd
                     and os.link in os.supports_follow_symlinks)
    else:
        supported = sys.platform == "darwin" and hasattr(os, "O_SEARCH")
    if (not supported
            or not all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW"))
            or not {os.open, os.stat} <= os.supports_dir_fd
            or os.stat not in os.supports_follow_symlinks):
        raise _AttachFailure("UNSUPPORTED", "output-filesystem")

    publication = _PrivatePublication() if args.private_lib else None
    try:
        with _open_lib() as (project_path, project_fd, lib_fd):
            data = _read_jar(args.max_bytes)
            _check_jar(data)
            receipt = verify_sdk_artifact_receipt(
                args.approved_release_id, args.approved_sha256, args.release_id, data,
            )
            if not receipt["matched"]:
                reason = receipt["status"]
                status = "MISMATCH" if reason.endswith("-mismatch") else "INVALID"
                raise _AttachFailure(status, reason)
            digest = receipt["sha256"]
            assert digest is not None  # A matched in-memory receipt always has a fingerprint.
            if publication is not None:
                publication.publish(project_path, project_fd, lib_fd, data)
            else:
                _publish_jar(project_path, project_fd, lib_fd, data, digest,
                             keep_protected=args.keep_lib_protected)
    except (OSError, KeyboardInterrupt) as exc:
        # Directory cleanup runs after publication and can itself fail.
        if publication is not None and publication.may_exist:
            raise _AttachFailure("PARTIAL", "output-unconfirmed") from None
        if isinstance(exc, KeyboardInterrupt):
            raise _AttachFailure("PARTIAL", "interrupted") from None
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP):
            raise _AttachFailure("RESTRICTED", "unsafe-output-directory") from None
        raise _output_error(exc) from None
    return {"status": "ATTACHED", "path": f"lib/{_JAR_NAME}", "releaseId": args.release_id,
            "sha256": digest}


class _AttachParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse's default error can echo a supplied path or arbitrary argument.
        print(json.dumps({"status": "INVALID", "reason": "invalid-arguments"}))
        raise SystemExit(2)


def main() -> int:
    parser = _AttachParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    attach = commands.add_parser("attach", help="Attach an approved JAR from standard input.",
                                 allow_abbrev=False)
    attach.add_argument("--lib-dir", required=True,
                        help="Existing lib opened at startup. Own both project and lib, without "
                             "shared writes or extended ACLs.")
    policy = attach.add_mutually_exclusive_group()
    policy.add_argument("--private-lib", action="store_true",
                        help="Linux private workspace with trusted owner, procfs and O_TMPFILE. "
                             "Atomic no-replace publication only. No lasting write protection.")
    policy.add_argument("--keep-lib-protected", action="store_true",
                        help="Local APFS. Allow setting lib append-only and keeping it protected "
                             "once the final JAR may exist.")
    attach.add_argument("--release-id", required=True, help="Selected release ID.")
    attach.add_argument("--approved-release-id", help="Independently approved release ID.")
    attach.add_argument("--approved-sha256", help="Independently approved SHA-256.")
    attach.add_argument("--max-bytes", type=int, default=_MAX_BYTES, help="Input limit in bytes.")
    args = parser.parse_args()
    try:
        result = _attach(args)
    except KeyboardInterrupt:
        print(json.dumps({"status": "PARTIAL", "reason": "interrupted"}))
        return 1
    except _AttachFailure as exc:
        print(json.dumps({"status": exc.status, "reason": exc.reason}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    raise SystemExit(main())
