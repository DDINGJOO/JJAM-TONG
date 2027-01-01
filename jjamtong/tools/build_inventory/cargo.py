"""Inspect one owner-exported Cargo workspace without executing the project."""
from __future__ import annotations

from hashlib import sha256
import os
from pathlib import PurePosixPath, PureWindowsPath
import re

from .discovery import MAX_MODULES, _result
from .inventory import ReadLimitExceeded, SafeReader, _json_no_duplicates, canonical_path

MAX_BYTES = 8 * 1024 * 1024
MAX_ITEMS = 4096
LIBRARIES = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}
OTHER = {"bin", "test", "example", "bench", "custom-build"}


class Gap(Exception):
    def __init__(self, status, reason):
        self.status, self.reason = status, reason


def _text(value, limit=512):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > limit:
        raise ValueError
    return value


def _name(value):
    if not re.fullmatch(r"[\w-]+", _text(value, 128)):
        raise Gap("UNSUPPORTED", "package-or-target-name")
    return value


def _list(value, limit):
    if not isinstance(value, list):
        raise ValueError
    if len(value) > limit:
        raise Gap("PARTIAL", "item-limit")
    return value


def _absolute(value):
    # Paths belong to the exporting machine. Never resolve them on this host.
    value = _text(value, 4096)
    if value.startswith("/") and not value.startswith("//"):
        path = PurePosixPath(value)
    elif re.match(r"^[A-Za-z]:\\", value):
        path = PureWindowsPath(value)
    else:
        raise Gap("UNSUPPORTED", "path-format")
    if ".." in path.parts or str(path) != value:
        raise ValueError
    return path


def _relative(root, value):
    path = _absolute(value)
    if type(path) is not type(root) or path.parts[:len(root.parts)] != root.parts:
        raise Gap("PARTIAL", "outside-workspace")
    relative = path.relative_to(root).as_posix()
    if len(relative) > 512 or ":" in relative:
        raise ValueError
    return canonical_path(relative) if relative != "." else relative


def _target(root, target):
    kinds = _list(target["kind"], 8)
    if not kinds or len(set(kinds)) != len(kinds):
        raise ValueError
    if set(kinds) <= LIBRARIES:
        role = "library"
    elif len(kinds) == 1 and kinds[0] in OTHER:
        role = "executable" if kinds == ["bin"] else "auxiliary"
    else:
        raise Gap("UNSUPPORTED", "target-kind")
    source = _relative(root, target["src_path"])
    if source == ".":
        raise ValueError
    name = _text(target["name"])
    if "/" in name or "\\" in name:
        raise Gap("UNSUPPORTED", "target-name")
    return dict(name=name, role=role, kinds=kinds, source=source)


def _dependency(root, dep, modules):
    name = _name(dep["name"])
    alias = _name(dep["rename"]) if dep["rename"] is not None else None
    if dep["kind"] not in (None, "dev", "build") or type(dep["optional"]) is not bool:
        raise Gap("UNSUPPORTED", "dependency-kind")
    conditioned = dep["target"] is not None
    if conditioned:
        _text(dep["target"])
    item = dict(package=name, alias=alias, kind=dep["kind"] or "normal",
                optional=dep["optional"], targetConditional=conditioned)
    if dep["source"] is not None:
        _text(dep["source"], 4096)
        if dep.get("path") is not None:
            raise ValueError
        return dict(item, scope="external")
    if not dep.get("path"):
        raise Gap("PARTIAL", "missing-dependency-path")
    path = _relative(root, dep["path"])
    if path not in modules:
        raise Gap("PARTIAL", "unresolved-path-dependency")
    if modules[path]["name"] != name:
        raise Gap("INVALID", "dependency-identity")
    return dict(item, scope="workspace", modulePath=path)


def _workspace(data):
    if type(data["version"]) is not int or data["version"] != 1:
        raise Gap("UNSUPPORTED", "metadata-version")
    if data["resolve"] is not None:
        raise Gap("UNSUPPORTED", "expected-no-deps")
    root = _absolute(data["workspace_root"])
    members = [_text(key, 8192) for key in _list(data["workspace_members"], MAX_MODULES)]
    if not members:
        raise Gap("PARTIAL", "empty-workspace")
    if len(set(members)) != len(members):
        raise Gap("AMBIGUOUS", "duplicate-member")
    packages = {}
    for package in _list(data["packages"], MAX_MODULES):
        key = _text(package["id"], 8192)
        if key in packages:
            raise Gap("AMBIGUOUS", "duplicate-package-id")
        packages[key] = package
    if set(members) - packages.keys():
        raise Gap("PARTIAL", "missing-member")
    if packages.keys() - set(members):
        raise Gap("UNSUPPORTED", "nonmember-packages")
    modules = {}
    candidates = []
    seen = set()
    total = 0
    for key in members:
        package = packages[key]
        descriptor = _relative(root, package["manifest_path"])
        if PurePosixPath(descriptor).name != "Cargo.toml" or package["source"] is not None:
            raise Gap("INVALID", "member-manifest")
        path = str(PurePosixPath(descriptor).parent)
        identity = path.casefold() if isinstance(root, PureWindowsPath) else path
        if identity in seen:
            raise Gap("AMBIGUOUS", "duplicate-module")
        seen.add(identity)
        modules[path] = package
        targets = _list(package["targets"], MAX_ITEMS)
        total += len(targets) + len(_list(package["dependencies"], MAX_ITEMS))
        if total > MAX_ITEMS:
            raise Gap("PARTIAL", "item-limit")
        if not targets:
            raise Gap("PARTIAL", "missing-target")
        version = _text(package["version"], 128)
        if not re.fullmatch(r"[0-9A-Za-z.+-]+", version):
            raise ValueError
        rows = [_target(root, target) for target in targets]
        if len({(tuple(sorted(t["kinds"])), t["name"]) for t in rows}) != len(rows):
            raise Gap("AMBIGUOUS", "duplicate-target")
        candidates.append(dict(descriptorPath=descriptor, modulePath=path, package=_name(package["name"]),
                               version=version, targets=rows, registrationStatus="REGISTRATION_PENDING"))
    for row in candidates:
        deps = modules[row["modulePath"]]["dependencies"]
        row["dependencies"] = [_dependency(root, dep, modules) for dep in deps]
    return sorted(candidates, key=lambda row: row["modulePath"])


def discover_cargo(root, entry, pin):
    """Only the pinned metadata file is read. Report no candidates on incomplete input."""
    def failure(status, reason):
        return _result("cargo", status, candidates=[], gaps=[dict(reason=reason)], limitations=[])

    if not entry or not pin:
        return failure("UNKNOWN", "metadata-or-approval-missing")
    if not isinstance(pin, str) or not re.fullmatch("[0-9a-fA-F]{64}", pin):
        return failure("INVALID", "approval")
    if os.name != "posix":
        return failure("UNSUPPORTED", "local-reader")
    try:
        with SafeReader(root, reject_parent_components=True) as reader:
            raw = reader.read_bytes(entry, max_bytes=MAX_BYTES)
    except ReadLimitExceeded:
        return failure("PARTIAL", "byte-limit")
    except (ValueError, OSError):
        return failure("UNKNOWN", "metadata-unavailable")
    digest = sha256(raw).hexdigest()
    if digest != pin.lower():
        return failure("MISMATCH", "metadata-digest")
    try:
        rows = _workspace(_json_no_duplicates(raw))
    except Gap as gap:
        return failure(gap.status, gap.reason)
    except KeyError:
        return failure("PARTIAL", "missing-field")
    except (TypeError, ValueError, RecursionError):
        return failure("INVALID", "invalid-metadata")
    return _result("cargo", metadataSha256=digest, formatVersion=1, candidates=rows, gaps=[],
                   limitations=["workspace declarations only; feature activation, binaries, service identity "
                                "and runtime calls are unverified"])
