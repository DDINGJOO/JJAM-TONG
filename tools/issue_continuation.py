"""Check whether the current idle roadmap has a prior PM review, without dispatching."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat

if __package__:
    from . import issue_automation as automation
else:
    import issue_automation as automation

import issue_rework as rework

dispatch = automation.dispatch


def _busy(state):
    # Both coordinators may own work. Do not create a lock or overwrite its PID.
    for subdir in ("issue-automation", "runner"):
        try:
            with dispatch._pinned_directory(state / subdir, "coordinator") as directory:
                fd = os.open("coordinator.lock", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
                try:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ValueError("invalid coordinator lock")
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
                finally:
                    os.close(fd)
        except FileNotFoundError:
            continue
    return False


def _observe(config, client):
    checked, issues, prepared = automation._check_queue(config, client)
    if (prepared is not None or checked.get("status") != "skipped" or not checked.get("ok")
            or checked.get("reason") not in automation.PM_REVIEW_REASONS or "roadmap" not in checked):
        return None
    return automation._pm_review_handoff_record(config, issues, automation._idle_dispatch_review(checked))


def _snapshot(path, home, expected):
    raw, _ = dispatch._read_review_file(path, automation.MAX_PM_HANDOFF_BYTES, "roadmap handoff")
    if raw is None:
        return None
    record = automation.read_roadmap_handoff(raw, expected["id"])
    if record["open_issue_count"] != expected["open_issue_count"]:
        raise ValueError("unexpected roadmap size")
    ack = rework._read_pm(home, "pm-acknowledged", path.name, 1024)
    if ack is None:
        return None
    review = rework._read_pm(home, "pm-reviews", path.stem + ".md", rework.MAX_PM_BYTES)
    if (not review or not review.decode("utf-8").strip()
            or dispatch._decode_record(ack, "PM acknowledgement") != {
                "id": expected["id"], "review_sha256": hashlib.sha256(review).hexdigest()}):
        raise ValueError("missing or inconsistent PM review")
    return raw, ack, review


def _profile(path):
    raw, _ = dispatch._read_review_file(path, automation.MAX_CONFIG_BYTES, "profile")
    if not raw:
        raise ValueError("missing profile")
    dispatch._decode_record(raw, "profile")
    return hashlib.sha256(raw).hexdigest()


def precheck(profile, home, *, client=None):
    """A positive result permits planning only. No work is claimed or approved."""
    reason = "profile_unverified"
    try:
        profile, home = Path(profile), Path(home)
        if not home.is_absolute() or ".." in home.parts:
            raise ValueError("invalid PM home")
        digest = _profile(profile)
        config = automation.load_config(profile)
        if not config.get("roadmap_root_issue_numbers") or config["_raw_digest"] != digest:
            raise ValueError("invalid roadmap profile")
        state = Path(config["state_dir"])
        if _busy(state):
            return {"status": "skipped", "reason": "automation_running"}
        reason = "github_client_unverified"
        client = client or automation.GhClient(config["gh_account"], config["max_github_bytes"])
        reason = "queue_unverified"
        expected = _observe(config, client)
        if expected is None:
            return {"status": "skipped", "reason": "no_idle_roadmap"}
        path = state / "issue-automation" / "pm-review-handoffs" / (expected["id"] + ".json")
        reason = "review_unverified"
        snapshot = _snapshot(path, home, expected)
        if snapshot is None:
            return {"status": "skipped", "reason": "awaiting_pm_review"}
        reason = "dispatch_audit_unverified"
        audit = automation.audit_dispatch(path)
        reason = "queue_recheck_unverified"
        if _observe(config, client) != expected:
            return {"status": "skipped", "reason": "inputs_changed_or_busy"}
        reason = "evidence_recheck_unverified"
        if _snapshot(path, home, expected) != snapshot or _profile(profile) != digest or _busy(state):
            return {"status": "skipped", "reason": "inputs_changed_or_busy"}
        return {"status": "planning_only", "handoff_id": expected["id"], "reason": expected["reason"],
                "dispatch_audit": audit}
    except automation.TemporaryGitHubRead:
        return {"status": "skipped", "reason": "github_read_transient"}
    except (ValueError, OSError, RuntimeError, KeyError, TypeError):
        return {"status": "invalid", "reason": reason}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--pm-home", type=Path, required=True)
    args = parser.parse_args(argv)
    result = precheck(args.config, args.pm_home)
    print(json.dumps(result, sort_keys=True))
    return {"planning_only": 0, "skipped": 1, "invalid": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
