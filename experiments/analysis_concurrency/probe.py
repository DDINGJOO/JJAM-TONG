"""Compare synchronized graph requests for pairs of synthetic analyses."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from threading import Barrier

from experiments.workspace_checks.lab import Lab
from jjamtong.platform.evidence.contracts import prepare, symbol
from jjamtong.tools.method_evidence.evidence import build_identity
from .oracle import verify


def pairs(indexes):
    groups = defaultdict(list)
    for index in indexes:
        prepare(index)
        key = json.dumps(build_identity(index["buildIdentity"]), sort_keys=True)
        groups[key].append(index)
    if (len(indexes) != 4 or len(groups) != 2 or any(len(g) != 2 for g in groups.values())
            or any(len({i[key] for i in indexes}) != 4 for key in ("analysisRunId", "indexSha256"))):
        raise ValueError("Supply two distinct runs per build for two builds")
    return list(groups.values())


def compare(lab, pair):
    first, second = pair
    counts = Counter()
    barrier = Barrier(4, timeout=10)

    def read(index, digest):
        params = dict(zip(("module", "class", "name", "descriptor"), root))
        params.update(run_id=index["analysisRunId"], index_sha256=digest,
                      analyzer=analyzer, depth=12, nodes=80, edges=200)
        barrier.wait()
        status, data = lab.get("/api/graph", params)
        if digest != index["indexSha256"]:
            if status != 409 or data.get("error") != "VERSION_MISMATCH" or set(data) != {"error", "message"}:
                raise AssertionError("Expected an explicit version mismatch without a graph")
            return "rejected"
        verify(index, analyzer, root, lab.tenant, status, data)
        return data["status"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        for analyzer, tool in first["staticEvidence"].items():
            roots = {symbol(m) for m in tool["methods"]}
            other = second["staticEvidence"][analyzer]
            if not roots or not other["methods"]:
                raise ValueError("Paired analyzers need nonempty method inventories")
            roots.update(symbol(m) for m in other["methods"])
            for root in sorted(roots):
                pending = [pool.submit(read, index, source["indexSha256"])
                           for index in pair for source in pair]
                counts.update(task.result() for task in pending)
    return dict(counts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indexes", nargs=4, type=Path)
    inputs = [json.loads(path.read_bytes()) for path in parser.parse_args().indexes]
    groups = pairs(inputs)
    with Lab(inputs).open() as workspace:
        for group in groups:
            print(json.dumps({"runs": [i["analysisRunId"] for i in group],
                              "counts": compare(workspace, group)}))
