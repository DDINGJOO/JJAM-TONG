"""Synthetic snapshots and method spans for the local preview only.

No analyzer, application or telemetry collector runs when building this sample.
"""
from jjamtong.tools.method_evidence.evidence import digest

MODULE = "orders"
ROOT_CLASS = "sample.orders.OrderController"
ROOT_METHOD = "create"
TRACE_ID = "1" * 32


def _method(owner, name):
    return {"module": MODULE, "class": owner, "name": name, "descriptor": "()V"}


def _index(version, write_method):
    entry = _method(ROOT_CLASS, ROOT_METHOD)
    reserve = _method("sample.orders.OrderService", "reserve")
    write = _method("sample.orders.StockRepository", write_method)
    release = _method("sample.orders.StockRepository", "release")
    methods = [entry, reserve, write, release]
    calls = [{"caller": caller, "target": target, "kind": "possible-call"}
             for caller, target in ((entry, reserve), (reserve, write), (reserve, release))]
    config = {"schema": "jjamtong.methods.v1", "adapter": "synthetic-preview", "tools": {}}
    identity = {"repository": "local:synthetic-orders", "module": MODULE,
                "revision": "revision-" + version, "build": "build-" + version,
                "artifactSha256": digest(["synthetic-artifact", version])}
    index = {
        "schema": "jjamtong.method-index.v1", "analysisRunId": "preview-" + version,
        "buildIdentity": identity, "config": config, "configSha256": digest(config),
        "input": {}, "provenance": {"adapterVersion": "synthetic-preview-1"},
        "methods": methods,
        "staticEvidence": {
            analyzer: {"version": "synthetic-1", "methods": methods, "calls": calls,
                       "unresolved": [], "excluded": []}
            for analyzer in ("javaparser", "wala")
        },
        "limitations": ["Synthetic sample. No source, bytecode or database access was verified."],
        "identityAssurance": "Synthetic identifiers for local preview only",
    }
    index["indexSha256"] = digest(index)
    return index


def build_sample():
    """Return two builds of one module, with a capture scoped to build B."""
    first = _index("a", "insert")
    second = _index("b", "save")
    telemetry_config = digest("synthetic-telemetry-v1")
    resource = dict(second["buildIdentity"], configSha256=telemetry_config)
    origin = 1794000000000000000

    def span(number, parent, method, start_ms, end_ms):
        return {
            "traceId": TRACE_ID, "spanId": f"{number:016x}",
            "parentSpanId": f"{parent:016x}" if parent else None,
            "resource": resource, "class": method["class"], "method": method["name"],
            "startTimeUnixNano": str(origin + start_ms * 1_000_000),
            "endTimeUnixNano": str(origin + end_ms * 1_000_000),
            "links": [], "error": False,
        }

    entry, reserve, write, _ = second["methods"]
    spans = [span(1, None, entry, 0, 130), span(2, 1, reserve, 8, 120),
             span(3, 2, write, 12, 104)]
    return [first, second], {"collectionReasons": [], "spans": spans}, telemetry_config
