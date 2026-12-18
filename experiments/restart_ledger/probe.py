"""Bounded restart experiment in a fresh private directory, one coordinator at a time."""
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

from experiments.parallel_isolation.probe import CHILD, LIMIT, STATE, Task, _plan

_STOPS = {"before": 71, "after": 72}


def _history(folder):
    entries = sorted(folder.iterdir()) if folder.exists() else []
    if len(entries) > LIMIT:
        raise ValueError("too many attempts")
    last = None
    for number, entry in enumerate(entries, 1):
        if entry.name != str(number) or not entry.is_dir():
            raise ValueError("invalid attempt sequence")
        files = {file.name for file in entry.iterdir()}
        if files == {"result"}:
            last = (entry / "result").read_bytes()
            if last not in (b"passed", b"failed", b"invalid", b"timeout"):
                raise ValueError("unknown result")
        elif not files or files == {"pending"}:
            last = None  # The reservation counts even if publication never started.
        else:
            raise ValueError("ambiguous attempt")
    return len(entries), last


def _attempt(entry, output, payload, fault, stop):
    output.parent.mkdir(parents=True, exist_ok=True)
    entry.mkdir(parents=True)
    try:
        child = subprocess.run([sys.executable, "-I", "-B", "-c", CHILD, str(output), fault],
                               env={}, input=payload, timeout=1)
    except subprocess.TimeoutExpired:
        status = "timeout"
    else:
        if child.returncode:
            status = "failed"
        elif not output.is_file() or output.read_bytes() != payload:
            status = "invalid"
        else:
            status = "passed"

    pending = entry / "pending"
    pending.write_bytes(status.encode("ascii"))
    if stop == "before":
        os._exit(_STOPS[stop])
    pending.replace(entry / "result")
    if stop == "after":
        os._exit(_STOPS[stop])
    return status


def _run(root, tasks, crash, faults):
    jobs, graph = _plan(tasks, faults)
    results = {}
    # Serialize siblings so no child remains alive at either stop point.
    while graph.is_active():
        names = graph.get_ready()
        for name in names:
            task = jobs[name]
            deps = [results[d] for d in sorted(set(task.deps))]
            payload = json.dumps([name, Path(task.scope).as_posix(), task.data,
                                  [d["fingerprint"] for d in deps]]).encode()
            key = hashlib.sha256(CHILD.encode() + payload).hexdigest()
            folder = root / STATE / key
            output = root / task.scope
            count, last = _history(folder)
            if any(d["status"] not in ("cached", "passed") for d in deps):
                status = "blocked"
            elif last == b"passed" and output.is_file() and output.read_bytes() == payload:
                status = "cached"
            elif count >= LIMIT:
                status = "exhausted"
            else:
                count += 1
                stop = crash[1] if crash and crash[0] == name else None
                status = _attempt(folder / str(count), output, payload, faults.get(name, ""), stop)
            results[name] = dict(status=status, attempts=count, fingerprint=key)
        graph.done(*names)
    return results


def _main():
    root, rows, crash, faults = json.load(sys.stdin)
    tasks = [Task(**dict(row, deps=tuple(row["deps"]))) for row in rows]
    json.dump(_run(Path(root), tasks, crash, faults), sys.stdout)


def launch(root, tasks, crash=None, faults=None):
    """Return None only when the requested publication boundary was reached."""
    if crash is not None and (len(crash) != 2 or crash[1] not in _STOPS):
        raise ValueError("unknown interruption")
    request = [str(root.resolve()), [asdict(t) for t in tasks], crash, faults or {}]
    process = subprocess.run([sys.executable, "-B", "-m", "experiments.restart_ledger.probe"],
                             cwd=Path(__file__).resolve().parents[2], env={},
                             input=json.dumps(request), text=True, stdout=subprocess.PIPE,
                             timeout=15)
    if crash is not None and process.returncode == _STOPS[crash[1]]:
        return None
    process.check_returncode()
    if crash is not None:
        raise ValueError("interruption point was not reached")
    return json.loads(process.stdout)


if __name__ == "__main__":
    _main()
