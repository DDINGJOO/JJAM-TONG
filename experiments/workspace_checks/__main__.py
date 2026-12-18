"""Run independent local workspace scenarios with two verified method indices."""
import argparse
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time

from jjamtong.platform.evidence.contracts import prepare
from jjamtong.platform.evidence.read_connections import ReadConnections
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import authenticated, capacity, failover, load, outage, permissions, readers, restore, streaming, sustained
from .lab import IMAGE, Lab


DEFAULTS = (capacity, sustained, readers, failover, permissions, outage, restore)
SCENARIOS = {check.__name__.split(".")[-1]: check for check in (*DEFAULTS, streaming, authenticated)}


def inputs(paths):
    indices = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    if len(indices) != 2:
        raise ValueError("Provide exactly two indices")
    for index in indices:
        if not all(projection["edges"] for projection in prepare(index).values()):
            raise ValueError("Each analyzer needs at least one indexed call")
    for key in ("analysisRunId", "indexSha256"):
        if indices[0][key] == indices[1][key]:
            raise ValueError("Expected distinct runs and hashes")
    a, b = (index["buildIdentity"] for index in indices)
    if a["build"] == b["build"] or any(a[k] != b[k] for k in ("module", "repository")):
        raise ValueError("Expected two builds of the same module and repository")
    return indices


def exercise(scenario, indices, seconds=30, clients=None):
    start = time.monotonic()
    with Lab(indices).open() as lab:
        if scenario is sustained:
            _, restricted = readers._login(lab, lab.tenant)
            with closing(ReadConnections(restricted.dsn)) as store, \
                    lab.serve(EvidenceWorkspace(store, lab.tenant)) as reader:
                result = sustained.run(reader, seconds, clients if clients is not None else 12)
        elif scenario is authenticated:
            result = authenticated.run(lab, seconds, clients if clients is not None else 4)
        else:
            result = scenario.run(lab)
    return {"elapsedMs": round(1000 * (time.monotonic() - start), 1), "observed": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indices", type=Path, nargs=2)
    parser.add_argument("--scenario", action="append", choices=sorted(SCENARIOS),
                        help="Repeat to select scenarios. Streaming and authenticated are opt-in.")
    parser.add_argument("--seconds", type=int, help="Load duration in seconds (1..3600, default 30)")
    parser.add_argument("--clients", type=int, help="Concurrent load clients (1..24)")
    args = parser.parse_args()
    selected = dict.fromkeys(args.scenario or [k for k, v in SCENARIOS.items() if v in DEFAULTS])
    if args.seconds is not None or args.clients is not None:
        if not {"sustained", "authenticated"}.intersection(selected):
            parser.error("Load options require sustained or authenticated")
        if args.seconds is not None and not 1 <= args.seconds <= sustained.MAX_SECONDS:
            parser.error("Expected 1..3600 seconds")
        if args.clients is not None and not 1 <= args.clients <= 24:
            parser.error("Expected 1..24 clients")
    indices = inputs(args.indices)
    report = {"database": IMAGE, "indexSha256": [item["indexSha256"] for item in indices],
              "scenarios": {}}
    failed = False
    with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
        futures = {pool.submit(exercise, SCENARIOS[name], indices, args.seconds or 30, args.clients): name for name in selected}
        for future in as_completed(futures):
            name = futures[future]
            try:
                report["scenarios"][name] = future.result()
            except Exception as error:
                # Avoid recording connection parameters or raw database/HTTP payloads.
                failed = True
                report["scenarios"][name] = {"failed": type(error).__name__}
                if isinstance(error, load.LoadFailure):
                    report["scenarios"][name]["observed"] = error.summary
                print(name, type(error).__name__, file=sys.stderr)
    print(json.dumps(report, indent=2, sort_keys=True))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
