#!/usr/bin/env python3
"""Build the experimental adapters or assemble a candidate for offline approval."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

if __name__ == "__main__" and not __package__:
    from analyze import file_sha256
    from offline_bundle import prepare_bundle
else:
    from jjamtong.analyzers.java.analyze import file_sha256
    from jjamtong.analyzers.java.offline_bundle import prepare_bundle

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
IMAGE = "maven:3.9.9-eclipse-temurin-21@sha256:3a4ab3276a087bf276f79cae96b1af04f53731bec53fb2e651aca79e4b10211e"


def runtime_jars(dependency_dir):
    pinned = json.loads((HERE / "dependency-provenance.json").read_text(encoding="utf-8"))["binarySha256"]
    for name, sha in pinned.items():
        if file_sha256(dependency_dir / name) != sha:
            raise ValueError(f"pinned runtime JAR fingerprint mismatch: {name}")
    return sorted(dependency_dir.glob("*.jar"))


def run_jdk_tool(java_home, tool, work, *arguments, launcher=()):
    env = {"HOME": str(work), "TMPDIR": str(work), "LANG": "C.UTF-8"}
    subprocess.run([*launcher, str(java_home / "bin" / tool), *map(str, arguments)],
                   cwd=work, env=env, check=True, timeout=90)


def compile_jar(java_home, dependencies, work, classes, sources):
    classes.mkdir()
    command = ["--release", "17", "-encoding", "UTF-8", "-proc:none", "-d", classes]
    if dependencies:
        command += ["-cp", os.pathsep.join(map(str, dependencies))]
    run_jdk_tool(java_home, "javac", work, *command, *sources)
    archive = classes.parent / f"{classes.name}.jar"
    run_jdk_tool(java_home, "jar", work, "--create", "--file", archive, "-C", classes, ".")
    return archive


def build_offline_bundle(output, release, java_home, dependency_dir):
    dependencies = runtime_jars(dependency_dir)
    with tempfile.TemporaryDirectory(prefix=".offline-build-", dir=output.parent) as temporary:
        work = Path(temporary)
        sources = sorted((HERE / "src/main/java").rglob("*.java"))
        jar = compile_jar(java_home, dependencies, work, work / "java-call-analysis", sources)
        return prepare_bundle(output, release, jar, dependencies)


def build_maven():
    command = [
        "docker", "run", "--rm", "--memory=1536m", "--cpus=2",
        "-e", "MAVEN_CONFIG=/tmp/maven-method-analysis/.m2",
        "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{REPO}:/workspace",
        "-w", "/workspace", IMAGE, "mvn", "-B", "-ntp",
        "-Duser.home=/tmp/maven-method-analysis",
        "-Dmaven.repo.local=/workspace/.local/method-analysis-m2",
        "-f", "jjamtong/analyzers/java/pom.xml", "clean", "package",
    ]
    subprocess.run(command, check=True, timeout=240)
    artifacts = sorted((HERE / "target/dependency").glob("*.jar")) + [HERE / "target/java-call-analysis-0.1.0.jar"]
    expected = json.loads((HERE / "dependency-provenance.json").read_text())["binarySha256"]
    for name, digest in expected.items():
        if hashlib.sha256((HERE / "target/dependency" / name).read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"pinned binary digest mismatch: {name}")
    manifest = {
        "schema": "jjamtong.analysis-dependencies.v1",
        "artifacts": [{"file": p.name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in artifacts],
    }
    (HERE / "target/dependency-sha256.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Built target/java-call-analysis-0.1.0.jar and target/dependency; verification: python3 jjamtong/analyzers/java/verify.py --java-home <JDK17-or-21>")


def main(argv=()):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--offline", action="store_true", help="build with local JDK and JARs")
    parser.add_argument("--java-home", type=Path)
    parser.add_argument("--dependencies", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--release")
    args = parser.parse_args(argv)
    provided = (args.java_home, args.dependencies, args.output, args.release)
    if args.offline:
        if not all(provided):
            parser.error("--offline requires --java-home, --dependencies, --output and --release")
        print(build_offline_bundle(args.output.resolve(), args.release, args.java_home.resolve(strict=True),
                                   args.dependencies.resolve(strict=True)))
    elif any(provided):
        parser.error("bundle options require --offline")
    else:
        build_maven()


if __name__ == "__main__":
    main(sys.argv[1:])
