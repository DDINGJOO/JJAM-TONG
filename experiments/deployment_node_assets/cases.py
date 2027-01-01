"""Synthetic, local-only inputs for the deployment asset CLI."""
import argparse
import hashlib
import json
import time
import sys
from pathlib import Path


def example(rollout=False):
    scope = dict(org="demo", environment="test", service="ledger", revision="rev-17")
    placements, catalog = [], []
    for i in range(2):
        generation = str(i if rollout else 0)
        node = dict(cluster="lab-east", nativeId="worker", incarnation=generation)
        window = dict(validFrom=i * 10 if rollout else 0,
                      validUntil=10 if rollout and not i else 20, collectedAt=5 + i * 10)
        placements.append(dict(node=node, namespace="market", kind="observed", source=f"watch-{i}",
                               workload="job" if rollout else "replicas", build="build-42",
                               podName="batch" if rollout else f"api-{i}", podUid=f"id-{i}", **window))
        if not i or rollout:
            catalog.append(dict(node=node.copy(), kind="declared", source="inventory",
                                asset=f"asset-{generation}", **window))
    return {role: dict(schema=role + "/v1", scope=scope.copy(), records=rows)
            for role, rows in (("placements", placements), ("catalog", catalog))}


def write(directory, snapshots):
    grant = dict(scope=snapshots["placements"]["scope"], expires=int(time.time()) + 300)
    frames = {}
    for role in ("placements", "catalog"):
        data = json.dumps(snapshots[role]).encode()
        frames[role] = data
        path = directory / (role + ".json")
        with path.open("xb") as stream:
            stream.write(data)
        grant[role] = dict(read=True, size=len(data), sha256=hashlib.sha256(data).hexdigest())
    return grant, frames


def packet(grant, frames):
    return json.dumps(grant).encode() + b"\n" + frames["placements"] + frames["catalog"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--rollout", action="store_true")
    args = parser.parse_args()
    sys.stdout.buffer.write(packet(*write(args.directory, example(args.rollout))))
