#!/usr/bin/env python3
"""Assemble a release candidate from explicitly selected, already available JARs."""
import argparse
import json
from pathlib import Path
import shutil

if __package__:
    from .analyze import APPROVAL_SCHEMA, HERE, JAR_NAME, file_sha256
else:
    from analyze import APPROVAL_SCHEMA, HERE, JAR_NAME, file_sha256


def prepare_bundle(output, release, analyzer, dependencies):
    """Return the candidate manifest digest for review and separate approval."""
    jars = [analyzer, *dependencies]
    names = [jar.name for jar in jars]
    if (not release.strip() or len(jars) < 2 or not all(JAR_NAME.fullmatch(name) for name in names)
            or len(set(map(str.casefold, names))) != len(names)):
        raise ValueError("provide a release, an analyzer JAR and uniquely named runtime dependency JARs")
    if not all(jar.is_file() for jar in jars):
        raise ValueError("all selected JARs must already be available as files")

    output.mkdir()
    launcher = output / "analyze.py"
    shutil.copyfile(HERE / "analyze.py", launcher)
    artifacts = []
    for jar in jars:
        target = output / jar.name
        shutil.copyfile(jar, target)
        artifacts.append({"file": jar.name, "sha256": file_sha256(target)})
    manifest = {"schema": APPROVAL_SCHEMA, "release": release, "launcherSha256": file_sha256(launcher),
                "analyzer": artifacts[0], "dependencies": artifacts[1:]}
    approval = output / "approval.json"
    approval.write_text(json.dumps(manifest, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")
    return file_sha256(approval)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--analyzer", type=Path, required=True)
    parser.add_argument("dependencies", nargs="+", type=Path)
    args = parser.parse_args()
    digest = prepare_bundle(args.output, args.release, args.analyzer, args.dependencies)
    print(digest)


if __name__ == "__main__":
    main()
