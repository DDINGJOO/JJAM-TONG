"""Attach bounded operator-declared display metadata to the raw API inventory."""
import hashlib
import json
from pathlib import Path
from unicodedata import normalize
from urllib.parse import unquote

from .workspace import Snapshot, SourceWorkspace
from .api_presentation import parse_config, present_endpoints

MAX_PRESENTATION_BYTES = 1024 * 1024
MAX_PRESENTATION_ENTRIES = 4096


class APIPresentationWorkspace:
    def __init__(self, workspace, config=None):
        self.workspace = workspace
        self.config = None
        if config is not None:
            path = Path(config)
            if path.is_symlink() or not path.is_file():
                raise ValueError("API presentation requires a regular configuration file")
            with path.open("rb") as stream:
                raw = stream.read(MAX_PRESENTATION_BYTES + 1)
            if len(raw) > MAX_PRESENTATION_BYTES:
                raise ValueError("API presentation configuration exceeds byte budget")
            self.config = json.loads(raw)
            parse_config(self.config)
            if len(self.config["endpoints"]) > MAX_PRESENTATION_ENTRIES:
                raise ValueError("API presentation configuration exceeds entry budget")

    def __getattr__(self, name):
        return getattr(self.workspace, name)

    def endpoints(self, params):
        result = self.workspace.endpoints(params)
        # The declaration changes presentation only; retain the source query's
        # paging, filters, generation checks, order and complete raw records.
        return {**result, **present_endpoints(result["items"], self.config),
                "presentationCountsScope": "RETURNED_PAGE"}


def _display_name(name):
    # The pinned Java collector owns lexical validity. Only check display boundaries
    # here so Python's Unicode version cannot discard a Java declaration.
    return (isinstance(name, str) and bool(name)
            and not any(c in " \t\r\n\f" or c in './\\:;{}()<>"\'?#' for c in name))


class _DeclarationSnapshot(Snapshot):
    def __init__(self, data, approved, private):
        # Different aliases can produce identical unresolved placeholders.
        # Only literals participate in route identity and consume display slots.
        self.unresolved = {r["module"] for r in data["endpoints"] if r["resolution"] != "literal"}
        literals = {}
        for route in data["endpoints"]:
            if route["resolution"] == "literal":
                # Alias spelling can normalize to the same route on one handler.
                if literals.setdefault(self.route_key(route), route) != route:
                    raise ValueError("Conflicting source declarations")
        self.withheld = set()
        prefixes = tuple(normalize("NFKC", root).casefold() + "/"
                         for row in data["provenance"]["sourceLayout"]["modules"]
                         for root in row["sourceRoots"])
        visible = []
        for route in literals.values():
            key = f"{route['module']}:{route['controller']}:{route['httpMethod']}:{route['path']}"
            if route["id"] != hashlib.sha256(key.encode()).hexdigest():
                raise ValueError("Inconsistent route identity")
            if _withhold_route(route["path"], approved, prefixes, private):
                self.withheld.add(route["module"])
            else:
                visible.append(route)
        self._initialize(dict(data, endpoints=visible), "current")

    @staticmethod
    def route_key(route):
        return Snapshot.route_key(route) + (route["handlerId"],)


class DeclarationWorkspace(SourceWorkspace):
    """Single publication only. Conditional handlers share a route across declarations."""

    def __init__(self, data, approved, private):
        self._initialize(_DeclarationSnapshot(data, approved, private), None)


def _withhold_route(literal, approved, prefixes, private):
    """Keep file-like literals private across languages and checkout layouts."""
    if hashlib.sha256(literal.encode()).hexdigest() not in approved:
        return True
    for value in (literal, unquote(literal)):
        normalized = normalize("NFKC", value)
        if ("//" in normalized or ":/" in normalized or "\\" in normalized or "%" in normalized
                or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in normalized)):
            return True
        canonical = normalized.casefold()
        parts = canonical.split("/")[1:]
        if (len(canonical) > 2048 or len(parts) > 64 or any(c in canonical for c in "?#;")
                or any(part in (".", "..") for part in parts)
                or any(prefix in canonical for prefix in prefixes)
                or (len(parts) > 1 and ".java" in canonical)):
            return True
        # Compare entire segments to catch both absolute checkout prefixes
        # and trailing path information without opening the repository.
        for start in range(len(parts)):
            for end in range(start + 1, len(parts) + 1):
                path = "/".join(parts[start:end])
                if hashlib.sha256(path.encode()).hexdigest() in private:
                    return True
    return False


def declaration_page(workspace, module, roots, limit):
    """Project the first source-only page without exposing file or raw source fields."""
    page = workspace.endpoints({"module": module, "limit": str(limit)})
    items = []
    gaps = {"UNRESOLVED_ROUTE"} if module in workspace.current.unresolved else set()
    if module in workspace.current.withheld:
        gaps.add("ROUTE_WITHHELD")
    for route in page["items"]:
        handler = workspace.index[route["handlerId"]]
        location = route["source"]
        path = location["path"]
        identity = f"{module}:{handler['className']}#{handler['name']}{handler['signature']}@{path}:0"
        if (handler["id"] != hashlib.sha256(identity.encode()).hexdigest()
                or not path.endswith(".java")
                or handler["module"] != module or handler["className"] != route["controller"]
                or handler["kind"] != "method" or handler["path"] != path
                or not any(path.startswith(root + "/") for root in roots)
                or "\\" in path or any(part in ("", ".", "..") for part in path.split("/"))):
            raise ValueError("Inconsistent declaration")
        if (type(location["line"]) is not int or location["line"] < 1
                or not route["path"].startswith("/") or route["path"].startswith("//")
                or route["httpMethod"] not in {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"}
                or not all(_display_name(part) for part in handler["className"].split("."))
                or not _display_name(handler["name"])):
            raise ValueError("Invalid route fields")
        items.append({"route": route["path"], "httpMethod": route["httpMethod"],
                      "controller": handler["className"], "method": handler["name"],
                      "line": location["line"], "declarationId": handler["id"]})
    if page["hasMore"]:
        gaps.add("DISPLAY_LIMIT")
    return items, gaps
