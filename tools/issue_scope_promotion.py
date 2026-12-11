"""Preview or explicitly apply one independently reviewed local issue scope."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

if __package__:
    from . import issue_automation as automation
else:
    import issue_automation as automation


REVIEW_SCHEMA = "jjamtong.issue-automation.scope-review.v1"
APPROVAL_SCHEMA = "jjamtong.issue-automation.scope-approval.v1"
REVIEW_FIELDS = {"schema", "repository", "profile", "handoff_id", "issue", "issue_id", "issue_sha256",
                 "base_ref", "base", "paths", "evidence"}
APPROVAL_FIELDS = {"schema", "decision", "review_sha256"}
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_REVIEW_BYTES = 16 * 1024


def _read_local(path, limit):
    if path.resolve(strict=True) != path:
        raise ValueError("scope promotion input path crosses a symbolic link")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
                or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH) or metadata.st_size > limit):
            raise ValueError("invalid local scope promotion file")
        data = stream.read(limit + 1)
        current = path.lstat()
        if (not os.path.samestat(metadata, current) or len(data) != metadata.st_size
                or (metadata.st_size, metadata.st_mtime_ns, metadata.st_ctime_ns)
                != (current.st_size, current.st_mtime_ns, current.st_ctime_ns)):
            raise ValueError("local scope promotion file changed during read")
    return data


def _object(data):
    def fields(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate local scope promotion fields")
        return result

    def reject_constant(_):
        raise ValueError("invalid local scope promotion number")

    value = json.loads(data.decode("utf-8"), object_pairs_hook=fields, parse_constant=reject_constant)
    if not isinstance(value, dict):
        raise ValueError("invalid local scope promotion JSON")
    return value


def _validated_config(data):
    # Reuse the scheduler's exact config/path validation without staging inside its state directory.
    with tempfile.TemporaryDirectory(prefix="jjamtong-scope-preview-") as directory:
        path = Path(directory) / "config.json"
        path.write_bytes(data)
        return automation.load_config(path)


def _require_local_inputs(config, paths):
    source = Path(config["source_root"])
    for path in paths:
        if not path.is_relative_to(source / ".local"):
            raise ValueError("scope promotion inputs must be under the source .local directory")
        relative = str(path.relative_to(source))
        ignored = subprocess.run(["git", "check-ignore", "-q", "--", relative], cwd=source, capture_output=True)
        tracked = subprocess.run(["git", "ls-files", "--", relative], cwd=source, capture_output=True)
        if ignored.returncode or tracked.returncode or tracked.stdout:
            raise ValueError("scope promotion inputs must be Git ignored and untracked")


def _lock_file(path):
    metadata = path.lstat()
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.geteuid()
            or metadata.st_nlink != 1 or metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        raise ValueError("invalid scope promotion lock file")
    return metadata


@contextmanager
def _lock_coordinator(path):
    """Acquire the scheduler's existing flock without rewriting its PID marker."""
    fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(fd)
        if not os.path.samestat(metadata, _lock_file(path)):
            raise ValueError("scope promotion lock file changed")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("local coordinator is already running") from exc
        if not os.path.samestat(metadata, _lock_file(path)):
            raise ValueError("scope promotion lock file changed")
        yield metadata
    finally:
        os.close(fd)


def issue_revision(issue):
    """Build the exact candidate revision for a local review without publishing issue text."""
    return automation._digest({key: issue.get(key) for key in ("number", "id", "title", "body")})


def _review(review_bytes, approval_bytes, config, profile):
    review, approval = _object(review_bytes), _object(approval_bytes)
    if (approval.keys() != APPROVAL_FIELDS or approval["schema"] != APPROVAL_SCHEMA
            or approval["decision"] != "approved"
            or approval["review_sha256"] != hashlib.sha256(review_bytes).hexdigest()):
        raise ValueError("independent approval does not match the scope review")
    repository = (config["repository_owner"] + "/" + config["repository_name"]).casefold()
    if (review.keys() != REVIEW_FIELDS or review["schema"] != REVIEW_SCHEMA
            or review["repository"] != repository or review["profile"] != str(profile)
            or review["base_ref"] != config["dispatch_base_ref"]
            or any(type(review[key]) is not int or not 0 < review[key] < 2**63 for key in ("issue", "issue_id"))
            or any(not isinstance(review[key], str) or not SHA256.fullmatch(review[key])
                   for key in ("issue_sha256", "handoff_id"))
            or not isinstance(review["evidence"], str) or not review["evidence"].strip()):
        raise ValueError("scope review does not match this local profile")
    return review


def _candidate_root(receipt, review, config):
    roadmap = receipt["roadmap"]
    group = roadmap.get("needs_trusted_scope")
    rows = group.get("issues") if isinstance(group, dict) else None
    roots = config["roadmap_root_issue_numbers"]
    if (receipt.get("repository_owner") != config["repository_owner"].casefold()
            or receipt.get("repository_name") != config["repository_name"].casefold()
            or receipt.get("gh_account") != config["gh_account"].casefold()
            or roadmap.get("root_issue_numbers") != roots or not isinstance(rows, list)):
        raise ValueError("roadmap handoff does not match this local profile")
    matching = [row for row in rows if isinstance(row, dict) and type(row.get("issue")) is int
                and row["issue"] == review["issue"]]
    if (len(matching) != 1 or matching[0].get("reason") != "scope_not_approved"
            or type(matching[0].get("root")) is not int or matching[0]["root"] not in roots):
        raise ValueError("roadmap handoff does not list the issue for scope review")
    return matching[0]["root"]


def _confirmation(config, client, review, root, outer):
    number = review["issue"]
    if automation.dispatch.reservation(outer, number) is not None:
        raise ValueError("reviewed issue already has a dispatch reservation")
    # Test only the reviewed scope for selection. The dispatcher still receives
    # the full queue, history and reservations to validate every prerequisite.
    key = str(number)
    candidate_config = dict(config, task_scopes={key: config["task_scopes"][key]})
    decision, issues, prepared = automation._check_queue(candidate_config, client)
    if prepared is None or decision.get("issue") != number or decision["status"] != "ready":
        reasons = decision.get("pm_exclusions", {})
        reason = reasons.get(number, decision.get("reason", "not_selected"))
        raise ValueError("reviewed issue is not currently dispatchable: " + reason)
    issue = prepared[2]
    if [label for label in issue["labels"] if label.startswith("kind:")] != ["kind:task"]:
        raise ValueError("reviewed issue is not currently dispatchable: task_kind_required")
    if (issue["id"] != review["issue_id"] or issue_revision(issue) != review["issue_sha256"]
            or decision["dispatch_base"] != review["base"] or prepared[0]["scopes"] != review["paths"]):
        raise ValueError("reviewed issue content, identity, base or scope changed")
    ancestry = decision.get("roadmap_ancestry")
    if ancestry is None:
        # A ready issue bypasses fallback traversal in the scheduler.
        open_issues = {row["number"]: row for row in automation._open_queue(issues)}
        leaves, _, _ = automation._roadmap_index(config, open_issues)
        if number in leaves:
            ancestry = automation._roadmap_ancestry(client, config, open_issues, leaves[number],
                                                    automation._roadmap_read_budget(), {})
    if not ancestry or ancestry[0][0] != root:
        raise ValueError("reviewed issue is no longer a leaf in its roadmap")
    return decision, ancestry


def promote_scope(config_path, review_path, approval_path, *, apply=False, client=None):
    """Evaluate an explicit trusted local approval. Only apply writes a profile."""
    if approval_path is None:
        raise ValueError("scope promotion requires separate local approval")
    profile, proposal, approval = (Path(value).expanduser().absolute()
                                   for value in (config_path, review_path, approval_path))
    inputs = (profile, proposal, approval)
    limits = (automation.MAX_CONFIG_BYTES, MAX_REVIEW_BYTES, MAX_REVIEW_BYTES)
    raw_profile = _read_local(profile, limits[0])
    original = _object(raw_profile)
    config = _validated_config(raw_profile)
    _require_local_inputs(config, inputs)
    if not config.get("roadmap_root_issue_numbers"):
        raise ValueError("scope promotion requires an isolated roadmap profile")

    outer = Path(config["state_dir"]) / "issue-automation"
    lock_path = outer / "coordinator.lock"
    if outer.resolve() != outer or lock_path in inputs:
        raise ValueError("invalid scope promotion lock path")
    if os.path.lexists(lock_path):
        _lock_file(lock_path)
    snapshots = (raw_profile, _read_local(proposal, limits[1]), _read_local(approval, limits[2]))
    review = _review(snapshots[1], snapshots[2], config, profile)
    handoff_path = outer / "pm-review-handoffs" / (review["handoff_id"] + ".json")
    handoff = _read_local(handoff_path, automation.MAX_PM_HANDOFF_BYTES)
    root = _candidate_root(automation.read_roadmap_handoff(handoff, handoff_path.stem), review, config)

    def same_inputs():
        return (_read_local(handoff_path, automation.MAX_PM_HANDOFF_BYTES) == handoff
                and all(_read_local(path, limit) == saved
                        for path, limit, saved in zip(reversed(inputs), reversed(limits), reversed(snapshots))))

    with _lock_coordinator(lock_path) as held_lock:
        if not same_inputs():
            raise ValueError("local inputs changed before scope promotion")
        if automation.dispatch.base_commit(config["source_root"], review["base_ref"]) != review["base"]:
            raise ValueError("reviewed base is stale")

        number, paths = str(review["issue"]), review["paths"]
        result = {"ok": True, "status": "preview", "issue": review["issue"], "issue_id": review["issue_id"],
                  "base": review["base"], "paths": paths, "handoff_id": handoff_path.stem,
                  "review_sha256": hashlib.sha256(snapshots[1]).hexdigest()}
        current = config["task_scopes"].get(number)
        if current is not None:
            if current != paths:
                raise ValueError("review would replace an existing scope")
            return dict(result, status="already_applied")
        payload = (automation._canonical(dict(original, task_scopes={**original["task_scopes"], number: paths}))
                   + "\n").encode("ascii")
        staged = _validated_config(payload)
        if staged["task_scopes"][number] != paths:
            raise ValueError("scope review requires a normalized ordered path list")

        client = client or automation.GhClient(config["gh_account"], config["max_github_bytes"])
        first = _confirmation(staged, client, review, root, outer)
        decision, ancestry = first
        result.update(roadmap_ancestry=ancestry, prerequisite_sha256=decision["prerequisite_sha256"],
                      dependencies=decision["dependencies"], dependency_count=decision["dependency_count"])
        if ((apply and first != _confirmation(staged, client, review, root, outer))
                or automation.dispatch.base_commit(config["source_root"], review["base_ref"]) != review["base"]
                or not same_inputs() or not os.path.samestat(held_lock, _lock_file(lock_path))):
            raise ValueError("scope promotion inputs changed during confirmation")
        if not apply:
            return result
        automation._write(profile, payload)
        automation.dispatch._sync_directory(profile.parent)
        return dict(result, status="applied")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--review", required=True)
    parser.add_argument("--approval")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = promote_scope(args.config, args.review, args.approval, apply=args.apply)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
