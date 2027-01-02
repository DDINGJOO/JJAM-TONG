"""Build, run and compare the synthetic #85 fixtures using only local inputs."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile, ZipInfo

from ..oracle import validate

HERE = Path(__file__).resolve().parent
LOMBOK_SHA256 = "85477a4655ebb2c074a9099cfb749be454449fee564d4282610df1b85f7c508b"
JDK_HEAP = "256m"
TIMEOUT = 45
VARIANTS = ("generated", "inherited")
IDENTITY_KEYS = ("module", "sourceSha256", "artifactSha256", "buildSha256")
ID_METHOD = ("archive.Shelf#getId", "()Ljava/lang/Long;", "non-private", "body")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(record):
    return sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode())


def identity_status(expected, observed):
    if any(not record.get(key) for record in (expected, observed) for key in IDENTITY_KEYS):
        return "UNRESOLVED"
    if any(expected[key] != observed[key] for key in IDENTITY_KEYS):
        return "MISMATCH"
    return "MATCHED"


def checked_copy(path, target, expected):
    data = path.read_bytes()
    require(sha256(data) == expected, f"SHA-256 mismatch for {path.name}")
    target.write_bytes(data)
    return target


def stage_dependencies(work, *, consumer=False):
    cache = Path(os.environ.get("GRADLE_USER_HOME", str(Path.home() / ".gradle")))
    modules = cache / "caches/modules-2/files-2.1"
    work.mkdir()
    jars = []
    digests = {}
    pins = (HERE / "runtime.sha256").read_text(encoding="utf-8").splitlines()
    if consumer:
        pins += (HERE / "consumer.sha256").read_text(encoding="utf-8").splitlines()
    for line in pins:
        digest, coordinate = line.split()
        _, artifact, version = coordinate.split("/")
        name = f"{artifact}-{version}.jar"
        candidates = sorted((modules / coordinate).glob(f"*/{name}"))
        require(len(candidates) == 1, f"expected one cached JAR for {coordinate}, found {len(candidates)}")
        jars.append(checked_copy(candidates[0], work / name, digest))
        digests[coordinate] = digest
    lombok = checked_copy(Path(os.environ["LOMBOK_JAR"]), work / "lombok-1.18.48.jar", LOMBOK_SHA256)
    digests["org.projectlombok/lombok/1.18.48"] = LOMBOK_SHA256
    return jars, lombok, digests


def run(*args, cwd):
    env = os.environ.copy()
    env["TMPDIR"] = str(cwd)
    for key in ("JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS", "CLASSPATH"):
        env.pop(key, None)
    result = subprocess.run(args, cwd=cwd, env=env, text=True, encoding="utf-8",
                            capture_output=True, timeout=TIMEOUT)
    if result.returncode:
        raise ValueError(f"{Path(args[0]).name} exited {result.returncode}\n{result.stderr}")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="")
    return result.stdout


def classpath(*paths):
    return os.pathsep.join(map(str, paths))


def stage_sources(work, variant, *, consumer=False):
    sources = {}
    trees = [HERE / "shared", HERE / variant]
    if consumer:
        trees.append(HERE / "consumer")
    for tree in trees:
        for path in sorted(tree.rglob("*.java")):
            name = path.relative_to(tree).as_posix()
            require(name not in sources, f"duplicate source path: {name}")
            target = work / name
            target.parent.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()
            target.write_bytes(data)
            sources[name] = sha256(data)
    return sources


def class_entries(classes):
    return {path.relative_to(classes).as_posix(): path.read_bytes()
            for path in sorted(classes.rglob("*.class"))}


def verify_jar(artifact, entries):
    with ZipFile(artifact) as jar:
        require(sorted(jar.namelist()) == sorted(entries), "JAR class inventory mismatch")
        for name, data in entries.items():
            require(jar.read(name) == data, f"JAR class bytes mismatch for {name}")


def collect(source_output, runtime_output, control_output, work, variant, identity):
    source = []
    calls = []
    for line in source_output.splitlines():
        kind, *fields = line.split("\t")
        if kind == "source":
            source.append(tuple(fields))
        elif kind == "call":
            caller, select, path, line_no, column = fields
            calls.append(dict(caller=caller, select=select, path=Path(path).relative_to(work).as_posix(),
                              line=int(line_no), column=int(column)))
        else:
            raise ValueError(f"unexpected source record: {kind}")

    rows = []
    bytecode = []
    external = []
    proxies = []
    artifacts = []
    for line in runtime_output.splitlines(keepends=True):
        kind, *fields = line.rstrip("\n").split("\t")
        if kind == "bytecode":
            bytecode.append(tuple(fields))
        elif kind == "external":
            external.append(tuple(fields))
        elif kind == "proxy":
            proxy, handler = fields
            proxies.append(dict(type=proxy, handler=handler))
        elif kind == "artifact":
            digest, = fields
            artifacts.append(digest)
        else:
            rows.append(line)
    require(len(artifacts) == 1, "expected a single runtime JAR identity")
    observed = dict(identity, artifactSha256=artifacts[0])
    require(identity_status(identity, observed) == "MATCHED", "runtime JAR identity mismatch")
    validate("".join(rows))
    without_processor = [tuple(line.split("\t")[1:]) for line in control_output.splitlines()]

    source_keys = {name for name, *_ in source}
    source_getter = "archive.Shelf#getId/0" in source_keys
    manual = variant == "inherited"
    require(ID_METHOD in bytecode, "compiled getId missing")
    require((("archive.Shelf#getId/0", "non-private", "body") in source) == manual,
            "unexpected source form of getId")
    require((ID_METHOD in without_processor) == manual, "processor-off getId control failed")
    if manual:
        require(("catalog.key.RecordKey#getId/0", "non-private", "body") in source
                and ("catalog.key.RecordKey#getId", *ID_METHOD[1:]) in bytecode,
                "mapped superclass getter missing")

    for name, arity, descriptor, visibility, body in (
        ("archive.Shelf#getSection", 0, "()Ljava/lang/String;", "non-private", "body"),
        ("archive.Lookup#matches", 2, "(Ljava/lang/Long;Ljava/lang/Long;)Z", "private", "body"),
        ("archive.ShelfStore#findBySection", 1, "(Ljava/lang/String;)Ljava/util/Optional;",
         "non-private", "abstract"),
    ):
        require((f"{name}/{arity}", visibility, body) in source, f"source declaration missing: {name}")
        require((name, descriptor, visibility, body) in bytecode, f"compiled declaration missing: {name}")

    require(external == [("org.springframework.data.repository.CrudRepository#findById",
                          "(Ljava/lang/Object;)Ljava/util/Optional;", "non-private", "abstract")],
            "unexpected external declaration")
    require("archive.ShelfStore#findById/1" not in source_keys, "findById redeclared in fixture")
    require(len(proxies) == 2 and all(proxy["handler"] == "org.springframework.aop.framework.JdkDynamicAopProxy"
                                      for proxy in proxies), "expected two Spring Data proxy instances")
    # These fixture call sites have known receiver types. Keep unresolved source sites
    # even when the independently checked classpath supplies a declaration.
    sites = []
    for caller, select, target in (
        ("archive.Lookup#sameId/2", "left.getId", "archive.Shelf#getId/0"),
        ("archive.Lookup#sameId/2", "right.getId", "archive.Shelf#getId/0"),
        ("archive.Lookup#byId/1", "store.findById", "archive.ShelfStore#findById/1"),
    ):
        found = [site for site in calls if site["caller"] == caller and site["select"] == select]
        require(len(found) == 1 and found[0]["line"] > 0 and found[0]["column"] > 0,
                f"source call location missing: {caller} {select}")
        if target in source_keys:
            site = dict(found[0], sourceStatus="RESOLVED", sourceDeclaration=target)
        else:
            site = dict(found[0], sourceStatus="UNRESOLVED", reason="target declaration absent from fixture source")
        sites.append(site)

    counts = [line.split() for line in rows]
    return dict(sourceDeclarations=source, bytecodeDeclarations=bytecode, callSites=sites,
                getIdOrigin="source" if source_getter else "lombok-processor-control",
                getIdWithoutProcessor=ID_METHOD in without_processor, externalDeclarations=external,
                repositoryProxies=proxies, runtimeArtifactSha256=artifacts[0],
                phases={phase: dict(hibernatePrepared=int(prepared), jdbcCompletedReads=int(completed))
                        for phase, prepared, completed in counts})


def replay(work, jdk, jars, lombok, inputs, variant, *, consumer_root=None):
    source_root = work / (consumer_root or "src")
    sources = stage_sources(source_root, variant, consumer=consumer_root is not None)
    source_paths = [source_root / name for name in sources]
    config = (HERE / "lombok.config").read_bytes()
    (source_root / "lombok.config").write_bytes(config)
    logging_config = work / "logging.properties"
    logging_config.write_text(".level=WARNING\n", encoding="utf-8")
    classes = work / "classes"
    runner = work / "runner"
    control = work / "control"
    cp = classpath(*jars)
    javac = (jdk / "javac", f"-J-Xmx{JDK_HEAP}", f"-J-Djava.io.tmpdir={work}", "--release", "21",
             "-encoding", "UTF-8", "-parameters", "-Werror")
    java = (jdk / "java", f"-Xmx{JDK_HEAP}", f"-Djava.io.tmpdir={work}",
            "-Dorg.jboss.logging.provider=jdk", f"-Djava.util.logging.config.file={logging_config}")

    start = time.perf_counter()
    run(*javac, "-cp", classpath(lombok, *jars), "-processorpath", lombok,
        "-processor", "lombok.launch.AnnotationProcessorHider$AnnotationProcessor",
        "-d", classes, *source_paths, cwd=work)
    compile_seconds = time.perf_counter() - start
    entries = class_entries(classes)
    require(entries, "fixture produced no classes")
    artifact = work / "fixture.jar"
    if consumer_root is not None:
        entries_in_jar = {f"BOOT-INF/classes/{name}": data for name, data in entries.items()}
        entries_in_jar.update({f"BOOT-INF/lib/{jar.name}": jar.read_bytes() for jar in jars})
    else:
        entries_in_jar = entries
    # ZipInfo's fixed timestamp makes identical inputs produce the same JAR.
    with ZipFile(artifact, "w") as jar:
        for name, data in entries_in_jar.items():
            jar.writestr(ZipInfo(name), data)
    verify_jar(artifact, entries_in_jar)
    artifact_hash = sha256(artifact.read_bytes())
    source_hash = fingerprint(sources)
    build = dict(inputs, compilerOptions=["--release", "21", "-encoding", "UTF-8", "-parameters"],
                 lombokConfigSha256=sha256(config), sourceSha256=source_hash,
                 artifactSha256=artifact_hash)
    identity = dict(module="experiments/jpa_context/replay", sourceSha256=source_hash,
                    artifactSha256=artifact_hash, buildSha256=fingerprint(build))

    tool_sources = []
    tool_digests = {}
    probes = [HERE / "Evidence.java", HERE / "Run.java", HERE.parent / "ContextProbe.java"]
    if consumer_root is not None:
        probes.append(HERE / "BootLayoutRun.java")
    for path in probes:
        target = work / path.name
        data = path.read_bytes()
        target.write_bytes(data)
        tool_digests[path.name] = sha256(data)
        tool_sources.append(target)
    run(*javac, "-proc:none", "-cp", classpath(classes, *jars), "-d", runner, *tool_sources, cwd=work)
    source = run(*java, "-cp", runner, "Evidence", *source_paths, cwd=work)

    # The processor-off control compiles the entity without the caller of getId.
    model = [path for path in source_paths if path.name not in ("Lookup.java", "ShelfStore.java")]
    run(*javac, "-proc:none", "-cp", classpath(lombok, *jars), "-d", control, *model, cwd=work)
    control_output = run(*java, "-cp", classpath(runner, control, *jars),
                         "Evidence", "classes", "archive.Shelf", cwd=work)

    verify_jar(artifact, entries_in_jar)
    require(sha256(artifact.read_bytes()) == artifact_hash, "JAR changed before execution")
    class_names = [name[:-len(".class")].replace("/", ".") for name in entries]
    launch = ("-cp", classpath(runner, artifact, *jars), "Run", artifact)
    if consumer_root is not None:
        launch = ("-cp", runner, "BootLayoutRun", artifact, classpath(runner, *jars))
    start = time.perf_counter()
    output = run(*java, *launch, *class_names, cwd=work)
    run_seconds = time.perf_counter() - start
    require(sha256(artifact.read_bytes()) == artifact_hash, "JAR changed during execution")
    require(all(sha256((source_root / name).read_bytes()) == digest for name, digest in sources.items()),
            "source bytes changed during replay")
    return dict(collect(source, output, control_output, work, variant, identity), identity=identity,
                sourceFiles=sources, classFiles={name: sha256(data) for name, data in entries.items()},
                probeSources=tool_digests,
                seconds=dict(compile=round(compile_seconds, 3), runtime=round(run_seconds, 3)))


def check_identities(generated, inherited):
    cases = {
        "generated": (generated, generated, "MATCHED"),
        "inherited": (inherited, inherited, "MATCHED"),
        "otherBuild": (generated, inherited, "MISMATCH"),
        "otherSource": (generated, dict(generated, sourceSha256=inherited["sourceSha256"]), "MISMATCH"),
        "otherArtifact": (generated, dict(generated, artifactSha256=inherited["artifactSha256"]), "MISMATCH"),
        "otherBuildId": (generated, dict(generated, buildSha256=inherited["buildSha256"]), "MISMATCH"),
        "noBuildIdentity": (generated, {"module": generated["module"]}, "UNRESOLVED"),
    }
    results = {}
    for case, (expected, observed, status) in cases.items():
        results[case] = identity_status(expected, observed)
        require(results[case] == status, f"identity check failed: {case}")
    return results


def main():
    jdk = (Path(os.environ["JDK21_HOME"]) / "bin").resolve()
    start = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="jpa-context-replay-") as directory:
        work = Path(directory)
        jdk_version = run(jdk / "java", f"-Xmx{JDK_HEAP}", "--version", cwd=work).strip()
        javac_version = run(jdk / "javac", f"-J-Xmx{JDK_HEAP}", "--version", cwd=work).strip()
        require(jdk_version.split()[1].split(".")[0] == "21"
                and javac_version.split()[1].split(".")[0] == "21", "JDK21_HOME must point to JDK 21")
        jars, lombok, dependencies = stage_dependencies(work / "lib")
        inputs = dict(schemaVersion=1, repository="DDINGJOO/JJAM-TONG", java=jdk_version,
                      javac=javac_version, dependencies=dependencies)
        results = {variant: replay(work / variant, jdk, jars, lombok, inputs, variant) for variant in VARIANTS}
        checks = check_identities(*(results[variant]["identity"] for variant in VARIANTS))
    print(json.dumps(dict(inputs=inputs, variants=results, identityChecks=checks,
                          javaHeap=JDK_HEAP, timeoutSecondsPerProcess=TIMEOUT,
                          totalSeconds=round(time.perf_counter() - start, 3)), indent=2))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        sys.exit(f"replay failed: {error}")
