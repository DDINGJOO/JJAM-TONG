"""Run one owned community capture in the foreground on macOS or Linux.

With an existing local integration output and JJAMTONG_EVIDENCE_DSN configured:
    python3 -B -m experiments.community_capture_supervisor --output OUTPUT --max-restarts 2

Send SIGTERM or SIGINT to stop. Each attempt owns a POSIX process group, including
its Docker CLI calls. Processes that leave the group are outside this boundary.
Nonzero child exits consume this invocation's restart budget. A zero exit ends
supervision. Restarts require the original capture settings from integration.json,
telemetry.json and compose.json, including the resolved Compose project, watched
services, Docker Unix socket address and Engine ID. Before each launch the
supervisor verifies the effective Docker context and Engine ID. Each child pins
the address and checks the Engine ID around log reads. The checkpoint retains this binding
across supervisor invocations. Use a separate output and source ID for a changed
configuration. Preserve older checkpoints with unverified sources for read-only
inspection or owner-approved archival.
Log lookups use the verified project name and still resolve live containers.
External Compose inputs can still affect lookup availability.
The collector handles its own polling errors.
Read OUTPUT/capture-supervisor.json for process state. RUNNING means spawned.
The collection-status API describes the collector's last heartbeat and coverage.
Capture reads up to 32 MiB per Docker window and rotates at 128 MiB per segment.
The default module limit is 512 MiB. Retention warns within 32 MiB of that limit
and rejects writes beyond it. An owner can raise --retained-bytes within the
configured range or verify a confirmed segment's copy with
experiments.community_capture_archive_lab before deciding on cleanup. Keep raw
files referenced by an unconfirmed window. A torn append, changed Docker input,
or a legacy open window without an input fingerprint leaves the cursor in place.
For changed input, the owner can retry with the original response bytes after
restoring capacity. A legacy open window needs manual review of the evidence.
If the watched container changes while a window has durable records, replay
must validate them against the original container. An abandoned empty window
stays unverified.
After a host reboot, the owner runs the same command against the original output
to resume the checkpoint.

Offline reproduction from the repository root:
    python3 -B -m unittest -v experiments.test_community_capture_supervisor
    python3 -B -m unittest -v experiments.test_community_capture_continuity
Set JJAMTONG_TEST_COMPOSE to the absolute path of an installed docker-compose
executable to use its offline config parser in the same tests.
"""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

from experiments.community_capture import (
    CAPTURE_CONFIGURATION, CAPTURE_LOCK_FD, CAPTURE_WORK_FD, _CaptureConfigurationChanged,
    _CaptureConfigurationUnverified, _capture_lock, _checked_configuration, _load, _now,
    _recorded_configuration, _save, _stamp,
)


RESTART_DELAY_SECONDS = 1
STOP_TIMEOUT_SECONDS = 5
POLL_SECONDS = 0.05


def _signal_child_group(process, signum, work):
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        pass
    except PermissionError:
        # Darwin can return EPERM for a group containing only an unreaped
        # process. Fail if a tracked process still holds the work pipe.
        if not _pipe_closed(work, 0):
            raise


@contextmanager
def _pipe():
    read_fd, write_fd = os.pipe()
    with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
        yield reader, writer


def _pipe_closed(reader, timeout):
    poller = select.poll()
    poller.register(reader, select.POLLHUP)
    return any(events & select.POLLHUP for _, events in poller.poll(int(timeout * 1000)))


def _wait_for_exit(process, stopping):
    # Observe exit without reaping. The retained PID anchors the process group
    # until cleanup has signalled it.
    if hasattr(os, "waitid"):
        flags = os.WEXITED | os.WNOHANG | os.WNOWAIT
        while not stopping() and os.waitid(os.P_PID, process.pid, flags) is None:
            time.sleep(POLL_SECONDS)
        return
    with closing(select.kqueue()) as queue:
        event = select.kevent(process.pid, filter=select.KQ_FILTER_PROC,
                              flags=select.KQ_EV_ADD, fflags=select.KQ_NOTE_EXIT)
        try:
            queue.control([event], 0, 0)
        except ProcessLookupError:
            return
        while not stopping() and not queue.control(None, 1, POLL_SECONDS):
            pass


def _run_attempt(command, env, lock_fd, stopping, running):
    with _pipe() as (work, work_writer):
        try:
            process = subprocess.Popen(
                command, env=dict(env, **{CAPTURE_WORK_FD: str(work_writer.fileno())}),
                pass_fds=(lock_fd, work_writer.fileno()), start_new_session=True,
            )
        except OSError:
            return None
        work_writer.close()
        try:
            running(process.pid)
            _wait_for_exit(process, stopping)
            if stopping():
                _signal_child_group(process, signal.SIGTERM, work)
                _pipe_closed(work, STOP_TIMEOUT_SECONDS)
        finally:
            # A dead leader or a TERM-resistant Docker CLI can leave work in
            # the group. Signal the group before the leader PID can be reused.
            try:
                _signal_child_group(process, signal.SIGKILL, work)
            finally:
                code = process.wait(timeout=STOP_TIMEOUT_SECONDS)
            if not _pipe_closed(work, STOP_TIMEOUT_SECONDS):
                raise RuntimeError("Capture attempt still owns a Docker work descriptor")
        return code


def _read_configuration(output, env):
    receipt = json.loads((output / "integration.json").read_bytes())
    state = Path(receipt["state"]).resolve()
    telemetry = json.loads((state / "telemetry.json").read_bytes())
    pages = receipt["pages"]
    if not isinstance(pages, dict):
        raise ValueError("CAPTURE_PAGES_INVALID")
    compose = (state / "compose.json").read_bytes()
    recorded = _recorded_configuration(output, _load(output / "capture-state.json"))
    expected = env.get(CAPTURE_CONFIGURATION)
    if expected is not None and recorded is not None and expected != recorded:
        raise _CaptureConfigurationChanged()
    configuration, _, _, _ = _checked_configuration(state, pages, telemetry, compose, expected or recorded, env=env)
    return configuration


def _supervise(output, command, max_restarts, lock_fd, stopping):
    env = os.environ.copy()
    env.pop(CAPTURE_CONFIGURATION, None)
    env[CAPTURE_LOCK_FD] = str(lock_fd)
    path = output / "capture-supervisor.json"
    attempt = 0
    last_exit = last_failure = None

    def publish(status, reason=None, child_pid=None):
        _save(path, {
            "schema": "jjamtong.local-capture-supervisor.v1",
            "status": status,
            "reason": reason,
            "updatedAt": _stamp(_now()),
            "supervisorPid": os.getpid(),
            "childPid": child_pid,
            "attempt": attempt,
            "maxRestarts": max_restarts,
            "lastExitCode": last_exit,
            "lastFailure": last_failure,
        })

    while not stopping():
        try:
            env[CAPTURE_CONFIGURATION] = _read_configuration(output, env)
        except (_CaptureConfigurationChanged, _CaptureConfigurationUnverified) as error:
            last_failure = str(error)
            break
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            last_failure = "CAPTURE_CONFIGURATION_UNAVAILABLE"
            break
        attempt += 1
        publish("STARTING")
        if stopping():
            break
        try:
            last_exit = _run_attempt(command, env, lock_fd, stopping,
                                     lambda pid: publish("RUNNING", child_pid=pid))
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            print("CAPTURE_ATTEMPT: " + str(error), file=sys.stderr)
            last_exit = None
            last_failure = "CHILD_CLEANUP_FAILED"
            break
        if stopping():
            break
        if last_exit == 0:
            publish("STOPPED", "CHILD_EXITED_NORMALLY")
            return 0
        last_failure = "CHILD_START_FAILED" if last_exit is None else "CHILD_EXITED"
        if attempt > max_restarts:
            publish("FAILED", "RESTART_LIMIT_EXHAUSTED")
            print("RESTART_LIMIT_EXHAUSTED", file=sys.stderr)
            return 1
        publish("RESTART_WAIT", last_failure)
        deadline = time.monotonic() + RESTART_DELAY_SECONDS
        while not stopping():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(remaining, POLL_SECONDS))
    if last_failure == "CHILD_CLEANUP_FAILED" or not stopping():
        publish("FAILED", last_failure)
        print(last_failure, file=sys.stderr)
        return 1
    publish("STOPPED", "STOP_REQUESTED")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", required=True, type=Path, help="existing local integration output")
    parser.add_argument("--max-restarts", type=int, default=3, help="total retries after the initial launch")
    capture_options = ("retained-bytes", "docker-log-timeout-seconds", "docker-window-seconds")
    for name in capture_options:
        parser.add_argument("--" + name, type=int, help="forwarded to the collector")
    args = parser.parse_args()
    if args.max_restarts < 0:
        parser.error("--max-restarts must be nonnegative")
    output = args.output.resolve()
    command = [sys.executable]
    if sys.dont_write_bytecode:
        command.append("-B")
    command.extend(["-m", "experiments.community_msa", "watch", "--output", str(output)])
    for name in capture_options:
        value = getattr(args, name.replace("-", "_"))
        if value is not None:
            command.extend(["--" + name, str(value)])

    stop_requested = False

    def stop(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        with _capture_lock(output) as lock_fd:
            return _supervise(output, command, args.max_restarts, lock_fd, lambda: stop_requested)
    except (OSError, RuntimeError) as error:
        print("CAPTURE_SUPERVISOR: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
