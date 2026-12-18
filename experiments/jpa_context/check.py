"""Run the pinned local shelf-1 experiment without writing to the fixture."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .oracle import validate

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parents[1] / ".local/verification/runtime85"
PIN = "037bca26e640c3e4c901a12dab5bfe9c145cead0176d76ff2272e8aee40e3f2d"


def checked(path, expected):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"unexpected digest for {path.name}")
    return data


def run(*args):
    return subprocess.run(args, check=True, timeout=45, stdout=subprocess.PIPE).stdout.decode("utf-8")


def probe(work):
    inputs = json.loads(checked(FIXTURE / "inputs.json", PIN))
    identity = inputs["identity"]
    sources = sorted((FIXTURE / "src").rglob("*.java"))
    records = [{"path": p.relative_to(FIXTURE / "src").as_posix(),
                "sha256": hashlib.sha256(p.read_bytes()).hexdigest()} for p in sources]
    if hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest() != identity["revision"]:
        raise ValueError("source revision mismatch")
    harness = FIXTURE / "runner/Run.java"
    checked(harness, inputs["harnessSha256"])
    artifact = FIXTURE / "shelf.jar"
    checked(artifact, identity["artifactSha256"])

    jdk = Path(run("/usr/libexec/java_home", "-v", "21").strip()) / "bin"
    if run(jdk / "java", "--version").strip() != inputs["jdk"]:
        raise ValueError("JDK mismatch")
    cache = Path.home() / ".gradle/caches/modules-2/files-2.1"
    jars = {}
    for name, digest in inputs["jars"].items():
        path, = cache.glob(f"*/*/*/*/{name}")
        checked(path, digest)
        jars[name] = path
    cp = os.pathsep.join(map(str, jars.values()))
    compile_args = (jdk / "javac", "--release", "21", "-d", work)
    run(*compile_args, "-parameters", "-cp", cp, "-processorpath",
        jars["lombok-1.18.48.jar"], *sources)
    with ZipFile(artifact) as jar:
        for name, digest in inputs["classes"].items():
            original = checked(FIXTURE / name, digest)
            checked(work / Path(name).relative_to("classes"), digest)
            if jar.read("BOOT-INF/" + name) != original:
                raise ValueError(f"artifact mismatch for {name}")
    runtime = str(work) + os.pathsep + cp
    run(*compile_args, "-proc:none", "-cp", runtime, harness, HERE / "ContextProbe.java")
    return run(jdk / "java", "-Xmx256m", "-Dorg.jboss.logging.provider=slf4j",
               "-cp", runtime, "ContextProbe")


if __name__ == "__main__":
    with TemporaryDirectory(dir=HERE) as directory:
        output = probe(Path(directory))
        validate(output)
        print(output, end="")
