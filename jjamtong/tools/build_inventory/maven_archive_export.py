"""Export selected local Git blobs. Read decisions belong to the separate consumer."""
from __future__ import annotations

from hashlib import new, sha256
import os
from pathlib import Path, PurePosixPath
import selectors
import subprocess
import tarfile
import tempfile
import time

from . import maven_archive as archive
from .discovery import MAX_DESCRIPTOR_BYTES, MAX_MODULES


class _Interrupted(Exception):
    pass


def _git(repo, *args, limit=archive.MAX_APPROVAL_BYTES, accept_empty=False, object_id=None):
    # Do not inherit caller Git routing, remotes, replacement refs or user filters.
    env = dict(PATH=os.defpath, LC_ALL="C", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0", GIT_ATTR_NOSYSTEM="1")
    command = ["git", "--no-replace-objects", "--literal-pathspecs", "-c", "core.fsmonitor=false",
               "-c", "core.hooksPath=" + os.devnull, *args]
    deadline = time.monotonic() + 20
    with subprocess.Popen(command, cwd=repo, env=env, stdin=subprocess.DEVNULL if object_id is None else subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        data, errors = bytearray(), bytearray()
        try:
            if object_id is not None and proc.stdin is not None:
                with proc.stdin:
                    proc.stdin.write((object_id + "\n").encode("ascii"))
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                selector.register(proc.stderr, selectors.EVENT_READ)
                while selector.get_map():
                    left = deadline - time.monotonic()
                    ready = selector.select(left) if left > 0 else []
                    if not ready:
                        raise _Interrupted
                    for key, _ in ready:
                        block = os.read(key.fd, 65536)
                        if not block:
                            selector.unregister(key.fd)
                        elif key.fileobj is proc.stderr:
                            errors.extend(block)
                            if b"Permission denied" in errors or b"Operation not permitted" in errors:
                                raise PermissionError
                            if len(errors) > 65536:
                                raise _Interrupted
                        else:
                            data.extend(block)
                            if len(data) > limit:
                                raise archive._LimitExceeded
            code = proc.wait(timeout=deadline - time.monotonic())
            if code and not (accept_empty and code == 1 and not data):
                raise _Interrupted
            return bytes(data)
        finally:
            if proc.poll() is None:
                proc.kill()


def _blobs(repo, revision, paths):
    data = _git(repo, "ls-tree", "-z", "-l", revision, "--", *paths)
    blobs = {}
    for record in data.split(b"\0"):
        if not record:
            continue
        fields, name = record.split(b"\t", 1)
        mode, kind, oid, size = fields.split()
        if mode not in (b"100644", b"100755") or kind != b"blob":
            raise archive._UnsupportedArchiveFormat
        if int(size) > MAX_DESCRIPTOR_BYTES:
            raise archive._LimitExceeded
        blobs[name.decode()] = oid.decode()
    return blobs


def _verify(data, scope, blobs):
    revision, poms, directories, names = archive._scan_archive(data, scope)
    parents = {str(parent) for path in blobs for parent in PurePosixPath(path).parents if str(parent) != "."}
    if (revision != scope.revision or set(poms) != scope.allowed or directories != parents
            or set(names) != parents | scope.allowed):
        raise archive._ArchiveMismatch
    algorithm = "sha1" if len(scope.revision) == 40 else "sha256"
    for path, (offset, size) in poms.items():
        # Git's blob object ID covers the type, decimal byte count, NUL and exact contents.
        digest = new(algorithm, f"blob {size}\0".encode())
        digest.update(data[offset:offset + size])
        if digest.hexdigest() != blobs[path]:
            raise archive._ArchiveMismatch


def _publish(destination, data):
    # Link a complete private file into an unused name. A concurrent creator wins.
    with tempfile.NamedTemporaryFile(dir=destination.parent) as staging:
        if staging.write(data) != len(data):
            raise _Interrupted
        staging.flush()
        os.fsync(staging.fileno())
        os.link(staging.name, destination)


def export_archive(repository, revision, entry, output, *, allowed):
    if not revision or not allowed or not entry or not output or not repository:
        return dict(status="UNKNOWN", reason="SELECTION_MISSING")
    if os.name != "posix" or not archive._COMMIT.fullmatch(revision):
        return dict(status="UNSUPPORTED", reason="ENVIRONMENT_OR_REVISION")
    source = dict(kind="local-git", revision=revision)
    try:
        if len(allowed) > MAX_MODULES or sum(len(p.encode()) for p in allowed) > archive.MAX_APPROVAL_BYTES:
            raise archive._LimitExceeded
        paths = sorted({archive._pom_path(name) for name in allowed})
        if len(paths) != len(allowed) or entry not in paths:
            return dict(status="RESTRICTED")
        if os.path.basename(output) in ("", ".", ".."):
            return dict(status="RESTRICTED")
        root, target = Path(repository), Path(output)
        if root.is_symlink() or target.parent.is_symlink() or os.path.lexists(target):
            return dict(status="RESTRICTED")
        repo = root.resolve(strict=True)
        folder = target.parent.resolve(strict=True)
        if (any(repo.samefile(parent) for parent in (folder, *folder.parents)) or not repo.is_dir() or not folder.is_dir()
                or not repo.stat().st_mode & 0o444 or not folder.stat().st_mode & 0o222
                or not os.access(repo, os.R_OK | os.X_OK) or not os.access(folder, os.W_OK | os.X_OK)):
            return dict(status="RESTRICTED")
        # Only the selected repository root, never an enclosing checkout.
        git_dir = repo / ".git"
        if git_dir.is_symlink() or not (git_dir.is_dir() or git_dir.is_file() or (repo / "HEAD").is_file()):
            raise archive._UnsupportedArchiveFormat
        if _git(repo, "rev-parse", "--show-prefix") != b"\n":
            raise archive._UnsupportedArchiveFormat
        if _git(repo, "config", "--get-regexp", r"^filter\..*\.(smudge|process)$", accept_empty=True):
            raise archive._UnsupportedArchiveFormat
        info = _git(repo, "cat-file", "--batch-check=%(objectname) %(objecttype)", object_id=revision)
        if info == f"{revision} missing\n".encode():
            return dict(status="UNKNOWN", reason="REVISION_MISSING")
        if info != f"{revision} commit\n".encode():
            raise archive._UnsupportedArchiveFormat
        blobs = _blobs(repo, revision, paths)
        if set(blobs) != set(paths):
            return dict(status="PARTIAL", reason="POM_MISSING", source=source)
        raw = _git(repo, "archive", "--format=tar", revision, "--", *paths, limit=archive.MAX_ARCHIVE_BYTES)
        _verify(raw, archive._ExportScope(revision, frozenset(paths)), blobs)
        _publish(folder / target.name, raw)
        return dict(status="OK", revision=revision, entryPom=entry, allowedPoms=paths,
                    archiveSha256=sha256(raw).hexdigest())
    except archive._LimitExceeded:
        return dict(status="PARTIAL", reason="EXPORT_LIMIT", source=source)
    except (archive._UnsupportedArchiveFormat, NotImplementedError):
        return dict(status="UNSUPPORTED", reason="GIT_INPUT")
    except (archive._ArchiveMismatch, tarfile.HeaderError, ValueError):
        return dict(status="INVALID", reason="PATH_OR_ARCHIVE_MISMATCH")
    except (PermissionError, FileExistsError):
        return dict(status="RESTRICTED")
    except FileNotFoundError:
        return dict(status="UNSUPPORTED", reason="LOCAL_INPUT_UNAVAILABLE")
    except (_Interrupted, subprocess.TimeoutExpired, OSError):
        return dict(status="PARTIAL", reason="EXPORT_INTERRUPTED", source=source)
