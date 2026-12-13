"""Discover, preview or explicitly apply a local issue scope."""

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import issue_automation as automation
else:
    import issue_automation as automation


REVIEW_SCHEMA = "jjamtong.issue-automation.scope-review.v1"
APPROVAL_SCHEMA = "jjamtong.issue-automation.scope-approval.v1"
CANDIDATE_SCHEMA = "jjamtong.issue-automation.scope-candidate.v1"
CATALOG_SCHEMA = "jjamtong.issue-automation.scope-review-catalog.v1"
BROKER_DECISION_SCHEMA = "jjamtong.issue-automation.scope-review-decision.v2"
CATALOG_FIELDS = {"schema", "repository", "entries"}
CATALOG_ENTRY_FIELDS = {"issue", "issue_id", "issue_sha256", "paths", "acceptance", "verification"}
VERDICT_FIELDS = {"candidate_id", "review_sha256", "verdict", "reason"}
SCOPE_SLOT_SECONDS = 900
REVIEW_FIELDS = {"schema", "repository", "profile", "handoff_id", "issue", "issue_id", "issue_sha256",
                 "base_ref", "base", "paths", "evidence"}
APPROVAL_FIELDS = {"schema", "decision", "review_sha256"}
SHA256 = re.compile(r"[0-9a-f]{64}")
MAX_REVIEW_BYTES = 16 * 1024


class ScopeReviewRejected(ValueError):
    """An optional review was rejected before any profile publication."""

    def __init__(self, message, *, reason="invalid_review"):
        super().__init__(message)
        self.reason = reason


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


def _require_profile_digest(raw, expected):
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("scope preflight profile changed")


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


def _candidate_context(config, profile):
    return {"schema": CANDIDATE_SCHEMA, "status": "needs_trusted_scope",
            "repository": (config["repository_owner"] + "/" + config["repository_name"]).casefold(),
            "gh_account": config["gh_account"].casefold(), "profile": str(profile),
            "roots": config["roadmap_root_issue_numbers"], "base_ref": config["dispatch_base_ref"]}


def _catalog_entries(config):
    authority = config.get("scope_preflight", {}).get("review_authority")
    if authority is None:
        raise ValueError("operator scope catalog is not configured")
    path = Path(authority["catalog"])
    _require_local_inputs(config, (path,))
    raw = _read_local(path, automation.MAX_CONFIG_BYTES)
    try:
        catalog = _object(raw)
    except RecursionError as exc:
        raise ValueError("invalid local scope review catalog") from exc
    repository = (config["repository_owner"] + "/" + config["repository_name"]).casefold()
    if (catalog.keys() != CATALOG_FIELDS or catalog["schema"] != CATALOG_SCHEMA
            or catalog["repository"] != repository or not isinstance(catalog["entries"], list)):
        raise ValueError("invalid local scope review catalog")
    entries = {}
    for entry in catalog["entries"]:
        if (not isinstance(entry, dict) or entry.keys() != CATALOG_ENTRY_FIELDS
                or any(type(entry[key]) is not int or not 0 < entry[key] < 2**63 for key in ("issue", "issue_id"))
                or entry["issue"] in entries or not isinstance(entry["issue_sha256"], str)
                or not SHA256.fullmatch(entry["issue_sha256"])
                or any(not isinstance(entry[key], str) or not entry[key].strip() or len(entry[key]) > 2048
                       for key in ("acceptance", "verification"))):
            raise ValueError("invalid scope review catalog entry")
        paths = entry["paths"]
        normalized = [str(scope) for scope in automation.dispatch._scope_paths(paths)]
        if paths != sorted(set(normalized)):
            raise ValueError("scope catalog requires exact normalized path lists")
        entries[entry["issue"]] = entry
    return entries


def _catalog_entry(entries, number, issue_id, revision):
    entry = entries.get(number)
    if entry is not None and entry["issue_id"] == issue_id and entry["issue_sha256"] == revision:
        return entry


def scope_catalog_entry(config, candidate):
    """Return only the catalog entry for this exact hosted candidate revision."""
    return _catalog_entry(_catalog_entries(config), candidate["issue"], candidate["issue_id"], candidate["issue_sha256"])


def broker_decision_binding(config, entry):
    settings = config["scope_preflight"]
    authority = settings["review_authority"]
    return {"schema": BROKER_DECISION_SCHEMA, "model": authority["model"], "reviewer": authority["reviewer"],
            "release": settings["release"], "profile_sha256": config["_raw_digest"],
            "catalog_entry_sha256": automation._digest(entry)}


def broker_record_stem(candidate_id, binding):
    return candidate_id + "." + automation._digest(binding)


def _check_broker_authority(config, review, review_raw, candidate, decision_path):
    try:
        entry = scope_catalog_entry(config, candidate)
        if entry is None:
            raise ValueError("operator scope catalog entry was withdrawn")
        decision = _object(_read_local(decision_path, MAX_REVIEW_BYTES))
        expected = broker_decision_binding(config, entry)
        stem = broker_record_stem(candidate["id"], expected)
        expected.update(candidate_id=candidate["id"], review_sha256=hashlib.sha256(review_raw).hexdigest(), verdict="approve")
        if (decision_path != Path(config["scope_preflight"]["review_dir"]) / (stem + ".decision.json")
                or entry["paths"] != review["paths"]
                or review["evidence"] != automation._canonical({key: entry[key] for key in ("acceptance", "verification")})
                or decision.keys() != expected.keys() | {"reason", "slot"}
                or any(decision[key] != value for key, value in expected.items())
                or not isinstance(decision["reason"], str) or not 0 < len(decision["reason"].strip()) <= 2048
                or type(decision["slot"]) is not int or not 0 < decision["slot"] <= int(time.time())
                or decision["slot"] % SCOPE_SLOT_SECONDS):
            raise ValueError("scope decision is not bound to current operator authority")
    except (OSError, ValueError, RecursionError) as exc:
        raise ScopeReviewRejected("operator scope catalog or independent proof changed", reason="review_authority_changed") from exc


def _lock_path(config, inputs):
    outer = Path(config["state_dir"]) / "issue-automation"
    lock_path = outer / "coordinator.lock"
    if outer.resolve() != outer or lock_path in inputs:
        raise ValueError("invalid scope promotion lock path")
    return lock_path


def _ancestry_ids(ancestry):
    identities = [[number, identity] for number, identity, _ in ancestry]
    if any(value >= 2**63 for row in identities for value in row):
        raise ValueError("scope candidate ancestry identity exceeds limit")
    return identities


def _scope_candidate(config, client, profile, base, entries):
    state = automation.runner.read_state(Path(config["state_dir"]) / "runner")
    open_issues = {row["number"]: row for row in automation._open_queue(automation._open_issues(client, config))}
    reservations, recovery = automation._dispatch_reservations(config, state, open_issues)
    if recovery is not None:
        return {"status": "no_scope_candidate", "reason": "recovery_required"}, {}
    leaves, _, _ = automation._roadmap_index(config, open_issues)
    priorities = {number: index for index, number in enumerate(config["priority_issue_numbers"])}
    roots = {number: index for index, number in enumerate(config["roadmap_root_issue_numbers"])}
    before_page = automation._roadmap_read_budget()
    verified_links = {}
    excluded = {}
    for number in sorted(leaves, key=lambda n: (priorities.get(n, len(priorities)), roots[leaves[n][0]], n)):
        issue = open_issues[number]
        if (number in roots or str(number) in config["task_scopes"]
                or automation._statuses(issue) not in (["status:ready"], ["status:backlog"])
                or [label for label in automation._labels(issue) if label.startswith("kind:")] != ["kind:task"]):
            continue
        revision = issue_revision(issue)
        if entries is not None:
            entry = _catalog_entry(entries, number, issue["id"], revision)
            if entry is None:
                excluded[number] = "no_exact_operator_scope"
                continue
            try:
                automation.dispatch.verify_literal_files(config["source_root"], entry["paths"], base)
            except ValueError:
                excluded[number] = "operator_scope_not_supported_at_base"
                continue
        if number in reservations or automation._terminal_interruption(config, issue, state):
            excluded[number] = "previous_dispatch_requires_review"
            continue
        reason, evidence = automation._dispatch_prerequisites(config, client, issue, before_page=before_page)
        if reason is not None:
            excluded[number] = reason
            continue
        ancestry = automation._roadmap_ancestry(client, config, open_issues, leaves[number], before_page, verified_links)
        candidate = {**_candidate_context(config, profile), "base": base, "issue": number,
                     "issue_id": issue["id"], "issue_sha256": revision, "ancestry": _ancestry_ids(ancestry),
                     "prerequisite_sha256": automation._digest(evidence)}
        return dict(candidate, id=automation._digest(candidate)), excluded
    return {"status": "no_scope_candidate"}, excluded


def discover_scope(config_path, *, client=None, expected_profile_sha256=None, catalog_aware=False):
    """Return one candidate from the configured roadmap without writing local state."""
    profile = Path(config_path).expanduser().absolute()
    raw = _read_local(profile, automation.MAX_CONFIG_BYTES)
    _require_profile_digest(raw, expected_profile_sha256)
    _object(raw)
    config = _validated_config(raw)
    _require_local_inputs(config, (profile,))
    if not config.get("roadmap_root_issue_numbers"):
        raise ValueError("scope discovery requires an isolated roadmap profile")
    lock_path = _lock_path(config, (profile,))
    lock = _lock_coordinator(lock_path) if os.path.lexists(lock_path) else nullcontext()
    with lock as held_lock:
        base = automation.dispatch.base_commit(config["source_root"], config["dispatch_base_ref"])
        client = client or automation.GhClient(config["gh_account"], config["max_github_bytes"])
        entries = None
        if catalog_aware:
            try:
                entries = _catalog_entries(config)
            except (OSError, ValueError) as exc:
                raise ScopeReviewRejected("trusted scope catalog is unavailable", reason="review_authority_unavailable") from exc
        result, excluded = _scope_candidate(config, client, profile, base, entries)
        bounded = dict(list(excluded.items())[:automation.MAX_PM_HANDOFF_REFS])
        if not catalog_aware and result["status"] == "no_scope_candidate" and "reason" not in result:
            result.update(excluded_count=len(excluded), exclusions=bounded)
        if len(automation._canonical(result)) + 1 > automation.MAX_PM_HANDOFF_BYTES:
            raise ValueError("scope candidate receipt exceeds byte limit")
        if (_read_local(profile, automation.MAX_CONFIG_BYTES) != raw
                or automation.dispatch.base_commit(config["source_root"], config["dispatch_base_ref"]) != base
                or (held_lock is None and os.path.lexists(lock_path))
                or (held_lock is not None and not os.path.samestat(held_lock, _lock_file(lock_path)))):
            raise ValueError("scope discovery inputs changed during observation")
        if catalog_aware:
            return {"candidate": result, "scope_excluded_count": len(excluded), "scope_exclusions": bounded}
        return result


def _review(review_bytes, approval_bytes, config, profile):
    try:
        review, approval = _object(review_bytes), _object(approval_bytes)
    except (ValueError, RecursionError) as exc:
        raise ScopeReviewRejected("invalid local scope review or approval JSON") from exc
    if (approval.keys() != APPROVAL_FIELDS or approval["schema"] != APPROVAL_SCHEMA
            or approval["decision"] != "approved"
            or approval["review_sha256"] != hashlib.sha256(review_bytes).hexdigest()):
        raise ScopeReviewRejected("independent approval does not match the scope review", reason="approval_mismatch")
    repository = (config["repository_owner"] + "/" + config["repository_name"]).casefold()
    if (review.keys() != REVIEW_FIELDS or review["schema"] != REVIEW_SCHEMA
            or review["repository"] != repository or review["profile"] != str(profile)
            or review["base_ref"] != config["dispatch_base_ref"]
            or any(type(review[key]) is not int or not 0 < review[key] < 2**63 for key in ("issue", "issue_id"))
            or any(not isinstance(review[key], str) or not SHA256.fullmatch(review[key])
                   for key in ("issue_sha256", "handoff_id"))
            or not isinstance(review["evidence"], str) or not review["evidence"].strip()):
        raise ScopeReviewRejected("scope review does not match this local profile")
    return review


def _candidate_receipt(data, review, config, profile):
    record = _object(data)
    expected = _candidate_context(config, profile)
    expected.update({key: review[key] for key in ("base", "issue", "issue_id", "issue_sha256")})
    expected["id"] = review["handoff_id"]
    ancestry, prerequisite = record.get("ancestry"), record.get("prerequisite_sha256")
    if (record.keys() != expected.keys() | {"ancestry", "prerequisite_sha256"}
            or any(record.get(key) != value for key, value in expected.items())
            or any(type(record[key]) is not int for key in ("issue", "issue_id"))
            or any(type(n) is not int for n in record["roots"])
            or not isinstance(prerequisite, str) or not SHA256.fullmatch(prerequisite)
            or not isinstance(ancestry, list) or not 2 <= len(ancestry) <= automation.MAX_ROADMAP_NODES
            or any(not isinstance(row, list) or len(row) != 2
                   or not all(type(n) is int and 0 < n < 2**63 for n in row) for row in ancestry)
            or len({row[0] for row in ancestry}) != len(ancestry)
            or len({row[1] for row in ancestry}) != len(ancestry)
            or ancestry[0][0] not in expected["roots"]
            or ancestry[-1] != [review["issue"], review["issue_id"]]
            or data != (automation._canonical(record) + "\n").encode("ascii")
            or record["id"] != automation._digest({key: value for key, value in record.items() if key != "id"})):
        raise ValueError("invalid scope candidate receipt")
    return record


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


def _confirmation(config, client, review, root, outer, candidate):
    number = review["issue"]
    if automation.dispatch.reservation(outer, number) is not None:
        raise ScopeReviewRejected("reviewed issue already has a dispatch reservation", reason="candidate_stale")
    # Test only the reviewed scope for selection. The dispatcher still receives
    # the full queue, history and reservations to validate every prerequisite.
    key = str(number)
    candidate_config = dict(config, task_scopes={key: config["task_scopes"][key]})
    decision, issues, prepared = automation._check_queue(candidate_config, client, include_scope_proof=candidate is not None)
    if prepared is None or decision.get("issue") != number or decision["status"] != "ready":
        reasons = decision.get("pm_exclusions", {})
        reason = reasons.get(number, decision.get("reason", "not_selected"))
        raise ScopeReviewRejected("reviewed issue is not currently dispatchable: " + reason, reason="candidate_stale")
    issue = prepared[2]
    if [label for label in issue["labels"] if label.startswith("kind:")] != ["kind:task"]:
        raise ScopeReviewRejected("reviewed issue is not currently dispatchable: task_kind_required", reason="candidate_stale")
    if (issue["id"] != review["issue_id"] or issue_revision(issue) != review["issue_sha256"]
            or decision["dispatch_base"] != review["base"] or prepared[0]["scopes"] != review["paths"]):
        raise ScopeReviewRejected("reviewed issue content, identity, base or scope changed", reason="candidate_stale")
    ancestry = decision.get("roadmap_ancestry")
    if ancestry is None:
        # A ready issue bypasses fallback traversal in the scheduler.
        open_issues = {row["number"]: row for row in automation._open_queue(issues)}
        leaves, _, _ = automation._roadmap_index(config, open_issues)
        if number in leaves:
            ancestry = automation._roadmap_ancestry(client, config, open_issues, leaves[number],
                                                    automation._roadmap_read_budget(), {})
    if not ancestry or ancestry[0][0] != root:
        raise ScopeReviewRejected("reviewed issue is no longer a leaf in its roadmap", reason="candidate_stale")
    if candidate is not None:
        if _ancestry_ids(ancestry) != candidate["ancestry"]:
            raise ScopeReviewRejected("scope candidate ancestry changed", reason="candidate_stale")
        if decision["scope_prerequisite_sha256"] != candidate["prerequisite_sha256"]:
            raise ScopeReviewRejected("scope candidate prerequisites changed", reason="candidate_stale")
    return decision, ancestry


def promote_scope(config_path, review_path, approval_path, *, apply=False, client=None, candidate_receipt_path=None,
                  expected_profile_sha256=None, broker_decision_path=None):
    """Evaluate an explicit trusted local approval. Only apply writes a profile."""
    if approval_path is None:
        raise ValueError("scope promotion requires separate local approval")
    profile, proposal, approval = (Path(value).expanduser().absolute()
                                   for value in (config_path, review_path, approval_path))
    inputs = (profile, proposal, approval)
    limits = (automation.MAX_CONFIG_BYTES, MAX_REVIEW_BYTES, MAX_REVIEW_BYTES)
    raw_profile = _read_local(profile, limits[0])
    _require_profile_digest(raw_profile, expected_profile_sha256)
    original = _object(raw_profile)
    config = _validated_config(raw_profile)
    receipt_path = Path(candidate_receipt_path).expanduser().absolute() if candidate_receipt_path is not None else None
    local_inputs = inputs if receipt_path is None else (*inputs, receipt_path)
    decision_path = Path(broker_decision_path).expanduser().absolute() if broker_decision_path is not None else None
    if decision_path is not None:
        authority = config.get("scope_preflight", {}).get("review_authority")
        if authority is None or receipt_path is None:
            raise ScopeReviewRejected("scope broker authorization is absent", reason="review_authority_changed")
        local_inputs = (*local_inputs, decision_path, Path(authority["catalog"]))
    _require_local_inputs(config, local_inputs)
    if not config.get("roadmap_root_issue_numbers"):
        raise ValueError("scope promotion requires an isolated roadmap profile")

    lock_path = _lock_path(config, local_inputs)
    outer = lock_path.parent
    if os.path.lexists(lock_path):
        _lock_file(lock_path)
    try:
        snapshots = (raw_profile, _read_local(proposal, limits[1]), _read_local(approval, limits[2]))
    except (OSError, ValueError) as exc:
        raise ScopeReviewRejected("invalid local scope review or approval input") from exc
    review = _review(snapshots[1], snapshots[2], config, profile)
    handoff_path = receipt_path or outer / "pm-review-handoffs" / (review["handoff_id"] + ".json")
    handoff = _read_local(handoff_path, automation.MAX_PM_HANDOFF_BYTES)
    candidate = None
    if receipt_path is None:
        root = _candidate_root(automation.read_roadmap_handoff(handoff, review["handoff_id"]), review, config)
    else:
        try:
            candidate = _candidate_receipt(handoff, review, config, profile)
        except ValueError as exc:
            raise ScopeReviewRejected(str(exc), reason="candidate_stale") from exc
        root = candidate["ancestry"][0][0]

    def same_inputs():
        return (_read_local(handoff_path, automation.MAX_PM_HANDOFF_BYTES) == handoff
                and all(_read_local(path, limit) == saved
                        for path, limit, saved in zip(reversed(inputs), reversed(limits), reversed(snapshots))))

    with _lock_coordinator(lock_path) as held_lock:
        if not same_inputs():
            raise ValueError("local inputs changed before scope promotion")
        if decision_path is not None:
            _check_broker_authority(config, review, snapshots[1], candidate, decision_path)
        if automation.dispatch.base_commit(config["source_root"], review["base_ref"]) != review["base"]:
            raise ScopeReviewRejected("reviewed base is stale", reason="candidate_stale")

        number, paths = str(review["issue"]), review["paths"]
        result = {"ok": True, "status": "preview", "issue": review["issue"], "issue_id": review["issue_id"],
                  "base": review["base"], "paths": paths, "handoff_id": review["handoff_id"],
                  "review_sha256": hashlib.sha256(snapshots[1]).hexdigest()}
        current = config["task_scopes"].get(number)
        if current is not None:
            if current != paths:
                raise ScopeReviewRejected("review would replace an existing scope")
            return dict(result, status="already_applied")
        updated = dict(original, task_scopes={**original["task_scopes"], number: paths})
        if decision_path is not None:
            updated["task_scope_file_issues"] = sorted([*original.get("task_scope_file_issues", []), review["issue"]])
        payload = (automation._canonical(updated) + "\n").encode("ascii")
        try:
            staged = _validated_config(payload)
        except ValueError as exc:
            _validated_config(raw_profile)
            raise ScopeReviewRejected(str(exc), reason="invalid_scope_paths") from exc
        if staged["task_scopes"][number] != paths:
            raise ScopeReviewRejected("scope review requires a normalized ordered path list", reason="invalid_scope_paths")

        client = client or automation.GhClient(config["gh_account"], config["max_github_bytes"])
        first = _confirmation(staged, client, review, root, outer, candidate)
        decision, ancestry = first
        result.update(roadmap_ancestry=ancestry, prerequisite_sha256=decision["prerequisite_sha256"],
                      dependencies=decision["dependencies"], dependency_count=decision["dependency_count"])
        if ((apply and first != _confirmation(staged, client, review, root, outer, candidate))
                or automation.dispatch.base_commit(config["source_root"], review["base_ref"]) != review["base"]
                or not same_inputs() or not os.path.samestat(held_lock, _lock_file(lock_path))):
            raise ValueError("scope promotion inputs changed during confirmation")
        if not apply:
            return result
        if decision_path is None:
            automation._write(profile, payload)
        else:
            def verify_before_replace():
                _check_broker_authority(config, review, snapshots[1], candidate, decision_path)
                if (not same_inputs() or not os.path.samestat(held_lock, _lock_file(lock_path))
                        or automation.dispatch.base_commit(config["source_root"], review["base_ref"]) != review["base"]):
                    raise ScopeReviewRejected("scope inputs changed before publication", reason="review_authority_changed")

            automation._write(profile, payload, before_replace=verify_before_replace)
        automation.dispatch._sync_directory(profile.parent)
        result["status"] = "applied"
        if expected_profile_sha256 is not None:
            result["profile_sha256"] = hashlib.sha256(payload).hexdigest()
        return result


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    discover = bool(argv and argv[0] == "discover")
    parser = argparse.ArgumentParser(description=__doc__, epilog="Discover a candidate with discover --config PROFILE.")
    parser.add_argument("--config", required=True)
    if not discover:
        parser.add_argument("--review", required=True)
        parser.add_argument("--approval")
        parser.add_argument("--candidate-receipt")
        parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv[1:] if discover else argv)
    try:
        if discover:
            print(automation._canonical(discover_scope(args.config)))
            return 0
        result = promote_scope(args.config, args.review, args.approval, apply=args.apply,
                               candidate_receipt_path=args.candidate_receipt)
    except (OSError, ValueError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
