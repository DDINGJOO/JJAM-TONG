"""Replay synthetic five-second windows across a child process exit."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


_STOPS = {"before": 71, "after": 72}


def _verdict(session, seconds, windows):
    if (not isinstance(session, str) or not session.strip()
            or type(seconds) is not int or seconds <= 0 or seconds % 5
            or not isinstance(windows, list) or len(windows) != seconds // 5):
        return "partial"
    for index, window in enumerate(windows):
        if (not isinstance(window, dict) or window.get("session") != session
                or type(window.get("startSeconds")) is not int
                or window["startSeconds"] != index * 5
                or type(window.get("success")) is not int or window["success"] <= 0
                or type(window.get("requests")) is not int
                or window["requests"] != window["success"]):
            return "partial"
    return "complete"


def _encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False).encode("ascii")


def _child():
    root, session, seconds, windows, action = json.load(sys.stdin)
    folder = Path(root) / hashlib.sha256(_encode(session)).hexdigest()
    pending, result = folder / "pending", folder / "result"
    verdict = _verdict(session, seconds, windows)
    expected = _encode([session, seconds, windows, verdict])
    if action == "recover":
        # A pending retry supersedes even an identical, previously saved success.
        if pending.exists() or not result.is_file() or result.read_bytes() != expected:
            return "unconfirmed"
    else:
        folder.mkdir(exist_ok=True)
        pending.write_bytes(expected)
        if action == "before":
            os._exit(_STOPS[action])
        pending.replace(result)
        if action == "after":
            os._exit(_STOPS[action])
    return verdict


def _invoke(root, session, seconds, windows, action):
    payload = _encode([str(root.resolve()), session, seconds, windows, action])
    child = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve())],
                           input=payload, stdout=subprocess.PIPE, env={}, timeout=10)
    if action in _STOPS and child.returncode == _STOPS[action]:
        return None
    child.check_returncode()
    if action in _STOPS:
        raise RuntimeError("child missed the requested interruption")
    return json.loads(child.stdout)


def launch(root, session, seconds, windows, stop=None):
    """Publish one attempt, or exit at the specified side of the rename."""
    if stop is not None and stop not in _STOPS:
        raise ValueError("unknown stop point")
    return _invoke(root, session, seconds, windows, stop)


def recover(root, session, seconds, windows):
    """Check the supplied snapshot against the session's last committed verdict."""
    return _invoke(root, session, seconds, windows, "recover")


if __name__ == "__main__":
    json.dump(_child(), sys.stdout)
