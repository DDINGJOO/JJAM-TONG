"""Compile two synthetic Java layouts and query their pinned, merged indexes."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from jjamtong.tools.method_evidence.evidence import create_index, save_index
from tests.test_static_call_paths import (
    ANALYZERS, KEY_FIELDS, ROOT, JsonObject, Method, OfflineJava, canonical,
    dependencies, java_home, recorded_dependency_manifest, sha,
)

EXPERIMENT = Path(__file__).resolve().parent
PROVENANCE_FIELDS = ("analysisRunId", "configSha256", "indexSha256")


@dataclass(frozen=True)
class Fixture:
    selected: Method
    bridge: Method
    overload: Method
    source_root: Path
    artifact: Path
    manifest: JsonObject
    publication: Path
    index: Path
    approval: JsonObject


def workspace() -> TemporaryDirectory:
    return TemporaryDirectory(prefix=".work-", dir=EXPERIMENT)


def runtime() -> tuple[Path, list[Path], dict[str, str]] | None:
    home, available = java_home(), dependencies()
    if home is None or available is None:
        return None
    jars, versions = available
    actual_pins = {jar.name: sha(jar.read_bytes()) for jar in jars}
    expected_pins = recorded_dependency_manifest()
    if len(actual_pins) != 16 or actual_pins != expected_pins:
        raise AssertionError("expected the recorded 16-JAR analyzer classpath")
    return home, jars, versions


def run_main(java: OfflineJava, source_root: Path, artifact: Path, metadata: Path,
             module: str, package: str, owner: str, output: Path) -> None:
    java.run(
        "java", "-XX:ActiveProcessorCount=2", "-XX:+UseSerialGC", "-Xmx768m",
        f"-Djava.io.tmpdir={java.directory}", "-cp", java.cp, "io.jjamtong.analysis.Main",
        "--source-root", source_root, "--artifact", artifact, "--metadata", metadata,
        "--module", module, "--include-package", package, "--exclude-package", package + ".internal",
        "--entrypoint", owner, "--output", output,
    )


def publish(java: OfflineJava, layout: str, *, broken: bool) -> Fixture:
    root = java.directory / layout / ("overload" if broken else "cycle")
    if layout == "root":
        scope, module, selected_name, bridge_name = "sample.relay", "relay", "send", "returnToSender"
        owner = coordinator = "sample.relay.Relay"
        source_root = root / "src"
        return_argument = '"end"' if broken else "count"
        sources = {"Relay.java": f'''
package {scope};
public class Relay {{
    public static void main(String[] args) {{ send(2); }}
    public static void send(int count) {{ if (count > 0) returnToSender(count - 1); }}
    public static void send(String label) {{}}
    public static void returnToSender(int count) {{ send({return_argument}); }}
}}
'''.lstrip()}
        descriptor = "(I)V"
    elif layout == "nested":
        scope, module, selected_name, bridge_name = "example.routing", "router", "dispatch", "bounce"
        owner, coordinator = "example.routing.entry.Switchboard", "example.routing.flow.ReturnLeg"
        source_root = root / "components/router/inputs/java"
        return_argument = '"end"' if broken else "budget"
        sources = {
            "example/routing/entry/Switchboard.java": '''
package example.routing.entry;
import example.routing.flow.ReturnLeg;
public class Switchboard {
    public static void main(String[] args) { dispatch(2L); }
    public static void dispatch(long budget) { if (budget > 0) ReturnLeg.bounce(budget - 1); }
    public static void dispatch(String label) {}
}
'''.lstrip(),
            "example/routing/flow/ReturnLeg.java": f'''
package example.routing.flow;
import example.routing.entry.Switchboard;
public class ReturnLeg {{
    public static void bounce(long budget) {{ Switchboard.dispatch({return_argument}); }}
}}
'''.lstrip(),
        }
        descriptor = "(J)V"
    else:
        raise ValueError("unknown synthetic Java layout")

    files = []
    for relative, body in sources.items():
        path = source_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        files.append(path)
    classes = root / "classes"
    classes.mkdir()
    java.run("javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17", "-d", classes, *files)
    artifact = root / "application.jar"
    java.run("jar", "-J-XX:ActiveProcessorCount=2", "--create", "--file", artifact, "-C", classes, ".")

    identity = {
        "repository": "example/cycle-" + module, "revision": "synthetic", "build": "release-1",
        "module": module, "artifactSha256": sha(artifact.read_bytes()),
    }
    manifest = dict(identity, sourceState="clean", sourceFiles=[
        {"path": path.relative_to(source_root).as_posix(), "sha256": sha(path.read_bytes())} for path in files
    ])
    metadata = root / "manifest.json"
    metadata.write_bytes(canonical(manifest))
    publication = root / "analysis.json"
    run_main(java, source_root, artifact, metadata, module, scope, owner, publication)
    analysis = json.loads(publication.read_bytes())
    run_id = f"{layout}-{root.name}"
    index = create_index(analysis, manifest, artifact, source_root, run_id)
    index_path = save_index(index, root)
    approval = {
        "buildIdentity": identity, "analysisRunId": run_id, "fileSha256": sha(index_path.read_bytes()),
        "configSha256": sha(canonical(index["config"])),
        "indexSha256": sha(canonical({key: value for key, value in index.items() if key != "indexSha256"})),
    }
    selected: Method = dict(zip(KEY_FIELDS, (module, owner, selected_name, descriptor)))
    bridge: Method = dict(zip(KEY_FIELDS, (module, coordinator, bridge_name, descriptor)))
    overload = dict(selected, descriptor="(Ljava/lang/String;)V")
    return Fixture(selected, bridge, overload, source_root, artifact, manifest, publication, index_path, approval)


def invoke(path: Path, approval: JsonObject, method: Method) -> tuple[int, JsonObject]:
    result = subprocess.run(
        [sys.executable, "-B", "-m", "jjamtong.tools.project_analysis", "call-cycles", "--index", str(path),
         "--approval", json.dumps(approval), "--method", *(method[key] for key in KEY_FIELDS)],
        cwd=ROOT, env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
        capture_output=True, text=True, timeout=10,
    )
    if result.stderr or not result.stdout:
        raise AssertionError("call-cycles failed to produce a clean JSON response: " + result.stderr.strip())
    return result.returncode, json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--producers-only", action="store_true", help="inspect Main and saved indexes before querying")
    args = parser.parse_args()
    available = runtime()
    if available is None:
        parser.error("set JDK21_HOME and JJAMTONG_ANALYZER_DEPENDENCIES to the offline runtime")
    home, jars, _ = available
    with workspace() as directory:
        java = OfflineJava(home, Path(directory), jars)
        print(json.dumps({"java": java.properties["java.version"], "pinnedJars": len(jars)}), flush=True)
        for layout in ("root", "nested"):
            for broken in (False, True):
                fixture = publish(java, layout, broken=broken)
                label = {"layout": layout, "variant": "overload" if broken else "cycle"}
                if args.producers_only:
                    index = json.loads(fixture.index.read_bytes())
                    tools = index["staticEvidence"]
                    print(json.dumps({**label, "schema": index["schema"],
                                      "calls": {name: len(tools[name]["calls"]) for name in ANALYZERS}}), flush=True)
                else:
                    exit_code, response = invoke(fixture.index, fixture.approval, fixture.selected)
                    print(json.dumps({**label, "exitCode": exit_code, "result": response}), flush=True)
                    if exit_code:
                        return exit_code
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
