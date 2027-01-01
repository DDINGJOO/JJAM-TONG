"""Read two pre-authorized, single-revision snapshots. No cluster access."""
import argparse
from collections import defaultdict
import hashlib
import os
import select
import json
import re
import sys
import time

from jjamtong.packages.contracts.evidence import NodeIdentity

ROLES = ("placements", "catalog")
MAX_EXPIRY = 253402300799  # 9999-12-31 23:59:59 UTC
MAX_BYTES = 1024 * 1024
RESTRICTED = {"status": "restricted"}
COMMON = {"node", "kind", "source", "validFrom", "validUntil", "collectedAt"}
PLACEMENT = {"namespace", "workload", "podName", "podUid", "build"}


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[\w][\w.:@+-]{0,127}", value))


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def reject_constant(_):
    raise ValueError("nonstandard JSON constant")


def decode(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject_constant)


def authorized(grant, scope):
    if (not isinstance(grant, dict) or grant.keys() != {"scope", "expires", *ROLES}
            or grant.get("scope") != scope
            or type(grant.get("expires")) is not int or not time.time() < grant["expires"] <= MAX_EXPIRY):
        return False
    for role in ROLES:
        item = grant.get(role)
        if (not isinstance(item, dict) or item.get("read") is not True
                or type(item.get("size")) is not int or item["size"] < 0
                or item.keys() != {"read", "size", "sha256"}
                or not isinstance(item.get("sha256"), str)
                or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
            return False
    return True


def read_before(stream, size, expires):
    # A blocking pipe can outlive its grant, including while waiting for EOF.
    if not stream.seekable():
        if os.name != "posix":
            raise ValueError("unsupported input stream")
        while True:
            remaining = expires - time.time()
            if remaining <= 0:
                raise PermissionError
            if select.select([stream], [], [], min(remaining, 1))[0]:
                break
    if time.time() >= expires:
        raise PermissionError
    return stream.read(size)


def snapshot(stream, item, expires):
    # Consume exactly the approved frame. Never reopen a caller-supplied pathname.
    raw = bytearray()
    while len(raw) < item["size"]:
        chunk = read_before(stream, item["size"] - len(raw), expires)
        if not chunk:
            raise PermissionError
        raw.extend(chunk)
    if hashlib.sha256(raw).hexdigest() != item["sha256"]:
        raise PermissionError
    try:
        return decode(raw)
    except UnicodeDecodeError:
        raise ValueError("unsupported encoding") from None


def active_rows(records, placement, at, known, reasons, observed_nodes=None):
    fields = COMMON | (PLACEMENT if placement else {"asset"})
    for row in records:
        if not isinstance(row, dict):
            raise ValueError("unsupported record")
        start, end, collected = (row.get(k) for k in ("validFrom", "validUntil", "collectedAt"))
        interval = type(start) is int and type(end) is int and 0 <= start < end
        timestamp = type(collected) is int and collected >= 0
        # Either axis can independently rule out a record, even with incomplete metadata.
        if (timestamp and collected > known) or (interval and not start <= at < end):
            continue
        node = row.get("node")
        identity = None
        if (isinstance(node, dict) and node.keys() == {"cluster", "nativeId", "incarnation"}
                and all(map(identifier, node.values()))):
            identity = NodeIdentity(node["cluster"], node["nativeId"], node["incarnation"])
            if observed_nodes is not None and identity not in observed_nodes:
                continue
        if row.keys() - fields:
            raise ValueError("unexpected fields")
        kinds = ("observed", "declared") if placement else ("declared",)
        if row.get("kind") not in kinds:
            raise ValueError("unsupported evidence")
        if not interval or not timestamp:
            reasons.add("invalid-time")
            continue
        if placement and row["kind"] == "declared":
            reasons.add("unobserved")
            continue
        if not identifier(row.get("source")):
            reasons.add("unknown-source")
        if placement and not identifier(row.get("build")):
            reasons.add("unknown-build")
        chain = ("namespace", "workload", "podUid", "podName") if placement else ("asset",)
        if not all(identifier(row.get(k)) for k in chain):
            reasons.add("incomplete-chain")
        if identity is None:
            reasons.add("missing-node")
            if (placement and isinstance(node, dict) and identifier(node.get("cluster"))
                    and identifier(row.get("podUid"))):
                yield None, row
            continue
        if not placement and not identifier(row.get("asset")):
            continue
        yield identity, row


def disagree(records, fields):
    return any(len({row[key] for row in records if identifier(row.get(key))}) > 1
               for key in fields)


def reconcile(placements, catalog, at, known, limit):
    reasons = set()
    observed_nodes = set()
    pods = defaultdict(list)
    names = defaultdict(set)
    for node, row in active_rows(placements, True, at, known, reasons):
        # A mapping gap is observable even if this Pod cannot support a link.
        if node is not None:
            observed_nodes.add(node)
        if identifier(row.get("podUid")):
            key = row["node"]["cluster"], row["podUid"]
            pods[key].append((node, row))
            if identifier(row.get("namespace")) and identifier(row.get("podName")):
                names[key[0], row["namespace"], row["podName"]].add(key)

    disputed = {key for keys in names.values() if len(keys) > 1 for key in keys}
    if disputed:
        reasons.add("conflicting-pod-name")

    # Resolve conflicts before truncation, including observations beyond the display limit.
    by_node = defaultdict(list)
    for key, claims in pods.items():
        # Missing fields are not counter-evidence. Compare each known fact separately.
        facts = [r for _, r in claims]
        nodes = [r["node"] for r in facts]
        if (disagree(facts, ("namespace", "workload", "build", "podName"))
                or disagree(nodes, ("nativeId", "incarnation"))):
            reasons.add("conflicting-placement")
            continue
        if key in disputed:
            continue
        for node, row in claims:
            if node is not None and all(identifier(row.get(k)) for k in PLACEMENT | {"source"}):
                by_node[node].append(row)

    declarations = defaultdict(list)
    for node, row in active_rows(catalog, False, at, known, reasons, observed_nodes):
        declarations[node].append(row)

    assets, unmapped = [], []
    for node in sorted(observed_nodes):
        claims = declarations[node]
        if not claims or len({r["asset"] for r in claims}) != 1:
            reason = "conflicting-mapping" if claims else "missing-mapping"
            reasons.add(reason)
            if by_node[node]:
                unmapped.append(dict(node=node.to_dict(), observations=by_node[node], reason=reason))
            continue
        sourced = [r for r in claims if identifier(r.get("source"))]
        if not sourced:
            continue
        sources = {r["source"] for r in sourced}
        observations = [r for r in by_node[node] if sources - {r["source"]}]
        if len(observations) < len(by_node[node]):
            reasons.add("unknown-independent-source")
        if observations:
            assets.append(dict(asset=claims[0]["asset"], node=node.to_dict(),
                               declarations=sourced, observations=observations))
    if len(assets) + len(unmapped) > limit:
        reasons.add("query-limit")
    if not pods and not reasons:
        reasons.add("unobserved")
    unknown = {"unknown-build", "unobserved", "unknown-source", "unknown-independent-source"}
    status = "complete"
    if reasons:
        status = "unknown" if not assets and reasons <= unknown else "partial"
    result = dict(status=status, reasons=sorted(reasons), assets=assets[:limit])
    if unmapped and len(assets) < limit:
        result["unmapped"] = unmapped[:limit - len(assets)]
    return result


def query(grant, scope, at, known, limit, stream):
    if not authorized(grant, scope):
        return RESTRICTED
    if any(grant[role]["size"] > MAX_BYTES for role in ROLES):
        return {"status": "partial", "reasons": ["byte-limit"]}
    inputs = {}
    for role in ROLES:
        if not authorized(grant, scope):
            return RESTRICTED
        try:
            doc = snapshot(stream, grant[role], grant["expires"])
        except (ValueError, RecursionError):
            # The approved bytes were consumed, but the document is unsupported.
            # A later authorization failure still takes precedence.
            continue
        if isinstance(doc, dict):
            if doc.get("scope") != scope:
                return RESTRICTED
            if (doc.get("schema") == role + "/v1" and doc.keys() == {"schema", "scope", "records"}
                    and isinstance(doc["records"], list)):
                inputs[role] = doc["records"]
    if not authorized(grant, scope) or read_before(stream, 1, grant["expires"]):
        return RESTRICTED
    if len(inputs) != len(ROLES):
        return {"status": "unsupported"}
    return reconcile(**inputs, at=at, known=known, limit=limit)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


def main():
    parser = Parser(description=__doc__, allow_abbrev=False)
    names = ("org", "environment", "service", "revision")
    for name in names:
        parser.add_argument("--" + name, required=True)
    for name in ("at", "known"):
        parser.add_argument("--" + name, type=int, required=True)
    parser.add_argument("--limit", type=int, default=100)
    try:
        args = parser.parse_args()
        scope = {key: getattr(args, key) for key in names}
        if not all(map(identifier, scope.values())) or min(args.at, args.known) < 0 or not 1 <= args.limit <= 100:
            raise ValueError
        # Do not prefetch snapshot bytes before checking the caller's decision.
        buffer = getattr(sys.stdin, "buffer", None)
        if buffer is None or buffer.closed:
            raise PermissionError
        stream = getattr(buffer, "raw", buffer)
        raw = stream.readline(16385)
        if len(raw) > 16384 or not raw.endswith(b"\n"):
            raise ValueError
        grant = decode(raw)
    except (ValueError, RecursionError, OSError, OverflowError):
        result = RESTRICTED
    else:
        try:
            result = query(grant, scope, args.at, args.known, args.limit, stream)
        except (OSError, UnicodeError, OverflowError):
            result = RESTRICTED
        except (RecursionError, ValueError):
            result = {"status": "unsupported"}
    encoded = json.dumps(result, sort_keys=True)
    if result != RESTRICTED and not authorized(grant, scope):
        result = RESTRICTED
        encoded = json.dumps(result)
    print(encoded)
    return int(result["status"] != "complete")


if __name__ == "__main__":
    sys.exit(main())
