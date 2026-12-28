"""Prepare two synthetic local repositories and their separate Gradle approvals."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess


def _git(root, *args, data=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(
        ["git", "-C", str(root), *args], input=data, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, check=True, env=env, timeout=15,
    ).stdout.strip().decode("ascii")


def _record_fixture_revision(root):
    _git(root, "init", "--quiet", "--template=", "--object-format=sha1")
    _git(root, "add", "--all")
    tree = _git(root, "write-tree")
    # Fixed fixture objects make equivalent copies have the exact same revision.
    data = (
        f"tree {tree}\n"
        "author Synthetic Fixture <fixture@example.invalid> 1700000000 +0000\n"
        "committer Synthetic Fixture <fixture@example.invalid> 1700000000 +0000\n"
        "\nSynthetic Gradle descriptors\n"
    ).encode("ascii")
    revision = _git(root, "hash-object", "-t", "commit", "-w", "--stdin", data=data)
    _git(root, "update-ref", "HEAD", revision)
    return revision


def write_approval(path, document):
    data = (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.write_bytes(data)
    return sha256(data).hexdigest()


def _prepare(output, name, *, service_id, repository_ref, module_id, module_path,
             settings_path, descriptor, files):
    root = output / name
    root.mkdir()
    for path, data in files.items():
        target = root / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes(data)
    revision = _record_fixture_revision(root)
    identity = root.stat()
    approval = {
        "schema": "jjamtong.local-gradle-catalog-approval.v1",
        "tenantId": "local-lab",
        "repositoryRef": repository_ref,
        "directory": {"device": identity.st_dev, "inode": identity.st_ino},
        "revision": revision,
        "serviceId": service_id,
        "module": {"id": module_id, "path": module_path, "descriptor": descriptor},
        "settingsPath": settings_path,
        "files": [
            {"path": path, "sha256": sha256(files[path]).hexdigest()}
            for path in (settings_path, descriptor)
        ],
    }
    approval_path = output / f"{name}.approval.json"
    digest = write_approval(approval_path, approval)
    return {"root": str(root), "approval": str(approval_path), "approvalSha256": digest}


def prepare(output):
    output = Path(output).resolve()
    output.mkdir()
    return {
        "root": _prepare(
            output, "foundry", service_id="svc-smelter", repository_ref="ref-copper",
            module_id=":", module_path=".", settings_path="settings.gradle", descriptor="build.gradle",
            files={"settings.gradle": b"rootProject.name = 'foundry'\n",
                   "build.gradle": b"plugins { id 'base' }\n"},
        ),
        "nested": _prepare(
            output, "railway", service_id="svc-arrivals", repository_ref="ref-rail",
            module_id=":stations:arrivals", module_path="launch/sites/arrival-board",
            settings_path="settings.gradle.kts", descriptor="launch/sites/arrival-board/build.gradle.kts",
            files={
                "settings.gradle.kts": (
                    b'rootProject.name = "railway"\n'
                    b'include(":stations:arrivals", ":timing")\n'
                    b'project(":stations:arrivals").projectDir = file("launch/sites/arrival-board")\n'
                ),
                "launch/sites/arrival-board/build.gradle.kts": b'plugins { base }\n',
                "stations/arrivals/build.gradle.kts": b'// descriptor at the default path\n',
                "timing/build.gradle.kts": b'// unapproved module\n',
            },
        ),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, help="new directory for synthetic data")
    args = parser.parse_args()
    print(json.dumps(prepare(args.output), indent=2))


if __name__ == "__main__":
    main()
