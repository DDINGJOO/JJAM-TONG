"""Reverse a local collection recovery from independently pinned byte snapshots.

From the checkout root, run
``python3 -B -m unittest discover -s tests -p 'test_store_collection_reverse_recovery*.py' -v``.
The tests produce their own receipts and data in temporary directories.
"""
from contextlib import ExitStack, contextmanager, nullcontext
import ctypes
import errno
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import sys
from tempfile import gettempdir
from threading import Lock
import unicodedata
from uuid import uuid4

from .flow_store import _HASH, _LIMIT, _canonical, _collection_recovery_bytes, _decode


_PLAIN_BASENAME = re.compile(r"[A-Za-z0-9._-]*[A-Za-z0-9_-]")


class CollectionRestoreAccess:
    """Host-owned, revocable grants for the lifetime of an operation.

    Reads are (Path, digest) pairs for the receipt and store. Writes are
    (original Path, destination Path, collection digest) triples. Readback
    requires the same path and digest grants. Publication also requires a
    separate CollectionRestoreDestinationGrant. Share this object with the
    host's revoker. Revocation and publication are ordered by the same lock.
    """

    def __init__(self, *, reads=(), writes=()):
        base = Path.cwd()
        self._reads = frozenset((base / path, pin) for path, pin in reads)
        self._writes = frozenset((base / original, base / destination, pin)
                                 for original, destination, pin in writes)
        self._revoked = False
        self._lock = Lock()

    def revoke(self):
        with self._lock:
            self._revoked = True

    @contextmanager
    def _authorize(self, reads, write):
        with self._lock:
            if self._revoked or not reads <= self._reads or write not in self._writes:
                raise _RestoreFailure("restricted")
            yield


class _RestoreFailure(Exception):
    pass


class CollectionRestoreDestinationGrant:
    """Authorize one leaf in the directory identified by a caller-opened FD.

    Use this grant as a context manager. It duplicates the live directory FD
    at construction and owns that copy until close. Authority follows that
    directory object even if it moves or loses pathname access. Closing the
    grant prevents later publication and waits for any commit using it.
    """

    def __init__(self, directory_fd, leaf):
        if type(directory_fd) is not int:
            raise TypeError("A live directory file descriptor is required")
        if (not isinstance(leaf, str) or not leaf or leaf in (".", "..")
                or "/" in leaf or "\0" in leaf):
            raise ValueError("A single destination basename is required")
        self._leaf = leaf
        self._lock = Lock()
        fd = os.dup(directory_fd)
        try:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise ValueError("The descriptor must identify a directory")
        except (OSError, ValueError):
            os.close(fd)
            raise
        self._fd = fd

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with self._lock:
            if self._fd is not None:
                fd, self._fd = self._fd, None
                os.close(fd)

    @contextmanager
    def _authorize(self, leaf):
        with self._lock:
            if self._fd is None or leaf != self._leaf:
                raise _RestoreFailure("restricted")
            yield self._fd


def _name_key(name):
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", name).casefold())


def _absolute(paths):
    paths = tuple(map(Path, paths))
    if all(path.is_absolute() for path in paths):
        return paths
    base = Path.cwd()
    return tuple(base / path for path in paths)


def _check_paths(paths):
    if any(not path.name or path.anchor != os.sep or ".." in path.parts for path in paths):
        raise _RestoreFailure("invalid-path")
    keys = sorted(tuple(map(_name_key, path.parts)) for path in paths)
    if any(right[:len(left)] == left for left, right in zip(keys, keys[1:])):
        raise _RestoreFailure("path-conflict")


def _check_destination_name(destination, original):
    names = destination.name, original.name
    if _name_key(destination.name) == _name_key(original.name):
        raise _RestoreFailure("path-conflict")
    # A directory descriptor survives a move into the historical original's
    # parent path. The names must stay distinct regardless of directory identity.
    if not all(_PLAIN_BASENAME.fullmatch(name) for name in names):
        raise _RestoreFailure("unsupported")


@contextmanager
def _parent(path, ancestry=None):
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:-1]:
            if ancestry is not None:
                ancestry.append(os.fstat(fd))
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        if ancestry is not None:
            ancestry.append(os.fstat(fd))
        yield fd
    finally:
        os.close(fd)


def _exclude_original(path, parent, original):
    names = path.name, original.name
    matching = _name_key(path.name) == _name_key(original.name)
    # A filesystem can fold names using a Unicode table newer than Python's.
    # Different keys only establish separation for plain ASCII basenames.
    if not matching and all(_PLAIN_BASENAME.fullmatch(name) for name in names):
        return
    try:
        with _parent(original) as original_parent:
            # Check directory identity even if the original entry is absent.
            if os.path.samestat(os.fstat(parent), os.fstat(original_parent)):
                raise _RestoreFailure("path-conflict" if matching else "unsupported")
    except FileNotFoundError:
        pass  # A missing original parent cannot be the open parent.


def _private_file(info):
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1 or info.st_uid != os.geteuid()):
        raise PermissionError("Expected an owned private regular file with one name")


@contextmanager
def _file_bytes(path, parent):
    """Yield the bounded snapshot and metadata while the file remains open."""
    name = path.name
    entry = os.stat(name, dir_fd=parent, follow_symlinks=False)
    _private_file(entry)
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
    try:
        info = os.fstat(fd)
        # Some descriptor namespaces expose regular-file metadata but open
        # an existing descriptor on a different device. Verify before reading.
        if not os.path.samestat(entry, info):
            raise PermissionError("The entry and opened file differ")
        _private_file(info)
        if not 0 < info.st_size <= _LIMIT:
            raise ValueError("Invalid archive size")
        data = bytearray()
        while len(data) <= _LIMIT:
            chunk = os.read(fd, _LIMIT + 1 - len(data))
            if not chunk:
                break
            data.extend(chunk)
        if len(data) != info.st_size:
            raise ValueError("Archive size changed")
        yield bytes(data), info
    finally:
        os.close(fd)


def _snapshot(path, kind, original):
    try:
        with _parent(path) as parent:
            _exclude_original(path, parent, original)
            with _file_bytes(path, parent) as (raw, _):
                return raw
    except FileNotFoundError:
        raise _RestoreFailure(f"{kind}-missing") from None
    except PermissionError:
        raise _RestoreFailure("restricted") from None
    except ValueError:
        raise _RestoreFailure(f"{kind}-invalid") from None
    except OSError:
        raise _RestoreFailure(f"{kind}-unavailable") from None


def _candidate(receipt_raw, store_raw, collection_pin, store_pin, receipt_pin):
    if (sha256(receipt_raw).hexdigest() != receipt_pin
            or receipt_raw != _collection_recovery_bytes(collection_pin, store_pin)):
        raise _RestoreFailure("receipt-mismatch")
    if sha256(store_raw).hexdigest() != store_pin:
        raise _RestoreFailure("store-mismatch")
    try:
        evidence = _decode(store_raw, store_pin, "store", collection_pin)
    except ValueError:
        raise _RestoreFailure("store-invalid") from None
    if store_raw != _canonical("store", collection_pin, evidence):
        raise _RestoreFailure("store-invalid")
    if evidence["status"] != "matched":
        raise _RestoreFailure("incomplete")
    raw = _canonical("collect", None, evidence)
    if sha256(raw).hexdigest() != collection_pin:
        raise _RestoreFailure("collection-mismatch")
    return raw


def _owned_private_directory(info):
    return info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700


def _directory_state(info):
    return info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid


@contextmanager
def _destination_parent(path, granted, expected_ancestry=None):
    ancestry = []
    with _parent(path, ancestry) as parent:
        info = ancestry[-1]
        current_ancestry = tuple(map(_directory_state, ancestry))
        parent_state = current_ancestry[-1]
        if (not _owned_private_directory(info)
                or (granted is not None and _directory_state(os.fstat(granted)) != parent_state)
                or (expected_ancestry is not None and current_ancestry != expected_ancestry)
                or _directory_state(path.parent.lstat()) != parent_state):
            raise _RestoreFailure("restricted")
        yield parent, info, current_ancestry


def _check_readback_leaf(path, read_info):
    current = path.lstat()
    _private_file(current)
    if (not os.path.samestat(current, read_info)
            or current.st_size != read_info.st_size
            or current.st_mtime_ns != read_info.st_mtime_ns
            or current.st_ctime_ns != read_info.st_ctime_ns):
        raise _RestoreFailure("retry-required")


def _confirm_readback(path, parent, ancestry, read_info):
    # Descriptors can outlive a rename. After reopening the pinned chain and
    # checking the leaf, lstat each ancestor from the bottom up. An ancestor
    # symlink can lead to the same destination inode in a deeper pathname probe.
    try:
        with _destination_parent(path, parent, ancestry):
            _check_readback_leaf(path, read_info)
            for directory, expected in zip(path.parents, reversed(ancestry)):
                if _directory_state(directory.lstat()) != expected:
                    raise _RestoreFailure("retry-required")
            # A directory's own lstat does not require search access to it.
            # Resolve the full pathname again after its ancestors were sampled.
            _check_readback_leaf(path, read_info)
    except (OSError, _RestoreFailure):
        raise _RestoreFailure("retry-required") from None


def _existing(path, parent, raw, ancestry):
    try:
        with _file_bytes(path, parent) as (data, info):
            if data == raw:
                _confirm_readback(path, parent, ancestry, info)
                return True
    except FileNotFoundError:
        return False
    except PermissionError as exc:
        if exc.errno is not None:
            raise
    except ValueError:
        pass
    except OSError as exc:
        if exc.errno != errno.ELOOP:
            raise
    raise _RestoreFailure("destination-conflict")


@contextmanager
def _staged(destination_parent_info, raw):
    scratch = Path(gettempdir()).resolve(strict=True)
    # Keep cleanup authority in the scratch tree even if the destination tree
    # loses search or write access. Cleanup does not need to open another FD.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as cleanup:
        root = os.open(scratch, flags)
        cleanup.callback(os.close, root)
        if (os.path.samestat(os.fstat(root), destination_parent_info)
                or any(os.path.samestat(ancestor.stat(), destination_parent_info)
                       for ancestor in scratch.parents)):
            raise _RestoreFailure("unsupported")
        folder = ".flow-restore-" + uuid4().hex
        os.mkdir(folder, 0o700, dir_fd=root)
        cleanup.callback(os.rmdir, folder, dir_fd=root)
        parent = os.open(folder, flags, dir_fd=root)
        cleanup.callback(os.close, parent)
        name = "collection"
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
        try:
            try:
                os.fchmod(fd, 0o600)
                if os.write(fd, raw) != len(raw):
                    raise OSError("Incomplete collection write")
                os.fsync(fd)
            finally:
                os.close(fd)
            yield parent, name
        finally:
            try:
                os.unlink(name, dir_fd=parent)
            except FileNotFoundError:
                pass


def _publish(stage_parent, pending, destination, granted, ancestry, raw):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename, flag = getattr(libc, "renameatx_np", None), 4  # RENAME_EXCL
    else:
        rename, flag = getattr(libc, "renameat2", None), 1  # RENAME_NOREPLACE
    if rename is None:
        raise _RestoreFailure("unsupported")
    rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    rename.restype = ctypes.c_int
    source, target = os.fsencode(pending), os.fsencode(destination.name)
    with _destination_parent(destination, granted, ancestry):
        # The caller's object grant supplies the directory used by the syscall.
        if rename(stage_parent, source, granted, target, flag) != 0:
            error = ctypes.get_errno()
            if error in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL, errno.EXDEV):
                raise _RestoreFailure("unsupported")
            raise OSError(error, os.strerror(error))
    try:
        with _destination_parent(destination, granted, ancestry) as (parent, _, _):
            if not _existing(destination, parent, raw, ancestry):
                raise _RestoreFailure("retry-required")
    except (OSError, _RestoreFailure):
        # The rename committed. Keep the file for verification on retry.
        raise _RestoreFailure("retry-required") from None


def restore_collection(store, receipt, destination, collection_pin, store_pin, receipt_pin, *,
                       original, access, destination_grant=None, publish=True):
    """Recover canonical bytes using the local path and directory grant contract.

    Archive reads exclude the original by name and parent directory identity.
    At any destination, the final basename must differ from the original under
    case folding and Unicode normalization. Both basenames must use ASCII
    letters, digits, dots, underscores or hyphens, with no trailing dot.
    The receipt and store are copied to bounded immutable bytes under the read
    grant. Subsequent archive writes cannot alter those bytes. Replays take fresh
    snapshots. Use owned, single-link 0600 archive files and an owned 0700
    destination directory. The host supplies the original's canonical path.
    File-level mount aliases that expose the original inode in a different
    directory under a different name are outside this contract.
    Use symlink-free parents and a trusted, writable process temp directory on
    the destination filesystem, outside the destination tree. Publication
    requires exclusive rename on macOS or Linux. The rename commits publication.
    Readback compares each ancestor's identity, mode, owner and group with its
    descriptor sample. The final full-path lstat must resolve to the file read
    with matching metadata. Ancestor samples are separate, and pathname access
    can change after the final lstat. A process interruption during staging can
    leave a private temporary file. ACL-based isolation and power-loss
    durability are outside this local contract.
    """
    if not isinstance(access, CollectionRestoreAccess):
        return dict(status="restricted")
    try:
        if not all(isinstance(pin, str) and _HASH.fullmatch(pin)
                   for pin in (collection_pin, store_pin, receipt_pin)):
            return dict(status="invalid-pin")
        store, receipt, destination, original = _absolute((store, receipt, destination, original))
        reads = {(store, store_pin), (receipt, receipt_pin)}
        write = (original, destination, collection_pin)
        with access._authorize(reads, write):
            if sys.platform not in ("darwin", "linux"):
                raise _RestoreFailure("unsupported")
            if publish and destination_grant is None:
                raise _RestoreFailure("unsupported")
            if (destination_grant is not None
                    and not isinstance(destination_grant, CollectionRestoreDestinationGrant)):
                raise _RestoreFailure("restricted")
            _check_paths((store, receipt, destination, original))
            _check_destination_name(destination, original)
            receipt_raw = _snapshot(receipt, "receipt", original)
            store_raw = _snapshot(store, "store", original)
        raw = _candidate(receipt_raw, store_raw, collection_pin, store_pin, receipt_pin)
        restored = dict(status="restored", collectionSha256=collection_pin,
                        storeSha256=store_pin, receiptSha256=receipt_pin)
        binding = (destination_grant._authorize(destination.name) if destination_grant is not None
                   else nullcontext())
        with ExitStack() as stage:
            with access._authorize(reads, write), binding as granted:
                with _destination_parent(destination, granted) as (parent, parent_info, ancestry):
                    if _existing(destination, parent, raw, ancestry):
                        return restored
                    if not publish:
                        return dict(status="destination-missing")
                stage_parent, pending = stage.enter_context(_staged(parent_info, raw))
            with access._authorize(reads, write), destination_grant._authorize(
                    destination.name) as granted:
                try:
                    _publish(stage_parent, pending, destination, granted, ancestry, raw)
                except FileExistsError:
                    with _destination_parent(destination, granted, ancestry) as (current_parent, _, _):
                        if not _existing(destination, current_parent, raw, ancestry):
                            raise _RestoreFailure("retry-required") from None
    except _RestoreFailure as exc:
        return dict(status=exc.args[0])
    except PermissionError:
        return dict(status="restricted")
    except OSError:
        return dict(status="retry-required")
    except (TypeError, ValueError):
        return dict(status="invalid-path")
    return restored
