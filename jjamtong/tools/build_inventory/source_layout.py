"""Bridge explicit evaluated Gradle source directories to source-layout v1.

This module does not infer directories from source files or Gradle conventions.
The owner supplies every directory and its evaluated declaration state; the caller
separately selects the module/source-set pairs that may enter analysis.
"""
from __future__ import annotations

from pathlib import Path
import re
import stat
from typing import Any


SCHEMA = "jjamtong.gradle-evaluated-source-roots.v1"
SOURCE_LAYOUT_SCHEMA = "jjamtong.source-layout.v1"
_MODULE_ID = re.compile(r"[A-Za-z0-9_.-]{1,120}\Z")
_COMPLETE = "complete"
_NON_SUCCESS = frozenset(("unknown", "unresolved", "partial"))


def _exact(value: Any, fields: set[str], label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != fields:
        raise ValueError(f"invalid {label}")
    return value


def _module_id(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _MODULE_ID.fullmatch(value) or value in {".", ".."}:
        raise ValueError(f"invalid {label}")
    return value


def _name(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip() or "/" in value or "\\" in value:
        raise ValueError(f"invalid {label}")
    return value


def _directory(value: Any, allowed_root: Path) -> tuple[str, list[tuple[int, int]]]:
    item = _exact(value, {"path", "origin"}, "source directory")
    path, origin = item["path"], item["origin"]
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path or "\0" in path:
        raise ValueError("source directory must be a repository-relative POSIX path")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("source directory must not traverse or normalize")
    if not isinstance(origin, str) or not origin or origin != origin.strip():
        raise ValueError("source directory origin is required")
    current = allowed_root
    lineage: list[tuple[int, int]] = []
    try:
        for part in parts:
            current = current / part
            entry = current.lstat()
            if stat.S_ISLNK(entry.st_mode):
                raise ValueError("source directory must not contain symlinks")
            if not stat.S_ISDIR(entry.st_mode):
                raise ValueError("source directory must be an existing directory")
            if part.lower() == ".git":
                metadata = current.with_name(".git")
                if part == ".git" or (metadata.is_dir() and not metadata.is_symlink() and current.samefile(metadata)):
                    raise ValueError("source directory must not select .git metadata")
            lineage.append((entry.st_dev, entry.st_ino))
        resolved = current.resolve(strict=True)
    except FileNotFoundError as exc:
        raise ValueError("source directory must be an existing directory") from exc
    except OSError as exc:
        raise ValueError("source directory is unavailable") from exc
    if not resolved.is_relative_to(allowed_root):
        raise ValueError("source directory escapes allowed repository root")
    return resolved.relative_to(allowed_root).as_posix(), lineage


def to_source_layout(declaration: Any, selection: Any, allowed_root: Path) -> dict[str, Any]:
    """Return selected, canonical source-layout v1 modules.

    ``declaration`` is owner-provided evaluated data, not a Gradle build model.
    A source set can enter the result only when its explicit directory declaration
    is ``complete``.  ``unknown``, ``unresolved``, and ``partial`` are deliberately
    non-successful and are never repaired from files or ``src/main/java``.
    """
    lexical_root = Path(allowed_root)
    if not lexical_root.is_absolute() or ".." in lexical_root.parts:
        raise ValueError("allowed repository root must be an absolute canonical path")
    try:
        if any(part.is_symlink() for part in (lexical_root, *lexical_root.parents)):
            raise ValueError("allowed repository root must not cross a symlink")
        root = lexical_root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("allowed repository root must be a real directory")
    except OSError as exc:
        raise ValueError("allowed repository root is unavailable") from exc
    document = _exact(declaration, {"schema", "modules"}, "source-root declaration")
    if document["schema"] != SCHEMA or not isinstance(document["modules"], list) or not document["modules"]:
        raise ValueError("invalid source-root declaration")

    declared: dict[str, dict[str, tuple[str, ...]]] = {}
    directories_seen: set[tuple[int, int]] = set()
    ancestors_seen: set[tuple[int, int]] = set()
    for raw_module in document["modules"]:
        module = _exact(raw_module, {"id", "sourceSets"}, "declared module")
        module_id = _module_id(module["id"], "declared module id")
        if module_id in declared or not isinstance(module["sourceSets"], list) or not module["sourceSets"]:
            raise ValueError("duplicate or empty declared module")
        sets: dict[str, tuple[str, ...]] = {}
        for raw_set in module["sourceSets"]:
            source_set = _exact(raw_set, {"name", "status", "directories"}, "declared source set")
            name = _name(source_set["name"], "source set name")
            status = source_set["status"]
            if not isinstance(status, str) or status not in {_COMPLETE, *_NON_SUCCESS}:
                raise ValueError("invalid source set status")
            directory_items = source_set["directories"]
            if name in sets or not isinstance(directory_items, list):
                raise ValueError("duplicate or invalid source set")
            if status == _COMPLETE and not directory_items:
                raise ValueError("complete source set requires directories")
            if status != _COMPLETE and directory_items:
                raise ValueError("non-successful source set cannot claim directories")
            directories: list[str] = []
            for item in directory_items:
                directory, lineage = _directory(item, root)
                # Filesystem identities detect aliases that comparing relative path strings can miss.
                if lineage[-1] in ancestors_seen or not directories_seen.isdisjoint(lineage):
                    raise ValueError("source directories must not duplicate or overlap")
                directories_seen.add(lineage[-1])
                ancestors_seen.update(lineage[:-1])
                directories.append(directory)
            sets[name] = tuple(directories)
        declared[module_id] = sets

    requested = _exact(selection, {"modules"}, "source-root selection")
    if not isinstance(requested["modules"], list) or not requested["modules"]:
        raise ValueError("source-root selection requires modules")
    output: list[dict[str, Any]] = []
    selected_ids: set[str] = set()
    for raw_selection in requested["modules"]:
        selected = _exact(raw_selection, {"id", "sourceSets"}, "selected module")
        module_id = _module_id(selected["id"], "selected module id")
        names = selected["sourceSets"]
        if module_id in selected_ids or module_id not in declared or not isinstance(names, list) or not names:
            raise ValueError("ambiguous or unknown selected module")
        selected_ids.add(module_id)
        for value in names:
            _name(value, "selected source set name")
        if len(set(names)) != len(names):
            raise ValueError("duplicate selected source set")
        roots: list[str] = []
        for value in names:
            if value not in declared[module_id]:
                raise ValueError("unknown selected source set")
            directories = declared[module_id][value]
            if not directories:
                raise ValueError("selected source set is not complete")
            roots.extend(directories)
        output.append({"id": module_id, "sourceRoots": sorted(roots)})
    return {"schema": SOURCE_LAYOUT_SCHEMA, "modules": sorted(output, key=lambda item: item["id"])}
