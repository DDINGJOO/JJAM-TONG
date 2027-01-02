"""Build #336's synthetic release and projects using local JDK tools only."""
import argparse
import json
from pathlib import Path
import tempfile

from jjamtong.analyzers.java.analyze import file_sha256
from jjamtong.analyzers.java.build import build_offline_bundle, run_jdk_tool


PROJECTS = (
    {
        "module": "parcel", "source": "code", "artifact": "artifacts/dispatch.jar",
        "entrypoint": "dispatch.entry.Terminal", "package": "dispatch",
        "target": ("dispatch.ops.Rate", "compute", "(I)I"),
        "declaration": "dispatch/ops/Rate.java", "gap": "reflection-target-not-inferred",
        "files": {
            "dispatch/entry/Terminal.java": """package dispatch.entry;
import dispatch.ops.Rate;
public final class Terminal {
    public static void main(String[] args) throws Exception {
        System.out.println("CUSTOMER_CODE_RAN");
        Rate.compute(args.length);
        Class.forName(args[0]);
    }
}
""",
            "dispatch/ops/Rate.java": """package dispatch.ops;
public final class Rate {
    public static int compute(int count) { return count + 1; }
}
""",
        },
    },
    {
        "module": "signals", "source": "component/inputs/production/sources", "artifact": "release.jar",
        "entrypoint": "ocean.signal.Launch$Cli", "package": "ocean.signal",
        "target": ("ocean.signal.Launch$Window", "sample", "(J)J"),
        "declaration": "ocean/signal/Launch.java", "gap": "native-body-unavailable",
        "files": {
            "ocean/signal/Launch.java": """package ocean.signal;
public final class Launch {
    public static final class Cli {
        public static void main(String[] args) {
            System.out.println("CUSTOMER_CODE_RAN");
            Window.sample(args.length);
        }
    }
    static final class Window {
        static long sample(long tick) { return tick + 2; }
        static native long timestamp();
    }
}
""",
            "ocean/signal/spare/Cabinet.java": """package ocean.signal.spare;
public final class Cabinet {
    public static int slots() { return 3; }
}
""",
        },
    },
)


def write_project(root, spec):
    source = root / spec["source"]
    for name, contents in spec["files"].items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
    (root / Path(spec["artifact"]).parent).mkdir(exist_ok=True)


def build_project(java_home, root, spec, *, launcher=()):
    source = root / spec["source"]
    artifact = root / spec["artifact"]
    files = sorted(source.rglob("*.java"))
    with tempfile.TemporaryDirectory(prefix=".build-", dir=root) as temp:
        work = Path(temp)
        classes = work / "classes"
        classes.mkdir()
        run_jdk_tool(java_home, "javac", work, "--release", "17", "-encoding", "UTF-8", "-proc:none",
                     "-d", classes, *files, launcher=launcher)
        run_jdk_tool(java_home, "jar", work, "--create", "--file", artifact,
                     "--main-class", spec["entrypoint"], "-C", classes, ".", launcher=launcher)
    identity = {"repository": f"example/{spec['module']}", "revision": "1" * 40,
                "build": "synthetic-17", "module": spec["module"], "artifactSha256": file_sha256(artifact),
                "sourceState": "clean", "sourceFiles": [
                    {"path": path.relative_to(source).as_posix(), "sha256": file_sha256(path)} for path in files
                ]}
    (root / "metadata.json").write_text(json.dumps(identity) + "\n", encoding="utf-8")


def prepare(java_home, dependency_dir, output):
    output.mkdir()
    approved = build_offline_bundle(output / "bundle", "0.2.4-offline.2-example", java_home, dependency_dir)
    for spec in PROJECTS:
        root = output / spec["module"]
        write_project(root, spec)
        build_project(java_home, root, spec)
    (output / "result").mkdir()
    return approved


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--java-home", required=True, type=Path)
    parser.add_argument("--dependencies", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(prepare(args.java_home.resolve(strict=True), args.dependencies.resolve(strict=True),
                  args.output.resolve()))


if __name__ == "__main__":
    main()
