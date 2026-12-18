"""One bounded local tick of independently supervised, isolated issue dispatch."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import multiprocessing
from pathlib import Path
import time
import unicodedata

if __package__:
    from . import issue_automation as automation
else:
    import issue_automation as automation

dispatch, runner = automation.dispatch, automation.runner


def _slots(cpus, memory_mib, per_worker_mib, review_mib, editorial_mib):
    if any(type(n) is not int or n <= 0 for n in (cpus, memory_mib, per_worker_mib, review_mib, editorial_mib)):
        return 0
    # Keep one CPU and caller-defined RAM each for technical and language review.
    return max(0, min(3, cpus - 2, (memory_mib - review_mib - editorial_mib) // per_worker_mib))


def _paths(paths):
    # Conservatively serialize aliases on case-insensitive, normalizing volumes.
    return [Path(unicodedata.normalize("NFC", str(p)).casefold()) for p in paths]


def _conflict(paths, held):
    return any(a == b or a in b.parents or b in a.parents for a in _paths(paths) for b in held)


def _lane(config, root, number):
    key = str(number)
    return dict(config, state_dir=str(root / key), task_scopes={key: config["task_scopes"][key]},
                task_scope_file_issues=[n for n in config.get("task_scope_file_issues", []) if n == number])


def _worker(path, digest, number, decision, client):
    config = automation.load_config(path)
    if config["_raw_digest"] != digest:
        return {"status": "skipped", "reason": "profile_changed"}
    root = Path(config["state_dir"]) / "issue-automation" / "parallel"
    lane = _lane(config, root, number)

    def verify():
        if automation.load_config(path)["_raw_digest"] != digest:
            raise ValueError("profile changed before dispatch")

    result = automation.run(lane, client=client, verify_profile=verify, expected_dispatch=decision)
    return {key: result[key] for key in ("status", "reason", "dispatch_review") if key in result}


def _confirmed_closed(reader, repository, number, issue_id):
    # An item missing from a paginated open queue can still be open or moved.
    item, more = reader.get_page(f"/repos/{repository}/issues/{number}")
    return (more is False and isinstance(item, dict) and "pull_request" not in item
            and type(item.get("number")) is int and item["number"] == number
            and type(item.get("id")) is int and item["id"] == issue_id
            and str(item.get("repository_url")).casefold() == "https://api.github.com/repos/" + repository
            and item.get("state") == "closed")


def _held(root, repository, issues, reader):
    """Keep fences even for a failed worker, a removed declaration or a dead parent."""
    held, claimed = [], set()
    for folder in root.iterdir():
        if not folder.name.isascii() or not folder.name.isdigit() or not dispatch._directory(folder):
            raise ValueError("unknown batch ownership")
        number = int(folder.name)
        claim = dispatch._read_record(folder / "claim.json", automation.MAX_CONFIG_BYTES, "batch claim")
        if (not claim or claim.get("repository") != repository or claim.get("issue") != number
                or not automation._valid_issue_number(claim.get("issue_id"))
                or not isinstance(claim.get("scopes"), list) or not claim["scopes"]
                or not runner.IDENTITY.fullmatch(str(claim.get("input_identity", "")))):
            raise ValueError("invalid batch claim")
        paths = dispatch._scope_paths(claim["scopes"])
        terminal = dispatch._read_record(folder / "terminal.json", automation.MAX_CONFIG_BYTES, "batch outcome")
        if (not terminal or terminal.get("claim_sha256") != automation._digest(claim)
                or automation._outer_busy(folder)):
            raise ValueError("previous batch supervision uncertain")
        if number in issues and issues[number].get("id") != claim["issue_id"]:
            raise ValueError("issue identity changed")
        if terminal.get("status") not in ("succeeded", "failed", "cancelled", "skipped"):
            raise ValueError("previous batch supervision uncertain")
        if terminal.get("status") == "succeeded":
            # Check the immutable runner receipt before a closed issue releases its paths.
            proof = automation.read_dispatch_review(folder / "issue-automation", number)
            if (not proof or proof["input_identity"] != claim["input_identity"] or proof["scopes"] != claim["scopes"]
                    or proof["id"] != terminal.get("dispatch_review", {}).get("id")):
                raise ValueError("batch review evidence changed")
        if (number in issues or terminal.get("status") != "succeeded"
                or not _confirmed_closed(reader, repository, number, claim["issue_id"])):
            held.extend(_paths(paths))
        claimed.add(number)
    return held, claimed


def run(path, *, cpus, memory_mib, per_worker_mib, review_mib, editorial_mib, client=None):
    """CPU and RAM are the caller's available budget after host reservations."""
    slots = _slots(cpus, memory_mib, per_worker_mib, review_mib, editorial_mib)
    if not slots:
        return {"status": "skipped", "reason": "resource_budget_unavailable"}
    config = automation.load_config(path)
    if ("dispatch_base_ref" not in config or
            {"scope_preflight", "dispatch_rework", "task_scope_rework_issues", "dispatch_rework_grants"}
            & config.keys()):
        raise ValueError("batch requires an isolated, pre-approved implementation profile")
    outer = Path(config["state_dir"]) / "issue-automation"
    if outer.resolve() != outer:
        raise ValueError("invalid scheduler directory")
    repository = (config["repository_owner"] + "/" + config["repository_name"]).casefold()
    with runner.CoordinatorLock(outer):
        if (dispatch.reservations(outer) or (outer.parent / "runner/state.json").exists()
                or set(p.name for p in outer.iterdir()) - {"coordinator.lock", "parallel"}):
            raise ValueError("batch requires its own scheduler state")
        root = dispatch._state_subdir(outer, "parallel", create=True)
        reader = client or automation.GhClient(config["gh_account"], config["max_github_bytes"])
        rows = automation._open_issues(reader, config)
        issues = {row["number"]: row for row in automation._open_queue(rows)}
        if any(str(item.get("repository_url")).casefold() != "https://api.github.com/repos/" + repository
               for item in issues.values()):
            raise ValueError("unverified issue repository")
        held, claimed = _held(root, repository, issues, reader)
        priorities = {n: i for i, n in enumerate(config["priority_issue_numbers"])}
        plan, deferred = {}, {}
        for n in sorted(issues, key=lambda k: (priorities.get(k, len(priorities)), k)):
            if n in claimed or str(n) not in config["task_scopes"] or not automation._ready(issues[n]):
                continue
            lane = _lane(config, root, n)
            paths = lane["task_scopes"][str(n)]
            if _conflict(paths, held):
                deferred[n] = "scope_conflict"
                continue
            if len(plan) == slots:
                deferred[n] = "resource_budget"
                continue
            decision, _, task = automation._check_dispatch(lane, reader, runner._new_state(), rows)
            if task is None or decision.get("issue") != n:
                deferred[n] = "prerequisites_or_scope"
                continue
            plan[n] = decision
            held.extend(_paths(paths))
        if not plan:
            return {"status": "skipped", "reason": "no_admissible_work", "deferred": deferred}
        # Distinct main processes keep runner signal ownership and worktrees separate.
        results = {}
        with ProcessPoolExecutor(max_workers=slots, mp_context=multiprocessing.get_context("spawn")) as pool:
            jobs = {}
            for n, decision in plan.items():
                folder = root / str(n)
                folder.mkdir(mode=0o700)
                claim = dict(issue=n, issue_id=issues[n]["id"], repository=repository,
                             scopes=config["task_scopes"][str(n)], input_identity=decision["input_identity"],
                             base=decision["dispatch_base"], started_at=time.time())
                runner._atomic_write(folder / "claim.json", claim)
                future = pool.submit(_worker, path, config["_raw_digest"], n, decision, client)
                jobs[future] = (n, folder, claim)
            for future, (n, folder, claim) in jobs.items():
                try:
                    result = future.result()
                except Exception:
                    # No terminal receipt: retain the fence until independently inspected.
                    results[n] = {"status": "recovery_needed", "reason": "worker_outcome_unknown"}
                    continue
                results[n] = result
                runner._atomic_write(folder / "terminal.json",
                                     dict(result, claim_sha256=automation._digest(claim), finished_at=time.time()))
        return {"status": "recorded" if all(r["status"] == "succeeded" for r in results.values()) else "partial",
                "results": results, "deferred": deferred}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    for name in ("cpus", "memory-mib", "per-worker-mib", "review-mib", "editorial-mib"):
        parser.add_argument("--" + name, type=int, required=True)
    args = parser.parse_args()
    try:
        result = run(args.config, cpus=args.cpus, memory_mib=args.memory_mib, per_worker_mib=args.per_worker_mib,
                     review_mib=args.review_mib, editorial_mib=args.editorial_mib)
    except (OSError, RuntimeError, ValueError):
        result = {"status": "blocked", "reason": "batch_unverified"}
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"skipped", "recorded"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
