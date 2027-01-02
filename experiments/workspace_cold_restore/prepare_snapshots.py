"""Stage synthetic source-only publications for the #333 cold-restore experiment."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from jjamtong.tools.service_analysis.live import SCHEMA_V2, publish_workspace


LAYOUTS = {
    "harbor": ("now.json", "before.json", "shelf/approved.json"),
    "orchard": ("builds/live/source.json", "history/main/graph.json", "vault/retained/selection.json"),
}


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _snapshot(layout, version):
    current = version == "current"
    if layout == "harbor":
        modules = ["port"]
        route, verb = "/arrivals", "POST"
        handler = "arrive" if current else "dock"
        targets = ["record"] if current else ["reserve"]
        links = [(handler, targets[0])]
    else:
        modules = ["gateway/routes", "features/crop", "warehouse"]
        route, verb = ("/harvests", "GET") if current else ("/crop-batches", "POST")
        handler = "harvest"
        targets = ["sort", "weigh", "store"] if current else ["pick", "pack"]
        links = ([(handler, "sort"), (handler, "weigh"), ("sort", "store"), ("weigh", "store")]
                 if current else [(handler, "pick"), ("pick", "pack")])
    methods = []
    for index, name in enumerate([handler, *targets]):
        module = modules[min(index, len(modules) - 1)]
        type_name = f"{layout.title()}Api" if index == 0 else name.title()
        source_path = f"components/{module}/src/synthetic/{type_name}.java"
        methods.append({"id": name, "module": module, "className": f"synthetic.{type_name}", "name": name,
                        "signature": f"{name}()", "path": source_path, "line": 2, "kind": "method",
                        "visibility": "public", "fingerprintSha256": _hash(name),
                        "incoming": sum(target == name for _, target in links),
                        "outgoing": sum(source == name for source, _ in links)})
    root = methods[0]
    endpoint = {"id": f"api-{version}", "module": root["module"], "resolution": "literal",
                "path": route, "httpMethod": verb, "handlerId": handler, "controller": root["className"],
                "source": {"path": root["path"], "line": 2}, "fingerprintSha256": _hash(handler)}
    edges, calls = [], []
    for line, (source, target) in enumerate(links, 5):
        site = {"line": line, "conditions": []}
        edges.append({"source": source, "target": target, "kind": "source-resolved", "sites": [site]})
        calls.append({**site, "id": f"{source}:{line}", "source": source, "target": target,
                      "expression": f"{target}()", "resolution": "SOURCE_DECLARATION",
                      "resolutionReason": "SOURCE_DECLARATION"})
    if current:
        calls.append({"id": f"{handler}:11", "source": handler, "line": 11, "conditions": [],
                      "expression": "unknownDependency()", "resolution": "UNRESOLVED",
                      "resolutionReason": "UNRESOLVED_SYMBOL"})
    return {
        "schema": "jjamtong.service-source.v1",
        "service": {"name": f"Synthetic {layout}", "revision": _hash(f"{layout}:{version}")[:40],
                    "sourceSha256": _hash(f"source:{layout}:{version}"), "scope": "SOURCE_DECLARATIONS"},
        "metrics": {"routeCount": 1, "methodCount": len(methods), "edgeCount": len(edges),
                    "sourceFiles": len(methods) + int(current), "parsedFiles": len(methods),
                    "failedFiles": int(current), "unresolvedCallCount": int(current),
                    "resolutionReasonCounts": dict(Counter(call["resolutionReason"] for call in calls))},
        "provenance": {key: _hash(f"{layout}:{key}") for key in (
            "repositoryFingerprintSha256", "collectionPolicyFingerprintSha256",
            "classpathContentFingerprintSha256", "comparisonProvenanceFingerprintSha256")},
        "modules": [{"id": module, "routes": int(index == 0)} for index, module in enumerate(modules)],
        "methods": methods, "endpoints": [endpoint], "edges": edges, "calls": calls,
        "fields": [], "diagnostics": {}, "limitations": [{"code": "PARSE_FAILURE"}] if current else [],
    }


def prepare(base, layout):
    base = Path(base)
    base.mkdir(parents=True)
    current, baseline, approved = LAYOUTS[layout]
    for version, filename in (("current", current), ("baseline", baseline)):
        path = base / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_snapshot(layout, version)), encoding="utf-8")
    generation = f"published-{layout}"
    active = base / "workspace.json"
    publish_workspace(active, generation=generation, current=base / current,
                      baseline=base / baseline, schema=SCHEMA_V2)
    saved = active.read_bytes()
    backup = base / approved
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(saved)
    return {"activePointer": active.name, "approvedPointer": approved, "generation": generation,
            "approvedSha256": hashlib.sha256(saved).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publication-dir", required=True, type=Path, help="new directory for synthetic files")
    parser.add_argument("--layout", choices=LAYOUTS, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.publication_dir, args.layout), sort_keys=True))


if __name__ == "__main__":
    main()
