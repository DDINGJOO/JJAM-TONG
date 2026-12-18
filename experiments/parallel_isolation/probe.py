"""One coordinator, a private temporary directory and fixed synthetic children."""
import hashlib
import json
import subprocess
import sys
import threading
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path

CHILD = """
import sys, time
from pathlib import Path
data = sys.stdin.buffer.read()
path, fault = sys.argv[1:]
if fault == 'timeout':
    time.sleep(8)
if fault == 'fail':
    sys.exit(2)
Path(path).write_bytes(data + (b'!' if fault == 'wrong' else b''))
"""
LIMIT = 3
STATE = ".attempts"


@dataclass(frozen=True)
class Task:
    name: str
    scope: str
    data: str
    deps: tuple = ()


def _plan(tasks, faults):
    jobs = {t.name: t for t in tasks}
    if not 1 <= len(tasks) <= 3 or len(jobs) != len(tasks):
        raise ValueError("expected one to three distinct jobs")
    if faults.keys() - jobs.keys() or set(faults.values()) - {"fail", "timeout", "wrong"}:
        raise ValueError("unknown fault")
    paths = set()
    for task in tasks:
        if not all(isinstance(s, str) and s.strip() and "\0" not in s
                   for s in (task.name, task.scope)) or not isinstance(task.data, str):
            raise ValueError("invalid synthetic input")
        if not isinstance(task.deps, tuple) or set(task.deps) - jobs.keys():
            raise ValueError("unknown dependency")
        path = Path(task.scope)
        if path.is_absolute() or not path.parts or ".." in path.parts:
            raise ValueError("expected relative output file")
        # Conservative comparison for case-insensitive local volumes.
        key = Path(unicodedata.normalize("NFC", path.as_posix().casefold()))
        if key.parts[0] == STATE or any(
                key == p or key in p.parents or p in key.parents for p in paths):
            raise ValueError("overlapping output scopes")
        paths.add(key)
    graph = TopologicalSorter({t.name: t.deps for t in tasks})
    graph.prepare()
    return jobs, graph


def _execute(output, payload, fault, barrier, result, record):
    output.parent.mkdir(parents=True, exist_ok=True)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.touch(exist_ok=False)
    with subprocess.Popen([sys.executable, "-I", "-B", "-c", CHILD, str(output), fault],
                          stdin=subprocess.PIPE, env={}) as child:
        result["pid"] = child.pid
        try:
            # Each child waits for EOF. No child receives input until all exist.
            if child.poll() is not None:
                raise RuntimeError("child exited before start")
            barrier.wait(timeout=5)
            child.communicate(payload, timeout=1)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            result["status"] = "timeout"
        except BaseException:
            barrier.abort()
            child.kill()
            raise
        else:
            if child.returncode:
                result["status"] = "failed"
            elif not output.is_file() or output.read_bytes() != payload:
                result["status"] = "invalid"
            else:
                result["status"] = "passed"
    record.write_text(result["status"], encoding="ascii")


def run(root, tasks, faults=None):
    """Run a bounded batch in a trusted scratch directory, retaining attempt counts."""
    faults = faults or {}
    jobs, graph = _plan(list(tasks), faults)
    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        while graph.is_active():
            names = graph.get_ready()
            ready = []
            for name in names:
                task = jobs[name]
                deps = [results[d] for d in sorted(set(task.deps))]
                inputs = [name, Path(task.scope).as_posix(), task.data,
                          [d["fingerprint"] for d in deps]]
                payload = json.dumps(inputs).encode()
                key = hashlib.sha256(CHILD.encode() + payload).hexdigest()
                history = root / STATE / key
                output = root / task.scope
                records = sorted(history.iterdir()) if history.exists() else []
                count = len(records)
                if count > LIMIT or any(p.name != str(i) or p.read_text() not in (
                        "failed", "timeout", "invalid", "passed")
                        for i, p in enumerate(records, 1)):
                    raise ValueError("incomplete attempt history")
                result = dict(status="blocked", attempts=count, fingerprint=key, pid=None)
                results[name] = result
                if any(d["status"] not in ("passed", "cached") for d in deps):
                    continue
                if count and records[-1].read_text() == "passed" and (
                        output.is_file() and output.read_bytes() == payload):
                    result["status"] = "cached"
                elif count >= LIMIT:
                    result["status"] = "exhausted"
                else:
                    record = history / str(count + 1)
                    result["attempts"] += 1
                    ready.append((output, payload, faults.get(name, ""), result, record))
            if ready:
                barrier = threading.Barrier(len(ready))
                futures = [pool.submit(_execute, out, data, fault, barrier, result, record)
                           for out, data, fault, result, record in ready]
                for future in futures:
                    future.result()
            graph.done(*names)
    return results
