"""Run one scope preflight before the issue scheduler.

Supply --config and --receipts-dir. Receipt and optional --review-dir paths
belong under the profile's Git-ignored .local directory. The receipt directory
can be created under an existing parent. An explicit review directory must
already exist and contain independently prepared <id>.review.json and
<id>.approval.json files to apply the observed candidate. A matching digest
binds exact bytes. The trusted local inbox supplies authority.

Schedule this command before run, which holds the coordinator lock through
worker execution. On first use, an approved candidate waits for the ordinary
scheduler to initialize its lock. Busy, no candidate and awaiting states are
normal outcomes. Stale and invalid inputs exit 2. This command does not
install a schedule or produce approvals.
"""

import argparse
import fcntl
import os
from pathlib import Path
import secrets
import stat

if __package__:
    from . import issue_scope_promotion as promotion
else:
    import issue_scope_promotion as promotion


automation = promotion.automation
dispatch = automation.dispatch
LIMIT = automation.MAX_PM_HANDOFF_BYTES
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
}


def _absolute(path):
    return Path(path).expanduser().absolute()


def _owned(metadata):
    return metadata.st_uid == os.geteuid() and not metadata.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def _local_directory(path, local):
    if path == local or not path.is_relative_to(local) or path.resolve() != path:
        raise ValueError("scope cycle directories must be under source .local without symbolic links")


def _existing_receipt(directory, name, payload):
    existing, metadata = dispatch._read_review_file_at(directory, name, LIMIT, "scope candidate")
    if metadata is None:
        return False
    if not _owned(metadata) or existing != payload:
        raise ValueError("scope candidate receipt already contains different or untrusted bytes")
    return True


def _persist(directory_path, name, payload):
    with dispatch._pinned_directory(directory_path, "scope candidate", create=True) as directory:
        if not _owned(os.fstat(directory)):
            raise ValueError("untrusted scope candidate directory")
        # Keep cooperating writers from reading the receipt while the winner
        # removes its staging hardlink. Closing the pinned fd releases this lock.
        fcntl.flock(directory, fcntl.LOCK_EX)
        if _existing_receipt(directory, name, payload):
            os.fsync(directory)
            return False
        temporary = ".scope-candidate-" + secrets.token_hex(16)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
            except FileExistsError:
                if not _existing_receipt(directory, name, payload):
                    raise ValueError("scope candidate receipt changed during publication")
                created = False
            else:
                created = True
        finally:
            os.unlink(temporary, dir_fd=directory)
        os.fsync(directory)
        return created


def _awaiting(inbox, proposal, approval):
    with dispatch._pinned_directory(inbox, "scope review inbox") as directory:
        if not _owned(os.fstat(directory)):
            raise ValueError("untrusted scope review inbox")
        for path, status in ((proposal, "awaiting_review"), (approval, "awaiting_approval")):
            try:
                metadata = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            except FileNotFoundError:
                return status
            if not stat.S_ISREG(metadata.st_mode) or not _owned(metadata):
                raise ValueError("untrusted scope review inbox input")
    return None


def run_cycle(config_path, receipts_dir, *, review_dir=None, client=None):
    profile, receipts = _absolute(config_path), _absolute(receipts_dir)
    inbox = _absolute(review_dir) if review_dir is not None else None
    saved = promotion._read_local(profile, automation.MAX_CONFIG_BYTES)
    promotion._object(saved)
    config = promotion._validated_config(saved)
    local = Path(config["source_root"]) / ".local"
    directories = (receipts,) if inbox is None else (receipts, inbox)
    for directory in directories:
        _local_directory(directory, local)
    promotion._require_local_inputs(config, (profile, *directories))

    candidate = promotion.discover_scope(profile, client=client)
    if promotion._read_local(profile, automation.MAX_CONFIG_BYTES) != saved:
        raise ValueError("scope cycle profile changed after discovery")
    if candidate["status"] == "no_scope_candidate":
        return dict(candidate, ok=True)

    identity = candidate["id"]
    payload = (automation._canonical(candidate) + "\n").encode("ascii")
    if (candidate["schema"] != promotion.CANDIDATE_SCHEMA or len(payload) > LIMIT
            or not promotion.SHA256.fullmatch(identity)):
        raise ValueError("invalid scope candidate")
    path = receipts / (identity + ".json")
    created = _persist(receipts, path.name, payload)
    receipt = {"id": identity, "path": str(path), "issue": candidate["issue"], "created": created}
    if inbox is None:
        return {"ok": True, "status": "receipt_created" if created else "receipt_reused", "receipt": receipt}

    proposal = inbox / (identity + ".review.json")
    approval = inbox / (identity + ".approval.json")
    awaiting = _awaiting(inbox, proposal, approval)
    if awaiting:
        return {"ok": True, "status": awaiting, "receipt": receipt}
    try:
        result = promotion.promote_scope(profile, proposal, approval, apply=True,
                                         client=client, candidate_receipt_path=path)
    except FileNotFoundError as exc:
        lock = promotion._lock_path(config, (profile, proposal, approval, path))
        if exc.filename != str(lock):
            raise
        return {"ok": True, "status": "awaiting_coordinator", "receipt": receipt}
    return dict(result, receipt=receipt)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, help="trusted local coordinator profile")
    parser.add_argument("--receipts-dir", required=True, help="Git-ignored directory for canonical candidate receipts")
    parser.add_argument("--review-dir", help="trusted local inbox for independent review and approval files")
    args = parser.parse_args(argv)
    try:
        result = run_cycle(args.config, args.receipts_dir, review_dir=args.review_dir)
    except (OSError, ValueError, RecursionError) as exc:
        message = str(exc)
        if isinstance(exc.__cause__, BlockingIOError) and message == "local coordinator is already running":
            result = {"ok": True, "status": "busy", "reason": "coordinator_locked"}
        elif message in STALE_ERRORS or message.startswith("reviewed issue is not currently dispatchable: "):
            result = {"ok": False, "status": "stale", "error": message}
        else:
            result = {"ok": False, "status": "invalid", "error": message if type(exc) is ValueError else
                      "scope cycle local read or write failed"}
    print(automation._canonical(result))
    return 0 if result["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
