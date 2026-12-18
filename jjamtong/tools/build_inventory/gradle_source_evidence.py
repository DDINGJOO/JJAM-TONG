"""Check the owner-exported Gradle evidence for a source-only collection."""

from hashlib import sha256
from pathlib import Path, PurePosixPath

from jjamtong.tools.boot_evidence import git
from jjamtong.tools.service_analysis.collect import CollectionBudgets, git_identity, selected_source_inputs

from .evaluated_gradle import to_build_manifest
from .inventory import canonical_json, capture
from .source_layout import to_source_layout

SCHEMA = "jjamtong.gradle-source-evidence.v1"


def _layout_by_module(layout):
    return {item["id"]: sorted(item["sourceRoots"]) for item in layout["modules"]}


def _check_index_visibility(root, layout):
    roots = [path for module in layout["modules"] for path in module["sourceRoots"]]
    flags = git(root, "--literal-pathspecs", "ls-files", "-v", "-z", "--", *roots)
    for entry in flags.split("\0"):
        if entry.endswith(".java") and (entry[0] == "S" or entry[0].islower()):
            raise ValueError("Selected Java inputs are hidden from Git worktree checks")


def _selected_files(provenance, declarations, selection, entries):
    modules = {item["id"]: item for item in provenance["modules"]}
    roots = {}
    expected = {}
    for module in declarations["modules"]:
        chosen = selection.get(module["id"], ())
        if not chosen:
            continue
        model = modules.get(module["id"])
        if not model or model["status"] != "evaluated":
            raise ValueError("Selected Gradle module was not evaluated")
        source_sets = {item["name"]: item["sources"] for item in model["sourceSets"]}
        for declared in module["sourceSets"]:
            name = declared["name"]
            if name not in chosen:
                continue
            sources = source_sets.get(name)
            if not sources or sources["state"] != "present":
                raise ValueError("Selected Gradle source set has no file evidence")
            identity = (module["id"], name)
            for directory in declared["directories"]:
                roots[PurePosixPath(directory["path"])] = identity
            expected[identity] = {
                item["path"]: item["sha256"]
                for item in sources["files"] if item["path"].endswith(".java")
            }

    actual = {identity: {} for identity in expected}
    for item in entries:
        owner = next((roots[parent] for parent in PurePosixPath(item.relative).parents if parent in roots), None)
        if owner is None:
            raise ValueError("Collected Java input has no selected Gradle source set")
        actual[owner][item.relative] = item.sha256
    if not entries or actual != expected:
        raise ValueError("Selected Gradle source set does not match the Java inputs")


def selected_layout(evidence, root):
    if (not isinstance(evidence, dict) or set(evidence) != {"schema", "model", "sourceRoots", "selection"}
            or evidence["schema"] != SCHEMA):
        raise ValueError("Unsupported Gradle source evidence")
    return to_source_layout(evidence["sourceRoots"], evidence["selection"], Path(root))


def verify_inputs(evidence, root, tenant, project_layout):
    """Verify the explicit layout, checked-out revision, and selected Java inputs."""
    layout = selected_layout(evidence, root)
    converted = to_build_manifest(evidence["model"])
    manifest = converted["manifest"]
    if manifest["moduleCoverage"] != "complete":
        raise ValueError("Gradle model coverage is partial")

    root = Path(root)
    if _layout_by_module(project_layout) != _layout_by_module(layout):
        raise ValueError("Gradle source selection does not match the project layout")

    checkout = git_identity(root)
    if (checkout.dirty or not checkout.remote or checkout.revision != manifest["revision"]
            or checkout.remote.removesuffix(".git") != manifest["repository"]):
        raise ValueError("Gradle manifest does not match the clean checkout repository and revision")
    if git(root, "rev-parse", "--show-prefix"):
        raise ValueError("Gradle evidence paths require the Git checkout root")
    _check_index_visibility(root, layout)

    snapshot = capture(manifest, root, tenant)
    inputs = selected_source_inputs(root, layout, CollectionBudgets.defaults(),
                                    include_all_selected_java=True)
    selection = {item["id"]: set(item["sourceSets"]) for item in evidence["selection"]["modules"]}
    _selected_files(converted["provenance"], evidence["sourceRoots"], selection, inputs.entries)
    evidence_identity = {
        "repository": manifest["repository"],
        "revision": manifest["revision"],
        "build": manifest["build"],
        "modelSha256": sha256(canonical_json(evidence["model"])).hexdigest(),
        "manifestSha256": snapshot.manifest_sha256,
        "verificationSha256": snapshot.verification_sha256,
        "inputCaptureSha256": inputs.fingerprint(),
        "sourceSelectionSha256": sha256(canonical_json({
            "sourceRoots": evidence["sourceRoots"],
            "selection": evidence["selection"],
        })).hexdigest(),
    }
    return evidence_identity, checkout, snapshot


def verify_collection(source, evidence, checkout, root, project_layout):
    """Match the bytes captured by the analyzer before publishing its workspace."""
    service, provenance = source["service"], source["provenance"]
    if (service["revision"] != checkout.revision or service["dirty"]
            or provenance["repositoryFingerprintSha256"] != sha256(checkout.remote.encode()).hexdigest()
            or _layout_by_module(provenance["sourceLayout"]) != _layout_by_module(project_layout)
            or provenance["inputCapture"]["manifestSha256"] != evidence["inputCaptureSha256"]):
        raise ValueError("Collected Java inputs or checkout changed after Gradle verification")
    current = selected_source_inputs(root, project_layout, CollectionBudgets.defaults(),
                                     include_all_selected_java=True)
    if current.fingerprint() != evidence["inputCaptureSha256"] or git_identity(root) != checkout:
        raise ValueError("Collected Java inputs or checkout changed after Gradle verification")
    _check_index_visibility(root, project_layout)
