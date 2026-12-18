"""Serve real local evidence at http://127.0.0.1:28740 without new dependencies."""
import argparse
import os
import ssl
from pathlib import Path

import psycopg

from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
from jjamtong.platform.evidence.read_connections import ReadConnections
from jjamtong.platform.evidence.streaming import StreamingReader
from jjamtong.tools.method_evidence.evidence import HEX64, IDENTIFIER, read_otlp, valid_id
from jjamtong.collectors.trace_ingest import TraceIngest
from jjamtong.tools.evidence_web.accounts import Accounts
from jjamtong.tools.evidence_web.failover import FailoverReader
from jjamtong.tools.evidence_web.server import MAX_CONCURRENT_REQUESTS, WorkspaceServer
from jjamtong.tools.evidence_web.service import EvidenceWorkspace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--port", type=int, default=28740)
    parser.add_argument("--max-concurrent-requests", type=int, default=MAX_CONCURRENT_REQUESTS,
                        choices=range(1, MAX_CONCURRENT_REQUESTS + 1), metavar="LIMIT",
                        help=f"Concurrent request limit (1..{MAX_CONCURRENT_REQUESTS}, default %(default)s)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--pinned-standby", action="store_true",
                      help="Use a verified immutable restore via JJAMTONG_EVIDENCE_STANDBY_DSN")
    mode.add_argument("--streaming-replica", action="store_true",
                      help="Read from a fixed physical replica via JJAMTONG_EVIDENCE_REPLICA_DSN")
    parser.add_argument("--accounts", type=Path, help="Local human account registry for this tenant")
    parser.add_argument("--tls-cert", type=Path, help="Loopback HTTPS certificate chain")
    parser.add_argument("--tls-key", type=Path, help="Loopback HTTPS private key")
    parser.add_argument("--trace-log", type=Path)
    parser.add_argument("--telemetry-config")
    parser.add_argument("--trace-id", help="Optionally expose only this captured trace")
    parser.add_argument("--trace-source-id", help="Expose traces already stored by trace_ingest")
    args = parser.parse_args()
    auth = (args.accounts, args.tls_cert, args.tls_key)
    if any(auth) and not all(auth):
        parser.error("--accounts, --tls-cert and --tls-key are required together")
    dsn = os.environ.get("JJAMTONG_EVIDENCE_DSN")
    if not dsn:
        parser.error("JJAMTONG_EVIDENCE_DSN is required")
    standby = os.environ.get("JJAMTONG_EVIDENCE_STANDBY_DSN") if args.pinned_standby else None
    if args.pinned_standby and (not standby or standby == dsn):
        parser.error("A distinct JJAMTONG_EVIDENCE_STANDBY_DSN is required for --pinned-standby")
    replica = os.environ.get("JJAMTONG_EVIDENCE_REPLICA_DSN") if args.streaming_replica else None
    if args.streaming_replica and (not replica or replica == dsn):
        parser.error("A distinct JJAMTONG_EVIDENCE_REPLICA_DSN is required for --streaming-replica")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be 1..65535")
    if bool(args.trace_log) != bool(args.telemetry_config) or (args.trace_id and not args.trace_log):
        parser.error("Trace capture requires --trace-log and --telemetry-config together")
    if args.trace_source_id is not None and (not IDENTIFIER.fullmatch(args.trace_source_id) or standby or replica):
        parser.error("--trace-source-id requires a valid source ID and primary-only mode")
    if args.trace_source_id and (args.trace_log or args.telemetry_config or args.trace_id):
        parser.error("Stored trace input cannot be combined with startup trace capture")
    if args.telemetry_config and not HEX64.fullmatch(args.telemetry_config):
        parser.error("Expected exact telemetry configuration SHA-256")
    if args.trace_id and not valid_id(args.trace_id, 32):
        parser.error("Expected an exact 32-character trace ID")
    try:
        accounts = tls = None
        if args.accounts:
            accounts = Accounts(args.accounts, args.tenant)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(args.tls_cert, args.tls_key)
        collection = read_otlp(args.trace_log) if args.trace_log else None
        if args.trace_id:
            collection["spans"] = [span for span in collection["spans"] if span["traceId"] == args.trace_id]
        catalog = connections = None
        store = PostgresEvidenceStore(dsn)
        if standby:
            store = catalog = FailoverReader(store, PostgresEvidenceStore(standby), args.tenant)
        elif replica:
            store = StreamingReader(store, PostgresEvidenceStore(replica))
        else:
            store = connections = ReadConnections(dsn, args.max_concurrent_requests)
        workspace = EvidenceWorkspace(store, args.tenant, catalog=catalog, collection=collection,
                                      telemetry_config=args.telemetry_config,
                                      trace_store=TraceIngest(dsn) if args.trace_source_id else None,
                                      trace_source_id=args.trace_source_id)
        server = WorkspaceServer(workspace, args.port, max_concurrent_requests=args.max_concurrent_requests,
                                 accounts=accounts, tls_context=tls)
    except psycopg.Error:
        parser.error("Could not read the primary evidence database")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        parser.error("Could not initialize the local evidence workspace; check account, TLS, capture and port settings")
    print(f"JJAM-TONG local read-only workspace: {server.scheme}://127.0.0.1:{server.server_port}", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if connections is not None:
            connections.close()


if __name__ == "__main__":
    main()
