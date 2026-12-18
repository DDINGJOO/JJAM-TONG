"""Bounded, fail-closed local runner for caller-authored improvement manifests."""
import argparse
from contextlib import nullcontext
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid

SCHEMA = "jjamtong.improvement-run.v1"
MAX_TASKS, MAX_IMPLEMENTATIONS, MAX_REWORK = 3, 2, 2
MAX_ATTEMPTS = MAX_REWORK + 1
DEFAULT_TIMEOUT, MAX_TIMEOUT, MAX_RUN_SECONDS = 60, 600, 45 * 60
MAX_MANIFEST_BYTES = 64 * 1024
TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
IDENTITY = re.compile(r"^[0-9a-f]{64}$")
TERMINAL = {"succeeded", "failed", "skipped_no_change", "recovery_needed", "cancelled"}
RECORD_STATES = TERMINAL | {"running"}


def _now(): return time.time()
def _mono(): return time.monotonic()
def _fail(message): raise ValueError(message)


def load_manifest(path):
    try:
        raw = Path(path).read_bytes()
        if len(raw) > MAX_MANIFEST_BYTES: _fail("manifest exceeds byte limit")
        value = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid manifest") from exc
    validate_manifest(value)
    return value


def _argv(value, name):
    if not isinstance(value, list) or not value or not all(isinstance(x, str) and x for x in value): _fail("invalid " + name)


def _normalized_scopes(task):
    scopes = task.get("scopes")
    if not isinstance(scopes, list) or not scopes:
        _fail("invalid scopes")
    normalized = set()
    for scope in scopes:
        if not isinstance(scope, str) or not scope.strip() or "\0" in scope:
            _fail("invalid scopes")
        path = PurePosixPath(scope.strip())
        if path.is_absolute() or ".." in path.parts:
            _fail("invalid scopes")
        normalized.add(path.as_posix())
    return sorted(normalized)


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA: _fail("manifest schema must be " + SCHEMA)
    tasks = manifest.get("tasks")
    if not isinstance(tasks, list) or not tasks or len(tasks) > MAX_TASKS: _fail("tasks must contain 1..3 tasks")
    scopes, implementations = {}, 0
    for task in tasks:
        if not isinstance(task, dict): _fail("invalid task")
        for key in ("id", "ticket", "owner", "input_key", "input_revision", "input_fingerprint"):
            if not isinstance(task.get(key), str) or not task[key].strip(): _fail("task missing identity")
        task_id = task["id"]
        if not TASK_ID.fullmatch(task_id) or task_id in scopes: _fail("duplicate or unsafe task id")
        kind = task.get("kind", "implementation")
        if not isinstance(kind, str) or kind not in {"implementation", "review"}: _fail("invalid task kind")
        implementations += kind == "implementation"
        scopes[task_id] = _normalized_scopes(task)
        dependencies = task.get("dependencies")
        if not isinstance(dependencies, list) or not all(isinstance(x, str) and TASK_ID.fullmatch(x) for x in dependencies): _fail("invalid dependencies")
        _argv(task.get("argv"), "argv")
        if "validation_argv" in task: _argv(task["validation_argv"], "validation_argv")
        timeout = task.get("timeout_seconds", DEFAULT_TIMEOUT)
        if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= MAX_TIMEOUT: _fail("invalid timeout_seconds")
    if implementations > MAX_IMPLEMENTATIONS: _fail("at most two implementation tasks")
    lookup = {x["id"]: x for x in tasks}
    for task in tasks:
        deps = task["dependencies"]
        if len(set(deps)) != len(deps) or any(dep not in lookup or dep == task["id"] for dep in deps): _fail("invalid dependency")
        if task.get("kind", "implementation") == "review" and (not deps or not any(lookup[d].get("kind", "implementation") == "implementation" for d in deps)):
            _fail("review requires an implementation dependency")
    visiting, seen = set(), set()
    def visit(name):
        if name in visiting: _fail("dependency cycle")
        if name not in seen:
            visiting.add(name)
            for dep in lookup[name]["dependencies"]: visit(dep)
            visiting.remove(name); seen.add(name)
    for name in lookup: visit(name)
    def depends_on(start, wanted): return any(dep == wanted or depends_on(dep, wanted) for dep in lookup[start]["dependencies"])
    task_ids = list(lookup)
    for index, left in enumerate(task_ids):
        for right in task_ids[index + 1:]:
            overlap = any(a == b or "." in (a, b) or a.startswith(b + "/") or b.startswith(a + "/")
                          for a in scopes[left] for b in scopes[right])
            if overlap and not (depends_on(left, right) or depends_on(right, left)):
                _fail("ownership conflict: overlapping scopes require dependency")


def _atomic_write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".improvement-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out, sort_keys=True, separators=(",", ":")); out.flush(); os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        try: os.unlink(temporary)
        except FileNotFoundError: pass


def _state_path(state_dir): return Path(state_dir) / "state.json"
def _new_state(): return {"schema": SCHEMA, "history": {}, "tasks": {}}
def _valid_record(record):
    state = record.get("state") if isinstance(record, dict) else None
    if not isinstance(state, str) or state not in RECORD_STATES:
        return False
    if state == "failed":
        return True
    attempt = record.get("source_attempt", record.get("attempt")) if state == "skipped_no_change" else record.get("attempt")
    return (isinstance(record.get("identity"), str) and bool(IDENTITY.fullmatch(record["identity"]))
            and type(attempt) is int and attempt > 0)


def _receipt_path(evidence_root, reference):
    path = Path(reference)
    if not path.is_absolute():
        # Older checkpoints stored the invocation's state-directory spelling.
        # Resolve only the receipt name within the state directory being read.
        if path.parent.name != "evidence":
            _fail("invalid checkpoint evidence path")
        path = evidence_root / path.name
    path = path.resolve()
    path.relative_to(evidence_root)
    return path


def _validated_history_entry(evidence_root, task_identity, entry):
    """Accept only complete, durable cache entries; fail closed on checkpoints."""
    state = entry.get("state") if isinstance(entry, dict) else None
    if not isinstance(state, str) or state not in RECORD_STATES:
        return None
    attempts, attempt = entry.get("attempts"), entry.get("attempt")
    if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 1:
        return None
    if not isinstance(attempt, int) or isinstance(attempt, bool) or attempt != attempts:
        return None
    if not isinstance(entry.get("token"), str) or not entry["token"]:
        return None
    if state != "succeeded":
        return entry
    evidence_path, evidence_digest = entry.get("evidence_path"), entry.get("evidence_digest")
    if not isinstance(evidence_path, str) or not isinstance(evidence_digest, str) or not IDENTITY.fullmatch(evidence_digest):
        return None
    try:
        evidence_file = _receipt_path(evidence_root, evidence_path)
        evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
    except (OSError, RuntimeError, ValueError):
        return None
    if (not isinstance(evidence, dict) or evidence.get("state") != "succeeded"
            or evidence.get("identity") != task_identity or evidence.get("attempt") != attempt
            or _digest(evidence) != evidence_digest):
        return None
    return dict(entry, evidence_path=str(evidence_file))


def read_state(state_dir):
    path = _state_path(state_dir)
    if not path.exists(): return _new_state()
    try: value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc: raise ValueError("invalid checkpoint") from exc
    if not isinstance(value, dict) or value.get("schema") != SCHEMA or not isinstance(value.get("history", {}), dict) or not isinstance(value.get("tasks", {}), dict): _fail("invalid checkpoint")
    value.setdefault("history", {}); value.setdefault("tasks", {})
    evidence_root = (Path(state_dir) / "evidence").resolve()
    for key, entry in value["history"].items():
        normalized = _validated_history_entry(evidence_root, key, entry) if IDENTITY.fullmatch(key) else None
        if normalized is None:
            _fail("invalid checkpoint history")
        value["history"][key] = normalized
    for key, entry in value["tasks"].items():
        if not TASK_ID.fullmatch(key) or not _valid_record(entry):
            _fail("invalid checkpoint tasks")
        reference = entry.get("evidence_path")
        if isinstance(reference, str) and not Path(reference).is_absolute():
            try:
                entry["evidence_path"] = str(_receipt_path(evidence_root, reference))
            except (OSError, RuntimeError, ValueError) as exc:
                raise ValueError("invalid checkpoint tasks") from exc
    return value
def write_state(state_dir, value): _atomic_write(_state_path(state_dir), value)


class CoordinatorLock:
    """An advisory OS lock; a killed coordinator releases it without stale files."""
    def __init__(self, state_dir): self.path = Path(state_dir) / "coordinator.lock"; self.fd = None
    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        try: fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self.fd); self.fd = None; _fail("local coordinator is already running")
        os.ftruncate(self.fd, 0); os.write(self.fd, str(os.getpid()).encode()); os.fsync(self.fd)
        return self
    def __exit__(self, *_):
        if self.fd is not None:
            fcntl.flock(self.fd, fcntl.LOCK_UN); os.close(self.fd); self.fd = None


def _canonical(value): return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
def _digest(value): return hashlib.sha256(_canonical(value).encode("ascii")).hexdigest()


def identity(task, dependency_identities=()):
    return _digest({"id": task["id"], "ticket": task["ticket"], "kind": task.get("kind", "implementation"), "owner": task["owner"].strip(), "scopes": _normalized_scopes(task), "argv": task["argv"], "validation_argv": task.get("validation_argv"), "timeout_seconds": task.get("timeout_seconds", DEFAULT_TIMEOUT), "input": {key: task[key] for key in ("input_key", "input_revision", "input_fingerprint")}, "dependencies": list(dependency_identities)})
def _evidence_path(state_dir, task_id, attempt, task_identity):
    # Attempts are per identity, so a task whose inputs change can have more
    # than one attempt 1.  Include the identity to retain prior cache evidence.
    return str(Path(state_dir) / "evidence" / (task_id + "-" + task_identity + "-" + str(attempt) + ".json"))


class ProcessRegistry:
    def __init__(self): self._lock = threading.Lock(); self._processes = {}
    def add(self, key, process):
        with self._lock: self._processes[key] = process
    def remove(self, key):
        with self._lock: self._processes.pop(key, None)
    def terminate_all(self):
        with self._lock: processes = list(self._processes.values())
        for process in processes: _terminate_group(process)


def _group_alive(pgid):
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Darwin may return EPERM for an orphan group after its final member
        # exits. Confirm the group has no live members instead of treating a
        # successful cleanup as a spawn failure. A real permission denial stays
        # fail-closed; do not assume it means the children stopped.
        rows = subprocess.run(["ps", "-axo", "pgid=,stat="], capture_output=True,
                              text=True, check=True, timeout=2).stdout.splitlines()
        if any(parts[0] == str(pgid) and not parts[1].startswith("Z")
               for row in rows if len(parts := row.split()) == 2):
            raise
        return False


def _signal_group(pgid, sig):
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        if _group_alive(pgid):
            raise


def _terminate_group(process):
    """Stop the dedicated session even after its direct leader has exited."""
    pgid = process.pid
    if not _group_alive(pgid):
        return
    _signal_group(pgid, signal.SIGTERM)
    try: process.wait(timeout=2)
    except subprocess.TimeoutExpired: pass
    until = _mono() + 2
    while _mono() < until:
        if not _group_alive(pgid):
            return
        time.sleep(.03)
    _signal_group(pgid, signal.SIGKILL)
    try: process.wait(timeout=2)
    except subprocess.TimeoutExpired: pass


def _command(argv, timeout, deadline, cancel, registry, key, *, env=None, cwd=None):
    left = min(timeout, max(0, deadline - _mono()))
    if left <= 0: return {"outcome": "deadline", "exit_code": None}
    started = _mono(); process = None
    try:
        process = subprocess.Popen(argv, shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env, cwd=cwd)
        registry.add(key, process)
        while True:
            if cancel.is_set(): _terminate_group(process); return {"outcome": "cancelled", "exit_code": None, "seconds": round(_mono() - started, 6)}
            code = process.poll()
            if code is not None:
                _terminate_group(process)
                return {"outcome": "exit", "exit_code": code, "seconds": round(_mono() - started, 6)}
            if _mono() - started >= left:
                _terminate_group(process); return {"outcome": "timeout", "exit_code": None, "seconds": round(_mono() - started, 6)}
            time.sleep(.03)
    except OSError as exc: return {"outcome": "spawn_error", "exit_code": None, "errno": exc.errno, "error": str(exc)[:300]}
    finally:
        if process is not None: registry.remove(key)


def _run_task(task, deadline, cancel, registry, key, dry_run, *, env=None, cwd=None):
    if dry_run: return {"outcome": "dry_run", "exit_code": 0, "seconds": 0}
    result = _command(task["argv"], task.get("timeout_seconds", DEFAULT_TIMEOUT), deadline, cancel, registry, key, env=env, cwd=cwd)
    valid = result["outcome"] == "exit" and result["exit_code"] == 0
    if valid and task.get("validation_argv"):
        validation = _command(task["validation_argv"], task.get("timeout_seconds", DEFAULT_TIMEOUT), deadline, cancel, registry, key + ":validation", env=env, cwd=cwd)
        result["validation"] = validation
        if validation["outcome"] != "exit" or validation["exit_code"] != 0:
            result["outcome"] = "validation_failed"
            result["exit_code"] = validation["exit_code"]
    return result


def _history_attempts(history, task_identity):
    value = history.get(task_identity, {}); attempts = value.get("attempts", 0)
    return attempts if isinstance(attempts, int) and attempts >= 0 else 0
def _failure_state(state): return any(record.get("state") in {"failed", "recovery_needed", "cancelled"} for record in state["tasks"].values())


def run(manifest_path, state_dir, dry_run=False, *, env=None, cwd=None):
    manifest = load_manifest(manifest_path); ordered = manifest["tasks"]; tasks = {task["id"]: task for task in ordered}
    state_dir = Path(state_dir).resolve()
    # Creating a lock file is a state mutation, so dry-runs deliberately do
    # not lock the supplied directory.
    with (nullcontext() if dry_run else CoordinatorLock(state_dir)):
        state = read_state(state_dir)
        interrupted_records = [record for record in state["tasks"].values() if record["state"] == "running"]
        for record in interrupted_records:
            record.update(state="recovery_needed", recovery_reason="previous exit unknown", finished_at=_now())
        if interrupted_records and not dry_run:
            write_state(state_dir, state)
        if any(record["state"] == "recovery_needed" for record in state["tasks"].values()):
            return state
        token, deadline = uuid.uuid4().hex, _mono() + MAX_RUN_SECONDS
        run_tasks, identities, pending, futures, stale = {}, {}, set(tasks), {}, set()
        cancel, registry = threading.Event(), ProcessRegistry()
        if not dry_run:
            state["run"] = {"manifest": str(Path(manifest_path).resolve()), "token": token, "started_at": _now(), "dry_run": False}
            write_state(state_dir, state)
        old_handlers = {}
        def interrupted(signum, _frame):
            cancel.set(); registry.terminate_all(); raise KeyboardInterrupt("cancelled by signal " + str(signum))
        for sig in (signal.SIGINT, signal.SIGTERM): old_handlers[sig] = signal.signal(sig, interrupted)
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                while pending or futures:
                    progressed = False
                    for task in ordered:
                        task_id = task["id"]
                        if task_id not in pending: continue
                        deps = task["dependencies"]
                        if any(run_tasks.get(dep, {}).get("state") in {"failed", "recovery_needed", "cancelled"} for dep in deps):
                            run_tasks[task_id] = {"state":"failed", "reason":"dependency failed", "finished_at":_now()}; pending.remove(task_id); progressed = True; continue
                        if not all(dep in run_tasks and run_tasks[dep].get("state") in {"succeeded", "skipped_no_change"} for dep in deps): continue
                        current_identity = identity(task, [identities[dep] for dep in deps]); identities[task_id] = current_identity
                        prior = state["history"].get(current_identity, {})
                        if not dry_run and prior.get("state") == "succeeded":
                            run_tasks[task_id] = {"state":"skipped_no_change", "identity":current_identity, "source_attempt":prior.get("attempt"), "finished_at":_now()}; pending.remove(task_id); progressed = True; continue
                        if _history_attempts(state["history"], current_identity) >= MAX_ATTEMPTS:
                            run_tasks[task_id] = {"state":"failed", "identity":current_identity, "reason":"retry attempts exhausted", "finished_at":_now()}; pending.remove(task_id); progressed = True; continue
                        kind = task.get("kind", "implementation"); running_kinds = [tasks[name].get("kind", "implementation") for name in futures.values()]
                        if len(futures) >= 3 or (kind == "implementation" and running_kinds.count("implementation") >= MAX_IMPLEMENTATIONS) or (kind == "review" and running_kinds.count("review") >= 1): continue
                        attempt = _history_attempts(state["history"], current_identity) + 1
                        record = {"state":"running", "attempt":attempt, "token":token, "identity":current_identity, "started_at":_now()}
                        run_tasks[task_id] = record; pending.remove(task_id); progressed = True
                        if not dry_run:
                            state["tasks"][task_id] = record
                            state["history"][current_identity] = {"state":"running", "attempts":attempt, "attempt":attempt, "token":token}
                            write_state(state_dir, state)
                        execution_options = {} if env is None and cwd is None else {"env": env, "cwd": cwd}
                        futures[pool.submit(_run_task, task, deadline, cancel, registry, task_id + ":" + str(attempt), dry_run, **execution_options)] = task_id
                    if futures:
                        done, _ = wait(futures, timeout=0 if progressed else .1, return_when=FIRST_COMPLETED)
                        for future in done:
                            task_id = futures.pop(future); record = run_tasks[task_id]
                            try: result = future.result()
                            except BaseException as exc: result = {"outcome":"runner_error", "exit_code":None, "error":str(exc)[:300]}
                            valid = result["outcome"] in {"exit", "dry_run"} and result["exit_code"] == 0
                            record.update(state="succeeded" if valid else "cancelled" if result["outcome"] == "cancelled" else "failed", finished_at=_now(), run_seconds=result.get("seconds"), evidence_path=_evidence_path(state_dir, task_id, record["attempt"], record["identity"]), command_result=result)
                            if not dry_run:
                                durable = read_state(state_dir); current = durable["tasks"].get(task_id, {})
                                if current.get("token") != token or current.get("attempt") != record["attempt"] or current.get("identity") != record["identity"]:
                                    record.update(state="recovery_needed", recovery_reason="stale outcome rejected"); stale.add(task_id); state = durable
                                else:
                                    durable["tasks"][task_id] = record
                                    history = durable["history"].setdefault(record["identity"], {})
                                    _atomic_write(Path(record["evidence_path"]), record)
                                    if valid: history.update(state="succeeded", attempt=record["attempt"], attempts=record["attempt"], token=token, evidence_path=record["evidence_path"], evidence_digest=_digest(record))
                                    else: history.update(state=record["state"], attempt=record["attempt"], attempts=record["attempt"], token=token)
                                    write_state(state_dir, durable); state = durable
                    elif not progressed and pending:
                        for task_id in pending: run_tasks[task_id] = {"state":"failed", "reason":"dependency unresolved", "finished_at":_now()}
                        pending.clear()
                if dry_run:
                    state["run"] = {"manifest":str(Path(manifest_path).resolve()), "token":token, "dry_run":True}; state["tasks"] = run_tasks
                else:
                    # Every side-effecting transition was fenced and persisted above. Do
                    # not rewrite an in-memory snapshot over a newer coordinator state.
                    state = read_state(state_dir)
                    for task_id, record in run_tasks.items():
                        if task_id not in stale: state["tasks"][task_id] = record
                return state
        except KeyboardInterrupt:
            cancel.set(); registry.terminate_all()
            if not dry_run:
                state = read_state(state_dir)
                for record in state["tasks"].values():
                    if record["state"] != "running" or record.get("token") != token:
                        continue
                    record.update(state="cancelled", finished_at=_now(), recovery_reason="coordinator interrupted")
                    history = state["history"].get(record["identity"], {})
                    if history.get("state") == "running" and history.get("token") == token and history["attempt"] == record["attempt"]:
                        history["state"] = "cancelled"
                write_state(state_dir, state)
            raise
        finally:
            for sig, handler in old_handlers.items(): signal.signal(sig, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(); subs = parser.add_subparsers(dest="command", required=True)
    run_parser = subs.add_parser("run"); run_parser.add_argument("--manifest", required=True); run_parser.add_argument("--state-dir", required=True); run_parser.add_argument("--dry-run", action="store_true")
    status_parser = subs.add_parser("status"); status_parser.add_argument("--state-dir", required=True)
    args = parser.parse_args(argv)
    try:
        value = run(args.manifest, args.state_dir, args.dry_run) if args.command == "run" else read_state(args.state_dir)
        print(json.dumps(value, sort_keys=True)); return 1 if args.command == "run" and _failure_state(value) else 0
    except (ValueError, KeyboardInterrupt) as exc:
        print(json.dumps({"ok":False, "error":str(exc)})); return 2

if __name__ == "__main__": raise SystemExit(main())
