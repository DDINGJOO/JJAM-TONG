"""Launcher for the separately pinned local history listener."""
import argparse
import sys

from .history_transport import HistoryRouteAdapter, HistoryTransportError, load_history_transport
from .server import WorkspaceServer


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        boundary = load_history_transport(args.manifest)
    except HistoryTransportError as error:
        print(error.args[0], file=sys.stderr)
        return 2
    try:
        server = WorkspaceServer(None, args.port, assets={}, routes={}, max_concurrent_requests=8,
                                 history_hook=HistoryRouteAdapter(boundary))
    except OSError:
        print("LOCAL_HISTORY_LISTENER_UNAVAILABLE", file=sys.stderr)
        return 2
    with server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
