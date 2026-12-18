"""One loopback workspace with separate source, local workflow and recorded build evidence."""
import argparse
from contextlib import nullcontext
from copy import copy
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
from urllib.parse import urlencode

from jjamtong.tools.method_evidence.evidence import _scope_rejection
from .captures import count_traces, load_workspace
from .live_feed import LiveFeed
from .source_link import SourceLink
from .service import EvidenceWorkspace
from .server import ASSETS, ROUTES, WorkspaceServer, QUERY_CONTRACT_HEADER

SOURCE_CONTRACT = "jjamtong.service-query.v2"
LOCAL_ROUTES = {"/api/platform/" + name: "local_" + name
                for name in ("summary", "catalog", "graph", "runtime", "activity")}
MAX_BYTES = 512 * 1024
PAGE_SIZE = 20


def pick(data, *fields):
    return {key: data[key] for key in fields if key in data}


def method(data):
    return pick(data, "id", "module", "className", "name", "signature", "incoming", "outgoing")


def valid_trace_candidates(traces, *, require_count):
    if not isinstance(traces, list):
        return False
    seen = set()
    for row in traces:
        if not isinstance(row, dict):
            return False
        trace_id, count = row.get("traceId"), row.get("spanCount")
        if not isinstance(trace_id, str) or not trace_id.strip() or trace_id in seen:
            return False
        if (require_count or "spanCount" in row) and (type(count) is not int or count < 1):
            return False
        seen.add(trace_id)
    return True


def read_local(port, path, params):
    """Only contact the fixed read-only service selected by the local operator."""
    url = "/api/service/" + path
    if params:
        url += "?" + urlencode(params)
    connection = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", url, headers={"Accept": "application/json",
                                                QUERY_CONTRACT_HEADER: SOURCE_CONTRACT})
        response = connection.getresponse()
        if response.status in (401, 403):
            return {"problem": "restricted"}
        if response.getheader(QUERY_CONTRACT_HEADER) != SOURCE_CONTRACT:
            return {"problem": "contract"}
        if response.status == 409:
            return {"problem": "changed"}
        if response.status != 200:
            return {"problem": "unavailable"}
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            return {"problem": "too_large"}
        data = json.loads(body)
        if not isinstance(data, dict) or "problem" in data:
            return {"problem": "contract"}
        return data
    except (HTTPException, OSError, ValueError, RecursionError):
        return {"problem": "unavailable"}
    finally:
        connection.close()


def activity(directory):
    """Only expose the phase, public ticket number and timing, never the private ledger."""
    if directory is None:
        return {"state": "disabled"}
    from tools.issue_cycle_status import inspect_cycle, TOKEN

    try:
        event = json.loads((directory / "relay.json").read_bytes())
        raw = (directory / "plan.json").read_bytes()
        tasks = json.loads(raw)
        digest = sha256(json.dumps(tasks, sort_keys=True).encode()).hexdigest()
        state = event["state"]
        if (state not in ("claimed", "sent", "ready", "dispatching", "parked")
                or not TOKEN.fullmatch(event["parent"])):
            return {"state": "unknown"}
        if state != "parked" and event.get("plan_sha256") != digest:
            return {"state": "unknown"}
        previous = inspect_cycle(directory, event["parent"])
        if previous.get("status") != "recorded" or previous["notes_sha256"] != event["notes_sha256"]:
            return {"state": "unknown"}
        if state == "claimed":
            owner = json.loads((directory / "active.json").read_bytes())
            if owner["token"] != event["child"] or owner.get("plan_sha256") != digest:
                return {"state": "unknown"}
        remaining = [t["issue"] for t in tasks if t["issue"] not in event["completed"]]
        issue = remaining[0] if remaining else None
        if issue is not None and (type(issue) is not int or issue < 1):
            return {"state": "unknown"}
        return {"state": state, "paused": (directory / "paused").exists(), "issue": issue,
                "updatedAt": event["updated_at"], "lastFinishedAt": previous["finished_at"]}
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return {"state": "unknown"}


class UnifiedWorkspace(EvidenceWorkspace):
    link = feed = None
    update_counts = count_traces

    @property
    def trace_source(self):
        return "live-file" if self.feed else super().trace_source

    def refresh_feed(self):
        return self.feed.refresh(self) if self.feed else None

    def context(self, params):
        self._only(params, set())
        live = self.refresh_feed()
        return dict(super().context(params), buildEvidence=self.build_info, live=live,
                    linkedSource=self.link.generation if self.link else None)

    def traces(self, params):
        self.refresh_feed()
        return super().traces(params)

    def trace(self, params):
        self.refresh_feed()
        return super().trace(params)

    def method_traces(self, params):
        self.refresh_feed()
        return super().method_traces(params)

    def snapshots(self, params):
        self.refresh_feed()
        result = super().snapshots(params)
        for snapshot in result["snapshots"]:
            snapshot["recordedRequests"] = self.capture_counts[snapshot["ref"]["run_id"]]
        return result

    def local_activity(self, params):
        self._only(params, set())
        return activity(self.workflow)

    def local_summary(self, params):
        self._only(params, {"source"})
        if params.get("source", "default") not in ("default", "remote"):
            raise ValueError("Unknown source")
        linked = self.link and params.get("source") != "remote"
        data = self.link.summary() if linked else read_local(self.source_port, "summary", {})
        if "problem" in data:
            return data
        if (data.get("schema") != "jjamtong.service-source.v1"
                or not isinstance(data.get("service"), dict) or not isinstance(data.get("metrics"), dict)
                or not isinstance(data.get("workspaceStatus", {}), dict)
                or not isinstance(data.get("comparison") or {}, dict)):
            return {"problem": "contract"}
        generation = data.get("workspaceGeneration")
        if not isinstance(generation, str) or not generation.strip() or len(generation) > 256:
            return {"problem": "unpinned"}
        return {"generation": generation, "linkedBuild": data.get("linkedBuild") if linked else None,
                "status": data.get("workspaceStatus", {}).get("status"),
                "service": pick(data["service"], "name", "revision", "sourceSha256", "capturedAt", "dirty"),
                "metrics": pick(data["metrics"], "sourceFiles", "parsedFiles", "failedFiles",
                                "routeCount", "methodCount", "edgeCount", "unresolvedCallCount"),
                "comparison": pick(data.get("comparison") or {}, "availability", "counts")}

    def _query(self, path, params, extra):
        gen, version = params["generation"], params["version"]
        if not gen.strip() or len(gen) > 256 or version not in ("current", "baseline"):
            raise ValueError("A fixed source generation and version are required")
        if gen.startswith("bound-"):
            if not self.link or gen != self.link.generation or version != "current":
                return {"problem": "changed"}
            if path == "runtime":
                self.refresh_feed()
                # Pin the published collection and its completeness together.
                with self.feed.lock if self.feed else nullcontext():
                    snapshot = copy(self)
                    incomplete = bool(self.feed and (self.feed.status != "WATCHING" or self.feed.rejected))
                result = self.link.query(snapshot, path, extra)
                if not valid_trace_candidates(result.get("traces"), require_count=True):
                    return {"problem": "contract"}
                result["errorCountsByTrace"] = snapshot._candidate_errors(extra, result, incomplete)
                return result
            return self.link.query(self, path, extra)
        data = read_local(self.source_port, path, dict(extra, workspace_generation=gen, version=version))
        if "problem" in data:
            return data
        if data.get("workspaceGeneration") != gen or data.get("snapshotVersion") != version:
            return {"problem": "changed"}
        return data

    def local_catalog(self, params):
        self._only(params, {"kind", "generation", "version", "q", "offset"})
        kind, q, offset = params["kind"], params.get("q", ""), int(params.get("offset", "0"))
        if kind not in ("methods", "endpoints") or len(q) > 150 or not 0 <= offset <= 100000:
            raise ValueError("Invalid catalog query")
        extra = dict(offset=offset, limit=PAGE_SIZE)
        if q:
            extra["q"] = q
        if kind == "methods":
            extra.update(focus="all", include_private="true")
        data = self._query(kind, params, extra)
        if "problem" in data:
            return data
        if (not isinstance(data.get("items"), list) or len(data["items"]) > PAGE_SIZE
                or data.get("offset") != offset or type(data.get("hasMore")) is not bool):
            return {"problem": "contract"}
        items = []
        for item in data["items"]:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
                return {"problem": "contract"}
            if (kind == "endpoints" and item.get("changeStatus") == "REMOVED"
                    and item.get("snapshotVersion") != "baseline"):
                return {"problem": "contract"}
            version = item.get("snapshotVersion", params["version"])
            if version != params["version"] and not (
                    kind == "endpoints" and params["version"] == "current"
                    and version == "baseline" and item.get("changeStatus") == "REMOVED"):
                return {"problem": "contract"}
            row = method(item) if kind == "methods" else pick(
                item, "id", "module", "httpMethod", "path", "handlerId", "changeStatus")
            items.append(dict(row, version=version))
        return dict(pick(data, "total", "hasMore", "offset", "hiddenCount"), items=items)

    def local_graph(self, params):
        self._only(params, {"method_id", "generation", "version"})
        root = params["method_id"]
        data = self._query("graph", params, dict(method_id=root, depth=3, nodes=32, edges=56))
        if "problem" in data:
            return data
        methods, edges = data.get("methods"), data.get("edges")
        if (data.get("rootId") != root or not isinstance(methods, list) or len(methods) > 32
                or not isinstance(edges, list) or len(edges) > 56
                or not isinstance(data.get("snapshotIdentity"), dict)
                or any(not isinstance(m, dict) or not isinstance(m.get("id"), str) for m in methods)):
            return {"problem": "contract"}
        ids = {m["id"] for m in methods}
        if (root not in ids or len(ids) != len(methods)
                or any(not isinstance(e, dict) or e.get("source") not in ids or e.get("target") not in ids
                       for e in edges)):
            return {"problem": "contract"}
        return dict(pick(data, "rootId", "status", "boundaryCount", "reasons"),
                    identity=pick(data["snapshotIdentity"], "revision", "sourceSha256", "capturedAt"),
                    methods=[method(m) for m in data["methods"]],
                    edges=[pick(e, "source", "target", "kind") for e in data["edges"]])

    def _candidate_errors(self, selection, result, incomplete):
        counts = {row["traceId"]: None for row in result["traces"]}
        if (not counts or self.collection["collectionReasons"]
                or set(result["reasons"]) - {"BUILD_IDENTITY_MISMATCH", "TELEMETRY_CONFIG_MISMATCH"}
                or incomplete):
            return counts
        method_id = selection.get("method_id")
        if "endpoint_id" in selection:
            method_id = self.link.routes[selection["endpoint_id"]]["handlerId"]
        target = self.link.source.index[method_id]
        records = {trace_id: {} for trace_id in counts}
        for span in self.collection["spans"]:
            trace_id = span["traceId"]
            if (trace_id in records and span["class"] == target["className"]
                    and span["method"] == target["name"]
                    and not _scope_rejection(span["resource"], self.link.identity, self.telemetry_config)):
                # The candidate lookup already excludes conflicting replays.
                records[trace_id][span["spanId"]] = span.get("error")
        for row in result["traces"]:
            flags = records[row["traceId"]].values()
            if len(flags) == row["spanCount"] and all(type(flag) is bool for flag in flags):
                counts[row["traceId"]] = sum(flags)
        return counts

    def local_runtime(self, params):
        self._only(params, {"endpoint_id", "method_id", "generation", "version"})
        selection = pick(params, "endpoint_id", "method_id")
        if len(selection) != 1:
            raise ValueError("Choose one API or method")
        data = self._query("runtime", params, dict(selection, limit=5))
        if "problem" in data:
            return data
        key = "endpointId" if "endpoint_id" in params else "methodId"
        if not isinstance(data.get("traces"), list) or not isinstance(data.get("selection"), dict):
            return {"problem": "contract"}
        if data["selection"].get(key) != next(iter(selection.values())):
            return {"problem": "changed"}
        bound = self.link and params["generation"] == self.link.generation
        traces = data["traces"] if (data.get("availability") == "AVAILABLE"
                  or (bound and data.get("availability") == "PARTIAL")) else []
        if not bound and not valid_trace_candidates(traces, require_count=False):
            return {"problem": "contract"}
        result = dict(pick(data, "availability", "hasMore", "reasons"), ref=data.get("ref") if bound else None,
                    basis=data.get("basis") if bound else None,
                    traces=[pick(t, "traceId", "spanCount") for t in traces[:5]])
        if bound:
            result["errorCountsByTrace"] = data["errorCountsByTrace"]
        return result


def create_server(port, source_port, workflow=None, *, index_files=(), captures=(),
                  source_link=None, follow_log=None, telemetry_config=None):
    if not 1 <= source_port <= 65535 or port == source_port:
        raise ValueError("Specify a distinct local service analysis port")
    workspace = load_workspace(UnifiedWorkspace, index_files, captures, telemetry_config)
    if source_link:
        workspace.link = SourceLink(source_link, workspace)
    if follow_log:
        workspace.feed = LiveFeed(follow_log, workspace)
    workspace.source_port = source_port
    workspace.workflow = workflow
    assets = {**ASSETS, "/platform.js": ("unified.js", "text/javascript; charset=utf-8"),
              "/unified.css": ("unified.css", "text/css; charset=utf-8")}
    return WorkspaceServer(workspace, port, assets=assets, routes={**ROUTES, **LOCAL_ROUTES})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=28743)
    parser.add_argument("--source-port", type=int, required=True)
    parser.add_argument("--workflow", action="store_true", help="Show this workspace's local handoff state")
    parser.add_argument("--index", type=Path, action="append", default=[], help="One method index per run")
    parser.add_argument("--capture", type=Path, nargs=2, action="append", default=[],
                        metavar=("REPORT", "LOG"), help="Paired local smoke report and logging-OTLP file")
    parser.add_argument("--source-link", type=Path, help="Verified source and build binding")
    parser.add_argument("--follow-log", type=Path, help="Append-only logging-OTLP file")
    parser.add_argument("--telemetry-config", help="Capture configuration SHA-256 when no reports are loaded")
    args = parser.parse_args()
    folder = Path(__file__).resolve().parents[3] / ".local/continuation" if args.workflow else None
    try:
        server = create_server(args.port, args.source_port, folder, index_files=args.index, captures=args.capture,
                               source_link=args.source_link, follow_log=args.follow_log,
                               telemetry_config=args.telemetry_config)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        parser.error("Check the local ports, index files and matching capture reports and logs")
    with server:
        print(f"JJAM-TONG · http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
