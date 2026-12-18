"""Launcher for the separately pinned local history listener."""
import argparse
import sys

from .history_transport import HistoryRouteAdapter, HistoryTransportError, load_history_transport
from .server import WorkspaceServer


HISTORY_ASSETS = {"/": ("history.html", "text/html; charset=utf-8"),
                  "/history.css": ("history.css", "text/css; charset=utf-8"),
                  "/history.js": ("history.js", "text/javascript; charset=utf-8")}


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--browse", action="store_true",
                        help="Expose pinned selectors including the non-secret scope reference to local users")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    try:
        boundary = load_history_transport(args.manifest)
    except HistoryTransportError as error:
        print(error.args[0], file=sys.stderr)
        return 2
    if args.browse and not boundary.public_profile:
        parser.error("--browse requires the public record profile")
    try:
        server = WorkspaceServer(None, args.port, assets=HISTORY_ASSETS if args.browse else {},
                                 routes={}, max_concurrent_requests=8,
                                 history_hook=HistoryRouteAdapter(boundary, browse=args.browse))
    except OSError:
        print("LOCAL_HISTORY_LISTENER_UNAVAILABLE", file=sys.stderr)
        return 2
    with server:
        server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
