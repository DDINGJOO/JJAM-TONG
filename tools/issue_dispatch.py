"""Local dispatch reservations and detached worktrees for trusted callers."""

import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile


SCHEMA = "jjamtong.issue-automation.dispatch-reservation.v1"
MAX_RESERVATION_BYTES = 256 * 1024
MAX_RESERVATION_ENTRIES = 512
MAX_RESERVATION_SCOPES = 128
DEFAULT_MAX_SCOPE_FILES = 10_000
DEFAULT_MAX_SCOPE_BYTES = 64 * 1024 * 1024
IDENTITY = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
RESERVATION_NAME = re.compile(r"issue-([1-9][0-9]{0,18})\.json")
FIELDS = {"schema", "issue", "input_identity", "base", "task_identity", "repository", "issue_id", "scopes"}


def _git(root, *args, allowed=(0,), input_bytes=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1")
    command = ["git", "--no-pager", "--literal-pathspecs", "-c", f"core.hooksPath={os.devnull}",
               "-c", "core.fsmonitor=false", "-c", "core.filemode=true", "-c", "core.ignoreStat=false",
               "-c", "core.sparseCheckout=false", "-c", "submodule.recurse=false",
               "-c", "fetch.recurseSubmodules=false", "-c", "protocol.allow=never", *args]
    try:
        result = subprocess.run(command, cwd=root, env=env, input=input_bytes, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("dispatch Git command unavailable") from exc
    if result.returncode not in allowed:
        raise ValueError("dispatch Git command failed: " + args[0])
    return result.stdout


def _git_path(root, *args):
    return Path(os.fsdecode(_git(root, "rev-parse", "--path-format=absolute", *args).removesuffix(b"\n")))


def _repository(root):
    if _git_path(root, "--show-toplevel").resolve() != root:
        raise ValueError("dispatch source must be the Git working-tree root")
    return _git_path(root, "--git-common-dir").resolve(strict=True)


def _commit(value):
    return isinstance(value, str) and COMMIT.fullmatch(value) is not None


def base_commit(source, ref):
    """Resolve a locally configured complete ref (or HEAD) to its commit."""
    root = Path(source).resolve(strict=True)
    _repository(root)
    if ref == "HEAD":
        object_id = "HEAD"
    elif isinstance(ref, str) and ref.startswith("refs/") and "\0" not in ref:
        _git(root, "check-ref-format", ref)
        object_id = _git(root, "show-ref", "--verify", "--hash", "--", ref).strip().decode("ascii")
        if not _commit(object_id):
            raise ValueError("invalid dispatch base ref")
    else:
        raise ValueError("invalid dispatch base ref")
    commit = _git(root, "rev-parse", "--verify", "--end-of-options", object_id + "^{commit}").strip().decode("ascii")
    if not _commit(commit):
        raise ValueError("invalid dispatch base commit")
    return commit


def _issue(number):
    if type(number) is not int or not 0 < number < 2**63:
        raise ValueError("invalid dispatch issue number")
    return "issue-" + str(number)


def _record(value, issue):
    if (not isinstance(value, dict) or value.keys() != FIELDS or value["schema"] != SCHEMA
            or _issue(value["issue"]) != _issue(issue) or not _commit(value["base"])
            or any(not isinstance(value[key], str) or not IDENTITY.fullmatch(value[key])
                   for key in ("input_identity", "task_identity"))):
        raise ValueError("invalid dispatch reservation")
    repository, issue_id, scopes = (value[key] for key in ("repository", "issue_id", "scopes"))
    if (not isinstance(repository, str) or not REPOSITORY.fullmatch(repository)
            or repository.split("/")[1] in {".", ".."} or type(issue_id) is not int or not 0 < issue_id < 2**63
            or not isinstance(scopes, list) or not 1 <= len(scopes) <= MAX_RESERVATION_SCOPES):
        raise ValueError("invalid dispatch reservation metadata")
    if len({_scope_path(scope) for scope in scopes}) != len(scopes):
        raise ValueError("duplicate dispatch reservation scopes")
    return value


def _directory(path, *, create=False):
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError("invalid dispatch state directory")
    return True


def _state_subdir(outer_state, name, *, create=False):
    outer = Path(outer_state)
    root = outer.parent.resolve() / outer.name
    if create:
        root.parent.mkdir(parents=True, exist_ok=True)
    _directory(root, create=create)
    directory = root / name
    _directory(directory, create=create)
    return directory


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate dispatch reservation fields")
    return result


def reservation(outer_state, issue):
    """Return an existing immutable reservation, or None for an absent record."""
    name = _issue(issue)
    path = _state_subdir(outer_state, "reservations") / (name + ".json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("invalid dispatch reservation file") from exc
    try:
        with os.fdopen(fd, "rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > MAX_RESERVATION_BYTES:
                raise ValueError("invalid dispatch reservation file")
            payload = stream.read(MAX_RESERVATION_BYTES + 1)
            current = path.lstat()
            if (len(payload) != opened.st_size or current.st_size != opened.st_size
                    or not os.path.samestat(opened, current)
                    or opened.st_mtime_ns != current.st_mtime_ns or opened.st_ctime_ns != current.st_ctime_ns):
                raise ValueError("dispatch reservation changed during read")
        return _record(json.loads(payload, object_pairs_hook=_unique_fields), issue)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("invalid dispatch reservation file") from exc


def reservations(outer_state):
    """Read all reservations, including issues absent from current configuration."""
    directory = _state_subdir(outer_state, "reservations")
    records = []
    try:
        entries = os.scandir(directory)
    except FileNotFoundError:
        return records
    with entries:
        for count, entry in enumerate(entries, start=1):
            if count > MAX_RESERVATION_ENTRIES:
                raise ValueError("dispatch reservation directory exceeds entry limit")
            if entry.name.startswith("issue-") and entry.name.endswith(".json"):
                match = RESERVATION_NAME.fullmatch(entry.name)
                if match is None:
                    raise ValueError("invalid dispatch reservation name")
                record = reservation(outer_state, int(match[1]))
                if record is None:
                    raise ValueError("dispatch reservation disappeared during discovery")
                records.append(record)
    return sorted(records, key=lambda record: record["issue"])


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def reserve(outer_state, issue, input_identity, base, task_identity, *, repository, issue_id, scopes):
    """Persist one reservation per issue, without replacing an existing record."""
    name = _issue(issue)
    expected = _record({"schema": SCHEMA, "issue": issue, "input_identity": input_identity,
                        "base": base, "task_identity": task_identity, "repository": repository,
                        "issue_id": issue_id, "scopes": scopes}, issue)
    expected["scopes"] = scopes.copy()
    payload = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode("ascii")
    if len(payload) > MAX_RESERVATION_BYTES:
        raise ValueError("dispatch reservation exceeds byte limit")
    directory = _state_subdir(outer_state, "reservations", create=True)
    path = directory / (name + ".json")
    existing = reservation(outer_state, issue)
    if existing is None:
        fd, temporary = tempfile.mkstemp(prefix=".dispatch-", dir=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, path, follow_symlinks=False)
            except FileExistsError:
                pass
        finally:
            os.unlink(temporary)
        existing = reservation(outer_state, issue)
    if existing != expected:
        raise ValueError("dispatch issue already reserved with different inputs")
    _sync_directory(directory)
    _sync_directory(directory.parent)
    return existing


def _registered_worktree(source, path):
    key = b"worktree " + os.fsencode(path)
    for record in _git(source, "worktree", "list", "--porcelain", "-z").split(b"\0\0"):
        fields = record.split(b"\0")
        if fields[0] == key:
            return fields[1:]
    return None


def _check_filters(root):
    filters = _git(root, "config", "--name-only", "--get-regexp",
                   r"^filter\..*\.(clean|smudge|process|required)$", allowed=(0, 1))
    if filters:
        raise ValueError("dispatch checkout does not support configured Git filters")


def _linked_to(path, common):
    dotgit = path / ".git"
    try:
        if not stat.S_ISREG(dotgit.lstat().st_mode) or _repository(path) != common:
            return False
        git_dir = _git_path(path, "--git-dir").resolve(strict=True)
        if git_dir.parent != common / "worktrees":
            return False
        backlink = Path(os.fsdecode((git_dir / "gitdir").read_bytes().removesuffix(b"\n")))
        return (git_dir / backlink).resolve() == dotgit
    except OSError:
        return False


def workspace(source, outer_state, record, *, create=False):
    """Find or create the issue's verified worktree, leaving prior work intact."""
    issue = record.get("issue") if isinstance(record, dict) else None
    name = _issue(issue)
    _record(record, issue)
    source = Path(source).resolve(strict=True)
    common = _repository(source)
    directory = _state_subdir(outer_state, "worktrees")
    path = directory / name
    present = _directory(path)
    registered = _registered_worktree(source, path)
    if not present and registered is None and not create:
        return path
    if reservation(outer_state, issue) != record:
        raise ValueError("dispatch worktree requires its durable reservation")
    if registered is None:
        if present:
            metadata = path.lstat()
            if (not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.geteuid()
                    or stat.S_IMODE(metadata.st_mode) != 0o700 or any(path.iterdir())):
                raise ValueError("dispatch worktree path is already occupied")
        if not create:
            return path
        _check_filters(source)
        _git(source, "cat-file", "-e", record["base"] + "^{commit}")
        if not present:
            _state_subdir(outer_state, "worktrees", create=True)
            try:
                path.mkdir(mode=0o700)
            except FileExistsError as exc:
                raise ValueError("dispatch worktree path is already occupied") from exc
        _git(source, "worktree", "add", "--detach", "--", str(path), record["base"])
        present = _directory(path)
        registered = _registered_worktree(source, path)
    if (not present or registered is None or b"detached" not in registered
            or b"HEAD " + record["base"].encode("ascii") not in registered
            or not _linked_to(path, common) or base_commit(path, "HEAD") != record["base"]):
        raise ValueError("dispatch worktree registration or base does not match reservation")
    if create and _changed_paths(path, record["base"])[0]:
        raise ValueError("dispatch worktree contains changes")
    return path


def _changed_paths(root, base):
    _check_filters(root)
    status = _git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                  "--ignored=traditional", "--ignore-submodules=all", "--no-renames")
    staged = _git(root, "diff", "--cached", "--name-only", "-z", "--no-ext-diff", "--no-textconv",
                  "--ignore-submodules=dirty", "--no-renames", base, "--")
    status_paths = [row[3:] for row in status.split(b"\0") if row]
    if any(name.endswith(b"/") for name in status_paths):
        raise ValueError("dispatch worktree contains unenumerated paths")
    staged_paths = set(filter(None, staged.split(b"\0")))
    changed = staged_paths.union(status_paths)
    staged_blobs = {}
    entries = _git(root, "ls-files", "-v", "--stage", "-z").split(b"\0")
    for entry in filter(None, entries):
        info, _, filename = entry.partition(b"\t")
        kind, mode, object_id, stage = info.split()
        if kind == b"S" or kind.islower():
            raise ValueError("dispatch worktree contains masked index entries")
        if filename in changed and (mode in {b"120000", b"160000"} or stage != b"0"):
            raise ValueError("dispatch worktree contains changed symlink, submodule, or unmerged index entries")
        if filename in staged_paths:
            staged_blobs[os.fsdecode(filename)] = object_id
        if mode == b"160000":
            link = root / os.fsdecode(filename)
            if link.is_symlink() or (link.exists() and (not link.is_dir() or any(link.iterdir()))):
                raise ValueError("dispatch worktree contains a populated submodule")
    return {os.fsdecode(name) for name in changed}, staged_blobs


def _scope_path(value):
    if not isinstance(value, str) or not value or "\0" in value:
        raise ValueError("invalid dispatch scope")
    path = PurePosixPath(value)
    if (not path.parts or path.is_absolute() or path.as_posix() != value or ".." in path.parts
            or any(part.casefold() == ".git" for part in path.parts)):
        raise ValueError("invalid dispatch scope")
    return path


def _scope_paths(scopes):
    if not isinstance(scopes, (list, tuple)) or not 1 <= len(scopes) <= MAX_RESERVATION_SCOPES:
        raise ValueError("invalid dispatch scopes")
    return tuple(_scope_path(scope) for scope in scopes)


def _validate_limits(max_files, max_bytes):
    if any(type(value) is not int or value < 1 for value in (max_files, max_bytes)):
        raise ValueError("invalid dispatch scope budget")


def _check_limits(files, size, max_files, max_bytes):
    if files > max_files:
        raise ValueError("dispatch scope file limit exceeded")
    if size > max_bytes:
        raise ValueError("dispatch scope byte limit exceeded")


def verify_base_scopes(source, scopes, base, *, max_files=DEFAULT_MAX_SCOPE_FILES, max_bytes=DEFAULT_MAX_SCOPE_BYTES):
    """Check literal scope components in the pinned tree before reserving work."""
    _validate_limits(max_files, max_bytes)
    source = Path(source).resolve(strict=True)
    _repository(source)
    if not _commit(base) or _git(source, "cat-file", "-t", base).strip() != b"commit":
        raise ValueError("invalid dispatch base commit")
    children = {}
    authorized = set(_scope_paths(scopes))
    for scope in authorized:
        while scope.parts:
            children.setdefault(scope.parent, set()).add(scope.name)
            scope = scope.parent
    trees = {PurePosixPath(): base}
    scoped_entries = {}
    for parent in sorted(children, key=lambda path: len(path.parts)):
        if parent not in trees:
            continue  # A missing component can be created within the authorized scope.
        entries = _git(source, "ls-tree", "--full-tree", "-l", "-z", trees[parent], "--", *sorted(children[parent]))
        for entry in filter(None, entries.split(b"\0")):
            metadata, _, name = entry.partition(b"\t")
            mode, _, object_id, size = metadata.split()
            path = parent / os.fsdecode(name)
            if mode in {b"120000", b"160000"}:
                raise ValueError("dispatch base scope crosses a symlink or submodule")
            if path in children:
                if mode != b"040000":
                    raise ValueError("dispatch base scope crosses a file")
                trees[path] = object_id.decode("ascii")
            if path in authorized and authorized.isdisjoint(path.parents):
                scoped_entries[path] = (mode, object_id, size)
    files = size_bytes = 0
    for mode, object_id, size in scoped_entries.values():
        if mode == b"040000":
            entries = _git(source, "ls-tree", "-r", "-l", "-z", object_id.decode("ascii"))
            sizes = (entry.partition(b"\t")[0].split()[-1] for entry in entries.split(b"\0") if entry)
        else:
            sizes = (size,)
        for size in sizes:
            files += 1
            size_bytes += int(size) if size != b"-" else 0
            _check_limits(files, size_bytes, max_files, max_bytes)


def _check_scope_path(root, relative):
    metadata = None
    for part in relative.parts:
        root /= part
        try:
            metadata = root.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError("dispatch scope crosses a symlink")
    return metadata


def verify_changes(workspace, scopes, base, *, max_files=DEFAULT_MAX_SCOPE_FILES, max_bytes=DEFAULT_MAX_SCOPE_BYTES):
    """Return changed paths under authorized scopes, or fail with the tree intact."""
    _validate_limits(max_files, max_bytes)
    root = Path(workspace)
    if root.is_symlink() or not _commit(base) or base_commit(root, "HEAD") != base:
        raise ValueError("dispatch worktree HEAD differs from reservation")
    root = root.resolve(strict=True)
    if _git(root, "symbolic-ref", "--quiet", "HEAD", allowed=(0, 1)):
        raise ValueError("dispatch worktree HEAD is not detached")
    authorized = _scope_paths(scopes)
    for scope in authorized:
        _check_scope_path(root, scope)
    changed, staged_blobs = _changed_paths(root, base)
    _check_limits(len(changed), 0, max_files, max_bytes)
    staged_sizes = {}
    if staged_blobs:
        object_ids = b"\n".join(staged_blobs.values()) + b"\n"
        records = _git(root, "cat-file", "--batch-check=%(objecttype) %(objectsize)", input_bytes=object_ids).splitlines()
        if len(records) != len(staged_blobs):
            raise ValueError("dispatch staged file sizes are incomplete")
        for name, record in zip(staged_blobs, records):
            kind, _, size = record.partition(b" ")
            if kind != b"blob" or not size.isdigit():
                raise ValueError("dispatch staged file size is unavailable")
            staged_sizes[name] = int(size)
    changed = sorted(changed)
    size_bytes = 0
    for name in changed:
        path = _scope_path(name)
        if not any(scope == path or scope in path.parents for scope in authorized):
            raise ValueError("dispatch worktree changed outside authorized scopes")
        metadata = _check_scope_path(root, path)
        size = metadata.st_size if metadata and stat.S_ISREG(metadata.st_mode) else 0
        size_bytes += max(size, staged_sizes.get(name, 0))
        _check_limits(len(changed), size_bytes, max_files, max_bytes)
    return tuple(changed)
