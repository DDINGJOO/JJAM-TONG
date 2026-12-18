"""Serve a synthetic, read-only example of the evidence workspace on loopback."""
import argparse

from .data import build_sample
from jjamtong.tools.evidence_web.preview_store import PreviewStore
from jjamtong.tools.evidence_web.server import WorkspaceServer
from jjamtong.tools.evidence_web.service import EvidenceWorkspace


class PreviewWorkspace(EvidenceWorkspace):
    """Keep the sample's provenance explicit for browser and API consumers."""

    mode = "synthetic-preview"
    trace_source = "synthetic-sample"


def create_server(port=28741):
    indices, collection, config = build_sample()
    tenant = "synthetic-preview"
    store = PreviewStore(tenant, indices)
    workspace = PreviewWorkspace(store, tenant, catalog=store, collection=collection,
                                 telemetry_config=config)
    return WorkspaceServer(workspace, port)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=28741, help="Local port (0 assigns a free port)")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("port must be between 0 and 65535")
    try:
        server = create_server(args.port)
    except OSError as error:
        parser.error(f"Cannot open the local preview ({error}). Try --port 0.")
    with server:
        print(f"JJAM-TONG · 합성 예제 · http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
