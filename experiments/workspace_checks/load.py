"""Short, synchronized read bursts on the disposable loopback workspace only."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from errno import EADDRNOTAVAIL
from http.client import HTTPException, IncompleteRead, RemoteDisconnected
import json
from math import ceil
from threading import Barrier
from time import perf_counter
from urllib.parse import urlsplit

from jjamtong.platform.evidence.contracts import prepare
from jjamtong.tools.method_evidence.evidence import build_identity


class LoadFailure(AssertionError):
    def __init__(self, summary):
        super().__init__("Load check failed " + json.dumps(summary))
        self.summary = summary


def _cases(lab):
    port = urlsplit(lab.url).port
    if not port or lab.url not in (f"http://127.0.0.1:{port}", f"https://127.0.0.1:{port}"):
        raise ValueError("Load checks require a loopback workspace")
    if (len(lab.indices) != 2 or len({i["analysisRunId"] for i in lab.indices}) != 2
            or len({i["buildIdentity"]["build"] for i in lab.indices}) != 2):
        raise ValueError("Supply two distinct builds and analysis runs")
    for index in lab.indices:
        query = {"run_id": index["analysisRunId"], "index_sha256": index["indexSha256"]}
        yield "/api/snapshot", query, build_identity(index["buildIdentity"])
        for analyzer, rows in sorted(prepare(index).items()):
            # Only choose callers with actual indexed targets. Never start on a dangling call.
            callers = Counter(edge[1] for edge in rows["edges"])
            if not callers:
                raise ValueError("No indexed calls for " + analyzer)
            root = json.loads(max(callers, key=callers.get))
            params = dict(zip(("module", "class", "name", "descriptor"), root))
            yield "/api/graph", dict(query, analyzer=analyzer, **params), root


def _reference(lab, route, params, expected):
    status, data = lab.get(route, params)
    if status != 200 or not isinstance(data, dict):
        raise AssertionError("No sequential reference for " + route)
    ref = dict(tenant=lab.tenant, run_id=params["run_id"], index_sha256=params["index_sha256"])
    if route == "/api/snapshot":
        if data.get("ref") != ref or data.get("buildIdentity") != expected:
            raise AssertionError("Sequential snapshot identity mismatch")
    else:
        request = data["request"]
        if (request["ref"] != ref or request["analyzer"] != params["analyzer"]
                or request["root"] != expected or expected not in data["methods"]
                or not data["calls"] or "TIME_BUDGET" in data["reasons"]
                or data["status"] != ("PARTIAL" if data["reasons"] else "STATIC_CANDIDATES")):
            raise AssertionError("Invalid sequential graph reference")
    return data


_ERRORS = ("DATABASE_UNAVAILABLE", "REPLICA_NOT_READY", "HTTP_401", "HTTP_403",
           "EADDRNOTAVAIL", "DISCONNECT", "MALFORMED_RESPONSE", "OTHER")


def _counts(results):
    breakdown = {key: results[key] for key in _ERRORS if results[key]}
    if results["errors"]:
        breakdown["OTHER"] = breakdown.get("OTHER", 0) + results["errors"]
    return {"requests": sum(results.values()), "success": results["success"],
            "overload503": results["overload503"], "errors": sum(breakdown.values()),
            "errorBreakdown": breakdown, "timeouts": results["timeouts"],
            "mismatches": results["mismatches"]}


def _read(lab, case, *, detailed=False):
    """Return a fixed diagnostic key only when the load aggregator requests it."""
    def error(key):
        return (key if detailed else "errors"), None

    route, params, expected = case
    start = perf_counter()
    try:
        status, data = lab.get(route, params)
    except TimeoutError:
        return "timeouts", None
    except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, IncompleteRead, RemoteDisconnected):
        return error("DISCONNECT")
    except OSError as exc:
        return error("EADDRNOTAVAIL" if exc.errno == EADDRNOTAVAIL else "OTHER")
    except (HTTPException, ValueError):
        return error("MALFORMED_RESPONSE")
    elapsed = (perf_counter() - start) * 1000
    if status == 503 and isinstance(data, dict) and data.get("error") == "WORKSPACE_BUSY":
        return "overload503", None
    reasons = data.get("reasons", []) if isinstance(data, dict) else []
    if status == 504 or (isinstance(reasons, (list, str)) and "TIME_BUDGET" in reasons):
        return "timeouts", None
    if status == 503:
        if not isinstance(data, dict) or not isinstance(data.get("error"), str):
            return error("MALFORMED_RESPONSE")
        if data.get("error") in ("DATABASE_UNAVAILABLE", "REPLICA_NOT_READY"):
            return error(data["error"])
    if status in (401, 403):
        return error("HTTP_401" if status == 401 else "HTTP_403")
    if status != 200:
        return error("OTHER")
    if data != expected:
        return "mismatches", None
    return "success", elapsed


def _burst(lab, references, clients):
    barrier = Barrier(clients, timeout=15)

    def read(number):
        barrier.wait()
        return _read(lab, references[number % len(references)], detailed=True)

    counts = Counter()
    latencies = []
    successes = set()
    with ThreadPoolExecutor(max_workers=clients) as pool:
        for turn in range(len(references)):
            for worker, (result, ms) in enumerate(pool.map(read, range(turn, turn + clients))):
                counts[result] += 1
                if result == "success":
                    latencies.append(ms)
                    successes.add((turn + worker) % len(references))
    latencies.sort()

    def percentile(q):
        return round(latencies[ceil(q * len(latencies)) - 1], 3) if latencies else None

    return {"clients": clients, **_counts(counts), "successfulCases": len(successes),
            "p50Ms": percentile(.5), "p95Ms": percentile(.95)}


def run(lab, *, stress=False):
    """Compare each full response to its pinned reference, including partial evidence."""
    cases = list(_cases(lab))
    references = [(route, params, _reference(lab, route, params, expected))
                  for route, params, expected in cases]
    sizes = (1, 4, 12, 24) if stress else (1, 4, 12)
    levels = [_burst(lab, references, clients) for clients in sizes]
    restored = sum(_read(lab, case)[0] == "success" for case in references)
    summary = {"capacity": lab.capacity, "referenceCases": len(cases), "postLoadMatches": restored, "levels": levels,
               "graphStatuses": [body["status"] for route, _, body in references if route == "/api/graph"]}
    if restored != len(cases) or any(
            level["successfulCases"] != len(cases)
            or (level["clients"] <= lab.capacity and level["overload503"])
            or level["success"] + level["overload503"] != level["requests"] for level in levels):
        raise LoadFailure(summary)
    return summary
