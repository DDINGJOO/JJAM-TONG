"""Read paired synthetic analyses across a paused physical replay boundary."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

from experiments.analysis_concurrency.probe import compare, pairs
from experiments.workspace_checks import streaming
from experiments.workspace_checks.lab import Lab
from experiments.workspace_checks.readers import _catalog
from jjamtong.platform.evidence.contracts import SnapshotRef, symbol
from jjamtong.platform.evidence.streaming import StreamingReader
from jjamtong.tools.evidence_web.service import EvidenceWorkspace


def check_pending(status, body):
    if (status != 503 or not isinstance(body, dict) or set(body) != {"error", "message"}
            or body["error"] != "REPLICA_NOT_READY"
            or not isinstance(body["message"], str) or not body["message"].strip()):
        raise AssertionError("Expected replica delay without graph evidence")


def check_counts(pair, counts):
    expected = 2 * sum(len({symbol(method) for index in pair
                            for method in index["staticEvidence"][analyzer]["methods"]})
                       for analyzer in pair[0]["staticEvidence"])
    if (not expected or set(counts) - {"rejected", "STATIC_CANDIDATES", "PARTIAL", "UNRESOLVED"}
            or any(type(n) is not int or n < 0 for n in counts.values())
            or counts.get("rejected") != expected or sum(counts.values()) != 2 * expected):
        raise AssertionError("Incomplete paired graph comparison")


def paused_reads(client, pair):
    analyzer, tool = next(iter(pair[0]["staticEvidence"].items()))
    root = symbol(tool["methods"][0])

    def read(index, source):
        params = dict(zip(("module", "class", "name", "descriptor"), root))
        params.update(run_id=index["analysisRunId"], index_sha256=source["indexSha256"],
                      analyzer=analyzer, depth=12, nodes=80, edges=200)
        check_pending(*client.get("/api/graph", params))

    with ThreadPoolExecutor(max_workers=4) as pool:
        requests = [pool.submit(read, index, source) for index in pair for source in pair]
        for request in requests:
            request.result()
    return len(requests)


def run(indexes):
    groups = pairs(indexes)
    initial = [first for first, _ in groups]
    with Lab(initial).open() as primary, streaming.replica(primary) as standby:
        workspace = EvidenceWorkspace(StreamingReader(primary.store, standby.store), primary.tenant)
        with primary.serve(workspace) as client:
            _catalog(client, initial)
            with primary.connect() as conn:
                if conn.execute("SHOW synchronous_commit").fetchone() != ("on",):
                    raise AssertionError("Require synchronous local commit")
            with standby.connect() as conn:
                conn.execute("SELECT pg_wal_replay_pause()")
            streaming._wait(standby, "SELECT pg_get_wal_replay_pause_state() = 'paused'")
            for _, second in groups:
                if not primary.store.publish(primary.tenant, second):
                    raise AssertionError("Expected a fresh analysis")
            target = streaming.commit_lsn(primary)
            for _, second in groups:
                ref = SnapshotRef(primary.tenant, second["analysisRunId"], second["indexSha256"])
                streaming._check_lag(standby, target, ref)
            pending = [paused_reads(client, pair) for pair in groups]
            with standby.connect() as conn:
                conn.execute("SELECT pg_wal_replay_resume()")
            streaming.wait_replay(standby, target)
            _catalog(client, indexes)
            results = []
            for pair, deferred in zip(groups, pending):
                counts = compare(client, pair)
                check_counts(pair, counts)
                results.append({"runs": [i["analysisRunId"] for i in pair],
                                "pending": deferred, "counts": counts})
            return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indexes", nargs=4, type=Path)
    print(json.dumps(run([json.loads(path.read_bytes()) for path in parser.parse_args().indexes])))
