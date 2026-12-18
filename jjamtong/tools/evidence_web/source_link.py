"""Pin a local source snapshot to a validated method index before linking traces."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from jjamtong.tools.method_evidence.evidence import _tree_digest, method_trace_candidates, method_key
from jjamtong.tools.service_analysis.workspace import SourceWorkspace


def verify_sources(root, roots, module_root, service, module_digest):
    """Recompute SourceIndex.java's length-framed digest and the module tree in one pass."""
    root = Path(root).resolve(strict=True)
    files = {}
    if module_root not in roots:
        raise ValueError("Missing selected source root")
    for name in roots:
        folder = root / name
        if (not folder.is_dir() or folder.resolve() != folder or not folder.is_relative_to(root)
                or Path(name).is_absolute()):
            raise ValueError("Invalid source root")
        for path in folder.rglob("*.java"):
            relative = path.relative_to(root).as_posix()
            if relative in files or path.is_symlink() or not path.is_file():
                raise ValueError("Ambiguous Java source")
            files[relative] = path
    frame, module = sha256(), {}
    for relative, path in sorted(files.items()):
        content = path.read_bytes()
        for part in (relative.encode(), content):
            frame.update(len(part).to_bytes(8, "big"))
            frame.update(part)
        if path.is_relative_to(root / module_root):
            module[path.relative_to(root / module_root).as_posix()] = sha256(content).hexdigest()
    if (not module or _tree_digest(module) != module_digest
            or frame.hexdigest() != service["sourceSha256"]):
        raise ValueError("Source files differ from the snapshot or build")
    return {(Path(module_root) / file).as_posix() for file in module}


class SourceLink:
    def __init__(self, config, workspace):
        binding = json.loads(Path(config).read_bytes())
        self.ref = dict(run_id=binding["run"], index_sha256=binding["indexSha256"])
        index = workspace._index(workspace._ref(self.ref))
        identity = index["buildIdentity"]
        path = Path(binding["snapshot"])
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("Source input exceeds 32 MiB")
        raw = path.read_bytes()
        if sha256(raw).hexdigest() != binding["snapshotSha256"]:
            raise ValueError("Source snapshot has changed")
        self.source = SourceWorkspace.from_bytes(raw)
        data = self.source.data
        service = data["service"]
        repo = identity["repository"].removesuffix(".git")
        if (identity != binding["buildIdentity"] or service.get("dirty") is not False
                or index["input"].get("artifactSha256") != identity["artifactSha256"]
                or identity["module"] not in {m["id"] for m in data["modules"]}
                or service["revision"] != identity["revision"]
                or data["provenance"]["repositoryFingerprintSha256"] not in
                {sha256(r.encode()).hexdigest() for r in (repo, repo + ".git")}):
            raise ValueError("Source and build identities differ")
        self.files = verify_sources(binding["root"], binding["sourceRoots"], binding["moduleRoot"],
                                    service, index["input"]["sourceTreeSha256"])
        self.identity = identity
        self.index = index
        self.generation = "bound-" + sha256((binding["snapshotSha256"] + index["indexSha256"]).encode()).hexdigest()
        self.routes = {row["id"]: row for row in data["endpoints"]}
        if len(self.routes) != len(data["endpoints"]):
            raise ValueError("Ambiguous endpoint identity")
        self.names = Counter((m["module"], m["className"], m["name"]) for m in self.source.index.values())

    def summary(self):
        data = self.source.summary({})
        return dict(data, workspaceGeneration=self.generation, workspaceStatus={"status": "PINNED"},
                    linkedBuild=dict(self.ref, **self.identity))

    def query(self, workspace, path, params):
        if path == "runtime":
            return self.runtime(workspace, params)
        if path == "graph":
            result = self.source.graph({k: str(v) for k, v in params.items()})
            result["snapshotIdentity"] = self.source.data["service"]
            result["reasons"] = [r["code"] for r in result["reasons"]]
            return result
        query = {k: str(v) for k, v in params.items()}
        query["module"] = self.identity["module"]
        return getattr(self.source, path)(query)

    def runtime(self, workspace, params):
        endpoint = "endpoint_id" in params
        value = params["endpoint_id" if endpoint else "method_id"]
        selection = {"endpointId" if endpoint else "methodId": value}
        result = dict(selection=selection, availability="UNRESOLVED", traces=[], hasMore=False,
                      basis="HANDLER_EXECUTION_CANDIDATE" if endpoint else "METHOD_EXECUTION_CANDIDATE",
                      ref=self.ref)
        route = self.routes.get(value) if endpoint else None
        method = self.source.index.get((route or {}).get("handlerId") if endpoint else value)
        if (not method or method["module"] != self.identity["module"] or method["path"] not in self.files
                or (endpoint and route["module"] != method["module"])):
            return dict(result, reasons=["SOURCE_METHOD_NOT_BOUND"])
        key = (method["module"], method["className"], method["name"])
        candidates = [m for m in self.index["methods"] if method_key(m)[:3] == key]
        if self.names[key] != 1 or len(candidates) != 1:
            return dict(result, reasons=["AMBIGUOUS_OR_MISSING_METHOD"])
        lookup = method_trace_candidates(self.index, workspace.collection, "wala", method_key(candidates[0]),
                                         workspace.telemetry_config, params["limit"], 0)
        hits = [dict(traceId=t["traceId"], spanCount=t["matchingSpanRecords"]) for t in lookup["traces"]]
        return dict(result, traces=hits, reasons=lookup["reasons"], hasMore=lookup["hasMore"],
                    availability="AVAILABLE" if lookup["status"] == "MATCHED" else lookup["status"])
