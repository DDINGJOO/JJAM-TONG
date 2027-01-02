"""Serve a collected local source snapshot without opening the target application."""
import argparse
import os
from pathlib import Path
from jjamtong.tools.evidence_web.server import ASSETS, TRACE_GRAPH_ASSETS, WorkspaceServer
from .workspace import SourceWorkspace
from .evidence_inputs import EvidenceInputsWorkspace
from .live import LiveSourceWorkspace
from .collection_status import CollectionStatusWorkspace
from .trace_integrity import TraceIntegrityWorkspace
from .presentation_workspace import APIPresentationWorkspace

SERVICE_ASSETS = {k: v for k, v in ASSETS.items()
                  if k in ("/demo", "/demo-entry.js", "/prototype.js", "/prototype.css", "/app.css")}
SERVICE_ASSETS.update({"/": ("service.html", "text/html; charset=utf-8"),
                       "/service-analysis": ("service.html", "text/html; charset=utf-8"),
                       **TRACE_GRAPH_ASSETS,
                       "/service.js": ("service.js", "text/javascript; charset=utf-8"),
                       "/service-presentation.js": ("service-presentation.js", "text/javascript; charset=utf-8"),
                       "/federation-view.js": ("federation-view.js", "text/javascript; charset=utf-8"),
                       "/service.css": ("service.css", "text/css; charset=utf-8")})
SERVICE_ROUTES = {"/api/service/" + name: name.replace("-", "_") for name in (
    "summary", "comparison", "endpoints", "methods", "classes", "applications", "method", "graph",
    "runtime", "runtime-trace", "runtime-context", "evidence-inputs", "pipeline-status", "collection-status", "trace-integrity")}
SERVICE_ROUTES.update({"/api/service/federated-trace": "federated_runtime_trace",
                       "/api/service/federated-method": "federated_method",
                       "/api/service/federated-graph": "federated_graph"})

QUERY_CONTRACT = "jjamtong.service-query.v2"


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
                        help="local immutable member list, independent of account permissions")
    parser.add_argument("--evidence-inputs-config", type=Path,
                        help="explicit local log/SBOM input binding JSON; snapshotted only at startup")
    parser.add_argument("--api-presentation", type=Path,
                        help="operator-declared API display roles; unlisted APIs remain unknown")
    parser.add_argument("--collection-status", type=Path,
                        help="explicit local capture heartbeat; separate from exact build linkage")
    parser.add_argument("--trace-integrity-config", type=Path,
                        help="startup-pinned local trace integrity report registry")
    parser.add_argument("--accounts", type=Path, help="local user registry outside the repository")
    parser.add_argument("--tls-cert", type=Path)
    parser.add_argument("--tls-key", type=Path)
    parser.add_argument("--service-access", type=Path, help="per-user read grants, rechecked on each query")
    args = parser.parse_args()
    auth = (args.accounts, args.tls_cert, args.tls_key, args.service_access)
    if any(auth) and not (all(auth) and args.snapshot and args.runtime_config):
        parser.error("Scoped HTTPS requires --snapshot, --runtime-config, --accounts, --tls-cert, --tls-key and --service-access")
    if args.workspace_pointer and (args.baseline or args.runtime_config):
        parser.error("workspace-pointer owns baseline and runtime configuration")
    runtime_store = None
    if args.runtime_config or args.federation_config or (args.workspace_pointer and os.environ.get("JJAMTONG_EVIDENCE_DSN")):
        from jjamtong.collectors.trace_ingest.ingest import TraceIngest
        runtime_store = TraceIngest(os.environ["JJAMTONG_EVIDENCE_DSN"])
    workspace = (LiveSourceWorkspace(args.workspace_pointer, runtime_store, args.evidence_inputs_config) if args.workspace_pointer else
                 EvidenceInputsWorkspace(SourceWorkspace(args.snapshot, args.baseline), args.runtime_config, runtime_store,
                                         args.evidence_inputs_config))
    federation = None
    if args.federation_config:
        from .federation import FederationWorkspace
        workspace = federation = FederationWorkspace(workspace, args.federation_config, runtime_store)
    workspace = APIPresentationWorkspace(workspace, args.api_presentation)
    workspace = CollectionStatusWorkspace(workspace, args.collection_status)
    workspace = TraceIntegrityWorkspace(workspace, args.trace_integrity_config)
    routes = SERVICE_ROUTES if args.workspace_pointer else {k:v for k,v in SERVICE_ROUTES.items() if v != "pipeline_status"}
    if not args.federation_config:
        routes = {key: value for key, value in routes.items() if not value.startswith("federated_")}
    accounts = tls = scoped_query = None
    if args.service_access:
        import ssl
        from jjamtong.tools.evidence_web.accounts import Accounts
        from .access import ServiceAccess
        workspace = ServiceAccess(workspace, args.service_access, federation)
        accounts = Accounts(args.accounts, workspace.tenant)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(args.tls_cert, args.tls_key)
        scoped_query = workspace.authorize
    with WorkspaceServer(workspace, args.port, assets=SERVICE_ASSETS, routes=routes,
                         accounts=accounts, tls_context=tls, scoped_query=scoped_query,
                         inline_styles=("/", "/service-analysis"), query_contract=QUERY_CONTRACT) as server:
        print("Source analysis: %s://127.0.0.1:%s/service-analysis" % (server.scheme, server.server_port), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
