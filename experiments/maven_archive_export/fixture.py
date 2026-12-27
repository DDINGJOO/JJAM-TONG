"""Run the root and nested Maven archive handoffs with synthetic Git data."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Any

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
CLI = "jjamtong.tools.build_inventory.maven_archive_cli"


def git(repository: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ATTR_NOSYSTEM": "1",
    }
    return subprocess.run(
        ["git", "-c", "user.name=Fixture Owner", "-c", "user.email=owner@example.invalid",
         "-c", "commit.gpgsign=false", *args],
        cwd=repository, env=env, capture_output=True, text=True, check=True, timeout=10,
    ).stdout.strip()


def commit(repository: Path, subject: str) -> str:
    git(repository, "add", "--", ".")
    git(repository, "commit", "--quiet", "--allow-empty", "-m", subject)
    return git(repository, "rev-parse", "HEAD")


def create_repository(repository: Path, files: dict[str, bytes]) -> str:
    repository.mkdir()
    git(repository, "init", "--quiet", "--template=", "--object-format=sha1")
    for name, content in files.items():
        target = repository / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return commit(repository, "synthetic source")


def pom(name: str, *modules: str) -> bytes:
    declarations = "".join(f"<module>{module}</module>" for module in modules)
    packaging = "pom" if modules else "jar"
    return (
        "<project><modelVersion>4.0.0</modelVersion><groupId>fixture.example</groupId>"
        f"<artifactId>{name}</artifactId><version>1</version><packaging>{packaging}</packaging>"
        f"<modules>{declarations}</modules></project>\n"
    ).encode()


def cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-m", CLI, *args], cwd=PROJECT,
        capture_output=True, text=True, timeout=10,
    )


def export_archive(
    repository: Path, output: Path, revision: str | None, entry: str, allowed: tuple[str, ...],
) -> subprocess.CompletedProcess[str]:
    args = ["export", "--repository", str(repository), "--entry-pom", entry, "--output", str(output)]
    if revision is not None:
        args.extend(("--revision", revision))
    for path in allowed:
        args.extend(("--allow-pom", path))
    return cli(*args)


def write_approval(
    approval: Path, *, revision: str, digest: str, entry: str, allowed: tuple[str, ...],
    access: str = "granted",
) -> None:
    approval.write_text(json.dumps({
        "schema": "jjamtong.maven-archive-read.v1",
        "readAccess": access,
        "tenant": "fixture-tenant",
        "sourceRef": "fixture-source",
        "revision": revision,
        "archiveSha256": digest,
        "entryPom": entry,
        "allowedPoms": list(allowed),
    }), encoding="utf-8")


def _successful(process: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    if process.returncode != 0:
        raise SystemExit(process.stdout.strip() or process.stderr.strip() or "Maven archive command failed")
    result = json.loads(process.stdout)
    if result["status"] != "OK":
        raise SystemExit(process.stdout.strip())
    return result


def _handoff(root: Path, poms: dict[str, bytes]) -> dict[str, Any]:
    repository = root / "producer"
    entry, *children = poms
    allowed = (*children, entry)
    revision = create_repository(repository, poms)
    archive = root / "source.tar"
    exported = _successful(export_archive(repository, archive, revision, entry, allowed))
    approval = root / "current-read.json"
    write_approval(approval, revision=revision, digest=exported["archiveSha256"], entry=entry, allowed=allowed)
    shutil.rmtree(repository)
    discovered = _successful(cli("--archive", str(archive), "--approval", str(approval)))
    return {"export": exported, "discovery": discovered}


def main() -> None:
    with TemporaryDirectory(dir=HERE) as directory:
        root = Path(directory)
        nested = root / "nested"
        nested.mkdir()
        result = {
            "rootSingleModule": _handoff(root, {"pom.xml": pom("standalone")}),
            "nestedMultiModule": _handoff(nested, {
                "products/gateway/pom.xml": pom("gateway", "connectors/http"),
                "products/gateway/connectors/http/pom.xml": pom("http-connector"),
            }),
        }
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
