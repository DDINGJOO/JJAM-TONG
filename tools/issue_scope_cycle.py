"""Run one scope preflight before the issue scheduler.

Supply --config and --receipts-dir. Receipt and optional --review-dir paths
belong under the profile's Git-ignored .local directory. The receipt directory
can be created under an existing parent. An explicit review directory must
already exist and contain independently prepared <id>.review.json and
<id>.approval.json files to apply the observed candidate. A matching digest
binds exact bytes. The trusted local inbox supplies authority.

Pass --current-pointer, --slot, and --release together to publish an optional
candidate observation. The fixed current-scope-candidate.json file is local
and provisional. The slot is its scheduled quarter-hour UTC start in Unix
seconds. Pointer precedence uses the preflight start time before discovery.
When distinct invocations start in the same second, the first publication
wins. A later scope grant still uses the independently approved inputs and
the coordinator's live confirmation.

Schedule this command before run, which holds the coordinator lock through
worker execution. On first use, an approved candidate waits for the ordinary
scheduler to initialize its lock. Busy, no candidate and awaiting states are
normal outcomes. Stale and invalid inputs exit 2. This command does not
install a schedule or produce approvals.
"""

import argparse
from contextlib import contextmanager, nullcontext
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import time

if __package__:
    from . import issue_scope_promotion as promotion
else:
    import issue_scope_promotion as promotion


automation = promotion.automation
dispatch = automation.dispatch
LIMIT = automation.MAX_PM_HANDOFF_BYTES
POINTER_SCHEMA = "jjamtong.issue-automation.current-scope-candidate.v1"
POINTER_NAME = "current-scope-candidate.json"
POINTER_LIMIT = 4096
SLOT_SECONDS = promotion.SCOPE_SLOT_SECONDS
OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
POINTER_FIELDS = {"schema", "slot", "issued_at", "release", "profile", "profile_sha256",
                  "base_ref", "base", "candidate_id", "candidate_sha256"}
STALE_ERRORS = {
    "scope discovery inputs changed during observation",
    "scope cycle profile changed after discovery",
    "reviewed base is stale",
    "independent approval does not match the scope review",
    "local inputs changed before scope promotion",
    "scope promotion inputs changed during confirmation",
    "reviewed issue content, identity, base or scope changed",
    "reviewed issue already has a dispatch reservation",
    "reviewed issue is no longer a leaf in its roadmap",
    "scope candidate ancestry changed",
    "scope candidate prerequisites changed",
    "scope pointer slot is stale",
    "scope pointer already describes an equally recent or later observation",
    "scope pointer inputs changed after discovery",
}


class ScopeOutputBlocked(ValueError):
    """An existing optional scope output has invalid contents."""

    def __init__(self, message, *, reason):
        super().__init__(message)
        self.reason = reason


def _absolute(path):
    return Path(path).expanduser().absolute()


def _owned(metadata):
    return metadata.st_uid == os.geteuid() and not metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def _local_directory(path, local):
    if path == local or not path.is_relative_to(local) or path.resolve() != path:
        raise ValueError("scope cycle directories must be under source .local without symbolic links")


@contextmanager
def _output_directory(path, kind, *, create=False):
    blocked = None
    with dispatch._pinned_directory(path, kind, create=create) as directory:
        if not _owned(os.fstat(directory)):
            raise ValueError("untrusted local " + kind + " directory")
        try:
            yield directory
        except ScopeOutputBlocked as exc:
            # A deferral still requires the pinned directory chain to check out.
            blocked = exc
    if blocked is not None:
        raise blocked


@contextmanager
def _staged_file(directory, prefix, payload):
    temporary = prefix + secrets.token_hex(16)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    fd = os.open(temporary, flags, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        yield temporary
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _existing_receipt(directory, name, payload):
    existing = _read_output_at(directory, name, LIMIT, "scope candidate", oversized_reason="oversized_candidate_receipt")
    if existing is None:
        return False
    if existing != payload:
        raise ScopeOutputBlocked("scope candidate receipt already contains different bytes",
                                 reason="invalid_candidate_receipt")
    return True


def _persist(directory_path, name, payload):
    with _output_directory(directory_path, "scope candidate", create=True) as directory:
        # Keep cooperating writers from reading the receipt while the winner
        # removes its staging hardlink. Closing the pinned fd releases this lock.
        fcntl.flock(directory, fcntl.LOCK_EX)
        if _existing_receipt(directory, name, payload):
            os.fsync(directory)
            return False
        with _staged_file(directory, ".scope-candidate-", payload) as temporary:
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                if not _existing_receipt(directory, name, payload):
                    raise ValueError("scope candidate receipt changed during publication")
                created = False
            else:
                created = True
        os.fsync(directory)
        return created


def _profile_inputs(profile, expected_profile_sha256=None):
    raw = promotion._read_local(profile, automation.MAX_CONFIG_BYTES)
    promotion._require_profile_digest(raw, expected_profile_sha256)
    promotion._object(raw)
    return raw, promotion._validated_config(raw)


def _base(config):
    return dispatch.base_commit(config["source_root"], config["dispatch_base_ref"])


def _slot_start(slot):
    return type(slot) is int and 0 < slot < 2**63 - SLOT_SECONDS and slot % SLOT_SECONDS == 0


def _slot_time(slot):
    if not _slot_start(slot):
        raise ValueError("scope pointer requires a quarter-hour UTC slot")
    now = int(time.time())
    if not slot <= now < slot + SLOT_SECONDS:
        raise ValueError("scope pointer slot is stale")
    return now


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _pointer_context(profile, raw, config, base, release):
    return {"profile": str(profile), "profile_sha256": hashlib.sha256(raw).hexdigest(),
            "base_ref": config["dispatch_base_ref"], "base": base, "release": release}


def _pointer_path(pointer, profile, local):
    if (pointer == profile or pointer.name != POINTER_NAME or not pointer.is_relative_to(local)
            or pointer.resolve() != pointer):
        raise ValueError("scope pointer requires its fixed file under source .local without symbolic links")


def _read_output_at(directory, name, limit, kind, *, oversized_reason=None):
    try:
        data, metadata = dispatch._read_review_file_at(directory, name, limit, kind,
                                                       identify_oversized=oversized_reason is not None)
    except dispatch.ReviewFileTooLarge as exc:
        if not _owned(exc.metadata):
            raise ValueError("invalid local " + kind) from exc
        raise ScopeOutputBlocked(kind + " exceeds byte limit", reason=oversized_reason) from exc
    if metadata is not None and not _owned(metadata):
        raise ValueError("invalid local " + kind)
    return data


def _read_pointer_input(path, limit, kind, *, require_directory=False, oversized_reason=None):
    try:
        with _output_directory(path.parent, kind) as directory:
            return _read_output_at(directory, path.name, limit, kind, oversized_reason=oversized_reason)
    except FileNotFoundError:
        if require_directory:
            raise
        return None


def _decode_pointer(data):
    record = promotion._object(data)
    if (record.keys() != POINTER_FIELDS or record["schema"] != POINTER_SCHEMA
            or not _slot_start(record["slot"]) or type(record["issued_at"]) is not int
            or not record["slot"] <= record["issued_at"] < record["slot"] + SLOT_SECONDS
            or not all(_matches(OID, record[key]) for key in ("release", "base"))
            or not all(_matches(promotion.SHA256, record[key])
                       for key in ("profile_sha256", "candidate_id", "candidate_sha256"))
            or any(type(record[key]) is not str or not record[key] for key in ("profile", "base_ref"))
            or data != (automation._canonical(record) + "\n").encode("ascii")):
        raise ValueError("invalid canonical scope pointer")
    return record


def _previous_pointer(data, profile):
    if data is None:
        return None
    try:
        previous = _decode_pointer(data)
    except (ValueError, RecursionError) as exc:
        raise ScopeOutputBlocked("invalid canonical scope pointer", reason="invalid_current_pointer") from exc
    if previous["profile"] != str(profile):
        raise ValueError("scope pointer belongs to a different profile")
    return previous


def _publish_pointer(pointer, slot, issued_at, profile, raw, config, release, candidate, receipt, payload):
    with _output_directory(pointer.parent, "scope pointer") as directory:
        fcntl.flock(directory, fcntl.LOCK_EX)
        prior = _read_output_at(directory, pointer.name, POINTER_LIMIT, "scope pointer",
                                oversized_reason="oversized_current_pointer")
        previous = _previous_pointer(prior, profile)
        record = {"schema": POINTER_SCHEMA, "slot": slot, "issued_at": issued_at,
                  **_pointer_context(profile, raw, config, candidate["base"], release),
                  "candidate_id": candidate["id"], "candidate_sha256": hashlib.sha256(payload).hexdigest()}
        reuse = previous == record
        if previous is not None and not reuse and (previous["slot"], previous["issued_at"]) >= (slot, issued_at):
            raise ValueError("scope pointer already describes an equally recent or later observation")
        data = (automation._canonical(record) + "\n").encode("ascii")
        if len(data) > POINTER_LIMIT:
            raise ValueError("scope pointer exceeds byte limit")
        stage = nullcontext() if reuse else _staged_file(directory, ".scope-pointer-", data)
        with stage as temporary:
            if (promotion._read_local(profile, automation.MAX_CONFIG_BYTES) != raw
                    or _base(config) != candidate["base"]
                    or _read_pointer_input(receipt, LIMIT, "scope candidate receipt") != payload):
                raise ValueError("scope pointer inputs changed after discovery")
            if _slot_time(slot) < issued_at:
                raise ValueError("scope pointer slot is stale")
            if temporary is not None:
                os.replace(temporary, pointer.name, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)


def read_current_candidate(config_path, receipts_dir, pointer_path, *, slot, release):
    """Read a provisional receipt for this slot without GitHub or a coordinator lock."""
    observed = _slot_time(slot)
    if not _matches(OID, release):
        raise ValueError("scope pointer requires an exact release OID")
    profile, receipts, pointer = map(_absolute, (config_path, receipts_dir, pointer_path))
    raw, config = _profile_inputs(profile)
    if not config.get("roadmap_root_issue_numbers"):
        raise ValueError("scope pointer requires an isolated roadmap profile")
    local = Path(config["source_root"]) / ".local"
    _local_directory(receipts, local)
    _pointer_path(pointer, profile, local)
    promotion._require_local_inputs(config, (profile, receipts, pointer))
    data = _read_pointer_input(pointer, POINTER_LIMIT, "scope pointer")
    if data is None:
        return None
    pointer_record = _decode_pointer(data)
    if pointer_record["slot"] != slot:
        return None
    base = _base(config)
    context = _pointer_context(profile, raw, config, base, release)
    if any(pointer_record[key] != value for key, value in context.items()) or pointer_record["issued_at"] > observed:
        raise ValueError("current scope pointer context changed")
    identity = pointer_record["candidate_id"]
    receipt = receipts / (identity + ".json")
    promotion._require_local_inputs(config, (receipt,))
    payload = _read_pointer_input(receipt, LIMIT, "scope candidate receipt")
    if payload is None or hashlib.sha256(payload).hexdigest() != pointer_record["candidate_sha256"]:
        raise ValueError("current scope pointer receipt bytes do not match")
    record = promotion._object(payload)
    if not {"issue", "issue_id"} <= record.keys() or not _matches(promotion.SHA256, record.get("issue_sha256")):
        raise ValueError("invalid current scope pointer receipt")
    receipt_identity = {key: record[key] for key in ("issue", "issue_id", "issue_sha256")}
    candidate = promotion._candidate_receipt(payload, dict(receipt_identity, handoff_id=identity, base=base),
                                             config, profile)
    if (_read_pointer_input(pointer, POINTER_LIMIT, "scope pointer") != data
            or promotion._read_local(profile, automation.MAX_CONFIG_BYTES) != raw or _base(config) != base):
        raise ValueError("current scope pointer changed during verification")
    if _slot_time(slot) < pointer_record["issued_at"]:
        raise ValueError("scope pointer slot is stale")
    return candidate


def _awaiting(inbox, records):
    with dispatch._pinned_directory(inbox, "scope review inbox") as directory:
        if not _owned(os.fstat(directory)):
            raise ValueError("untrusted scope review inbox")
        for path, status in records:
            try:
                metadata = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return status
            if not stat.S_ISREG(metadata.st_mode) or not _owned(metadata):
                raise promotion.ScopeReviewRejected("untrusted scope review inbox input")
    return None


def _apply_if_reviewed(config, profile, path, candidate, inbox, client, expected_profile_sha256):
    identity = candidate["id"]
    stem, decision = identity, None
    settings = config.get("scope_preflight", {})
    if "review_authority" in settings:
        if inbox != Path(settings["review_dir"]):
            raise promotion.ScopeReviewRejected("scope broker inbox differs from pinned profile", reason="review_authority_changed")
        try:
            entry = promotion.scope_catalog_entry(config, candidate)
            if entry is None:
                raise ValueError("operator scope catalog entry was withdrawn")
        except (ValueError, OSError) as exc:
            raise promotion.ScopeReviewRejected("operator scope catalog changed during selection", reason="review_authority_changed") from exc
        stem = promotion.broker_record_stem(identity, promotion.broker_decision_binding(config, entry))
        decision = inbox / (stem + ".decision.json")
    proposal = inbox / (stem + ".review.json")
    approval = inbox / (stem + ".approval.json")
    records = [(proposal, "awaiting_review"), (approval, "awaiting_approval")]
    if decision is not None:
        records.append((decision, "awaiting_broker_decision"))
    awaiting = _awaiting(inbox, records)
    if awaiting:
        return {"ok": True, "status": awaiting}
    try:
        result = promotion.promote_scope(profile, proposal, approval, apply=True,
                                         client=client, candidate_receipt_path=path,
                                         expected_profile_sha256=expected_profile_sha256, broker_decision_path=decision)
    except FileNotFoundError as exc:
        lock = promotion._lock_path(config, (profile, proposal, approval, path))
        if exc.filename != str(lock):
            raise
        return {"ok": True, "status": "awaiting_coordinator"}
    return result


def run_cycle(config_path, receipts_dir, *, review_dir=None, pointer_path=None, slot=None, release=None, client=None,
              expected_profile_sha256=None):
    profile, receipts = _absolute(config_path), _absolute(receipts_dir)
    inbox = _absolute(review_dir) if review_dir is not None else None
    saved, config = _profile_inputs(profile, expected_profile_sha256)
    local = Path(config["source_root"]) / ".local"
    directories = (receipts,) if inbox is None else (receipts, inbox)
    for directory in directories:
        _local_directory(directory, local)
    inputs = (profile, *directories)
    pointer = None
    issued_at = None
    if any(value is not None for value in (pointer_path, slot, release)):
        if pointer_path is None or not _matches(OID, release):
            raise ValueError("scope pointer requires a fixed file, slot and exact release OID")
        issued_at = _slot_time(slot)
        pointer = _absolute(pointer_path)
        _pointer_path(pointer, profile, local)
        inputs += (pointer,)
    promotion._require_local_inputs(config, inputs)

    catalog_aware = "review_authority" in config.get("scope_preflight", {})
    discovery = promotion.discover_scope(profile, client=client, expected_profile_sha256=expected_profile_sha256,
                                         catalog_aware=catalog_aware)
    candidate = discovery.pop("candidate") if catalog_aware else discovery
    exclusions = discovery if catalog_aware else {}
    if promotion._read_local(profile, automation.MAX_CONFIG_BYTES) != saved:
        raise ValueError("scope cycle profile changed after discovery")
    if candidate["status"] == "no_scope_candidate":
        return dict(candidate, ok=True, **exclusions)
    if issued_at is not None and _slot_time(slot) < issued_at:
        raise ValueError("scope pointer slot is stale")

    identity = candidate["id"]
    payload = (automation._canonical(candidate) + "\n").encode("ascii")
    if (candidate["schema"] != promotion.CANDIDATE_SCHEMA or len(payload) > LIMIT
            or not promotion.SHA256.fullmatch(identity)):
        raise ValueError("invalid scope candidate")
    path = receipts / (identity + ".json")
    created = _persist(receipts, path.name, payload)
    receipt = {"id": identity, "path": str(path), "issue": candidate["issue"], "created": created}
    if inbox is None:
        result = {"ok": True, "status": "receipt_created" if created else "receipt_reused"}
    else:
        if pointer is not None:
            prior = _read_pointer_input(pointer, POINTER_LIMIT, "scope pointer", require_directory=True,
                                        oversized_reason="oversized_current_pointer")
            _previous_pointer(prior, profile)
        result = _apply_if_reviewed(config, profile, path, candidate, inbox, client, expected_profile_sha256)
    if issued_at is not None and result["status"] in (
            "receipt_created", "receipt_reused", "awaiting_review", "awaiting_approval", "awaiting_broker_decision",
            "awaiting_coordinator"):
        _publish_pointer(pointer, slot, issued_at, profile, saved, config, release, candidate, path, payload)
        result["current_pointer"] = str(pointer)
    return dict(result, receipt=receipt, **exclusions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="trusted local coordinator profile")
    parser.add_argument("--receipts-dir", required=True, help="Git-ignored directory for canonical candidate receipts")
    parser.add_argument("--review-dir", help="trusted local inbox for independent review and approval files")
    parser.add_argument("--current-pointer", help="trusted local current-scope-candidate.json destination")
    parser.add_argument("--slot", type=int, help="scheduled quarter-hour UTC slot in Unix seconds")
    parser.add_argument("--release", help="exact trusted preflight release commit OID")
    args = parser.parse_args(argv)
    try:
        result = run_cycle(args.config, args.receipts_dir, review_dir=args.review_dir,
                           pointer_path=args.current_pointer, slot=args.slot, release=args.release)
    except (OSError, ValueError, RecursionError) as exc:
        message = str(exc)
        if isinstance(exc.__cause__, BlockingIOError) and message == "local coordinator is already running":
            result = {"ok": True, "status": "busy", "reason": "coordinator_locked"}
        elif message in STALE_ERRORS or message.startswith("reviewed issue is not currently dispatchable: "):
            result = {"ok": False, "status": "stale", "error": message}
        else:
            result = {"ok": False, "status": "invalid", "error": message if isinstance(exc, ValueError) else
                      "scope cycle local read or write failed"}
    print(automation._canonical(result))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
