"""Fail-closed Java source-root mapping shared by build and runtime evidence."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath


MAX_SOURCE_FILES = 20_000
MAX_SOURCE_BYTES = 128 * 1024 * 1024
MAX_SOURCE_FILE_BYTES = 10 * 1024 * 1024
EXCLUDED_PARTS = frozenset((".git", "build", ".gradle", "node_modules", ".local"))


def _safe_root(root: Path) -> Path:
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise ValueError("Source project root unavailable")
    return root


def validate_source_roots(root: Path, source_roots: list[str]) -> list[Path]:
    """Resolve exact repository-relative roots without following symlinks."""
    root = _safe_root(root)
    if not isinstance(source_roots, list) or not source_roots:
        raise ValueError("sourceRoots must be a non-empty list")
    result, lexical = [], set()
    for value in source_roots:
        if not isinstance(value, str) or not value or value != value.strip() or "\\" in value:
            raise ValueError("Invalid source root")
        relative = PurePosixPath(value)
        if relative.is_absolute() or any(part in ("", ".", "..") for part in relative.parts):
            raise ValueError("Invalid source root")
        normalized = relative.as_posix()
        if normalized in lexical:
            raise ValueError("Duplicate source root")
        lexical.add(normalized)
        candidate = root.joinpath(*relative.parts)
        cursor = root
        for part in relative.parts:
            cursor /= part
            if cursor.is_symlink():
                raise ValueError("Source root symlink unavailable")
        if not candidate.is_dir():
            raise ValueError("Source root unavailable")
        result.append(candidate)
    for index, first in enumerate(result):
        for second in result[index + 1:]:
            if first.is_relative_to(second) or second.is_relative_to(first):
                raise ValueError("Overlapping source roots")
    return result


def _hash(path: Path) -> tuple[str, int]:
    digest, total = hashlib.sha256(), 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            total += len(chunk)
            if total > MAX_SOURCE_FILE_BYTES:
                raise ValueError("Source file exceeds budget")
            digest.update(chunk)
    return digest.hexdigest(), total


def _reject_symlink_segments(root: Path, path: Path) -> None:
    """Reject a selected path if any segment from its validated root is linked."""
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise ValueError("Selected source symlink unavailable")


def source_files(root: Path, source_roots: list[str], *, allow_empty: bool = False) -> list[tuple[Path, str, str, int]]:
    """Return (file, package-relative path, sha256, bytes), rejecting ambiguity."""
    root = _safe_root(root)
    roots = validate_source_roots(root, source_roots)
    result, names, total = [], set(), 0
    for source_root in roots:
        for directory, dirs, files in os.walk(source_root, followlinks=False):
            current = Path(directory)
            _reject_symlink_segments(source_root, current)
            retained = []
            for name in dirs:
                child = current / name
                _reject_symlink_segments(source_root, child)
                if name in EXCLUDED_PARTS:
                    continue
                retained.append(name)
            dirs[:] = retained
            for name in files:
                path = current / name
                _reject_symlink_segments(source_root, path)
                if not name.endswith(".java"):
                    continue
                if not path.is_file():
                    raise ValueError("Source file unavailable")
                relative = path.relative_to(source_root).as_posix()
                if relative in names:
                    raise ValueError("Duplicate package-relative Java source")
                names.add(relative)
                digest, size = _hash(path)
                total += size
                if total > MAX_SOURCE_BYTES:
                    raise ValueError("Source set exceeds budget")
                result.append((path, relative, digest, size))
    result.sort(key=lambda item: item[1])
    if (not result and not allow_empty) or len(result) > MAX_SOURCE_FILES:
        raise ValueError("Source set unavailable or exceeds budget")
    return result


def records(root: Path, source_roots: list[str]) -> list[dict[str, str]]:
    return [{"path": relative, "sha256": digest}
            for _path, relative, digest, _size in source_files(root, source_roots)]


def module_digest(root: Path, source_roots: list[str]) -> str:
    entries = [relative + "\0" + digest + "\n"
               for _path, relative, digest, _size in source_files(root, source_roots)]
    return hashlib.sha256("".join(entries).encode()).hexdigest()


def project_frame(root: Path, source_roots: list[str]) -> str:
    """Match SourceIndex's whole-project relative, length-prefixed byte framing."""
    root = _safe_root(root)
    # Package-relative names may repeat in separate logical modules; framing uses
    # whole-project paths, so only roots inside one module use duplicate rejection.
    validated = validate_source_roots(root, source_roots)
    entries = []
    for source_root in validated:
        relative_root = source_root.relative_to(root).as_posix()
        entries.extend(source_files(root, [relative_root], allow_empty=True))
    entries.sort(key=lambda item: item[0].relative_to(root).as_posix())
    if not entries or len(entries) > MAX_SOURCE_FILES or sum(item[3] for item in entries) > MAX_SOURCE_BYTES:
        raise ValueError("Source set exceeds budget")
    digest = hashlib.sha256()
    for path, _relative, _file_hash, _size in entries:
        relative = path.relative_to(root).as_posix().encode()
        digest.update(len(relative).to_bytes(8, "big")); digest.update(relative)
        digest.update(_size.to_bytes(8, "big"))
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
    return digest.hexdigest()


def legacy_source_roots(root: Path) -> list[str]:
    root = _safe_root(root)
    roots = []
    for directory, dirs, _files in os.walk(root, followlinks=False):
        path = Path(directory)
        retained = []
        for name in dirs:
            if name in EXCLUDED_PARTS:
                continue
            candidate = path / name
            if candidate.is_symlink():
                if candidate.relative_to(root).parts[-3:] == ("src", "main", "java"):
                    raise ValueError("Discovered source root symlink unavailable")
                continue
            retained.append(name)
        dirs[:] = retained
        relative = path.relative_to(root)
        if not path.is_symlink() and relative.parts[-3:] == ("src", "main", "java"):
            roots.append(relative.as_posix())
    return sorted(roots)
