"""Build and index small plain JARs in the caller's temporary workspace."""

from dataclasses import dataclass
import json
from pathlib import Path
from tempfile import mkdtemp

from experiments.static_call_cycles.prepare import run_main
from jjamtong.tools.method_evidence.evidence import BUILD_FIELDS, create_index, file_digest
from tests.test_static_call_paths import KEY_FIELDS, canonical, sha


@dataclass(frozen=True)
class Fixture:
    index: dict
    approval: dict
    analysis: dict
    artifact: Path
    source_root: Path
    entry: dict
    target: dict
    call_site: tuple
    target_location: tuple
    empty: dict
    bodyless: dict
    abstract_dispatch: dict
    deferred: dict
    many: dict
    filtered: dict
    filtered_target: dict
    nested_empty: dict
    nested_caller: dict


def _symbol(module, owner, name, descriptor):
    return dict(zip(KEY_FIELDS, (module, owner, name, descriptor)))


def publish(java, layout, *, replacement=False, moved=False, caller_directory=None, caller_filename=None,
            package_info_directory=None, include_source_files=True, extra_members=(), module_override=None,
            build_override=None, legacy_index=False, caller_header=None):
    workspace = Path(mkdtemp(prefix="call-map-", dir=java.directory))
    if layout == "flat":
        module, package = ":", "sample.signal"
        repository = "example/call-map-flat"
        build = "release candidate 1"
        caller = callee = package + ".Relay"
        source_root = workspace / "source"
        directory = "generated/new-layout" if moved else "cafe\u0301 generated v2"
        caller_path = callee_path = directory + "/Relay.java"
        target_name, primitive, descriptor, argument = "send", "int", "I", "7"
        filtered_class = package + ".internal.AuditHooks"
        nested_type = "Queue"
    elif layout == "nested":
        module, package = ":회계:Order Processing", "pricing.book"
        repository = "https://code.example.org:8443/finance/tools/call-map"
        build = "release/2026.01"
        caller, callee = package + ".dispatch.Runner", package + ".store.Prices"
        source_root = workspace / "services/ledger/generated sources/java"
        caller_path = ("sources[preview]/compiler(stage) output/Runner.java" if moved
                       else "generated (local)/build[release]+assets/Runner.java")
        # The JavaParser type solver resolves the imported class from its package under source_root.
        callee_path = callee.replace(".", "/") + ".java"
        target_name, primitive, descriptor, argument = "$견적", "long", "J", "7L"
        filtered_class = "external.archive.ArchivedRules"
        nested_type = "Batch"
    else:
        raise ValueError("Unknown synthetic source layout")

    if module_override is not None:
        module = module_override
    if build_override is not None:
        build = build_override
    if caller_directory is not None:
        caller_path = f"{caller_directory}/{Path(caller_path).name}"
    if caller_filename is not None:
        caller_path = Path(caller_path).with_name(caller_filename).as_posix()
    if caller == callee:
        callee_path = caller_path

    owner_package, _, owner_name = caller.rpartition(".")
    target_package, _, target_class = callee.rpartition(".")
    target_receiver = "" if caller == callee else target_class + "."
    target_call = target_receiver + target_name
    selected_argument = '"changed"' if replacement else argument
    call_line = f"        return {target_call}({selected_argument});"
    target_primitive = f"    public static int {target_name}({primitive} key) {{"
    target_string = f"    public static int {target_name}(String key) {{ return 70; }}"
    declarations = [target_primitive, "        return tail();", "    }", "", target_string,
                    "    private static int tail() { return 9; }"]
    deferred = "    public static Runnable deferred() {"
    reference = f"return {owner_name}::idle;"
    deferred_lines = [f"{deferred} {reference} }}"] if moved else [deferred, f"        {reference}", "    }"]
    if caller_header is None:
        caller_header = [f"package {owner_package};"]
        if caller != callee:
            caller_header.append(f"import {callee};")
    caller_lines = list(caller_header)
    visibility = "public " if caller_filename is None else ""
    caller_lines.extend([
        f"{visibility}abstract class {owner_name} {{",
        "    public static void main(String[] args) { start(); }",
        "    public static int start() {", call_line, "    }", "",
        "    public abstract int decide();",
        "    public static native void observe();",
        "    public int dispatch() { return decide(); }",
        *deferred_lines,
        "    public static void filtered() {",
        f"        {filtered_class}.audit();",
        "    }",
        "    public static void idle() {}",
        "    public static void many() {",
        f"        {target_call}({argument}); {target_call}({argument});",
        *[f"        {target_call}({argument});" for _ in range(20)],
        "    }",
    ])
    if caller == callee:
        caller_lines.extend(declarations)
    caller_lines.extend(extra_members)
    files = {caller_path: caller_lines + ["}"]}
    if caller != callee:
        files[callee_path] = [f"package {target_package};", "", f"public class {target_class} {{",
                              "", f"    private {target_class}() {{}}", "", *declarations, "}"]
    filtered_package, _, filtered_name = filtered_class.rpartition(".")
    files[filtered_class.replace(".", "/") + ".java"] = [
        f"package {filtered_package};",
        f"public class {filtered_name} {{ public static void audit() {{}} }}",
    ]
    nested_path = str(Path(caller_path).with_name("CallBoundary.java"))
    sibling = "        static int sibling() {"
    files[nested_path] = [
        f"package {owner_package};",
        "public class CallBoundary {",
        "    CallBoundary() {",
        "        this(12);",
        "    }",
        "    CallBoundary(int initial) {}",
        f"    static class {nested_type} {{",
        "        static void rest() {}",
        *([f"{sibling} return value(); }}"] if moved else [sibling, "            return value();", "        }"]),
        "        static int value() { return 1; }",
        "    }",
        "}",
    ]
    if package_info_directory is not None:
        files[f"{package_info_directory}/package-info.java"] = ["@Deprecated", f"package {package}.metadata;"]
    for relative, lines in files.items():
        source = source_root / relative
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("\n".join(lines) + "\n", encoding="utf-8")

    classes = workspace / "classes"
    classes.mkdir()
    sources = [source_root / relative for relative in files]
    java.run("javac", "-J-XX:ActiveProcessorCount=2", "-proc:none", "--release", "17", "-d", classes, *sources)
    artifact = workspace / "application.jar"
    java.run("jar", "-J-XX:ActiveProcessorCount=2", "--create", "--file", artifact, "-C", classes, ".")
    manifest = {
        "repository": repository, "revision": "synthetic", "build": build,
        "module": module, "artifactSha256": file_digest(artifact), "sourceState": "clean",
        "sourceFiles": [{"path": relative, "sha256": file_digest(source_root / relative)} for relative in files],
    }
    if layout == "nested":
        manifest["sourceFiles"][0]["language"] = "java"
    metadata = workspace / "manifest.json"
    metadata.write_bytes(canonical(manifest))
    publication = workspace / "analysis.json"
    run_main(java, source_root, artifact, metadata, module, package, caller, publication)
    analysis = json.loads(publication.read_bytes())
    run_id = "analysis-" + layout + ("-moved" if moved else "")
    # Pass the requested scope through the same path screening as any publication.
    approved_paths = set(files)
    if package_info_directory is not None:
        approved_paths.remove(f"{package_info_directory}/package-info.java")
    display_options = {} if legacy_index else {"approved_source_paths": approved_paths,
                                               "include_source_files": include_source_files}
    index = create_index(analysis, manifest, artifact, source_root, run_id, **display_options)
    approval = {
        "buildIdentity": {key: manifest[key] for key in BUILD_FIELDS}, "analysisRunId": run_id,
        "indexSha256": sha(canonical({key: value for key, value in index.items() if key != "indexSha256"})),
    }
    selected_type = "Ljava/lang/String;" if replacement else descriptor
    selected_line = target_string if replacement else target_primitive
    nested_owner = f"{owner_package}.CallBoundary${nested_type}"
    return Fixture(index, approval, analysis, artifact, source_root, _symbol(module, caller, "start", "()I"),
                   _symbol(module, callee, target_name, f"({selected_type})I"),
                   (caller_path, files[caller_path].index(call_line) + 1),
                   (callee_path, files[callee_path].index(selected_line) + 1),
                   _symbol(module, caller, "idle", "()V"),
                   _symbol(module, caller, "decide", "()I"),
                   _symbol(module, caller, "dispatch", "()I"),
                   _symbol(module, caller, "deferred", "()Ljava/lang/Runnable;"),
                   _symbol(module, caller, "many", "()V"),
                   _symbol(module, caller, "filtered", "()V"),
                   _symbol(module, filtered_class, "audit", "()V"),
                   _symbol(module, nested_owner, "rest", "()V"),
                   _symbol(module, nested_owner, "sibling", "()I"))
