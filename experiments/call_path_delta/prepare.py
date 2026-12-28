"""Build local synthetic Java publications for the call-path delta acceptance tests."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os
import time
from unittest.mock import patch

from tests.test_static_call_paths import KEY_FIELDS, OfflineJava, approval, canonical, dependencies, java_home, settings, sha


@dataclass(frozen=True)
class Layout:
    repository: str
    module: str
    package: str
    source_root: str
    owners: tuple[str, ...]
    names: tuple[str, ...]
    descriptor: str
    java_type: str
    main_argument: str

    def methods(self):
        return tuple(dict(zip(KEY_FIELDS, (self.module, f"{self.package}.{owner}", name, self.descriptor)))
                     for owner, name in zip(self.owners, self.names))


LAYOUTS = (
    Layout("samples/relay", "services/relay", "sample.relay", "src",
           ("Relay",) * 7, ("send", "dispatch", "normal", "express", "audit", "receive", "park"), "(I)I", "int", "3"),
    Layout("examples/reservations", ":zones:reservations", "example.reservations", "components/zone/inputs/java",
           ("api.Request", "flow.Router", "flow.Local", "flow.Remote", "flow.Recorder", "store.Ledger", "api.Hold"),
           ("submit", "route", "local", "remote", "record", "commit", "hold"), "(J)J", "long", "3"),
)


@dataclass(frozen=True)
class Publication:
    path: Path
    approval: dict
    artifact: Path
    source_root: Path


def offline_runtime(directory):
    home, available = java_home(), dependencies()
    if home is None or available is None:
        raise AssertionError("JDK 21 and the approved offline analyzer JARs are required")
    jars, versions = available
    # OfflineJava captures the environment inherited by each JDK subprocess.
    with patch.dict(os.environ, TMPDIR=str(directory)):
        java = OfflineJava(home, directory, jars)
    return java, versions


def publish(java, versions, layout, variant, *, change=False, relocate=False, resolution_gap=False,
            alternate_entrypoint=False, omit_stop=False):
    # Each build and its analyses have a bounded budget independent of earlier fixtures.
    java.deadline = time.monotonic() + 48
    root = java.directory / sha(layout.module.encode("utf-8")) / variant
    source_root = root / ("moved/modules/main/java" if relocate else layout.source_root)
    methods = layout.methods()
    start, bridge, old, new, stable, finish, stop = methods

    def call(method, value="value"):
        return f"{method['class']}.{method['name']}({value})"

    bodies = [f"return {call(bridge)};", f"{call(stable)}; return {call(new if change else old)};",
              *(f"return {call(finish)};" for _ in (old, new, stable)), "return value;", "return value;"]
    definitions = {}
    for method, body in zip(methods, bodies):
        if omit_stop and method == stop:
            continue
        definitions.setdefault(method["class"], []).append(
            f"public static {layout.java_type} {method['name']}({layout.java_type} value) {{ {body} }}")
    start_class = start["class"]
    # Both alternative methods are independently reachable from main. Only
    # the bridge's edge changes in the graph when the route is replaced.
    main_targets = (start, old, new) if omit_stop else (start, old, new, stop)
    main_calls = " ".join(f"{call(method, layout.main_argument)};" for method in main_targets)
    definitions[start_class].append(f"public static void main(String[] args) {{ {main_calls} }}")
    alternate = f"{layout.package}.Replay"
    definitions[alternate] = [f"public static void main(String[] args) {{ {start_class}.main(args); }}"]
    if resolution_gap:
        operator = {"int": "IntUnaryOperator", "long": "LongUnaryOperator"}[layout.java_type]
        definitions[start_class].append(
            f"public static java.util.function.{operator} deferred() {{ return {finish['class']}::{finish['name']}; }}")
    if relocate:
        for declarations in definitions.values():
            declarations.reverse()

    for owner, declarations in definitions.items():
        path = source_root / (owner.replace(".", "/") + ".java")
        path.parent.mkdir(parents=True, exist_ok=True)
        package, _, klass = owner.rpartition(".")
        header = "// relocated synthetic compilation unit\n" if relocate else ""
        path.write_text(f"{header}package {package};\npublic class {klass} {{\n" +
                        "\n".join(declarations) + "\n}\n", encoding="utf-8")

    classes = root / "classes"
    classes.mkdir()
    sources = sorted(source_root.rglob("*.java"))
    java.run("javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "-encoding", "UTF-8", "--release", "17",
             "-d", classes, *sources)
    artifact = root / "release.jar"
    java.run("jar", "-J-XX:ActiveProcessorCount=2", "--create", "--file", artifact, "-C", classes, ".")
    identity = {"repository": layout.repository, "module": layout.module, "build": "sample-release",
                "revision": variant, "artifactSha256": sha(artifact.read_bytes())}
    source_files = {path.relative_to(source_root).as_posix(): sha(path.read_bytes()) for path in sources}
    source_sha = sha("".join(f"{path}\0{source_files[path]}\n" for path in sorted(source_files)).encode())
    metadata = root / "manifest.json"
    metadata.write_bytes(canonical(dict(identity, sourceState="clean", sourceFiles=[
        {"path": path, "sha256": signature} for path, signature in source_files.items()])))
    scope = {"includePackage": layout.package, "excludedPackages": [layout.package + ".internal"]}

    def analyze(owner, output):
        entrypoint = dict(zip(KEY_FIELDS, (layout.module, owner, "main", "([Ljava/lang/String;)V")))
        config = settings(scope, entrypoint, java.properties["java.version"], java.properties["java.vendor"], versions)
        java.run("java", "-XX:ActiveProcessorCount=2", "-XX:+UseSerialGC", "-Xmx768m", f"-Djava.io.tmpdir={java.directory}",
                 "-cp", java.cp, "io.jjamtong.analysis.Main", "--source-root", source_root, "--artifact", artifact,
                 "--metadata", metadata, "--module", layout.module, "--include-package", layout.package,
                 "--exclude-package", scope["excludedPackages"][0], "--entrypoint", owner, "--output", output)
        return Publication(output, approval(output, identity, source_sha, config), artifact, source_root)

    result = analyze(start_class, root / "publication.json")
    if alternate_entrypoint:
        return result, analyze(alternate, root / "alternate-entrypoint.json")
    return result, None
