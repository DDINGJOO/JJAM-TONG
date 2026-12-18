"""Serve a collected local source snapshot without opening the target application."""
import argparse
import os
from pathlib import Path
from tools.evidence_web.server import ASSETS, WorkspaceServer
from .workspace import SourceWorkspace
from .evidence_inputs import EvidenceInputsWorkspace
from .live import LiveSourceWorkspace
from .collection_status import CollectionStatusWorkspace
from .trace_integrity import TraceIntegrityWorkspace
from .presentation_workspace import APIPresentationWorkspace
from tools.trace_ingest.ingest import TraceIngest

SERVICE_ROUTES = {"/api/service/" + name: name.replace("-", "_") for name in (
    "summary", "comparison", "endpoints", "methods", "classes", "applications", "method", "graph",
    "runtime", "runtime-trace", "runtime-context", "evidence-inputs", "pipeline-status", "collection-status", "trace-integrity")}
SERVICE_ROUTES.update({"/api/service/federated-trace": "federated_runtime_trace",
                       "/api/service/federated-method": "federated_method",
                       "/api/service/federated-graph": "federated_graph"})

QUERY_CONTRACT = "jjamtong.service-query.v1"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--snapshot", type=Path)
    source.add_argument("--workspace-pointer", type=Path, help="atomically published immutable source/runtime generation")
    parser.add_argument("--baseline", type=Path,
                        help="an immutable earlier source snapshot; never recollected by this server")
    parser.add_argument("--port", default=28742, type=int)
    parser.add_argument("--runtime-config", type=Path,
                        help="explicit local runtime binding JSON; absent keeps source-only mode")
    parser.add_argument("--federation-config", type=Path,
                        help="local immutable member allow-list; not caller authentication")
    parser.add_argument("--evidence-inputs-config", type=Path,
                        help="explicit local log/SBOM input binding JSON; snapshotted only at startup")
    parser.add_argument("--api-presentation", type=Path,
                        help="operator-declared API display roles; unlisted APIs remain unknown")
    parser.add_argument("--collection-status", type=Path,
                        help="explicit local capture heartbeat; separate from exact build linkage")
    parser.add_argument("--trace-integrity-config", type=Path,
                        help="startup-pinned local trace integrity report registry")
    args = parser.parse_args()
    assets = {k: v for k, v in ASSETS.items()
              if k in ("/demo", "/demo-entry.js", "/prototype.js", "/prototype.css", "/app.css")}
    assets.update({"/": ("service.html", "text/html; charset=utf-8"),
                   "/service-analysis": ("service.html", "text/html; charset=utf-8"),
                   "/graph-view.js": ("graph-view.js", "text/javascript; charset=utf-8"),
                   "/service.js": ("service.js", "text/javascript; charset=utf-8"),
                   "/service-presentation.js": ("service-presentation.js", "text/javascript; charset=utf-8"),
                   "/federation-view.js": ("federation-view.js", "text/javascript; charset=utf-8"),
                   "/service.css": ("service.css", "text/css; charset=utf-8")})
    if args.workspace_pointer and (args.baseline or args.runtime_config):
        parser.error("workspace-pointer owns baseline and runtime configuration")
    runtime_store = TraceIngest(os.environ["JJAMTONG_EVIDENCE_DSN"]) if args.runtime_config or args.federation_config or (args.workspace_pointer and os.environ.get("JJAMTONG_EVIDENCE_DSN")) else None
    workspace = (LiveSourceWorkspace(args.workspace_pointer, runtime_store, args.evidence_inputs_config) if args.workspace_pointer else
                 EvidenceInputsWorkspace(SourceWorkspace(args.snapshot, args.baseline), args.runtime_config, runtime_store,
                                         args.evidence_inputs_config))
    if args.federation_config:
        from .federation import FederationWorkspace
        workspace = FederationWorkspace(workspace, args.federation_config, runtime_store)
    workspace = APIPresentationWorkspace(workspace, args.api_presentation)
    workspace = CollectionStatusWorkspace(workspace, args.collection_status)
    workspace = TraceIntegrityWorkspace(workspace, args.trace_integrity_config)
    routes = SERVICE_ROUTES if args.workspace_pointer else {k:v for k,v in SERVICE_ROUTES.items() if v != "pipeline_status"}
    if not args.federation_config:
        routes = {key: value for key, value in routes.items() if not value.startswith("federated_")}
    with WorkspaceServer(workspace, args.port, assets=assets, routes=routes,
                         inline_styles=("/", "/service-analysis"), query_contract=QUERY_CONTRACT) as server:
        print("Source analysis: http://127.0.0.1:%s/service-analysis" % server.server_port, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
