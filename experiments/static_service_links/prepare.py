"""Collect two synthetic Git layouts with the offline, digest-pinned Java runtime."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from jjamtong.tools.service_analysis.collect import (
    CollectionBudgets, SourceInput, SourceManifest, git_identity, module_layout,
    provenance_sha256, selected_source_inputs,
)
from jjamtong.tools.service_analysis.service_dependency_graph import FAILURE_SCHEMA

ROOT = Path(__file__).resolve().parents[2]
CLI = "jjamtong.tools.service_analysis.service_dependency_graph"
# Keep the producer's compiler cache and existing dependency bundle outside the checkout.
COLLECTOR = """
from pathlib import Path
import sys
from jjamtong.tools.service_analysis import collect
collect.DEPS, collect.OUT = map(Path, sys.argv[1:3])
del sys.argv[1:3]
raise SystemExit(collect.main())
"""
BUDGET_ERRORS = {
    "selected source file count exceeds configured budget": "SOURCE_FILE_COUNT_LIMIT",
    "source file bytes exceeds configured budget": "SOURCE_FILE_BYTES_LIMIT",
    "selected source bytes exceeds configured budget": "SOURCE_TOTAL_BYTES_LIMIT",
    "serialized output bytes exceeds configured budget": "SERIALIZED_OUTPUT_BYTES_LIMIT",
}
JAVA_OUTPUT_BUDGET_ERRORS = {
    'Exception in thread "main" java.io.IOException: serialized output bytes exceeds configured budget',
    'Exception in thread "main" com.google.gson.JsonIOException: java.io.IOException: serialized output bytes exceeds configured budget',
}


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def environment(temporary=None):
    return {**{key: value for key, value in os.environ.items()
               if not key.startswith("GIT_") and key not in {
                   "PYTHONPATH", "JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH",
               }},
            "TMPDIR": str(temporary) if temporary is not None else os.environ["TMPDIR"],
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}


def runtime(directory):
    home = Path(os.environ["JDK21_HOME"]).resolve(strict=True)
    jars = Path(os.environ["JJAMTONG_ANALYZER_DEPENDENCIES"]).resolve(strict=True)
    version = subprocess.run([str(home / "bin/java"), "-version"], check=True, capture_output=True,
                             text=True, timeout=10, env=environment(directory)).stderr
    if not re.search(r'version "21(?:[.+-]|")', version) or not (home / "bin/javac").is_file():
        raise ValueError("A real JDK 21 is required")
    record = ROOT / "docs/experiments/java-compact-integration-results.json"
    pins = json.loads(record.read_bytes())["historicalReplay"]["runtimeDependencySha256"]
    if not isinstance(pins, dict) or not pins or any(
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.jar", name)
        or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
        for name, digest in pins.items()
    ):
        raise ValueError("Invalid recorded analyzer dependency manifest")
    staged = directory / "pinned-dependencies"
    staged.mkdir()
    for name, expected in pins.items():
        jar = staged / name
        shutil.copyfile(jars / name, jar)
        if sha(jar.read_bytes()) != expected:
            raise ValueError("Offline Java analyzer dependency fingerprint mismatch: " + name)
    return home, staged, directory / "compiler"


def git(checkout, *args):
    return subprocess.check_output(("git", "-C", str(checkout), "-c", "core.hooksPath=" + os.devnull,
                                    *args), env=environment(checkout.parent), timeout=15)


def commit(checkout):
    git(checkout, "add", "--all")
    git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "synthetic Java sources")
    return git(checkout, "rev-parse", "HEAD").decode().strip()


def committed_manifest(checkout, revision, modules):
    roots = [root for row in modules for root in row["sourceRoots"]]
    records = git(checkout, "--literal-pathspecs", "ls-tree", "-r", "-z", revision, "--", *roots).split(b"\0")
    entries = []
    for record in filter(None, records):
        meta, path = record.split(b"\t", 1)
        _mode, kind, blob = meta.decode().split()
        if kind == "blob" and path.endswith(b".java"):
            contents = git(checkout, "cat-file", "blob", blob)
            entries.append(SourceInput(path.decode(), len(contents), sha(contents)))
    return SourceManifest(tuple(sorted(entries, key=lambda entry: entry.relative)),
                          sum(entry.bytes for entry in entries))


def collect(checkout, output, layout, tools, *extra):
    home, jars, compiler = tools
    return subprocess.run(
        [sys.executable, "-B", "-c", COLLECTOR, str(jars), str(compiler),
         "--source", str(checkout), "--output", str(output), "--module-layout", str(layout),
         "--java-home", str(home), "--label", "SYNTHETIC_PRIVATE_LABEL", *extra],
        cwd=ROOT, env=environment(output.parent), capture_output=True, text=True, timeout=150,
    )


def record_budget_failure(checkout, output, layout_file, tools, budgets):
    """Record an actual aborted collect invocation for a small synthetic checkout."""
    layout = module_layout(layout_file, checkout)
    identity = git_identity(checkout)
    if identity.dirty or not identity.remote or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", identity.revision):
        raise ValueError("Collection failure fixture requires a clean Git revision and origin")
    manifest = committed_manifest(checkout, identity.revision, layout["modules"])
    if output.exists() or manifest != selected_source_inputs(checkout, layout, CollectionBudgets.defaults(),
                                                             include_all_selected_java=True):
        raise ValueError("Collection failure fixture must use committed Java sources and a new output path")

    result = collect(checkout, output, layout_file, tools,
                     "--max-source-files", str(budgets.max_source_files),
                     "--max-source-file-bytes", str(budgets.max_source_file_bytes),
                     "--max-source-bytes", str(budgets.max_source_bytes),
                     "--max-output-bytes", str(budgets.max_output_bytes))
    lines = set(result.stderr.splitlines())
    prefix = "service source collection rejected input; no output published: "
    reasons = {code for message, code in BUDGET_ERRORS.items() if prefix + message in lines}
    if lines & JAVA_OUTPUT_BUDGET_ERRORS:
        reasons.add("SERIALIZED_OUTPUT_BYTES_LIMIT")
    if result.returncode != 1 or output.exists() or len(reasons) != 1:
        raise ValueError("Collector did not produce a recognized budget failure")
    (code,) = reasons
    if (git_identity(checkout) != identity or module_layout(layout_file, checkout) != layout
            or manifest != selected_source_inputs(checkout, layout, CollectionBudgets.defaults(),
                                                   include_all_selected_java=True)):
        raise ValueError("Collection inputs changed during the failed attempt")
    return {"schema": FAILURE_SCHEMA, "code": code, "revision": identity.revision,
            "revisionManifestSha256": manifest.fingerprint(), "repositoryFingerprintSha256": sha(identity.remote.encode()),
            "sourceLayout": layout, "sourceLayoutFingerprintSha256": provenance_sha256(layout),
            "launcherImplementationSha256": sha((ROOT / "jjamtong/tools/service_analysis/collect.py").read_bytes()),
            "collectionBudgets": budgets.provenance()}


def make_checkout(directory, *, nested, route_case=None, extra_call=""):
    checkout = directory / "checkout"
    checkout.mkdir(parents=True)
    git(checkout, "init", "-q", "--template=")
    if nested:
        package, classes = "demo.dispatch", ("Sender", "Relay", "Ledger")
        module_ids, services = ("relay-gate", "bookkeeping", "relay-spare"), ("relay", "ledger", "relay")
        roots = (["src/main/java"], ["features/money/Generated Java", ":release-入口"], ["support/build/java"])
    else:
        package, classes = "example.shipping", ("Gateway", "Warehouse", "Inventory")
        module_ids, services = ("front", "stock", "front-util"), ("deliveries", "availability", "deliveries")
        roots = (["entry/java"], ["lib"], ["common/java"])
    caller, target, helper = classes
    controller = handlers = inspection = ""
    if route_case:
        services = (*services[:2], "reconciliation")
        controller = "@org.springframework.web.bind.annotation.RestController\n"
        mapping = "@org.springframework.web.bind.annotation.GetMapping"
        route = "/SYNTHETIC_PRIVATE_ROUTE"
        if route_case == "aliases":
            handlers = f"""
    {mapping}({{"{route}", "/{route}"}})
    public void brief() {{ {target}.hit(); }}
"""
        elif route_case in ("literal-first", "unresolved-first"):
            aliases = ['"/{unresolved}"', "ALIAS"]
            if route_case == "unresolved-first":
                aliases.reverse()
            handlers = f"""
    static final String ALIAS = "/{{unresolved}}";
    {mapping}({{{", ".join(aliases)}}})
    public void brief() {{ {target}.hit(); }}
"""
        elif route_case == "unresolved":
            handlers = f"""
    static final String FIRST = "/first", SECOND = "/second";
    {mapping}(FIRST) public void brief() {{ {target}.hit(); }}
    {mapping}(SECOND) public void detailed() {{ {target}.hit(); }}
"""
        else:
            brief = ', params="brief"' if route_case == "conditional" else ""
            detailed = ', params="detailed"' if route_case == "conditional" else ""
            handlers = f"""
    {mapping}(value="{route}"{brief})
    public void brief() {{ {target}.hit(); }}
    {mapping}(value="{route}"{detailed})
    public void detailed() {{ {target}.hit(); }}
"""
        if route_case == "mixed":
            handlers += f"""
    {mapping}(value="/SYNTHETIC_PRIVATE_OTHER", params="other")
    public void other() {{}}
"""
        inspection = f" static void inspect() {{ {target}.hit(); }}"
    ref = "https://example.invalid/synthetic/" + services[0] + ".git"
    git(checkout, "remote", "add", "origin", ref)
    java_paths = [checkout / root[-1] / package.replace(".", "/") / (name + ".java")
                  for root, name in zip(roots, classes)]
    bodies = [
        f"""{controller}class {caller} {{
    static void start() {{ {target}.hit(); {target}.hit(); {helper}.inside(); {extra_call} }}
    static void accept() {{ String privateValue = "SYNTHETIC_PRIVATE_SOURCE"; }}
{handlers}}}
""",
        f"class {target} {{ static void hit() {{ {caller}.accept(); }} }}\n",
        f"class {helper} {{ static void inside() {{}}{inspection} }}\n",
    ]
    for path, body in zip(java_paths, bodies):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"package {package};\n" + body, encoding="utf-8")
    if nested:
        empty_type = checkout / roots[1][0] / "demo/dispatch/Marker.java"
        empty_type.parent.mkdir(parents=True)
        empty_type.write_text("package demo.dispatch; class Marker {}\n", encoding="utf-8")
    modules = [{"id": name, "sourceRoots": root} for name, root in zip(module_ids, roots)]
    layout = directory / "layout.json"
    layout.write_text(json.dumps({"schema": "jjamtong.source-layout.v1", "modules": modules}), encoding="utf-8")
    return checkout, layout, ref, modules, dict(zip(module_ids, services)), package, classes, java_paths


def publish(directory, tools, *, nested, with_gaps=False, route_case=None, extra_call="", source_ref=None):
    checkout, layout, ref, modules, bindings, package, classes, paths = make_checkout(
        directory, nested=nested, route_case=route_case, extra_call=extra_call)
    if source_ref is not None:
        git(checkout, "remote", "set-url", "origin", source_ref)
        ref = source_ref
    revision = commit(checkout)
    if with_gaps:
        caller, target, helper = classes
        paths[2].with_name(target + ".java").write_text(
            f"package {package}; class {target} {{ static void hit() {{}} }}\n", encoding="utf-8")
        paths[1].with_name("Broken.java").write_text("SYNTHETIC_PRIVATE_DIAGNOSTIC", encoding="utf-8")
        paths[0].write_text(
            f"package {package}; class {caller} {{ static void accept() {{}} static void start() {{"
            + "if (true) {" * 20 + f"{helper}.inside();" + "}" * 20 + f"{target}.hit(); }} }}\n",
            encoding="utf-8",
        )
        revision = commit(checkout)
    manifest = committed_manifest(checkout, revision, modules)
    output = directory / "service-source.json"
    result = collect(checkout, output, layout, tools)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    approval = {
        "schema": "jjamtong.service-dependency-approval.v1",
        "tenantId": "offline-example",
        "sourceRef": ref,
        "revision": revision,
        "snapshotSha256": sha(output.read_bytes()),
        "revisionManifestSha256": manifest.fingerprint(),
        "moduleServices": bindings,
        "readScope": {"sourceFile": str(output), "modules": list(bindings)},
    }
    return output, approval


def invoke(path, approval, service, *, limit=100, tenant=None):
    return subprocess.run(
        [sys.executable, "-B", "-m", CLI, "--source", str(path), "--limit", str(limit),
         "--tenant-id", tenant or approval["tenantId"], "--service-id", service],
        cwd=ROOT, env=environment(), text=True, input=json.dumps(approval), capture_output=True, timeout=15,
    )


def main():
    with TemporaryDirectory(prefix="static-service-links-", dir=os.environ["TMPDIR"]) as temp:
        directory = Path(temp).resolve()
        tools = runtime(directory)
        for name, nested, gaps in (("flat", False, False), ("nested", True, False), ("gaps", True, True)):
            output, approval = publish(directory / name, tools, nested=nested, with_gaps=gaps)
            selected = next(iter(approval["moduleServices"].values()))
            result = invoke(output, approval, selected)
            print(result.stdout, end="")
            if result.returncode:
                return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
