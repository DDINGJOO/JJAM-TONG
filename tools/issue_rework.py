"""Validate a reviewed rework handoff and persist one claimant per dispatch."""

import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess

import issue_dispatch as dispatch


DECISION_SCHEMA = "jjamtong.pm-dispatch-review-decision.v1"
EVIDENCE_SCHEMA = "jjamtong.pm-rework-evidence.v1"
CLAIM_SCHEMA = "jjamtong.issue-automation.rework-claim.v1"
MAX_PM_BYTES = 256 * 1024
MAX_CLAIM_BYTES = 4096
GRANT_FIELDS = {"source_issue", "source_dispatch_id", "rework_evidence_id", "successor_issue",
                "successor_issue_id", "successor_base", "pm_home"}


class ReworkBlocked(ValueError):
    """A candidate-specific denial that leaves the ordinary queue available."""


def _canonical(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode("ascii")


def _sha(payload):
    return hashlib.sha256(payload).hexdigest()


def validate_grant(config):
    grant = config["dispatch_rework"]
    if ("dispatch_base_ref" not in config or not isinstance(grant, dict) or grant.keys() != GRANT_FIELDS
            or any(type(grant[key]) is not int or not 0 < grant[key] < 2**63
                   for key in ("source_issue", "successor_issue", "successor_issue_id"))
            or grant["source_issue"] == grant["successor_issue"]
            or str(grant["successor_issue"]) not in config["task_scopes"]
            or any(not isinstance(grant[key], str) or not dispatch.IDENTITY.fullmatch(grant[key])
                   for key in ("source_dispatch_id", "rework_evidence_id"))
            or not dispatch._commit(grant["successor_base"])):
        raise ValueError("invalid dispatch_rework grant")
    if not isinstance(grant["pm_home"], str) or "\0" in grant["pm_home"]:
        raise ValueError("invalid dispatch_rework PM directory")
    source = Path(config["source_root"])
    home = Path(grant["pm_home"])
    if (not home.is_absolute() or source / ".local" not in home.parents or home.resolve() != home
            or str(home) != grant["pm_home"]):
        raise ValueError("dispatch_rework PM directory must be an absolute source_root/.local descendant")
    relative = home.relative_to(source).as_posix()
    # check-ignore consumes paths directly and rejects Git's global literal-pathspecs mode.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    ignored = subprocess.run(["git", "check-ignore", "-q", "--", relative], cwd=source, env=env, capture_output=True)
    if ignored.returncode or dispatch._git(source, "ls-files", "--", relative):
        raise ValueError("dispatch_rework PM directory must be Git ignored and untracked")


def _owned(metadata):
    return metadata.st_uid == os.geteuid() and not metadata.st_mode & 0o022


def _read_pm(home, directory_name, name, limit):
    try:
        with dispatch._pinned_directory(home / directory_name, "rework PM evidence") as directory:
            if not _owned(os.fstat(directory)):
                raise ValueError("unsafe rework PM directory")
            data, metadata = dispatch._read_review_file_at(directory, name, limit, "rework PM evidence")
            if metadata is not None and not _owned(metadata):
                raise ValueError("unsafe rework PM file")
            return data
    except FileNotFoundError:
        return None


def _pm_bytes(home, identity):
    return (_read_pm(home, "pm-reviews", identity + ".md", MAX_PM_BYTES),
            _read_pm(home, "pm-reviews", identity + ".json", MAX_PM_BYTES),
            _read_pm(home, "pm-acknowledged", identity + ".json", 1024))


def _binding(proof):
    binding = {key: proof[key] for key in ("base", "terminal_evidence_sha256", "worker_report_sha256")}
    return dict(binding, review_id=proof["id"], changes_sha256=_sha(_canonical(proof["changes"])))


def _decision(raw):
    decision = dispatch._decode_record(raw, "rework PM decision")
    if (decision.keys() != {"schema", "id", "binding", "verdict", "commands"}
            or decision["schema"] != DECISION_SCHEMA or decision["verdict"] not in ("approved", "rework")
            or not isinstance(decision["commands"], list) or not 1 <= len(decision["commands"]) <= 32):
        raise ValueError("invalid rework PM decision")
    for command in decision["commands"]:
        if (not isinstance(command, dict) or command.keys() != {"argv", "exit_code"}
                or not isinstance(command["argv"], list) or not 1 <= len(command["argv"]) <= 64
                or any(not isinstance(arg, str) or not 1 <= len(arg) <= 4096 for arg in command["argv"])
                or type(command["exit_code"]) is not int
                or (decision["verdict"] == "approved" and command["exit_code"] != 0)):
            raise ValueError("invalid rework PM decision command record")
    return decision


def verify_evidence(grant, read_proof):
    """Recompute the private PM's advisory v1 receipt from bounded local evidence."""
    identity = grant["source_dispatch_id"]
    home = Path(grant["pm_home"])
    try:
        artifacts = _pm_bytes(home, identity)
        review, raw_decision, raw_ack = artifacts
        if raw_ack is None:
            raise ReworkBlocked("rework_acknowledgement_missing")
        ack = dispatch._decode_record(raw_ack, "rework PM acknowledgement")
        if ack.keys() == {"id", "review_sha256"}:
            raise ReworkBlocked("rework_acknowledgement_unbound")
        if review is None or raw_decision is None or not review.decode("utf-8").strip():
            raise ValueError("missing rework PM artifacts")
        decision = _decision(raw_decision)
        if (decision["id"] != identity
                or ack != {"id": identity, "review_sha256": _sha(review), "decision_sha256": _sha(raw_decision),
                           "verdict": decision["verdict"]}):
            raise ValueError("rework PM acknowledgement mismatch")
        if decision["verdict"] == "approved":
            raise ReworkBlocked("rework_decision_is_approval")
        proof = read_proof()
        if proof is None or proof["input_identity"] != identity or proof["issue"] != grant["source_issue"]:
            raise ValueError("sealed rework dispatch unavailable")
        binding = _binding(proof)
        if decision["binding"] != binding or _pm_bytes(home, identity) != artifacts:
            raise ValueError("rework PM evidence changed or mismatched")
        receipt = {"schema": EVIDENCE_SCHEMA, "repository": proof["repository"], "source_dispatch_id": identity,
                   "source_review_binding": binding, "review_sha256": ack["review_sha256"],
                   "decision_sha256": ack["decision_sha256"]}
        if _sha(_canonical(receipt)) != grant["rework_evidence_id"]:
            raise ValueError("rework receipt identity mismatch")
        return {"source_issue": proof["issue"], "source_dispatch_id": identity, "source_review_id": proof["id"],
                "rework_evidence_id": grant["rework_evidence_id"]}
    except ReworkBlocked:
        raise
    except (OSError, ValueError, RuntimeError) as exc:
        raise ReworkBlocked("rework_evidence_stale_or_invalid") from exc


def launch_plan(config):
    return {"grant": config["dispatch_rework"], "source_root": config["source_root"],
            "base_ref": config["dispatch_base_ref"]}


def launch_fence(plan):
    return plan["grant"]["source_dispatch_id"] + ":" + _sha(_canonical(plan))


def claim_record(lineage, plan, successor, base, identity, task_identity):
    return dict(lineage, schema=CLAIM_SCHEMA, plan=plan,
                successor_issue=successor["number"], successor_issue_id=successor["id"],
                successor_base=base, successor_dispatch_id=identity, successor_task_identity=task_identity)


def _claim_bytes(outer, source_identity, *, required):
    directory_path = outer / "rework-claims"
    name = dispatch._review_name(source_identity)
    try:
        with dispatch._pinned_directory(directory_path, "rework claim") as directory:
            if not _owned(os.fstat(directory)):
                raise ValueError("unsafe rework claim directory")
            existing, metadata = dispatch._read_review_file_at(directory, name, MAX_CLAIM_BYTES, "rework claim")
            if existing is not None and not _owned(metadata):
                raise ValueError("unsafe rework claim file")
    except FileNotFoundError:
        existing = None
    except (OSError, ValueError, RuntimeError) as exc:
        raise ReworkBlocked("rework_claim_invalid") from exc
    if existing is None and required:
        raise ReworkBlocked("rework_claim_missing")
    return existing


def check_claim(outer, expected, *, required=False):
    existing = _claim_bytes(outer, expected["source_dispatch_id"], required=required)
    if existing is not None and existing != _canonical(expected):
        raise ReworkBlocked("rework_claim_conflict")


def verify_launch(outer, fence, lineage, successor, base, identity, task_identity, read_proof):
    """Read the exact claimant and supporting evidence before work can start."""
    source_identity, _, digest = fence.partition(":")
    if not dispatch.IDENTITY.fullmatch(source_identity) or not dispatch.IDENTITY.fullmatch(digest):
        raise ReworkBlocked("rework_claim_invalid")
    raw = _claim_bytes(outer, source_identity, required=True)
    try:
        record = dispatch._decode_record(raw, "rework claim")
        plan = record["plan"]
        if _sha(_canonical(plan)) != digest or launch_fence(plan) != fence:
            raise ReworkBlocked("rework_claim_conflict")
        expected = claim_record(lineage, plan, successor, base, identity, task_identity)
        if raw != _canonical(expected):
            raise ReworkBlocked("rework_claim_conflict")
        grant = plan["grant"]
        current_base = dispatch.base_commit(plan["source_root"], plan["base_ref"])
        if (grant["successor_issue"] != successor["number"] or grant["successor_issue_id"] != successor["id"]
                or current_base != base or grant["successor_base"] != base):
            raise ReworkBlocked("rework_lineage_mismatch")
        if verify_evidence(grant, lambda: read_proof(grant["source_issue"])) != lineage:
            raise ReworkBlocked("rework_evidence_stale_or_invalid")
        check_claim(outer, expected, required=True)
    except ReworkBlocked:
        raise
    except (KeyError, TypeError, OSError, ValueError, RuntimeError) as exc:
        raise ReworkBlocked("rework_claim_invalid") from exc


def persist_claim(outer, expected):
    """Install a no-replace claim under the scheduler coordinator lock."""
    name = dispatch._review_name(expected["source_dispatch_id"])
    parent = outer / "rework-claims"
    payload = _canonical(expected)
    if len(payload) > MAX_CLAIM_BYTES:
        raise ReworkBlocked("rework_claim_invalid")
    with dispatch._pinned_directory(parent, "rework claim", create=True) as directory:
        if not _owned(os.fstat(directory)):
            raise ValueError("unsafe rework claim directory")
        temporary = ".claim-" + secrets.token_hex(16)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                existing, metadata = dispatch._read_review_file_at(directory, name, MAX_CLAIM_BYTES, "rework claim")
                if metadata is None or not _owned(metadata) or existing != payload:
                    raise ReworkBlocked("rework_claim_conflict")
        finally:
            os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)
