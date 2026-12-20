"""File and inventory contract shared by the Java analysis consumers."""

MAX_BYTES = 10 * 1024 * 1024


def has_graph_inventory(tool: dict) -> bool:
    # Both producers reject a publication with no methods or no calls.
    return all(isinstance(rows, list) and bool(rows) for rows in (tool.get("methods"), tool.get("calls")))
