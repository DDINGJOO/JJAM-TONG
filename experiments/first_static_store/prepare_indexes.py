"""Build #332's synthetic indexes with a supplied offline JDK and analyzer classpath."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
ADAPTER = ROOT / "jjamtong/analyzers/java"


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")


def prepare(output, java_home, dependencies):
    output.mkdir(parents=True, exist_ok=False)
    jars = {path.name: path.resolve() for path in sorted(dependencies.glob("*.jar"))}
    pins = json.loads((ADAPTER / "dependency-provenance.json").read_text())["binarySha256"]
    if any(name not in jars or fingerprint(jars[name]) != pin for name, pin in pins.items()):
        raise ValueError("Supply the pinned offline analyzer dependencies")
    env = {**os.environ, "TMPDIR": str(output)}
    for key in ("JDK_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS", "CLASSPATH"):
        env.pop(key, None)

    def run(command, cwd=output, **kwargs):
        subprocess.run([str(arg) for arg in command], cwd=cwd, env=env, check=True, timeout=60, **kwargs)

    cp = os.pathsep.join(map(str, jars.values()))
    adapter = output / "adapter"
    adapter.mkdir()
    run([java_home / "bin/javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17",
         "-cp", cp, "-d", adapter, *sorted(ADAPTER.glob("src/main/java/**/*.java"))])

    def publish(run_id, repository, module, source_layout, package, entry, files):
        case = output / run_id
        sources = case / source_layout
        inputs = []
        for relative, text in files.items():
            path = sources / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            inputs.append({"path": relative, "sha256": fingerprint(path)})
        classes = case / "classes"
        classes.mkdir()
        artifact = case / "app.jar"
        run([java_home / "bin/javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17",
             "-d", classes, *sorted(sources.rglob("*.java"))])
        run([java_home / "bin/jar", "-J-XX:ActiveProcessorCount=2", "--create", "--file", artifact,
             "-C", classes, "."])
        manifest = case / "manifest.json"
        identity = dict(repository=repository, module=module, revision=run_id,
                        build="release-7", artifactSha256=fingerprint(artifact))
        write_json(manifest, dict(identity, sourceState="clean", sourceFiles=inputs))
        analysis = case / "analysis.json"
        run([java_home / "bin/java", "-XX:ActiveProcessorCount=2", "-Xmx768m", "-cp", f"{adapter}{os.pathsep}{cp}",
             "io.jjamtong.analysis.Main", "--source-root", sources, "--artifact", artifact,
             "--metadata", manifest, "--module", module, "--include-package", package,
             "--entrypoint", entry, "--output", analysis])
        run([sys.executable, "-B", "-m", "jjamtong.tools.method_evidence", "index", "--analysis", analysis,
             "--manifest", manifest, "--artifact", artifact, "--sources", sources, "--store", output / "indexes",
             "--run-id", run_id], cwd=ROOT)

    # A root-level project with self-calls and two builds sharing the same release label.
    for run_id, target in (("counter-before", "check"), ("counter-after", "assess")):
        publish(run_id, "synthetic/counting", "counter", "src/main/java", "demo.count", "demo.count.Counter", {
            "demo/count/Counter.java": f"""package demo.count;
public class Counter {{
    public static void main(String[] args) {{ count(3); }}
    public static int count(int n) {{ return {target}(n) + settle(n); }}
    private static int {target}(int n) {{ return settle(n); }}
    private static int settle(int n) {{ return n + 1; }}
}}""",
        })

    # A relocated multi-package module with an implicit constructor outside the source inventory.
    publish("private-relay-run", "https://code.example.invalid/infra/relay", "layers:router", "modules/io/sources",
            "demo.relay", "demo.relay.Launch", {
        "demo/relay/Launch.java": """package demo.relay;
import demo.relay.work.Packet;
public class Launch {
    public static void main(String[] args) { dispatch(3); }
    public static int dispatch(int n) { return new Packet().transmit(n); }
}""",
        "demo/relay/work/Packet.java": """package demo.relay.work;
public class Packet {
    public int transmit(int n) { return n + 2; }
}""",
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    prepare(args.output.resolve(), Path(os.environ["JDK21_HOME"]).resolve(),
            Path(os.environ["JJAMTONG_ANALYZER_DEPENDENCIES"]).resolve())


if __name__ == "__main__":
    main()
