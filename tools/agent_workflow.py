#!/usr/bin/env python3
"""Local, data-only task completion checks for cooperative agent work.

Hooks check bounded local evidence and journal bound attempts. They never run
recorded validation commands or publish anything.
"""
import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
from itertools import islice
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time

MAX_INPUT = 64 * 1024
MAX_OUTPUT = 400
MAX_SCOPES = 128
MAX_ACCEPTANCE = 128
MAX_FILES = 512
MAX_BYTES = 4 * 1024 * 1024
MAX_FINGERPRINT_SECONDS = 2
STATES = ("planned", "running", "blocked", "deferred", "cancelled", "complete")
RESULT_STATES = ("complete", "partial", "unknown")
ASSESSMENT_KINDS = ("human", "agent")
SKIP_PARTS = {".git", ".local", ".omx", "build", "generated", "__pycache__"}
REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STATE_DIR = REPO_ROOT / ".local" / "agent-workflow"
ADR_DIR = "docs/decisions"
ADR_PATH = re.compile(r"docs/decisions/[0-9]{4}-[a-z0-9-]+\.md")
SCORE_AXES = ("correctness", "evidence", "portability", "operations")
REVIEW_VERDICTS = {"approve", "changes_requested", "blocked", "comment"}
MAX_REVIEW_ROUNDS = 32
MAX_PROCESS_ENTRIES = 64
PDCA_PHASES = ("plan", "do", "check", "act")
PROCESS_KINDS = {"observation", "hypothesis", "decision", "verification", "handoff", "topic_candidate"}
LESSON_KINDS = {"incorrect", "intent_mismatch", "inefficient"}


def fail(message):
    return {"ok": False, "message": str(message)[:MAX_OUTPUT]}


def nonblank_string(value):
    return isinstance(value, str) and bool(value.strip())


def finite_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def load_json(path, label="manifest"):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        raise ValueError("invalid " + label)
    if not isinstance(value, dict):
        raise ValueError("invalid " + label)
    return value


def normalize_scope(scope):
    if not isinstance(scope, str) or not scope or len(scope) > 1024:
        raise ValueError("invalid scope")
    path = Path(scope)
    if path.is_absolute():
        raise ValueError("invalid scope")
    parts = []
    for part in path.parts:
        if part in {"", "."}:
            continue
        if part == "..":
            if not parts:
                raise ValueError("invalid scope")
            parts.pop()
        else:
            parts.append(part)
    normalized = Path(*parts).as_posix()
    if normalized == "." or any(part in SKIP_PARTS for part in Path(normalized).parts):
        raise ValueError("invalid scope")
    return normalized.rstrip("/")


def normalized_scopes(scopes):
    if not isinstance(scopes, list) or not scopes or len(scopes) > MAX_SCOPES:
        raise ValueError("invalid scopes")
    return sorted({normalize_scope(item) for item in scopes})


def scope_overlap(left, right):
    try:
        left, right = normalized_scopes(left), normalized_scopes(right)
    except ValueError:
        return True
    return any(a == b or a.startswith(b + "/") or b.startswith(a + "/")
               for a in left for b in right)


def source_root(manifest):
    if not isinstance(manifest, dict):
        raise ValueError("invalid manifest")
    run = manifest.get("run", {})
    value = run.get("source_root", str(REPO_ROOT)) if isinstance(run, dict) else str(REPO_ROOT)
    if not isinstance(value, str) or not value:
        raise ValueError("invalid source root")
    root = Path(value).resolve()
    if not root.is_dir():
        raise ValueError("invalid source root")
    return root


def fingerprint_scopes(root, scopes):
    """Return a deterministic digest without following symlinks or caches."""
    root = Path(root).resolve()
    digest, files, size = hashlib.sha256(), 0, 0
    deadline = time.monotonic() + MAX_FINGERPRINT_SECONDS

    def check_deadline():
        if time.monotonic() > deadline:
            raise ValueError("source fingerprint limit exceeded")

    def check_path(path):
        nonlocal files, size
        check_deadline()
        if path.is_symlink():
            raise ValueError("owned scope contains symlink")
        if not path.is_file():
            return
        try:
            relative = path.relative_to(root).as_posix().encode("utf-8")
            data_size = path.stat().st_size
        except (OSError, ValueError):
            raise ValueError("owned scope unavailable")
        files, size = files + 1, size + data_size
        if files > MAX_FILES or size > MAX_BYTES:
            raise ValueError("source fingerprint limit exceeded")
        digest.update(len(relative).to_bytes(4, "big")); digest.update(relative)
        try:
            with path.open("rb") as source:
                while chunk := source.read(65536):
                    check_deadline()
                    digest.update(chunk)
        except OSError:
            raise ValueError("owned scope unavailable")

    for scope in normalized_scopes(scopes):
        candidate = root / scope
        ancestor = root
        for part in Path(scope).parts:
            ancestor /= part
            check_deadline()
            if ancestor.is_symlink():
                raise ValueError("owned scope escapes source root")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            raise ValueError("owned scope unavailable")
        if not resolved.is_relative_to(root):
            raise ValueError("owned scope escapes source root")
        if not candidate.is_dir():
            check_path(candidate)
            continue
        for current, dirs, names in os.walk(candidate, followlinks=False):
            check_deadline()
            current_path = Path(current)
            kept_dirs = []
            for name in sorted(dirs):
                check_deadline()
                path = current_path / name
                if name in SKIP_PARTS:
                    continue
                if path.is_symlink():
                    raise ValueError("owned scope contains symlink")
                kept_dirs.append(name)
            dirs[:] = kept_dirs
            for name in sorted(names):
                check_path(current_path / name)
    return "sha256:" + digest.hexdigest()


def task_fingerprint(manifest, task):
    if not isinstance(task, dict):
        raise ValueError("invalid task")
    return fingerprint_scopes(source_root(manifest), task.get("scopes", []))


def task_enum_error(task):
    state, result = task.get("state"), task.get("result")
    if state not in STATES:
        return "invalid state"
    if not isinstance(result, dict) or result.get("state") not in RESULT_STATES:
        return "task requires result state"
    if state != "complete":
        return None
    validation = task.get("validation", [])
    if (not isinstance(validation, list) or any(not isinstance(item, dict)
            or not nonblank_string(item.get("status")) for item in validation)):
        return "invalid validation status"
    if task.get("milestone"):
        assessments = task.get("assessments", [])
        if (not isinstance(assessments, list) or any(not isinstance(item, dict)
                or item.get("kind") not in ASSESSMENT_KINDS
                or not nonblank_string(item.get("status")) for item in assessments)):
            return "invalid assessment kind or status"
    return None


def evidence_current(task, run, fingerprint):
    # These are operator-recorded facts, not cryptographic command attestation.
    evidence = task.get("validation", [])
    if not isinstance(evidence, list) or not evidence:
        return False
    for item in evidence:
        if not isinstance(item, dict) or item.get("status") != "pass":
            return False
        if not nonblank_string(item.get("command")):
            return False
        if (not isinstance(item.get("exit_code"), int) or isinstance(item["exit_code"], bool)
                or item["exit_code"] != 0
                or not nonblank_string(item.get("version"))
                or item["version"] != run.get("version")):
            return False
        if (not nonblank_string(item.get("revision"))
                or not nonblank_string(item.get("fingerprint"))
                or item["revision"] != run.get("revision")
                or item["fingerprint"] != fingerprint):
            return False
        if not finite_number(item.get("timestamp")) or item["timestamp"] <= 0:
            return False
        if not nonblank_string(item.get("reference")):
            return False
    return True


def qa_current(task, run, fingerprint):
    if not task.get("milestone"):
        return True
    assessments, found = task.get("assessments", []), set()
    if not isinstance(assessments, list):
        return False
    for item in assessments:
        if not isinstance(item, dict) or item.get("kind") not in ASSESSMENT_KINDS:
            return False
        if not all(nonblank_string(item.get(field)) for field in ("version", "revision", "fingerprint")):
            return False
        bound = (item["version"] == run.get("version")
                 and item["revision"] == run.get("revision")
                 and item["fingerprint"] == fingerprint)
        if item.get("status") == "pass":
            qualified = nonblank_string(item.get("reviewer")) and item["reviewer"] != task.get("owner")
        elif item.get("status") == "na":
            qualified = (nonblank_string(item.get("reason"))
                         and nonblank_string(item.get("coordinator"))
                         and item["coordinator"] != task.get("owner"))
        else:
            qualified = False
        if bound and qualified:
            found.add(item["kind"])
    return {"human", "agent"}.issubset(found)


def review_rounds(task):
    rounds = task.get("review_rounds", [])
    if not isinstance(rounds, list) or len(rounds) > MAX_REVIEW_ROUNDS:
        raise ValueError("invalid review rounds")
    latest = {}
    for item in rounds:
        required = ("reviewer", "persona", "opinion", "evidence", "version", "revision", "fingerprint")
        if not isinstance(item, dict) or not all(
                nonblank_string(item.get(key)) and len(item[key]) <= 1200 for key in required):
            raise ValueError("invalid reviewer or review evidence")
        scores, verdict = item.get("scores"), item.get("verdict")
        if (item["reviewer"] == task.get("owner") or not isinstance(verdict, str)
                or verdict not in REVIEW_VERDICTS or not isinstance(scores, dict)
                or set(scores) != set(SCORE_AXES)
                or any(score is not None and (type(score) is not int or not 0 <= score <= 2)
                       for score in scores.values())):
            raise ValueError("invalid scoring or non-independent reviewer")
        if "scope_note" in item and (not nonblank_string(item["scope_note"]) or len(item["scope_note"]) > 1200):
            raise ValueError("invalid review note")
        if "author_response" in item:
            reply = item["author_response"]
            if (not isinstance(reply, dict) or set(reply) != {
                    "actor", "summary", "evidence", "version", "revision", "fingerprint"}
                    or reply["actor"] != task.get("owner") or not all(
                        nonblank_string(value) and len(value) <= 1200 for value in reply.values())):
                raise ValueError("invalid author response")
        if None in scores.values() and not nonblank_string(item.get("scope_note")):
            raise ValueError("out-of-scope review score requires a reason")
        if verdict == "approve" and (0 in scores.values() or not any(scores[key] for key in ("correctness", "evidence"))):
            raise ValueError("approval requires evidence and no insufficient score")
        identity = item["reviewer"], item["persona"]
        number = item.get("round")
        if type(number) is not int or number != latest.get(identity, {}).get("round", 0) + 1:
            raise ValueError("review rounds must be sequential per reviewer and persona")
        latest[identity] = item
    return rounds, latest.values()


def required_personas(task):
    personas = task.get("required_personas", [])
    if (not isinstance(personas, list) or len(personas) > MAX_REVIEW_ROUNDS
            or not all(nonblank_string(name) and len(name) <= 1200 for name in personas)):
        raise ValueError("invalid required review panel")
    return sorted(set(personas))


def process_entries(task, key, kinds, fields):
    entries = task.get(key, [])
    if not isinstance(entries, list) or len(entries) > MAX_PROCESS_ENTRIES:
        raise ValueError("invalid " + key)
    for entry in entries:
        if (not isinstance(entry, dict) or not isinstance(entry.get("kind"), str)
                or entry["kind"] not in kinds or not all(
                    nonblank_string(entry.get(field)) and len(entry[field]) <= 1200 for field in fields)):
            raise ValueError("invalid " + key + " entry")
        if "at" in entry:
            at = entry["at"]
            if not isinstance(at, str) or len(at) > 40:
                raise ValueError("invalid " + key + " time")
            if at.endswith("Z"):
                at = at[:-1] + "+00:00"
            try:
                when = datetime.fromisoformat(at)
            except ValueError:
                raise ValueError("invalid " + key + " time") from None
            if when.tzinfo is None:
                raise ValueError("invalid " + key + " time")
    return [{field: entry[field] for field in ("kind", *fields, "at") if field in entry}
            for entry in entries]


def evaluate(manifest, fingerprints=None):
    if not isinstance(manifest, dict):
        return fail("invalid manifest")
    run, tasks = manifest.get("run"), manifest.get("tasks")
    if not isinstance(run, dict) or not all(nonblank_string(run.get(key)) for key in ("id", "version", "revision", "source_scope")):
        return fail("run requires id, version, revision, and source_scope")
    if not isinstance(tasks, list) or len(tasks) > MAX_SCOPES:
        return fail("tasks must be a bounded list")
    ids, errors, pending = {}, [], []
    for task in tasks:
        if not isinstance(task, dict) or not all(nonblank_string(task.get(key)) for key in ("id", "ticket", "lane", "owner", "role")):
            errors.append("task requires id, ticket, lane, owner, and role"); continue
        if task["id"] in ids: errors.append("duplicate task id " + task["id"])
        enum_error = task_enum_error(task)
        if enum_error:
            errors.append(enum_error + " for " + task["id"])
            continue
        ids[task["id"]] = task
        if not isinstance(task.get("pdca_required", False), bool):
            errors.append("invalid PDCA requirement for " + task["id"])
        try: normalized_scopes(task.get("scopes", []))
        except ValueError: errors.append("task requires valid scopes " + task["id"])
        if task.get("state") in {"blocked", "deferred"} and (not isinstance(task.get("reason"), str) or not task["reason"].strip()):
            errors.append("blocked/deferred task requires reason " + task["id"])
    graph = {}
    for task_id, task in ids.items():
        dependencies = task.get("dependencies", [])
        if (not isinstance(dependencies, list) or len(dependencies) > MAX_SCOPES
                or any(not isinstance(dep, str) or dep not in ids for dep in dependencies)):
            errors.append("unknown dependency " + task_id); dependencies = []
        graph[task_id] = dependencies
        if task.get("state") in {"running", "complete"} and any(ids[dep].get("state") != "complete" for dep in dependencies):
            errors.append("task has incomplete dependency " + task_id)
        fingerprint = (fingerprints or {}).get(task_id, run.get("source_fingerprint"))
        result = task.get("result")
        acceptance = task.get("acceptance")
        try:
            _, latest = review_rounds(task)
            required = required_personas(task)
        except ValueError:
            errors.append("invalid review scorecard for " + task_id)
            continue
        if task.get("state") == "complete" and (
                not set(required).issubset(item["persona"] for item in latest) or any(
                    item["verdict"] != "approve" or item["version"] != run["version"]
                    or item["revision"] != run["revision"] or item["fingerprint"] != fingerprint
                    for item in latest)):
            errors.append("review approval missing or stale for " + task_id)
        if task.get("state") == "complete" and (not isinstance(result, dict) or result.get("state") != "complete"
                or not isinstance(acceptance, list) or not acceptance or len(acceptance) > MAX_ACCEPTANCE
                or not all(nonblank_string(item) for item in acceptance)
                or not nonblank_string(fingerprint) or not evidence_current(task, run, fingerprint)
                or not qa_current(task, run, fingerprint)):
            errors.append("completion evidence incomplete " + task_id)
        if task.get("state") not in {"complete", "cancelled"}:
            pending.append({"id": task_id, "state": task.get("state"), "reason": task.get("reason", "pending completion")})
    visiting, visited = set(), set()
    def visit(task_id):
        if task_id in visiting:
            return True
        if task_id in visited:
            return False
        visiting.add(task_id)
        cycle = any(visit(dependency) for dependency in graph[task_id])
        visiting.remove(task_id)
        visited.add(task_id)
        return cycle
    if any(visit(task_id) for task_id in graph):
        errors.append("task dependency cycle")
    active = [task for task in ids.values() if task.get("state") == "running"]
    for index, task in enumerate(active):
        for other in active[index + 1:]:
            if task.get("owner") == other.get("owner"): errors.append("owner has multiple running leaves " + task["owner"])
            if scope_overlap(task.get("scopes", []), other.get("scopes", [])):
                errors.append("running write scopes overlap " + task["id"] + "/" + other["id"])
    return {"ok": not errors, "message": "; ".join(errors)[:MAX_OUTPUT] if errors else "valid", "run": run.get("id"), "pending": pending, "task_count": len(tasks)}


def state_path(root): return Path(root) / "state.json"


def read_state(root):
    path = state_path(root)
    try:
        if not path.exists(): return {"sessions": {}}
        value = load_json(path, "workflow state")
        if not isinstance(value.get("sessions", {}), dict): raise ValueError("invalid workflow state")
        return value
    except (OSError, ValueError):
        return {"sessions": {}, "state_error": "workflow state invalid"}


@contextmanager
def state_lock(root):
    root = Path(root); root.mkdir(parents=True, exist_ok=True); lock = root / "state.lock"
    for _ in range(100):
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY); os.close(fd); break
        except FileExistsError:
            try:
                if time.time() - lock.stat().st_mtime > 30: lock.unlink(); continue
            except FileNotFoundError: continue
            time.sleep(.01)
    else: raise ValueError("state is busy")
    try:
        yield
    finally:
        try: lock.unlink()
        except FileNotFoundError: pass


def replace_json(path, value):
    fd, name = tempfile.mkstemp(prefix=".state-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
            output.flush()
            os.fsync(output.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def write_state(root, value):
    with state_lock(root):
        current = read_state(root)
        if current.get("state_error"): raise ValueError(current["state_error"])
        value = {**current, **value, "sessions": {**current.get("sessions", {}), **value.get("sessions", {})}}
        replace_json(state_path(root), value)


def check(manifest_path, root, *, manifest=None):
    try:
        if manifest is None:
            manifest = load_json(manifest_path)
    except ValueError:
        return fail("invalid manifest")
    return _check_loaded_manifest(manifest, manifest_path, root)


def _check_loaded_manifest(manifest, manifest_path, root):
    state = read_state(root)
    if state.get("state_error"): return fail(state["state_error"])
    fingerprints = {}
    try:
        for task in manifest.get("tasks", []):
            if isinstance(task, dict) and isinstance(task.get("id"), str): fingerprints[task["id"]] = task_fingerprint(manifest, task)
    except (ValueError, OSError, TypeError) as error:
        return fail(str(error))
    result = evaluate(manifest, fingerprints)
    result["fingerprints"] = fingerprints
    snapshot = {"manifest": str(Path(manifest_path).resolve()), "checked_at": int(time.time()), "result": result,
                "tasks": manifest.get("tasks", []), "run": manifest.get("run", {}), "fingerprints": fingerprints}
    write_state(root, snapshot)
    return result


def session_key(tool, session_id):
    return tool + ":" + session_id


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def adr_snapshot(manifest, task):
    """Hash only ADRs inside this task's owned scopes, within a fixed budget."""
    try:
        scopes = normalized_scopes(task.get("scopes"))
        if not scope_overlap(scopes, [ADR_DIR]):
            return {}
        root = source_root(manifest)
        directory = root / ADR_DIR
        if directory.is_symlink() or directory.parent.is_symlink():
            return None
        if not directory.exists():
            return {}
        candidates = list(islice(directory.iterdir(), MAX_FILES + 1))
        if len(candidates) > MAX_FILES:
            return None
        found = {}
        remaining = MAX_BYTES
        for path in sorted(candidates):
            relative = path.relative_to(root).as_posix()
            if not ADR_PATH.fullmatch(relative) or not scope_overlap(scopes, [relative]):
                continue
            if path.is_symlink() or not path.is_file():
                return None
            with path.open("rb") as stream:
                data = stream.read(remaining + 1)
            remaining -= len(data)
            if remaining < 0:
                return None
            found[relative] = hashlib.sha256(data).hexdigest()
        return found
    except (OSError, ValueError):
        return None


def adr_changes(before, after):
    if before is None or after is None:
        return None
    return [dict(path=path, before=before.get(path), after=after.get(path))
            for path in sorted(before.keys() | after.keys()) if before.get(path) != after.get(path)]


def journal_path(root, attempt, phase):
    if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{64}", attempt):
        raise ValueError("invalid journal attempt")
    return Path(root) / "journal" / (attempt + "." + phase + ".json")


def journal_once(path, record):
    """Publish a complete record once, even when two Stop hooks overlap."""
    if path.exists():
        return load_json(path, "journal record")
    path.parent.mkdir(mode=0o700, exist_ok=True, parents=True)
    fd, name = tempfile.mkstemp(prefix=".journal-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump(record, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            return load_json(path, "journal record")
        return record
    finally:
        Path(name).unlink(missing_ok=True)


def load_pdca(root, attempt, owner):
    path = journal_path(root, attempt, "pdca")
    if not path.exists():
        return {"schema": 1, "attempt": attempt, "entries": []}
    record = load_json(path, "PDCA record")
    entries = record.get("entries")
    if (record.get("schema") != 1 or record.get("attempt") != attempt
            or not isinstance(entries, list) or len(entries) > MAX_PROCESS_ENTRIES):
        raise ValueError("invalid PDCA record")
    for index, entry in enumerate(entries):
        round_number, phase = divmod(index, len(PDCA_PHASES))
        if (not isinstance(entry, dict) or entry.get("round") != round_number + 1
                or entry.get("phase") != PDCA_PHASES[phase] or entry.get("actor") != owner
                or not all(nonblank_string(entry.get(key)) and len(entry[key]) <= 1200
                           for key in ("summary", "evidence", "at"))):
            raise ValueError("invalid PDCA step")
    return record


def record_pdca(args):
    path = journal_path(args.state_dir, args.attempt, "pdca")
    start = load_json(journal_path(args.state_dir, args.attempt, "start"), "journal start")
    if start.get("attempt") != args.attempt or not nonblank_string(start.get("owner")):
        raise ValueError("invalid PDCA owner or attempt")
    if start.get("pdca_required") is not True:
        raise ValueError("bind a task with pdca_required before recording progress")
    if not 1 <= args.round <= MAX_PROCESS_ENTRIES // len(PDCA_PHASES):
        raise ValueError("PDCA round out of range")
    if not all(nonblank_string(value) and len(value) <= 1200 for value in (args.summary, args.evidence)):
        raise ValueError("PDCA summary and evidence must each have 1 to 1200 characters")
    position = (args.round - 1) * len(PDCA_PHASES) + PDCA_PHASES.index(args.phase)
    step = {"phase": args.phase, "round": args.round, "actor": start["owner"],
            "summary": args.summary, "evidence": args.evidence}
    with state_lock(args.state_dir):
        record = load_pdca(args.state_dir, args.attempt, start["owner"])
        entries = record["entries"]
        if position < len(entries):
            existing = entries[position]
            if any(existing[key] != value for key, value in step.items()):
                raise ValueError("PDCA step already recorded with different evidence")
            return {"ok": True, "step": existing}
        if journal_path(args.state_dir, args.attempt, "finish").exists():
            raise ValueError("attempt already ended; bind a new run")
        if position != len(entries):
            raise ValueError("record Plan, Do, Check, Act in order")
        step["at"] = utc_now()
        entries.append(step)
        replace_json(path, record)
    return {"ok": True, "step": step}


def bind(args):
    if args.tool not in {"codex", "claude"} or not nonblank_string(args.session_id):
        return fail("invalid tool or session id")
    manifest = load_json(args.manifest)
    tasks, run = manifest.get("tasks"), manifest.get("run")
    matches = ([task for task in tasks if isinstance(task, dict) and task.get("id") == args.task]
               if isinstance(tasks, list) else [])
    if len(matches) != 1:
        return fail("bound task unavailable")
    task = matches[0]
    enum_error = task_enum_error(task)
    if enum_error:
        return fail(enum_error)
    if not isinstance(run, dict) or not all(nonblank_string(run.get(key)) for key in ("id", "version", "revision")):
        return fail("invalid run identity")
    if not all(nonblank_string(task.get(key)) for key in ("ticket", "owner", "role")):
        return fail("invalid bound task identity")
    if not isinstance(task.get("pdca_required", False), bool):
        return fail("invalid PDCA requirement")
    state = read_state(args.state_dir)
    if state.get("state_error"): return fail(state["state_error"])
    key = session_key(args.tool, args.session_id)
    path = str(Path(args.manifest).resolve())
    attempt = hashlib.sha256(json.dumps([key, path, run["id"], args.task, task["ticket"]]).encode()).hexdigest()
    start_path = journal_path(args.state_dir, attempt, "start")
    if not start_path.exists():
        journal_once(start_path, {"schema": 1, "attempt": attempt, "started_at": utc_now(),
                                 "tool": args.tool, "run_id": run["id"], "task_id": args.task,
                                 "ticket": task["ticket"], "owner": task["owner"], "role": task["role"],
                                 "version": run["version"], "revision": run["revision"],
                                 "pdca_required": task.get("pdca_required", False),
                                 "required_personas": required_personas(task),
                                 "adr_before": adr_snapshot(manifest, task)})
    binding = {"task_id": args.task, "manifest": path, "attempt": attempt}
    write_state(args.state_dir, {"sessions": {key: binding}})
    return {"ok": True, "message": "task session bound", "task": args.task, "attempt": attempt}


def finish_attempt(root, binding, manifest, task, fingerprint):
    attempt = binding.get("attempt")
    if attempt is None:  # Bindings made before journaling have no known start time.
        return
    start = load_json(journal_path(root, attempt, "start"), "journal start")
    run = manifest["run"]
    if start.get("run_id") != run["id"] or any(start.get(key) != task[key] for key in ("ticket", "owner", "role")):
        raise ValueError("binding no longer matches run or ticket")
    if not set(start.get("required_personas", [])).issubset(required_personas(task)):
        raise ValueError("required reviewers changed after binding")
    pdca_required = start.get("pdca_required", False)
    if pdca_required != task.get("pdca_required", False):
        raise ValueError("PDCA requirement changed; bind a new run")
    with state_lock(root) if pdca_required else nullcontext():
        if pdca_required:
            entries = load_pdca(root, attempt, task["owner"])["entries"]
            if task["state"] == "complete" and (not entries or entries[-1]["phase"] != "act"):
                raise ValueError("complete Plan, Do, Check, Act before finishing")
        publish_finish(root, attempt, manifest, task, fingerprint, start)


def publish_finish(root, attempt, manifest, task, fingerprint, start):
    run = manifest["run"]
    path = journal_path(root, attempt, "finish")
    terminal = {"state": task["state"], "result": task["result"]["state"],
                "version": run["version"], "revision": run["revision"], "fingerprint": fingerprint,
                "reason": task["reason"][:1200] if isinstance(task.get("reason"), str) else None}
    if path.exists():
        existing = load_json(path, "journal finish")
        if any(existing.get(key) != value for key, value in terminal.items()):
            raise ValueError("terminal outcome changed; bind a new run")
        return
    rounds, _ = review_rounds(task)
    allowed = ("reviewer", "persona", "round", "verdict", "scores", "opinion", "evidence",
               "version", "revision", "fingerprint", "scope_note", "author_response")
    related = task.get("related_adrs", [])
    if (not isinstance(related, list) or len(related) > MAX_SCOPES or
            any(not isinstance(item, str) or not ADR_PATH.fullmatch(item) for item in related)):
        raise ValueError("invalid related ADR paths")
    validation = task.get("validation")
    assessment_keys = ("kind", "status", "reviewer", "coordinator", "reason", "opinion",
                       "reference", "version", "revision", "fingerprint")
    assessments = task.get("assessments")
    checkpoints = process_entries(task, "checkpoints", PROCESS_KINDS, ("actor", "summary", "evidence"))
    lessons = process_entries(task, "lessons", LESSON_KINDS,
                              ("pattern", "impact", "correction", "verification", "evidence"))
    handoff = {}
    for field in ("next_action", "evidence_comment_url"):
        if field in task:
            if not nonblank_string(task[field]) or len(task[field]) > 1200:
                raise ValueError("invalid journal " + field)
            handoff[field] = task[field]
    existing = journal_once(path, {"schema": 1, "attempt": attempt, "finished_at": utc_now(), **terminal,
                        **handoff,
                        "related_adrs": sorted(set(related)),
                        "checkpoints": checkpoints,
                        "lessons": lessons,
                        "adr_changes": adr_changes(start.get("adr_before"), adr_snapshot(manifest, task)),
                        "validation_references": [item["reference"][:1200] for item in validation[:MAX_ACCEPTANCE]
                                                  if isinstance(item, dict) and isinstance(item.get("reference"), str)]
                        if isinstance(validation, list) else [],
                        "assessments": [{key: item[key][:1200] for key in assessment_keys if isinstance(item.get(key), str)}
                                        for item in assessments[:MAX_REVIEW_ROUNDS] if isinstance(item, dict)]
                        if isinstance(assessments, list) else [],
                        "review_rounds": [{key: item[key] for key in allowed if key in item} for item in rounds]})
    if any(existing.get(key) != value for key, value in terminal.items()):
        raise ValueError("terminal outcome changed; bind a new run")


def hook(args):
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT: return fail("hook input too large")
    try: event = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError): return fail("invalid hook input")
    if not isinstance(event, dict): return fail("invalid hook input")
    args.event_name = event.get("hook_event_name") if isinstance(event.get("hook_event_name"), str) else ""
    event_name, session_id = args.event_name, event.get("session_id")
    if event_name in {"Stop", "SubagentStop"} and event.get("stop_hook_active") is True:
        return {"ok": True, "message": "workflow stop check already active"}
    # Subagents do not inherit a parent session's completion gate.  A future
    # explicit child binding can add a separate policy without changing this
    # safe default for client/internal child events.
    if event_name == "SubagentStop":
        return {"ok": True, "message": "workflow advisory: subagent stop"}
    state = read_state(args.state_dir)
    if state.get("state_error"):
        if event_name == "Stop":
            return {"ok": True, "message": "workflow advisory: state unavailable"}
        return {"ok": True, "message": "workflow advisory: workflow state invalid"}
    binding = (state.get("sessions", {}).get(session_key(args.tool, session_id))
               if nonblank_string(session_id) else None)
    if event_name in {"SessionStart", "UserPromptSubmit"}:
        message = "workflow skill: bound validation+QA contract" if binding else "workflow skill: advisory bind task for completion contract"
        if isinstance(session_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", session_id):
            message += f"; active {args.tool} session id: {session_id}"
        return {"ok": True, "message": message}
    if event_name != "Stop": return {"ok": True, "message": "workflow advisory: unsupported event"}
    if not isinstance(binding, dict): return {"ok": True, "message": "workflow advisory: no bound task"}
    return finish_bound(args.state_dir, binding)


def finish_bound(root, binding):
    manifest = binding.get("manifest")
    if not isinstance(manifest, str): return fail("bound task manifest unavailable")
    try:
        loaded = load_json(manifest)
    except ValueError:
        return fail("bound task manifest unavailable")
    result = check(manifest, root, manifest=loaded)
    if not result.get("ok"):
        return fail("bound task incomplete")
    task = next((item for item in loaded["tasks"] if item["id"] == binding.get("task_id")), None)
    if task is None:
        return fail("bound task unavailable")
    if task["state"] not in {"complete", "blocked", "deferred", "cancelled"}:
        return fail("bound task incomplete")
    try:
        finish_attempt(root, binding, loaded, task, result["fingerprints"][task["id"]])
    except ValueError as error:
        return fail(str(error))
    except OSError:
        return fail("bound task journal unavailable")
    if task.get("state") in {"blocked", "deferred", "cancelled"}:
        return {"ok": True, "message": "task " + task["state"] + ": " + str(task.get("reason", "unresolved"))[:200]}
    return {"ok": True, "message": "bound task complete"}


def hook_wire(event_name, result):
    message = str(result.get("message", "workflow check"))[:MAX_OUTPUT]
    if event_name in {"Stop", "SubagentStop"}:
        return {} if result.get("ok") else {"decision": "block", "reason": message}
    return {"hookSpecificOutput": {"hookEventName": event_name or "UserPromptSubmit", "additionalContext": message}}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    subs = parser.add_subparsers(dest="command", required=True)
    check_parser = subs.add_parser("check"); check_parser.add_argument("--manifest", required=True)
    fingerprint_parser = subs.add_parser("fingerprint"); fingerprint_parser.add_argument("--manifest", required=True); fingerprint_parser.add_argument("--task", required=True)
    bind_parser = subs.add_parser("bind"); bind_parser.add_argument("--manifest", required=True); bind_parser.add_argument("--task", required=True); bind_parser.add_argument("--session-id", required=True); bind_parser.add_argument("--tool", required=True, choices=("codex", "claude"))
    subs.add_parser("status")
    journal_parser = subs.add_parser("journal")
    journal_parser.add_argument("--attempt", required=True)
    finish_parser = subs.add_parser("finish")
    finish_parser.add_argument("--attempt", required=True)
    pdca_parser = subs.add_parser("record-pdca")
    pdca_parser.add_argument("--attempt", required=True)
    pdca_parser.add_argument("--round", type=int, default=1)
    pdca_parser.add_argument("--phase", choices=PDCA_PHASES, required=True)
    pdca_parser.add_argument("--summary", required=True)
    pdca_parser.add_argument("--evidence", required=True)
    hook_parser = subs.add_parser("hook"); hook_parser.add_argument("--tool", required=True, choices=("codex", "claude"))
    args = parser.parse_args(argv)
    try:
        if args.command == "check": result = check(args.manifest, args.state_dir)
        elif args.command == "fingerprint":
            manifest = load_json(args.manifest); task = next((item for item in manifest.get("tasks", []) if isinstance(item, dict) and item.get("id") == args.task), None)
            result = {"ok": True, "task": args.task, "fingerprint": task_fingerprint(manifest, task)} if task else fail("task unavailable")
        elif args.command == "bind": result = bind(args)
        elif args.command == "record-pdca": result = record_pdca(args)
        elif args.command == "finish":
            state = read_state(args.state_dir)
            bindings = [value for value in state.get("sessions", {}).values()
                        if isinstance(value, dict) and value.get("attempt") == args.attempt]
            result = (finish_bound(args.state_dir, bindings[0]) if len(bindings) == 1
                      else fail(state.get("state_error", "attempt is not actively bound")))
        elif args.command == "journal":
            start = load_json(journal_path(args.state_dir, args.attempt, "start"), "journal start")
            finish_path = journal_path(args.state_dir, args.attempt, "finish")
            result = {"ok": True, "start": start,
                      "finish": load_json(finish_path, "journal finish") if finish_path.exists() else None,
                      "pdca": load_pdca(args.state_dir, args.attempt, start["owner"])["entries"]}
        elif args.command == "status":
            value = read_state(args.state_dir); result = fail(value["state_error"]) if value.get("state_error") else value.get("result", fail("no workflow state")); result["pending"] = result.get("pending", [])
        else:
            result = hook(args); print(json.dumps(hook_wire(getattr(args, "event_name", ""), result), separators=(",", ":"))); return 0
    except (ValueError, OSError) as error: result = fail(str(error))
    print(json.dumps(result, separators=(",", ":")))
    return 0 if result.get("ok") else 1


if __name__ == "__main__": raise SystemExit(main())
