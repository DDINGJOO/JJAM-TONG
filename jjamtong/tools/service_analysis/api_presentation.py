"""Caller-supplied API display metadata; route names never imply a role.

This adapter deliberately operates on an inventory projection rather than the
source collector.  A caller can identify an endpoint by its stable endpoint ID
or by an exact HTTP method/path pair.  Missing configuration remains explicit
``unknown`` metadata, so consumers must not mistake an unclassified route for
a management or business API.
"""
from __future__ import annotations

from copy import deepcopy

SCHEMA = "jjamtong.api-presentation.v1"
ROLES = frozenset(("business", "management", "internal", "unknown"))


def _fail(message):
    raise ValueError(message)


def _text(value, field):
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        _fail("Invalid API presentation " + field)
    return value


def _selector(record):
    has_id = "endpointId" in record
    has_route = "httpMethod" in record or "path" in record
    if has_id == has_route:
        _fail("API presentation needs exactly one endpoint selector")
    if has_id:
        return ("id", _text(record["endpointId"], "endpointId"))
    if set(("httpMethod", "path")) - set(record):
        _fail("API presentation route selector is incomplete")
    return ("route", _text(record["httpMethod"], "httpMethod").upper(),
            _text(record["path"], "path"))


def parse_config(value):
    """Validate a config document and return selectors mapped to metadata."""
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) != {"schema", "endpoints"}:
        _fail("Invalid API presentation configuration")
    if value["schema"] != SCHEMA or not isinstance(value["endpoints"], list):
        _fail("Unsupported API presentation configuration")
    result = {}
    for record in value["endpoints"]:
        if not isinstance(record, dict) or set(record) - {"endpointId", "httpMethod", "path", "role", "provenance"}:
            _fail("Invalid API presentation entry")
        selector = _selector(record)
        role = record.get("role")
        provenance = record.get("provenance")
        if role not in ROLES:
            _fail("Invalid API presentation role")
        if not isinstance(provenance, dict) or set(provenance) - {"source", "recordedAt", "reference"} or "source" not in provenance:
            _fail("Invalid API presentation provenance")
        checked = {"role": role, "provenance": {key: _text(item, "provenance." + key)
                                                    for key, item in provenance.items()}}
        if selector in result:
            _fail("Duplicate API presentation selector")
        result[selector] = checked
    return result


def _presentation_for(endpoint, metadata):
    if not isinstance(endpoint, dict):
        _fail("Invalid API inventory endpoint")
    endpoint_id = endpoint.get("id", endpoint.get("endpointId"))
    route = (endpoint.get("httpMethod"), endpoint.get("path"))
    selected = (metadata.get(("id", endpoint_id)) if isinstance(endpoint_id, str) else None)
    if selected is None and all(isinstance(item, str) and item for item in route):
        selected = metadata.get(("route", route[0].upper(), route[1]))
    if selected is None:
        return {"role": "unknown", "provenance": {"state": "NOT_CONFIGURED",
                                                        "reason": "API_DISPLAY_METADATA_NOT_CONFIGURED"}}
    return deepcopy(selected)


def presentation_for(endpoint, config=None):
    """Return explicit metadata or the non-successful default for one endpoint."""
    return _presentation_for(endpoint, parse_config(config))


def present_endpoints(endpoints, config=None):
    """Copy an inventory with metadata and counts without filtering it."""
    if not isinstance(endpoints, list):
        _fail("Invalid API inventory")
    parsed = parse_config(config)
    result, counts = [], {role: 0 for role in sorted(ROLES)}
    for endpoint in endpoints:
        item = deepcopy(endpoint)
        item["apiPresentation"] = _presentation_for(item, parsed)
        counts[item["apiPresentation"]["role"]] += 1
        result.append(item)
    return {"items": result, "presentationCounts": counts,
            "presentationHiddenReasons": {"business": "EXPLICIT_BUSINESS_ROLE",
                                           "management": "EXPLICIT_MANAGEMENT_ROLE",
                                           "internal": "EXPLICIT_INTERNAL_ROLE",
                                           "unknown": "UNCLASSIFIED_OR_EXPLICIT_UNKNOWN_ROLE"}}
