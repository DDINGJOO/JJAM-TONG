"""Launch the local Codex worker from an already verified isolated dispatch."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from issue_automation import ISSUE_HEADER, VERIFIED_LAUNCH_HEADER, _write


def run(config_path):
    config = json.loads(Path(config_path).read_text())
    prompt = sys.stdin.buffer.read()
    prefix = prompt.split(ISSUE_HEADER, 1)[0]
    if VERIFIED_LAUNCH_HEADER not in prefix:
        raise ValueError("verified dispatch launch required")
    verified = json.loads(prefix.rsplit(VERIFIED_LAUNCH_HEADER, 1)[1])
    task_id, identity = verified["task_id"], verified["input_identity"]
    workspace = Path.cwd().resolve()
    state = Path(config["state_dir"]).resolve(strict=True) / "issue-automation"
    if (verified["launch_pid"] != os.getppid() or not re.fullmatch(r"issue-[1-9][0-9]*", task_id)
            or not re.fullmatch(r"[a-f0-9]{64}", identity)
            or verified["dispatch"]["workspace"] != str(workspace)
            or workspace != state / "worktrees" / task_id):
        raise ValueError("dispatch worker does not match the verified workspace")

    inputs = state / "inputs"
    if inputs.resolve(strict=True) != inputs:
        raise ValueError("invalid dispatch input directory")
    env = {key: value for key, value in os.environ.items()
           if key not in {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"}}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Ignore personal connector settings while retaining Codex account authentication.
    command = [
        "codex", "exec", "-c", 'approval_policy="never"',
        "--ephemeral", "--ignore-user-config", "--ignore-rules", "--sandbox", "workspace-write",
        "--disable", "apps", "--disable", "plugins", "--disable", "hooks",
        "--disable", "multi_agent", "--disable", "multi_agent_v2", "--enable", "shell_tool",
        "-c", "agents.enabled=false", "-c", 'web_search="disabled"',
        "-m", "gpt-6.2-sol", "-c", 'model_reasoning_effort="xhigh"',
        "-c", "sandbox_workspace_write.network_access=false",
        "--cd", str(workspace), "--output-last-message", str(inputs / (identity + ".last.md")), "-",
    ]
    with (inputs / (identity + ".log")).open("xb") as log:
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
                              cwd=workspace, env=env) as worker:
            started = {"task_id": task_id, "input_identity": identity, "workspace": str(workspace),
                       "worker_pid": worker.pid, "started_at": time.time()}
            _write(inputs / (identity + ".started.json"), json.dumps(started, sort_keys=True).encode("ascii"))
            worker.communicate(input=prompt)
            return worker.returncode


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    try:
        sys.exit(run(parser.parse_args().config))
    except (KeyError, OSError, TypeError, ValueError) as exc:
        sys.exit(str(exc))
