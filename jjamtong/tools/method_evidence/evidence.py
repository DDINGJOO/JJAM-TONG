"""Fail-closed join of a verified artifact index and allowlisted OTLP span evidence.

Resource metadata is a caller assertion, not remote build provenance attestation.
The selected OTel agent supplies names but no JVM descriptors. Unique resolution
is therefore explicitly derived from this exact index, never reported as emitted.
"""
from collections import Counter
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from unicodedata import category
from urllib.parse import urlsplit

BUILD_FIELDS = ("repository", "revision", "build", "module", "artifactSha256")
RESOURCE_KEYS = {key: "jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key)
                 for key in BUILD_FIELDS}
RESOURCE_KEYS["configSha256"] = "jjamtong.config.sha256"
HEX64 = re.compile(r"^[0-9a-f]{64}$")
IDENTIFIER = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
MAX_BYTES = 10 * 1024 * 1024
TRACE_RECORD_LIMIT = 100
DIAGNOSTIC_PAGE_SIZE = 20
TRACE_CANDIDATE_LIMIT = 10000
_LABEL_PART = r"[A-Za-z0-9_][A-Za-z0-9_.+-]*"
_LABEL = re.compile(_LABEL_PART)
_NAMESPACED_LABEL = re.compile(rf"{_LABEL_PART}(?:/{_LABEL_PART})*")
_REPOSITORY_ALIAS = re.compile(rf"(?![A-Za-z]:){_LABEL_PART}:{_LABEL_PART}")
_HTTPS_AUTHORITY = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9.-]*|\[[A-Fa-f0-9:.]+\])(?::[0-9]+)?")
_SOURCE_PATH_POLICY = "verified-source-labels-v3"
_SOURCE_PATH_BRACKETS = {"(": ")", "[": "]"}

# Run only for local publication. The JDK parses verified copies without compiling
# or executing the analyzed app. Only matches against submitted labels go to stdout.
_JAVA_SOURCE_SCREEN = r'''
import com.sun.source.tree.*;
import com.sun.source.util.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.regex.*;
import javax.tools.*;

class SourceScreen {
    private static final Pattern SPACE = Pattern.compile("(?U)\\s+");
    private static final Pattern LITERALS_OR_COMMENTS = Pattern.compile(
        "\"\"\"(?:\\\\[\\s\\S]|(?!\"\"\")[^\\\\])*+\"\"\""
        + "|\"(?:\\\\[^\\r\\n]|[^\"\\\\\\r\\n])*+\""
        + "|'(?:\\\\[^\\r\\n]|[^'\\\\\\r\\n])*+'"
        + "|(?<comment>//[^\\r\\n]*|/\\*[\\s\\S]*?\\*/)");

    public static void main(String[] args) throws IOException {
        var input = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        var labels = new HashSet<>(input.lines().toList());
        var compiler = ToolProvider.getSystemJavaCompiler();
        try (var files = compiler.getStandardFileManager(null, Locale.ROOT, StandardCharsets.UTF_8);
             var entries = Files.list(Path.of("sources"));
             var output = new PrintWriter(System.out, false, StandardCharsets.UTF_8)) {
            for (var entry : entries.toList()) {
                var diagnostics = new DiagnosticCollector<JavaFileObject>();
                var task = (JavacTask) compiler.getTask(null, files, diagnostics,
                    List.of("-proc:none", "--source", args[0]), null, files.getJavaFileObjects(entry));
                var units = task.parse().iterator();
                var unit = units.next();
                if (units.hasNext() || diagnostics.getDiagnostics().stream()
                        .anyMatch(diagnostic -> diagnostic.getKind() == Diagnostic.Kind.ERROR)) {
                    throw new IllegalArgumentException();
                }

                String body = unit.getSourceFile().getCharContent(false).toString();
                body.lines().forEach(line -> check(line, labels, output));
                var positions = Trees.instance(task).getSourcePositions();
                new TreePathScanner<Void, Void>() {
                    @Override
                    public Void scan(Tree tree, Void unused) {
                        if (tree instanceof PackageTree || tree instanceof ImportTree
                                || (tree instanceof StatementTree && !(tree instanceof BlockTree)
                                    && !(tree instanceof ClassTree))
                                || isCompoundExpression(tree)) {
                            long start = positions.getStartPosition(unit, tree);
                            long end = positions.getEndPosition(unit, tree);
                            if (end == Diagnostic.NOPOS && (isImplicitRecordParameter(tree, start)
                                    || isImplicitEnumInitializer(tree, start))) {
                                return null;
                            }
                            if (start < 0 || end < start || end > body.length()) {
                                throw new IllegalArgumentException();
                            }
                            String text = body.substring((int) start, (int) end);
                            check(text, labels, output);
                            var tokens = LITERALS_OR_COMMENTS.matcher(text);
                            String uncommented = tokens.replaceAll(match -> Matcher.quoteReplacement(
                                tokens.group("comment") == null ? match.group() : " "));
                            check(uncommented, labels, output);
                            if (text.contains("\\u")) {
                                check(tree.toString(), labels, output);
                            }
                        }
                        return super.scan(tree, unused);
                    }

                    private boolean isImplicitRecordParameter(Tree tree, long start) {
                        // javac copies record components into a compact constructor's parameters.
                        // The copies start in the record header, which is visited separately.
                        var parent = getCurrentPath();
                        return start >= 0 && tree instanceof VariableTree
                            && parent.getLeaf() instanceof MethodTree constructor
                            && constructor.getReturnType() == null
                            && parent.getParentPath().getLeaf().getKind() == Tree.Kind.RECORD
                            && constructor.getParameters().contains(tree)
                            && start < positions.getStartPosition(unit, constructor);
                    }

                    private boolean isImplicitEnumInitializer(Tree tree, long start) {
                        // javac inserts a constructor node for an enum constant with no
                        // arguments or class body, even when it has written parentheses.
                        // The enclosing constant's range has already been screened.
                        var parent = getCurrentPath();
                        return start >= 0 && tree instanceof NewClassTree initializer
                            && parent.getLeaf() instanceof VariableTree constant
                            && parent.getParentPath().getLeaf() instanceof ClassTree owner
                            && owner.getKind() == Tree.Kind.ENUM
                            && constant.getInitializer() == initializer
                            && initializer.getEnclosingExpression() == null && initializer.getTypeArguments().isEmpty()
                            && initializer.getArguments().isEmpty() && initializer.getClassBody() == null
                            && positions.getStartPosition(unit, constant) <= start
                            && start < positions.getEndPosition(unit, constant)
                            && initializer.getIdentifier() instanceof IdentifierTree type
                            && type.getName().contentEquals(owner.getSimpleName())
                            && positions.getStartPosition(unit, type) == start
                            && positions.getEndPosition(unit, type) == Diagnostic.NOPOS;
                    }
                }.scan(unit, null);
            }
            if (output.checkError()) throw new IOException();
        }
    }

    private static boolean isCompoundExpression(Tree tree) {
        if (!(tree instanceof ExpressionTree) || tree instanceof LiteralTree) return false;
        // Java identifiers and qualified names can also be ordinary source path components.
        while (tree instanceof MemberSelectTree member) tree = member.getExpression();
        return !(tree instanceof IdentifierTree);
    }

    private static void check(String source, Set<String> labels, PrintWriter output) {
        String text = SPACE.matcher(source).replaceAll(" ").trim();
        if (labels.remove(text)) output.println(text);
        if (text.endsWith(";")) {
            String statement = text.substring(0, text.length() - 1).stripTrailing();
            if (labels.remove(statement)) output.println(statement);
        }
    }
}
'''


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def file_digest(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def build_identity(value):
    result = {}
    for key in BUILD_FIELDS:
        item = value.get(key)
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            raise ValueError("Missing or invalid build field: " + key)
        result[key] = item
    result["artifactSha256"] = result["artifactSha256"].lower()
    if not HEX64.fullmatch(result["artifactSha256"]):
        raise ValueError("Invalid artifact digest")
    return result


def method_key(method):
    return tuple(method[key] for key in ("module", "class", "name", "descriptor"))


def _valid_source_label_characters(text, punctuation):
    return all(character.isalnum() or character in punctuation or category(character) in {"Mn", "Mc"}
               for character in text)


def _valid_source_label_part(part):
    return (bool(part) and (part[0].isalnum() or part[0] == "_") and not part.endswith(" ")
            and _valid_source_label_characters(part[1:], " _.+-"))


def _valid_source_module(module):
    """Validate an exact module identifier that can be shown in source navigation."""
    if not isinstance(module, str) or len(module) > 4096 or not module.isprintable():
        return False
    if module.startswith(":"):
        from jjamtong.tools.build_inventory.evaluated_gradle import _project_path

        try:
            _project_path(module)
        except ValueError:
            return False
        # Gradle's project-path grammar also accepts source syntax in a segment.
        return (not {".", ".."}.intersection(module.split(":"))
                and _valid_source_label_characters(module, " :_.+-@~"))
    return all(map(_valid_source_label_part, module.split(":" if ":" in module else "/")))


def _valid_source_build_label(label):
    """Use the same display-safe build name for publication and navigation."""
    if not isinstance(label, str) or not label or len(label) > 4096:
        return False
    if "/" in label:
        return _NAMESPACED_LABEL.fullmatch(label) is not None
    return _valid_source_label_part(label)


def _valid_source_repository(repository):
    if _NAMESPACED_LABEL.fullmatch(repository) or _REPOSITORY_ALIAS.fullmatch(repository):
        return True
    if not repository.isprintable() or any(character.isspace() or character in "?#" for character in repository):
        return False
    try:
        url = urlsplit(repository)
        port = url.port
    except ValueError:
        return False
    return (url.scheme == "https" and _HTTPS_AUTHORITY.fullmatch(url.netloc) is not None
            and (port is None or port > 0) and _NAMESPACED_LABEL.fullmatch(url.path.removeprefix("/")) is not None)


def _source_display_metadata(index):
    """The free-form provenance labels shared by the publisher and public readers."""
    build, config = index["buildIdentity"], index["config"]
    return {
        "repository": build["repository"], "revision": build["revision"],
        "build": build["build"], "module": build["module"],
        "analysisRunId": index["analysisRunId"], "adapterVersion": config["adapter"],
        "analyzerVersion": config["tools"]["javaparser"]["version"],
    }


def _source_display_metadata_issue(labels):
    validators = {
        "repository": _valid_source_repository, "revision": _LABEL.fullmatch,
        "build": _valid_source_build_label, "module": _valid_source_module,
        "analysisRunId": IDENTIFIER.fullmatch, "adapterVersion": _LABEL.fullmatch,
        "analyzerVersion": _LABEL.fullmatch,
    }
    for field, validate in validators.items():
        value = labels[field]
        if not isinstance(value, str) or len(value) > 4096 or not validate(value):
            return field
    return None


def _source_path_shape(path):
    """Check the syntax of an exact, source-root-relative Java file path."""
    return (isinstance(path, str) and len(path) <= 4096 and path.endswith(".java")
            and path.isprintable() and "\\" not in path and ":" not in path
            and all(part not in {"", ".", ".."} for part in path.split("/")))


def _source_display_path_shape(path):
    if not _source_path_shape(path):
        return False
    for part in path.split("/"):
        # A space before a slash can introduce a second, absolute path label.
        if not part.strip() or part.endswith(" ") or not _valid_source_label_characters(part, " _.$+-@~()[]"):
            return False
        # Brackets used as labels must open and close in the same component.
        if "()" in part or "[]" in part:
            return False
        closing = []
        for character in part:
            if character in _SOURCE_PATH_BRACKETS:
                closing.append(_SOURCE_PATH_BRACKETS[character])
            elif character in ")]" and (not closing or character != closing.pop()):
                return False
        if closing:
            return False
    return True


def _source_display_parts(value):
    return {value, *(part for part in re.split(r"[/:]", value) if part)}


def _screen_source_labels(root, sources, labels, language_level):
    """Check display text and its components against the verified Java files."""
    by_text = {}
    for label in labels:
        parts = _source_display_parts(label)
        if label.endswith(".java"):
            parts.add(label.rsplit("/", 1)[-1].removesuffix(".java"))
        for part in parts:
            by_text.setdefault(" ".join(part.split()), set()).add(label)
    release = {"JAVA_17": "17", "JAVA_21": "21"}.get(language_level) if isinstance(language_level, str) else None
    if release is None:
        raise ValueError("Java source level unavailable for display screening")
    home = (os.environ.get("JDK21_HOME") or os.environ.get("JAVA_HOME")
            or (os.environ.get("JDK17_HOME") if release == "17" else None))
    java = str((Path(home) / "bin/java").absolute()) if home else "java"
    launcher_options = {"JDK_JAVA_OPTIONS", "JDK_JAVAC_OPTIONS", "JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "CLASSPATH"}
    environment = {key: value for key, value in os.environ.items() if key not in launcher_options}
    try:
        with tempfile.TemporaryDirectory(prefix="source-display-") as directory:
            scratch = Path(directory)
            (scratch / "SourceScreen.java").write_text(_JAVA_SOURCE_SCREEN, encoding="utf-8")
            (scratch / "sources").mkdir()
            for number, (path, signature) in enumerate(sources.items()):
                body = (Path(root) / path).read_bytes()
                if hashlib.sha256(body).hexdigest() != signature:
                    raise ValueError("Source bytes changed during display screening")
                (scratch / "sources" / f"{number}.java").write_bytes(body.removeprefix(b"\xef\xbb\xbf"))
            result = subprocess.run([java, "-XX:ActiveProcessorCount=2", "--source", "17", "SourceScreen.java", release],
                                    cwd=scratch, env=environment, input="\n".join(by_text).encode(),
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=60)
        return {label for match in result.stdout.decode("utf-8").splitlines() for label in by_text[match]}
    except (KeyError, OSError, UnicodeError, subprocess.SubprocessError):
        raise ValueError("Java source ranges unavailable for display screening") from None


def _publish_source_locations(parser, paths, source_groups):
    published = dict(parser)
    group_fields = {"sourceGroup", "callLineGroup"}
    location_fields = {"source", "line", "column"} | group_fields
    call_line_groups = {}
    for field in ("methods", "calls", "unresolved", "excluded"):
        if field not in parser:
            continue
        rows = []
        for row in parser[field]:
            if isinstance(row, dict) and location_fields & row.keys():
                path = row.get("source")
                if isinstance(path, str) and path in paths:
                    row = {key: value for key, value in row.items() if key not in group_fields}
                else:
                    group = source_groups.get(path) if isinstance(path, str) else None
                    line = row.get("line")
                    row = {key: value for key, value in row.items() if key not in location_fields}
                    if group is not None:
                        row["sourceGroup"] = group
                        if field == "calls" and type(line) is int and line > 0:
                            # Preserve same-line equality without storing the source position.
                            row["callLineGroup"] = call_line_groups.setdefault((group, line), len(call_line_groups) + 1)
            rows.append(row)
        published[field] = rows
    return published


def _source_files(root):
    root = Path(root)
    files = {}
    for path in root.rglob("*.java"):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Expected regular Java source files")
        files[path.relative_to(root).as_posix()] = file_digest(path)
    return files


def _tree_digest(files):
    # Match the Java adapter's full POSIX path order, not pathlib component order.
    entries = (path + "\0" + files[path] + "\n" for path in sorted(files))
    return hashlib.sha256("".join(entries).encode()).hexdigest()


def source_digest(root):
    return _tree_digest(_source_files(root))


def _screened_source_display(index, root, files, paths):
    labels = _source_display_metadata(index)
    if _source_display_metadata_issue(labels) is not None:
        raise ValueError("Source-navigation metadata failed display screening")
    if not isinstance(paths, (list, tuple, set, frozenset)):
        raise ValueError("Expected a collection of approved source paths")
    approved = set()
    for path in paths:
        if not isinstance(path, str) or path not in files or path in approved:
            raise ValueError("Invalid approved source path")
        approved.add(path)
    candidates = {path for path in approved if _source_display_path_shape(path)}
    metadata = set(labels.values())
    tools = index.get("staticEvidence")
    parser = tools.get("javaparser") if isinstance(tools, dict) else None
    language_level = parser.get("languageLevel") if isinstance(parser, dict) else None
    withheld = _screen_source_labels(root, files, candidates | metadata, language_level)
    if metadata & withheld:
        raise ValueError("Source-navigation metadata failed display screening")
    return {"policy": _SOURCE_PATH_POLICY, "paths": sorted(candidates - withheld), "metadataSha256": digest(labels)}


def approve_source_display(index, sources, approved_source_paths):
    """Screen display labels for an already selected v1 index with verified local source."""
    validate_index(index)
    files = _source_files(sources)
    if not files or index["input"]["sourceTreeSha256"] != _tree_digest(files):
        raise ValueError("Analysis source bytes mismatch")
    display = _screened_source_display(index, sources, files, approved_source_paths)
    return dict(display, indexSha256=index["indexSha256"])


def create_index(analysis, manifest, artifact, sources, run_id, *, include_source_files=False,
                 approved_source_paths=None):
    """Publish a verified snapshot of static evidence.

    For terminal navigation, pass exact relative paths independently approved
    for display. The publisher screens paths and provenance labels against
    the verified source. The default index keeps the original analyzer
    evidence. Use approve_source_display for terminal approval of that index.
    Other JavaParser locations use index-local groups for verified files and
    for the original lines of resolved calls. A full inventory requires every path to pass.
    """
    if not IDENTIFIER.fullmatch(run_id):
        raise ValueError("Invalid analysis run ID")
    identity = build_identity(manifest)
    public = include_source_files or approved_source_paths is not None
    if public:
        # The declaration consumer owns the source-navigation scope contract.
        from .declaration_lookup import _validate_source_scope

        if not _valid_source_module(identity["module"]):
            raise ValueError("Invalid source-navigation module")
        if not _valid_source_build_label(identity["build"]):
            raise ValueError("Invalid source-navigation build label")
        _validate_source_scope(analysis.get("scope"), require_exclusions=True)
    if manifest.get("sourceState") != "clean":
        raise ValueError("Final evidence requires a clean-source manifest")
    if analysis.get("schema") != "jjamtong.methods.v1" or analysis.get("module") != identity["module"]:
        raise ValueError("Unsupported schema or module")
    if build_identity(analysis.get("metadata", {})) != identity:
        raise ValueError("Analysis/manifest build mismatch")
    if file_digest(artifact) != identity["artifactSha256"] or analysis["input"]["artifactSha256"] != identity["artifactSha256"]:
        raise ValueError("Artifact bytes mismatch")
    actual_sources = _source_files(sources)
    if analysis["input"]["sourceTreeSha256"] != _tree_digest(actual_sources):
        raise ValueError("Analysis source bytes mismatch")
    listed = manifest.get("sourceFiles")
    if not actual_sources or not isinstance(listed, list):
        raise ValueError("Build manifest source set mismatch")
    seen = set()
    for entry in listed:
        path = entry.get("path") if isinstance(entry, dict) else None
        if (not isinstance(path, str) or path in seen or path not in actual_sources
                or entry.get("sha256") != actual_sources[path]):
            raise ValueError("Build manifest source entry mismatch or duplicate")
        seen.add(path)
    if seen != actual_sources.keys():
        raise ValueError("Build manifest source set mismatch")
    tools = analysis["tools"]
    if set(tools) != {"javaparser", "wala"}:
        raise ValueError("Expected the two experimental static adapters")
    config = {"scope": analysis["scope"], "schema": analysis["schema"],
              "adapter": analysis["provenance"]["adapterVersion"],
              "tools": {key: {field: value.get(field) for field in
                               ("version", "algorithm", "entrypoints", "reflectionPolicy")}
                        for key, value in tools.items()}}
    inputs = dict(analysis["input"])
    inputs.pop("sourceFiles", None)
    inputs.pop("displaySourcePaths", None)
    inputs.pop("sourcePathPolicy", None)
    display = None
    display_paths = set()
    if approved_source_paths is not None:
        display = _screened_source_display(
            {"buildIdentity": identity, "config": config, "analysisRunId": run_id, "staticEvidence": tools},
            sources, actual_sources, approved_source_paths,
        )
        display_paths = set(display["paths"])
        inputs["displaySourcePaths"] = display["paths"].copy()
        inputs["sourcePathPolicy"] = _SOURCE_PATH_POLICY
    if include_source_files:
        if display_paths != actual_sources.keys():
            raise ValueError("Source file inventory requires display approval for every path")
        inputs["sourceFiles"] = [
            {"path": path, "sha256": sha256} for path, sha256 in sorted(actual_sources.items())
        ]
    if approved_source_paths is not None:
        hidden = sorted(actual_sources.keys() - display_paths)
        source_groups = {path: group for group, path in enumerate(hidden, 1)}
        tools = dict(tools, javaparser=_publish_source_locations(tools["javaparser"], display_paths, source_groups))
    methods = {}
    for tool in tools.values():
        for item in tool["methods"]:
            key = method_key(item)
            if key[0] != identity["module"] or not all(isinstance(v, str) and v for v in key):
                raise ValueError("Invalid method identity")
            methods[key] = dict(zip(("module", "class", "name", "descriptor"), key))
    if not methods:
        raise ValueError("Empty method inventory is not successful analysis")
    result = {"schema": "jjamtong.method-index.v1", "analysisRunId": run_id,
              "buildIdentity": identity, "configSha256": digest(config), "config": config,
              "input": inputs, "provenance": analysis["provenance"],
              "methods": [methods[key] for key in sorted(methods)],
              "staticEvidence": tools, "limitations": analysis["limitations"],
              "identityAssurance": "local bytes checked against caller-supplied manifest; not build attestation"}
    if display is not None:
        result["sourceDisplay"] = display
    result["indexSha256"] = digest(result)
    return result


def _validate_index_digests(index):
    body = {key: value for key, value in index.items() if key != "indexSha256"}
    if index.get("schema") != "jjamtong.method-index.v1" or digest(body) != index.get("indexSha256"):
        raise ValueError("Index digest or schema mismatch")
    if digest(index["config"]) != index["configSha256"]:
        raise ValueError("Altered configuration")


def validate_index(index):
    _validate_index_digests(index)
    build_identity(index["buildIdentity"])
    if not index.get("methods"):
        raise ValueError("Missing inventory")
    return index


def save_index(index, store):
    validate_index(index)
    run_id = index["analysisRunId"]
    if not IDENTIFIER.fullmatch(run_id):
        raise ValueError("Invalid analysis run ID")
    destination = Path(store) / (run_id + ".json")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive create: no implicit overwrite or latest-pointer mutation.
    data = json.dumps(index, ensure_ascii=False, separators=(",", ":"))
    if len(data.encode()) > MAX_BYTES:
        raise ValueError("Index exceeds 10 MiB")
    descriptor, temporary = tempfile.mkstemp(prefix=".index-", dir=destination.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, destination)  # atomic publish; fails if this run already exists
    finally:
        Path(temporary).unlink()
    return destination


def load_index(store, run_id):
    if not IDENTIFIER.fullmatch(run_id):
        raise ValueError("Invalid analysis run ID")
    destination = Path(store) / (run_id + ".json")
    if not destination.is_file():
        return None
    if destination.stat().st_size > MAX_BYTES:
        raise ValueError("Index exceeds 10 MiB")
    index = validate_index(json.loads(destination.read_text()))
    if index["analysisRunId"] != run_id:
        raise ValueError("Analysis run mismatch")
    return index


def _valid_key(key):
    return (isinstance(key, (tuple, list)) and len(key) == 4
            and all(isinstance(v, str) and v.strip() for v in key))


def _record_key(record):
    if isinstance(record, dict):
        key = tuple(record.get(field) for field in ("module", "class", "name", "descriptor"))
        if _valid_key(key):
            return key
    return None


def _declaration(tool, key):
    if not isinstance(tool, dict) or not isinstance(tool.get("methods"), list):
        return "NOT_COLLECTED"
    matches = []
    for method in tool["methods"]:
        candidate = _record_key(method)
        if candidate is None:
            return "UNKNOWN"
        if candidate == key:
            matches.append(method)
    if not matches:
        return "NOT_INDEXED"
    if len(matches) > 1:
        return "AMBIGUOUS"
    flags = tuple(matches[0].get(field) for field in ("hasBody", "abstract", "native"))
    if not all(type(v) is bool for v in flags):
        return "UNKNOWN"
    return {(True, False, False): "WITH_BODY", (False, True, False): "ABSTRACT",
            (False, False, True): "NATIVE"}.get(flags, "UNKNOWN")


def _diagnostic_pages(records, key, offset, *, inventory=None):
    """Page missing and ambiguous endpoints independently in one pass over calls."""
    if not isinstance(records, list):
        return None
    pages = {name: {"count": 0, "sites": [], "offset": offset}
             for name in (("danglingCalls", "ambiguousCalls") if inventory is not None else ("reported",))}

    def add(group, reason, **counts):
        page = pages[group]
        if offset <= page["count"] < offset + DIAGNOSTIC_PAGE_SIZE:
            site = {"reason": reason, **counts}
            for name in ("line", "column", "bytecodeIndex"):
                if name in record:
                    site[name] = record[name]
            if target:
                site["target"] = list(target)
            page["sites"].append(site)
        page["count"] += 1

    for record in records:
        if not isinstance(record, dict):
            return None
        caller = _record_key(record.get("caller"))
        target = _record_key(record.get("target"))
        if ("caller" in record and caller is None) or ("target" in record and target is None):
            return None
        # Match the index contract. Producers use -1 for an unknown location.
        for name in ("line", "bytecodeIndex"):
            if name in record and (type(record[name]) is not int or record[name] < -1):
                return None
        if "column" in record and (type(record["column"]) is not int or record["column"] <= 0
                                   or record.get("line", -1) <= 0):
            return None
        if inventory is None:
            reason = record.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                return None
            if caller == key:
                add("reported", reason)
            continue
        if caller is None or target is None:
            return None
        if caller != key:
            continue
        callers, targets = inventory[caller], inventory[target]
        if not callers:
            add("danglingCalls", "CALLER_NOT_INDEXED" if targets else "CALLER_AND_TARGET_NOT_INDEXED")
        elif not targets:
            add("danglingCalls", "TARGET_NOT_INDEXED")
        if callers > 1 or targets > 1:
            add("ambiguousCalls", "AMBIGUOUS_DECLARATION", callerCount=callers, targetCount=targets)

    for page in pages.values():
        end = offset + len(page["sites"])
        page["truncated"] = page["count"] > len(page["sites"])
        page["nextOffset"] = end if end < page["count"] else None
    return pages


def _call_diagnostics(tool, key, offset):
    if not isinstance(tool, dict):
        tool = {}
    result = {"danglingCalls": None, "ambiguousCalls": None}
    for field in ("unresolved", "excluded"):
        pages = _diagnostic_pages(tool.get(field), key, offset)
        result[field] = pages["reported"] if pages else None
    if isinstance(tool.get("methods"), list):
        inventory = Counter(_record_key(m) for m in tool["methods"])
        if None not in inventory and all(item[0] == key[0] for item in inventory):
            pages = _diagnostic_pages(tool.get("calls"), key, offset, inventory=inventory)
            if pages:
                result.update(pages)
    return result


def declaration_evidence(index, key, *, diagnostic_offset=0):
    """Compare exact declarations without inferring execution from static calls."""
    if type(diagnostic_offset) is not int or diagnostic_offset < 0:
        raise ValueError("Expected a nonnegative diagnostic offset")
    if index is None:
        return {"status": "UNRESOLVED", "reason": "HISTORY_NOT_COLLECTED"}
    validate_index(index)
    if not _valid_key(key):
        raise ValueError("Expected a full method key")
    key = tuple(key)
    result = {"analysisRunId": index["analysisRunId"], "indexSha256": index["indexSha256"],
              "buildIdentity": index["buildIdentity"], "method": list(key)}
    if key[0] != index["buildIdentity"]["module"]:
        return dict(result, status="MISMATCH", reason="MODULE_MISMATCH")
    tools = index.get("staticEvidence")
    if not isinstance(tools, dict):
        tools = {}
    source = _declaration(tools.get("javaparser"), key)
    bytecode = _declaration(tools.get("wala"), key)
    known = {"WITH_BODY", "ABSTRACT", "NATIVE"}
    status = "UNRESOLVED"
    if source in known or bytecode in known:
        status = "MATCHED" if source == bytecode else "PARTIAL"
    if status == "MATCHED" and sum(_record_key(m) == key for m in index["methods"]) != 1:
        status = "PARTIAL"
    diagnostics = {name: _call_diagnostics(tools.get(name), key, diagnostic_offset)
                   for name in ("javaparser", "wala")}
    return dict(result, status=status, javaparser=source, wala=bytecode, callDiagnostics=diagnostics)


def attributes(values):
    result = {}
    for item in values:
        key, value = item.get("key"), item.get("value", {})
        if key in result:
            raise ValueError("Duplicate OTLP attribute")
        if "stringValue" in value:
            result[key] = value["stringValue"]
    return result


def valid_id(value, size):
    return (isinstance(value, str) and re.fullmatch("[0-9a-f]{" + str(size) + "}", value)
            is not None and int(value, 16) != 0)


def read_otlp(path):
    """Read logging-otlp ResourceSpans messages, discarding all payload fields.

    A byte limit is a persistence boundary, not a claim that the application or
    SDK has stopped generating spans. Raw test logs remain private/ignored.
    """
    spans, reasons, consumed = [], [], 0
    # A caller may already have verified the digest of these exact bytes.
    with (BytesIO(path) if isinstance(path, bytes) else Path(path).open("rb")) as stream:
        while True:
            raw = stream.readline(MAX_BYTES + 1)
            if not raw:
                break
            consumed += len(raw)
            if consumed > MAX_BYTES:
                reasons.append("OUTPUT_BYTE_LIMIT")
                break
            line = raw.decode("utf-8", errors="replace")
            start = line.find("{")
            if start < 0:
                continue
            try:
                message = json.loads(line[start:])
            except json.JSONDecodeError:
                continue
            if not isinstance(message, dict) or "resource" not in message or "scopeSpans" not in message:
                continue
            try:
                raw_resource = attributes(message["resource"].get("attributes", []))
            except ValueError:
                reasons.append("DUPLICATE_RESOURCE_ATTRIBUTE")
                continue
            resource = {key: raw_resource[value] for key, value in RESOURCE_KEYS.items() if value in raw_resource}
            for scope in message["scopeSpans"]:
                for span in scope.get("spans", []):
                    try:
                        attrs = attributes(span.get("attributes", []))
                    except ValueError:
                        reasons.append("DUPLICATE_SPAN_ATTRIBUTE")
                        continue
                    trace, span_id = span.get("traceId"), span.get("spanId")
                    parent = span.get("parentSpanId") or None
                    if not valid_id(trace, 32) or not valid_id(span_id, 16) or (parent and not valid_id(parent, 16)):
                        reasons.append("INVALID_SPAN_ID")
                        continue
                    links = [{"traceId": link["traceId"], "spanId": link["spanId"]}
                             for link in span.get("links", [])
                             if valid_id(link.get("traceId"), 32) and valid_id(link.get("spanId"), 16)]
                    spans.append({"traceId": trace, "spanId": span_id, "parentSpanId": parent,
                                  "resource": resource, "class": attrs.get("code.namespace"),
                                  "method": attrs.get("code.function"), "links": links,
                                  "startTimeUnixNano": span.get("startTimeUnixNano"),
                                  "endTimeUnixNano": span.get("endTimeUnixNano"),
                                  "error": span.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")})
    return {"spans": spans, "collectionReasons": sorted(set(reasons)), "consumedBytes": consumed,
            "policy": "allowlist-v1; arguments, return bodies, SQL, URL, events and exception messages discarded"}


def _scope_rejection(resource, identity, telemetry_config):
    try:
        observed = build_identity(resource)
    except ValueError:
        return "MISSING_BUILD_IDENTITY"
    if observed != identity:
        return "BUILD_IDENTITY_MISMATCH"
    config = resource.get("configSha256")
    if not isinstance(config, str) or not HEX64.fullmatch(config):
        return "MISSING_CAPTURE_TELEMETRY_CONFIG"
    if config != telemetry_config:
        return "TELEMETRY_CONFIG_MISMATCH"
    return None


def _trace_symbol_issue(methods, key):
    """A descriptor-free span needs one complete, matching declaration."""
    if not isinstance(methods, list):
        return "METHOD_NOT_INDEXED"
    name = key[1:3]
    found = False
    possible = 0
    for method in methods:
        candidate = _record_key(method)
        if candidate is None:
            return "METHOD_NOT_INDEXED"
        if candidate[1:3] == name:
            possible += 1
            found = found or candidate == key
    if not found:
        return "METHOD_NOT_INDEXED"
    if possible > 1:
        return "AMBIGUOUS_CODE_SYMBOL"
    return None


def method_trace_candidates(index, collection, analyzer, key, telemetry_config, limit, offset):
    """Find Trace IDs whose scoped, deduplicated detail can show this method."""
    def response(status, reasons, counts=None):
        counts = counts or {}
        ids = sorted(counts)[:TRACE_CANDIDATE_LIMIT]
        return {"status": status, "reasons": sorted(reasons),
                "traces": [{"traceId": trace_id, "matchingSpanRecords": counts[trace_id]}
                           for trace_id in ids[offset:offset + limit]],
                "hasMore": len(ids) > offset + limit, "offset": offset, "limit": limit}

    tools = index.get("staticEvidence")
    tool = tools.get(analyzer) if isinstance(tools, dict) else None
    methods = tool.get("methods") if isinstance(tool, dict) else None
    issue = _trace_symbol_issue(methods, key)
    if issue:
        return response("UNRESOLVED", {issue})
    if collection is None:
        return response("UNRESOLVED", {"TRACE_CAPTURE_NOT_CONFIGURED"})
    if not isinstance(telemetry_config, str) or not HEX64.fullmatch(telemetry_config):
        return response("UNRESOLVED", {"MISSING_TELEMETRY_CONFIG"})
    issue = _trace_symbol_issue(index.get("methods"), key)
    if issue:
        return response("UNRESOLVED", {issue})

    name = key[1:3]
    collection_reasons = set(collection["collectionReasons"])
    scope_reasons, seen, conflicts = set(), {}, set()
    counts = {}
    for item in collection["spans"]:
        matches_name = (item["class"], item["method"]) == name
        rejection = _scope_rejection(item["resource"], index["buildIdentity"], telemetry_config)
        if rejection:
            if matches_name:
                scope_reasons.add(rejection)
            continue
        trace_id, span_id = item["traceId"], item["spanId"]
        trace_spans = seen.setdefault(trace_id, {})
        previous = trace_spans.get(span_id)
        if previous is not None:
            if previous != item:
                conflicts.add(trace_id)
                if matches_name or (previous["class"], previous["method"]) == name:
                    collection_reasons.add("CONFLICTING_SPAN_REPLAY")
            continue
        trace_spans[span_id] = item
        if matches_name:
            if len(trace_spans) <= TRACE_RECORD_LIMIT:
                counts[trace_id] = counts.get(trace_id, 0) + 1
            else:
                collection_reasons.add("PER_TRACE_RECORD_LIMIT")

    for trace_id in conflicts & counts.keys():
        del counts[trace_id]
        collection_reasons.add("CONFLICTING_SPAN_REPLAY")

    if len(counts) > TRACE_CANDIDATE_LIMIT:
        collection_reasons.add("TRACE_CANDIDATE_LIMIT")
    reasons = collection_reasons | scope_reasons
    if counts:
        return response("PARTIAL" if reasons else "MATCHED", reasons, counts)
    unknown_scope = {"MISSING_BUILD_IDENTITY", "MISSING_CAPTURE_TELEMETRY_CONFIG"}
    if collection_reasons or scope_reasons & unknown_scope:
        return response("UNRESOLVED", reasons)
    if scope_reasons:
        return response("MISMATCH", scope_reasons)
    return response("EMPTY", {"NO_MATCHING_SPANS"})


def query(index, collection, trace_id, telemetry_config=None, per_trace_limit=TRACE_RECORD_LIMIT):
    if not valid_id(trace_id, 32) or not isinstance(per_trace_limit, int) or per_trace_limit < 1:
        raise ValueError("Invalid trace ID or collection limit")
    if index is None:
        return {"status": "UNRESOLVED", "reason": "HISTORY_NOT_COLLECTED", "traceId": trace_id}
    validate_index(index)
    if not isinstance(telemetry_config, str) or not HEX64.fullmatch(telemetry_config):
        return {"status": "UNRESOLVED", "reason": "MISSING_TELEMETRY_CONFIG",
                "traceId": trace_id, "analysisRunId": index["analysisRunId"]}
    reasons = set(collection["collectionReasons"])
    candidates = {}
    for item in index["methods"]:
        candidates.setdefault((item["class"], item["name"]), []).append(item)
    selected, seen, rejected = [], {}, []
    for item in collection["spans"]:
        if item["traceId"] != trace_id:
            continue
        rejection = _scope_rejection(item["resource"], index["buildIdentity"], telemetry_config)
        if rejection:
            # Preserve the existing detail response's reason codes.
            if rejection == "MISSING_CAPTURE_TELEMETRY_CONFIG":
                rejection = "TELEMETRY_CONFIG_MISMATCH"
            rejected.append({"spanId": item["spanId"], "reason": rejection})
            continue
        span_id = item["spanId"]
        if span_id in seen:
            if seen[span_id] != item:
                raise ValueError("Conflicting span replay")
            continue
        seen[span_id] = item
        if len(selected) >= per_trace_limit:
            reasons.add("PER_TRACE_RECORD_LIMIT")
            continue
        possible = candidates.get((item["class"], item["method"]), [])
        record = dict(item)
        record["symbolCandidates"] = possible
        record["symbolStatus"] = ("unique-name-resolved" if len(possible) == 1
                                  else "UNRESOLVED_CODE_SYMBOL")
        record["symbolReason"] = ("sole class/name candidate in this exact index; descriptor derived"
                                  if len(possible) == 1 else "OTel method span supplies no JVM descriptor")
        selected.append(record)
    present = {item["spanId"] for item in selected}
    edges = [{"parentSpanId": item["parentSpanId"], "childSpanId": item["spanId"],
              "relation": "observed-span-parent", "parentState": "collected" if item["parentSpanId"] in present
              else "external-or-not-collected"}
             for item in selected if item["parentSpanId"]]
    if any(edge["parentState"] == "external-or-not-collected" for edge in edges):
        reasons.add("PARENT_EXTERNAL_OR_NOT_COLLECTED")
    reasons.update(item["reason"] for item in rejected)
    if not selected:
        reasons.add("NO_MATCHING_SPANS")
    # Missing spans alone cannot distinguish sampling, out-of-scope, native,
    # exporter loss or an unexecuted path. Independent controls supply that cause.
    return {"status": "OBSERVED" if selected and not reasons else "PARTIAL" if selected else
            "MISMATCH" if "BUILD_IDENTITY_MISMATCH" in reasons else "UNRESOLVED",
            "traceId": trace_id, "analysisRunId": index["analysisRunId"],
            "indexSha256": index["indexSha256"], "analysisConfigSha256": index["configSha256"],
            "buildIdentity": index["buildIdentity"], "spans": selected, "edges": edges,
            "rejected": rejected, "collectionReasons": sorted(reasons),
            "limitations": ["Span parentage is observed context, not proof of a synchronous source call.",
                            "No spans does not prove non-execution; collection completeness needs an independent oracle."]}
