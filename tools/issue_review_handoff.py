"""Compare one exact Git candidate with sealed dispatch and independent PM review."""

import argparse
import errno
import hashlib
import json
import math
import os
import tempfile
import time
from pathlib import Path

if __package__:
    from . import issue_automation as automation, issue_rework as rework
else:
    import issue_automation as automation
    import issue_rework as rework

dispatch = automation.dispatch
runner = automation.runner
MAX_PM_RECORD = 256 * 1024
MAX_TREE_BYTES = 8 * 1024 * 1024
GIT_FILE_MODES = {b"100644", b"100755"}
TREE = b"40000"
GIT_TREE_MODES = GIT_FILE_MODES | {TREE, b"120000", b"160000"}


def _sha(payload):
    return hashlib.sha256(payload).hexdigest()


def _objects(source, identities, kind, limit):
    """Read immutable Git objects only after checking aggregate size and type."""
    if not identities:
        return {}, 0
    query = b"".join(oid + b"\n" for oid in identities)
    info = dispatch._git(source, "cat-file", "--batch-check", input_bytes=query).splitlines()
    sizes = []
    if len(info) != len(identities):
        raise ValueError("invalid Git object metadata")
    for oid, row in zip(identities, info):
        fields = row.split(b" ")
        if (len(fields) != 3 or fields[:2] != [oid, kind]
                or not fields[2].isdigit() or len(fields[2]) > 20):
            raise ValueError("missing or incompatible Git object")
        sizes.append(int(fields[2]))
    size = sum(sizes)
    if size > limit:
        raise ValueError("candidate Git object limit exceeded")
    data = dispatch._git(source, "cat-file", "--batch", input_bytes=query)
    objects, at = {}, 0
    for oid, row, length in zip(identities, info, sizes):
        header = row + b"\n"
        start = at + len(header)
        end = start + length
        if data[at:start] != header or data[end:end + 1] != b"\n":
            raise ValueError("invalid Git object stream")
        objects[oid] = data[start:end]
        at = end + 1
    if at != len(data):
        raise ValueError("invalid Git object stream")
    return objects, size


def _tree(data, object_width):
    entries, at, previous = {}, 0, b""
    while at < len(data):
        stop = data.index(b"\0", at)
        mode, name = data[at:stop].split(b" ", 1)
        oid = data[stop + 1:stop + 1 + object_width].hex().encode("ascii")
        order = name + (b"/" if mode == TREE else b"\0")
        if (mode not in GIT_TREE_MODES or not name or b"/" in name or name in {b".", b".."}
                or name in entries or order <= previous
                or len(oid) != object_width * 2):
            raise ValueError("invalid Git tree path")
        entries[name] = (mode, oid)
        previous = order
        at = stop + 1 + object_width
    return entries


def _commit(data, width):
    metadata, separator, _ = data.partition(b"\n\n")
    lines = metadata.split(b"\n")
    root = lines[0].removeprefix(b"tree ")
    if not separator or lines[0] == root or len(root) != width or not dispatch._commit(root.decode("ascii")):
        raise ValueError("invalid Git commit tree")
    parents = [line[7:] for line in lines[1:] if line.startswith(b"parent ")]
    if (lines[1:1 + len(parents)] != [b"parent " + parent for parent in parents]
            or any(line.startswith(b"tree ") for line in lines[1:])):
        raise ValueError("invalid Git commit ancestry")
    return root, parents


def _candidate_delta(source, before, after, expected):
    parents = {b""}
    for path in expected:
        parts = path.split(b"/")
        parents.update(b"/".join(parts[:end]) for end in range(1, len(parts)))
    delta, stack, remaining = {}, [(b"", before, after)], MAX_TREE_BYTES
    width = len(before) // 2
    absent = (None, None)
    while stack:
        prefix, old, new = stack.pop()
        if old == new:
            continue
        if prefix not in parents:
            return None
        trees, size = _objects(source, sorted({oid for oid in (old, new) if oid is not None}), b"tree", remaining)
        remaining -= size
        left = _tree(trees[old], width) if old is not None else {}
        right = _tree(trees[new], width) if new is not None else {}
        for name in left.keys() | right.keys():
            prior, current = left.get(name, absent), right.get(name, absent)
            if prior == current:
                continue
            path = prefix + b"/" + name if prefix else name
            if prior[0] == TREE or current[0] == TREE:
                stack.append((path, prior[1] if prior[0] == TREE else None,
                              current[1] if current[0] == TREE else None))
                prior = absent if prior[0] == TREE else prior
                current = absent if current[0] == TREE else current
            if prior != current:
                if path not in expected:
                    return None
                delta[path] = (prior[0], *current)
    return delta


def _candidate_check(source, base, head, proof):
    if base != proof["base"]:
        return "candidate_base_mismatch"
    if len(head) != len(base) or head == base:
        return "candidate_head_mismatch"
    dispatch._repository(source)
    ids = [base.encode("ascii"), head.encode("ascii")]
    commits, _ = _objects(source, ids, b"commit", MAX_PM_RECORD)
    before, _ = _commit(commits[ids[0]], len(base))
    after, parents = _commit(commits[ids[1]], len(base))
    if parents != ids[:1]:
        return "candidate_parent_mismatch"
    expected = {os.fsencode(row["path"]): row for row in proof["changes"]["files"]}
    delta = _candidate_delta(source, before, after, expected)
    if delta is None or delta.keys() != expected.keys():
        return "candidate_paths_mismatch"
    blobs_to_check = {}
    for path, (old_mode, new_mode, oid) in delta.items():
        row = expected[path]
        if old_mode is not None and old_mode not in GIT_FILE_MODES:
            return "candidate_mode_mismatch"
        if row.get("deleted") is True:
            if new_mode is not None:
                return "candidate_mode_mismatch"
            continue
        mode = row["mode"]
        if mode & 0o7000 or new_mode != (b"100755" if mode & 0o100 else b"100644"):
            return "candidate_mode_mismatch"
        blobs_to_check[path] = oid
    limit = min(proof["limits"]["max_bytes"], dispatch.DEFAULT_MAX_SCOPE_BYTES)
    blobs, _ = _objects(source, sorted(set(blobs_to_check.values())), b"blob", limit)
    hashes = {oid: _sha(payload) for oid, payload in blobs.items()}
    if any(expected[path]["sha256"] != hashes[oid] for path, oid in blobs_to_check.items()):
        return "candidate_content_mismatch"
    return None


def _decision(snapshot, proof):
    review, raw_decision, raw_ack = snapshot
    decision = rework._decision(raw_decision)
    ack = dispatch._decode_record(raw_ack, "PM acknowledgement")
    identity = proof["input_identity"]
    if (not review.decode("utf-8").strip() or decision["id"] != identity
            or decision["binding"] != rework._binding(proof)
            or ack != {"id": identity, "review_sha256": _sha(review),
                       "decision_sha256": _sha(raw_decision), "verdict": decision["verdict"]}):
        raise ValueError("PM review does not match sealed dispatch")
    return decision


def _task(key, index, argv, timeout):
    return {"id": f"verify-{index}", "ticket": key, "owner": "independent verifier",
            "input_key": "candidate", "input_revision": key, "input_fingerprint": key,
            "scopes": ["."], "dependencies": [], "argv": argv, "timeout_seconds": timeout}


def _receipt(directory, key, commands):
    """Require the runner's exact terminal records in addition to the PM's command claims."""
    raw = rework._read_pm(directory.parent, directory.name, "seal.json", MAX_PM_RECORD)
    if raw is None:
        return None
    seal = dispatch._decode_record(raw, "verification seal")
    entries = seal.get("entries")
    if (seal.get("id") != key or not isinstance(entries, list) or len(entries) != len(commands)):
        raise ValueError("invalid verification seal")
    for i, (entry, command) in enumerate(zip(entries, commands)):
        if (not isinstance(entry, dict) or type(entry.get("timeout")) is not int
                or not 1 <= entry["timeout"] <= runner.MAX_TIMEOUT):
            raise ValueError("invalid verification entry")
        task = _task(key, i, command["argv"], entry["timeout"])
        identity = runner.identity(task)
        folder = directory / str(i)
        state = dispatch._decode_record(rework._read_pm(directory, str(i), "state.json", MAX_PM_RECORD),
                                        "verifier history")
        if (not state or state.get("schema") != runner.SCHEMA or not isinstance(state.get("history"), dict)):
            raise ValueError("missing verifier state")
        history = state["history"].get(identity)
        path = Path(runner._evidence_path(folder, task["id"], 1, identity))
        evidence = dispatch._decode_record(rework._read_pm(folder, "evidence", path.name, MAX_PM_RECORD),
                                           "verification command")
        if (not evidence or not isinstance(history, dict) or not isinstance(history.get("token"), str)
                or not history["token"] or history.get("state") != "succeeded"
                or any(type(history.get(field)) is not int or history[field] != 1 for field in ("attempt", "attempts"))
                or state.get("tasks") != {task["id"]: evidence}
                or not isinstance(state.get("run"), dict) or state["run"].get("dry_run") is not False
                or state["run"].get("token") != history["token"]
                or history.get("evidence_digest") != entry.get("digest")
                or history.get("evidence_path") != str(path) or entry.get("digest") != runner._digest(evidence)
                or evidence.get("state") != "succeeded" or evidence.get("identity") != identity
                or type(evidence.get("attempt")) is not int or evidence["attempt"] != 1
                or evidence.get("token") != history["token"] or evidence.get("evidence_path") != str(path)):
            raise ValueError("invalid verifier terminal evidence")
        result = evidence.get("command_result")
        if (not isinstance(result, dict) or result.get("outcome") != "exit"
                or type(result.get("exit_code")) is not int or result["exit_code"] != 0):
            raise ValueError("verification did not succeed")
    return _sha(raw)


def inspect_candidate(source, outer, home, issue, base, head):
    """Observe one candidate without running commands or publishing any state."""
    dispatch._issue(issue)
    if not dispatch._commit(base) or not dispatch._commit(head):
        raise ValueError("candidate requires full lowercase Git object IDs")
    source, outer, home = Path(source), Path(outer), Path(home)
    if any(path.anchor != "/" or ".." in path.parts for path in (source, outer, home)):
        raise ValueError("candidate review requires absolute local paths")
    result = {"issue": issue, "base": base, "head": head}
    try:
        proof = automation.read_dispatch_review(outer, issue)
    except FileNotFoundError:
        proof = None
    except (OSError, ValueError, RuntimeError):
        return dict(result, status="blocked", reason="sealed_dispatch_invalid")
    if proof is None:
        return dict(result, status="pending", reason="sealed_dispatch_unavailable")
    result.update(repository=proof["repository"], review_id=proof["id"])
    try:
        mismatch = _candidate_check(source, base, head, proof)
    except (OSError, ValueError, RuntimeError):
        return dict(result, status="blocked", reason="candidate_git_invalid")
    if mismatch:
        return dict(result, status="blocked", reason=mismatch)
    identity = proof["input_identity"]
    try:
        snapshot = rework._pm_bytes(home, identity)
        decision = None if None in snapshot else _decision(snapshot, proof)
    except (OSError, ValueError, RuntimeError):
        return dict(result, status="blocked", reason="independent_pm_review_invalid")
    receipt = None
    if decision and decision["verdict"] == "approved":
        key = automation._digest({"head": head, "base": base, "ack": _sha(snapshot[2]), "review_id": proof["id"]})
        result.update(verification_id=key, commands_sha256=automation._digest(decision["commands"]))
        directory = home / "pm-verifications" / key
        try:
            receipt = _receipt(directory, key, decision["commands"])
        except (OSError, ValueError, RuntimeError):
            return dict(result, status="blocked", reason="independent_verifier_evidence_invalid")
    if receipt is not None:
        # Finish the expensive Git comparison before the final mutable evidence reads.
        try:
            if _candidate_check(source, base, head, proof):
                raise ValueError("stale verification")
        except (OSError, ValueError, RuntimeError):
            return dict(result, status="blocked", reason="independent_verifier_evidence_changed")
    try:
        if automation.read_dispatch_review(outer, issue) != proof:
            return dict(result, status="blocked", reason="sealed_dispatch_changed")
    except (OSError, ValueError, RuntimeError):
        return dict(result, status="blocked", reason="sealed_dispatch_changed")
    if receipt is not None:
        # Re-read terminal evidence after both Git and sealed dispatch checks.
        try:
            if _receipt(directory, key, decision["commands"]) != receipt:
                raise ValueError("stale verification")
        except (OSError, ValueError, RuntimeError):
            return dict(result, status="blocked", reason="independent_verifier_evidence_changed")
    try:
        if rework._pm_bytes(home, identity) != snapshot:
            return dict(result, status="blocked", reason="independent_pm_review_changed")
    except (OSError, ValueError, RuntimeError):
        return dict(result, status="blocked", reason="independent_pm_review_changed")
    if decision is None:
        return dict(result, candidate_match=True, status="pending", reason="independent_pm_review_unavailable")
    result.update(candidate_match=True, pm_acknowledgement="matched")
    if decision["verdict"] == "rework":
        return dict(result, status="blocked", reason="independent_pm_rework")
    if not proof["worker_report_sha256"]:
        return dict(result, status="pending", reason="worker_report_unavailable")
    if receipt is None:
        return dict(result, status="pending", reason="independent_verifier_evidence_unavailable")
    return dict(result, status="eligible", reason="exact_candidate_verified", verification_sha256=receipt)


def _checkout(source, root, head):
    # Keep the caller's index, files and worktree registrations untouched.
    objects = dispatch._repository(Path(source)) / "objects"
    if "\n" in str(objects) or "\r" in str(objects):
        raise ValueError("unsupported Git object directory")
    checkout = root / "checkout"
    checkout.mkdir()
    dispatch._git(checkout, "init", "-q", "--template=", "--object-format=" + ("sha1" if len(head) == 40 else "sha256"))
    (checkout / ".git/objects/info/alternates").write_text(str(objects) + "\n")
    dispatch._git(checkout, "checkout", "--quiet", "--detach", head)
    return checkout


def _clean(checkout, head):
    return (dispatch.base_commit(checkout, "HEAD") == head
            and not dispatch._git(checkout, "status", "--porcelain", "--untracked-files=all", "--ignored"))


def verify_candidate(source, outer, home, issue, base, head, commands, *, timeout=120):
    """Run caller-selected checks only. Both commands and candidate code require caller trust."""
    args = source, outer, home, issue, base, head
    observed = inspect_candidate(*args)
    if observed["reason"] not in ("independent_verifier_evidence_unavailable", "exact_candidate_verified"):
        return observed
    commands = list(commands)
    claims = [{"argv": argv, "exit_code": 0} for argv in commands]
    if (type(timeout) is not int or not 1 <= timeout <= runner.MAX_TIMEOUT
            or automation._digest(claims) != observed["commands_sha256"]):
        return dict(observed, status="blocked", reason="trusted_verification_commands_mismatch")
    if observed["status"] == "eligible":
        return observed
    key = observed["verification_id"]
    parent = Path(home) / "pm-verifications"
    directory = parent / key
    entries = []
    try:
        with dispatch._pinned_directory(parent, "PM verifications", create=True) as fd:
            if not rework._owned(os.fstat(fd)):
                raise ValueError("unsafe verification directory")
            try:
                os.mkdir(key, 0o700, dir_fd=fd)
            except FileExistsError:
                return dict(observed, status="pending", reason="verification_in_progress_or_interrupted")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            checkout = _checkout(source, root, head)
            env = {"HOME": str(root), "TMPDIR": str(root), "PATH": os.defpath,
                   "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                   "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1"}
            deadline = time.monotonic() + timeout
            for i, argv in enumerate(commands):
                seconds = min(timeout, math.ceil(deadline - time.monotonic()))
                if seconds <= 0 or not _clean(checkout, head):
                    return dict(observed, status="blocked", reason="verification_checkout_or_timeout")
                task = _task(key, i, argv, seconds)
                manifest = root / "checks.json"
                runner._atomic_write(manifest, {"schema": runner.SCHEMA, "tasks": [task]})
                state = runner.run(manifest, directory / str(i), env=env, cwd=checkout)
                result = state["history"].get(runner.identity(task), {})
                if result.get("state") != "succeeded" or time.monotonic() > deadline:
                    return dict(observed, status="blocked", reason="independent_verification_failed")
                entries.append({"digest": result["evidence_digest"], "timeout": seconds})
            if not _clean(checkout, head) or inspect_candidate(*args) != observed:
                return dict(observed, status="blocked", reason="verification_inputs_changed")
            runner._atomic_write(directory / "seal.json", {"id": key, "entries": entries})
    except (OSError, ValueError, RuntimeError):
        return dict(observed, status="blocked", reason="independent_verification_unavailable")
    return inspect_candidate(*args)


def _permission_denied(command):
    # EX_NOPERM (77) is the explicit protocol for an adapter whose connection
    # was denied after process creation. Ordinary nonzero exits do not qualify.
    return ((command.get("outcome") == "spawn_error" and command.get("errno") in (errno.EPERM, errno.EACCES))
            or (command.get("outcome") == "exit" and command.get("exit_code") == 77))


def _denial_matches(directory, receipt, binding):
    if (not receipt or receipt.get("binding") != binding or receipt.get("reason") != "nested_permission_denied"):
        return False
    stage = directory / "nested"
    raw = rework._read_pm(directory, "nested", "state.json", MAX_PM_RECORD)
    state = dispatch._decode_record(raw, "nested reviewer state")
    record = (state or {}).get("tasks", {}).get("verify-0", {})
    identity = record.get("identity")
    if not isinstance(identity, str) or not runner.IDENTITY.fullmatch(identity):
        return False
    expected = Path(runner._evidence_path(stage, "verify-0", 1, identity))
    evidence = rework._read_pm(stage, "evidence", expected.name, MAX_PM_RECORD)
    return (record.get("state") == "failed" and record.get("attempt") == 1
            and record.get("evidence_path") == str(expected)
            and receipt.get("terminal_sha256") == automation._digest(record)
            and dispatch._decode_record(evidence, "nested reviewer outcome") == record
            and _permission_denied(record.get("command_result", {})))


def request_review(source, outer, home, issue, base, head, argv, *, separate=False, timeout=120):
    """Start one caller-authorized reviewer per stage, never authorize a merge."""
    args = source, outer, home, issue, base, head
    runner._argv(argv, "review command")
    if type(timeout) is not int or not 1 <= timeout <= runner.MAX_TIMEOUT:
        raise ValueError("invalid review timeout")
    observed = inspect_candidate(*args)
    if observed["reason"] != "independent_pm_review_unavailable":
        return observed
    proof = automation.read_dispatch_review(outer, issue)
    if not proof or proof["id"] != observed["review_id"] or not proof["worker_report_sha256"]:
        return dict(observed, status="blocked", reason="implementation_report_unavailable")
    # Deduplicate even when another commit has the same content. The exact head
    # remains part of the receipt and cannot inherit the earlier review.
    key = proof["id"]
    root = Path(home) / "pm-review-starts"
    directory = root / key
    binding = {name: proof[name] for name in ("base", "issue", "input_identity", "scopes",
               "implementation_state", "terminal_evidence_sha256", "worker_report_sha256")}
    binding.update(head=head, review_id=key, changes_sha256=automation._digest(proof["changes"]))
    stage = "separate" if separate else "nested"
    with dispatch._pinned_directory(root, "review starts", create=True) as fd:
        if not rework._owned(os.fstat(fd)):
            raise ValueError("unsafe review start directory")
        if not separate:
            try:
                os.mkdir(key, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
    if separate:
        raw = rework._read_pm(root, key, "nested.json", MAX_PM_RECORD)
        if raw is None:
            return dict(observed, reason="nested_outcome_unknown")
        receipt = dispatch._decode_record(raw, "nested review attempt")
        if not _denial_matches(directory, receipt, binding):
            return dict(observed, reason="no_matching_review_handoff")
    with dispatch._pinned_directory(directory, "review start") as fd:
        if not rework._owned(os.fstat(fd)):
            raise ValueError("unsafe review attempt directory")
        try:
            os.mkdir(stage, 0o700, dir_fd=fd)
        except FileExistsError:
            return dict(observed, reason="review_already_requested")
    if inspect_candidate(*args) != observed:
        return dict(observed, status="blocked", reason="review_input_changed")
    attempt = directory / stage
    manifest = attempt / "manifest.json"
    task = _task(key, 0, argv, timeout)
    runner._atomic_write(manifest, {"schema": runner.SCHEMA, "tasks": [task]})
    # A caller supplies a trusted local command. Only pass a descriptor for the
    # already sealed implementation, never a command sourced from the ticket.
    runner._atomic_write(attempt / "binding.json", binding)
    env = dict(PATH=os.defpath, PYTHONDONTWRITEBYTECODE="1", JJAMTONG_REVIEW_BINDING=str(attempt / "binding.json"))
    result = runner.run(manifest, attempt, cwd=directory, env=env)
    record = result["tasks"][task["id"]]
    command = record.get("command_result", {})
    reason = "review_command_finished" if record["state"] == "succeeded" else "review_command_failed"
    if not separate and _permission_denied(command):
        reason = "nested_permission_denied"
    runner._atomic_write(directory / (stage + ".json"),
                         dict(binding=binding, reason=reason, terminal_sha256=automation._digest(record)))
    current = inspect_candidate(*args)
    if current != observed:
        return current
    return dict(observed, reason=reason)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--outer-state", required=True)
    parser.add_argument("--pm-home", required=True)
    parser.add_argument("--issue", type=int, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--nested-review", type=json.loads, help="trusted reviewer argv as JSON")
    action.add_argument("--separate-review", type=json.loads, help="trusted fallback reviewer argv as JSON")
    action.add_argument("--verify-argv", action="append", type=json.loads, help="trusted command as a JSON array, repeated in order")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    try:
        candidate = args.source, args.outer_state, args.pm_home, args.issue, args.base, args.head
        if args.nested_review is not None or args.separate_review is not None:
            separate = args.separate_review is not None
            result = request_review(*candidate, args.separate_review if separate else args.nested_review,
                                    separate=separate, timeout=args.timeout)
        else:
            result = (verify_candidate(*candidate, args.verify_argv, timeout=args.timeout)
                      if args.verify_argv else inspect_candidate(*candidate))
    except (OSError, ValueError, RuntimeError):
        result = {"status": "blocked", "reason": "invalid_candidate_review_arguments"}
    print(json.dumps(result, sort_keys=True))
    return {"eligible": 0, "pending": 1, "blocked": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
