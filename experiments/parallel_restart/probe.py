"""Interrupt publication after both fixed children have exited in a private lab."""
import hashlib
import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from experiments.parallel_isolation.probe import CHILD, LIMIT, STATE, _execute, _plan
from experiments.restart_ledger.probe import _history, launch as recover

LAB = Path(__file__).resolve().parent
STOP = 73


def _interrupt(batch, first):
    barrier = threading.Barrier(2)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_execute, Path(output), payload.encode(), fault, barrier, {}, Path(record))
            for output, payload, fault, record in batch.values()
        ]
        for future in futures:
            future.result()
    pending = Path(batch[first][3])
    pending.replace(pending.with_name("result"))
    os._exit(STOP)


def launch(root, tasks, first=None, faults=None):
    """Use a fresh private directory below this experiment, one coordinator at a time."""
    root = Path(root).resolve(strict=True)
    if LAB not in root.parents or not root.is_dir():
        raise ValueError("expected a private directory under the lab")
    tasks = list(tasks)
    if first is None:
        return recover(root, tasks, faults=faults)

    faults = faults or {}
    jobs, graph = _plan(tasks, faults)
    ready = graph.get_ready()
    if len(ready) != 2 or first not in ready:
        raise ValueError("select one of two independent jobs")
    batch = {}
    for name in ready:
        task = jobs[name]
        output = root / task.scope
        # Match the restart ledger's input identity for jobs without prerequisites.
        payload = json.dumps([name, Path(task.scope).as_posix(), task.data, []])
        key = hashlib.sha256(CHILD.encode() + payload.encode()).hexdigest()
        folder = root / STATE / key
        count, last = _history(folder)
        if count >= LIMIT or (last == b"passed" and output.is_file()
                              and output.read_bytes() == payload.encode()):
            raise ValueError("both jobs must need a new attempt")
        pending = folder / str(count + 1) / "pending"
        batch[name] = (str(output), payload, faults.get(name, ""), str(pending))

    process = subprocess.run(
        [sys.executable, "-B", "-m", "experiments.parallel_restart.probe"],
        cwd=LAB.parents[1], env={}, input=json.dumps([batch, first]), text=True, timeout=15,
    )
    if process.returncode != STOP:
        process.check_returncode()
        raise RuntimeError("coordinator did not interrupt publication")


if __name__ == "__main__":
    _interrupt(*json.load(sys.stdin))
