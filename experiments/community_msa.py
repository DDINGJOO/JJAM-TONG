"""Local synthetic MSA integration glue, separate from reusable platform mechanisms.

Requires explicit app state and evidence DSN; never starts/stops the target apps.
Collector OTLP transport is independently observed. UI ingestion uses the existing
logging-otlp adapter; it is not an OTLP network receiver or federated Trace UI.
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from jjamtong.platform.evidence.contracts import SnapshotRef
from jjamtong.tools.project_analysis import collect_project, record_build
from experiments.community_capture import Capture

MODULES = ("community-command", "community-projection", "community-query")
JAVA_HOME = "/Library/Java/JavaVirtualMachines/amazon-corretto-21.jdk/Contents/Home"


def write(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def prepare(state, output, java_home, classpath_jars=(), analysis_id=None):
    built = json.loads((state / "build.json").read_text())
    source = Path(built["sourceRoot"])
    output.mkdir(parents=True, exist_ok=False)
    project = {"schema": "jjamtong.project-analysis.v1", "sourceRoot": str(source),
               "javaHome": str(java_home), "tenant": "local-community", "label": "Community MSA · local synthetic", "modules": []}
    if classpath_jars:
        from jjamtong.tools.service_analysis.collect import classpath_inputs
        copied = []
        for path, size, digest in classpath_inputs(list(classpath_jars)):
            destination = source / ".local/analysis-dependencies" / (digest + ".jar")
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                if hashlib.sha256(destination.read_bytes()).hexdigest() != digest:
                    raise ValueError("Existing captured dependency differs")
            else:
                raw = path.read_bytes()
                if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
                    raise ValueError("Dependency changed during fixture capture")
                with destination.open("xb") as stream:
                    stream.write(raw)
            copied.append(destination.relative_to(source).as_posix())
        project["classpathJars"] = copied
    (source / ".local/manifests").mkdir(parents=True, exist_ok=True)
    for module in MODULES:
        suffix = module.removeprefix("community-")
        project["modules"].append({"id": module,
            "sourceRoots": [f"enterprise/{module}/src/main/java"],
            "artifact": str(Path(built["artifacts"][module]["path"]).relative_to(source)),
            "buildManifest": f".local/manifests/{module}.json",
            "includePackage": "io.jjamtong.community." + suffix})
    config = output / "project.json"
    write(config, project)
    for module in MODULES:
        manifest = source / f".local/manifests/{module}.json"
        if not manifest.exists(): record_build(config, module, built["build"])
        recorded = json.loads(manifest.read_text())
        for key in ("repository", "revision", "build", "module", "artifactSha256"):
            if recorded[key] != built["artifacts"][module][key]:
                raise ValueError("Captured manifest identity differs from running build")
    pages = {}
    for i, module in enumerate(MODULES):
        run = (analysis_id or built["build"]) + "-" + module.removeprefix("community-")
        result = collect_project(config, output / module, run, runtime_module=module, publish_index=True)
        pages[module] = {"ref": result["ref"], "tenant": project["tenant"],
                         "sourceId": run, "workspace": result["workspace"], "port": 28761+i,
                         "url": f"http://127.0.0.1:{28761+i}/service-analysis"}
    receipt = {"state": str(state), "pages": pages,
               "limitations": ["Each page binds one runtime module; all three source modules are browsable.",
                 "UI ingest uses logging-otlp; Collector OTLP file export requires independent evidence verification.",
                 "Captured local commit is caller evidence, not remote attestation."]}
    write(output / "integration.json", receipt)
    return receipt


def start_pages(output):
    receipt = json.loads((output / "integration.json").read_text())
    processes = {}
    for module, page in receipt["pages"].items():
        with socket.socket() as sock: sock.bind(("127.0.0.1", page["port"]))
        with (output / (module + "-ui.log")).open("ab") as log:
            process = subprocess.Popen([sys.executable, "-m", "jjamtong.tools.service_analysis", "--workspace-pointer", page["workspace"],
                                        "--port", str(page["port"])], stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        processes[module] = {"pid": process.pid, "url": page["url"]}
    write(output / "ui-processes.json", processes)
    return processes


def poll(output, once=False, retained_bytes=None, docker_log_timeout_seconds=None, docker_window_seconds=None):
    from jjamtong.collectors.trace_ingest.ingest import TraceIngest
    receipt = json.loads((output / "integration.json").read_text())
    state = Path(receipt["state"])
    telemetry = json.loads((state / "telemetry.json").read_text())
    store = TraceIngest(os.environ["JJAMTONG_EVIDENCE_DSN"])
    store.initialize()
    return Capture(output, state, store, telemetry, retained_bytes=retained_bytes,
                   docker_log_timeout_seconds=docker_log_timeout_seconds,
                   docker_window_seconds=docker_window_seconds).watch(receipt["pages"], once=once)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "start-pages", "poll", "watch"))
    parser.add_argument("--state", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, default=Path(JAVA_HOME))
    parser.add_argument("--classpath-jar", type=Path, action="append", default=[],
                        help="explicit existing dependency JAR; copied by hash for this local fixture")
    parser.add_argument("--analysis-id", help="new analysis identity; runtime build identity remains unchanged")
    parser.add_argument('--retained-bytes', type=int,
                        help='explicit per-module local raw retention budget, 1 byte to 8 GiB; default 512 MiB; never deletes files')
    parser.add_argument('--docker-log-timeout-seconds', type=int,
                        help='bounded Docker log read timeout, 1 to 120 seconds; default 20')
    parser.add_argument('--docker-window-seconds', type=int,
                        help='bounded maximum Docker log window, 1 to 86400 seconds; default 3600')
    args = parser.parse_args()
    if args.docker_log_timeout_seconds is not None and not 1 <= args.docker_log_timeout_seconds <= 120:
        parser.error('--docker-log-timeout-seconds must be between 1 and 120')
    if args.docker_window_seconds is not None and not 1 <= args.docker_window_seconds <= 86400:
        parser.error('--docker-window-seconds must be between 1 and 86400')
    if not os.environ.get("JJAMTONG_EVIDENCE_DSN"): parser.error("JJAMTONG_EVIDENCE_DSN is required")
    if args.action == "prepare":
        if args.state is None: parser.error("prepare requires explicit --state")
        result = prepare(args.state.resolve(), args.output.resolve(), args.java_home,
                         args.classpath_jar, args.analysis_id)
    elif args.action == "start-pages": result = start_pages(args.output)
    else: result = poll(args.output.resolve(), once=args.action == "poll", retained_bytes=args.retained_bytes,
                        docker_log_timeout_seconds=args.docker_log_timeout_seconds,
                        docker_window_seconds=args.docker_window_seconds)
    if result is not None: print(json.dumps(result, ensure_ascii=False, indent=2))

if __name__ == "__main__": main()
