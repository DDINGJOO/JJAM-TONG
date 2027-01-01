"""Local lookup over caller-authorized synthetic service links and asset owners.

Replay registration gap queries from the repository root:
python3 -B -m unittest discover -s tests -p 'test_catalog_registration_gaps*.py' -v
"""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import combinations
from typing import Iterable, Tuple


@dataclass(frozen=True)
class AssetClaim:
    organization: str
    environment: str
    service: str
    deployment: str
    resource: Tuple[str, str, str]  # provider scope, resource type, native ID
    owner: str  # asset owner, independent of the service team
    kind: str
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


@dataclass(frozen=True)
class RevisedAssetClaim(AssetClaim):
    catalog_revision: str
    mapping_revision: str


@dataclass(frozen=True)
class MappingProposal:
    """One proposed resource for a single-valued slot of a deployment."""
    organization: str
    environment: str
    service: str
    deployment: str
    slot: str
    resource: Tuple[str, str, str]
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


def _present(value):
    return isinstance(value, str) and bool(value.strip())


_PREAUTHORIZED = object()
_ALL_SLOTS = object()
_ALL_PROPOSAL_SOURCES = object()
_NO_EXPECTED_SOURCES = object()
_ALL_PROPOSAL_PAIRS = object()
_ALL_PROPOSAL_TRIPLES = object()
_ALL_PROVIDER_SCOPES = object()
_ALL_RESOURCE_KINDS = object()
_ALL_RESOURCES = object()
_ALL_DEPLOYMENTS = object()
_ALL_CLAIM_KINDS = object()
_ALL_CLAIM_SOURCES = object()
_ALL_CLAIM_OWNERS = object()
_ALL_MAPPING_REVISIONS = object()
_ANY_PEER = object()
_CLAIM_KINDS = ("declared", "observed")


def _identified(resource):
    return isinstance(resource, tuple) and len(resource) == 3 and all(map(_present, resource))


def query_assets(claims: Iterable[AssetClaim], *, organization: str, environment: str,
                 service: str, valid_at: int, known_at: int,
                 require_revisions: bool = False, asset_grants=_PREAUTHORIZED,
                 provider_scope=_ALL_PROVIDER_SCOPES,
                 resource_kind=_ALL_RESOURCE_KINDS, resource_id=_ALL_RESOURCES,
                 deployment=_ALL_DEPLOYMENTS, claim_kind=_ALL_CLAIM_KINDS,
                 shared_with=_ANY_PEER, claim_source=_ALL_CLAIM_SOURCES,
                 claim_owner=_ALL_CLAIM_OWNERS,
                 claim_mapping_revision=_ALL_MAPPING_REVISIONS,
                 shared_only: bool = False, conflicts_only: bool = False) -> dict:
    """Omit asset_grants only for preauthorized inputs. Each granted
    (organization, environment, resource) includes all peer relationships.
    Intersect provider scope, type and full resource ID filters after authorization.
    Service, deployment, kind, source, owner and mapping revision must match one link. shared_with
    names the required peer. shared_only accepts any distinct service when
    no peer is named. conflicts_only selects owner conflicts and, when
    required, revision conflicts. Retain all peers on selected resources.
    """
    if (not all(map(_present, (organization, environment, service)))
            or type(valid_at) is not int or type(known_at) is not int):
        raise ValueError("Expected a populated scope and integer time ticks")

    if type(shared_only) is not bool:
        raise ValueError("Expected a boolean shared_only")
    if type(conflicts_only) is not bool:
        raise ValueError("Expected a boolean conflicts_only")
    if shared_with is not _ANY_PEER and (not _present(shared_with) or shared_with == service):
        raise ValueError("Expected a distinct nonblank peer service")
    if deployment is not _ALL_DEPLOYMENTS and not _present(deployment):
        raise ValueError("Expected a nonblank deployment")
    if claim_kind is not _ALL_CLAIM_KINDS and claim_kind not in _CLAIM_KINDS:
        raise ValueError("Expected declared or observed")
    if claim_source is not _ALL_CLAIM_SOURCES and not _present(claim_source):
        raise ValueError("Expected a nonblank claim source")
    if claim_owner is not _ALL_CLAIM_OWNERS and not _present(claim_owner):
        raise ValueError("Expected a nonblank claim owner")
    filter_revision = claim_mapping_revision is not _ALL_MAPPING_REVISIONS
    if filter_revision and not _present(claim_mapping_revision):
        raise ValueError("Expected a nonblank mapping revision")
    if provider_scope is not _ALL_PROVIDER_SCOPES and not _present(provider_scope):
        raise ValueError("Expected a nonblank provider scope")
    if resource_kind is not _ALL_RESOURCE_KINDS and not _present(resource_kind):
        raise ValueError("Expected a nonblank resource type")
    if resource_id is not _ALL_RESOURCES and not _identified(resource_id):
        raise ValueError("Expected provider scope, resource type and native ID")
    if asset_grants is not _PREAUTHORIZED and not isinstance(asset_grants, (set, frozenset)):
        return dict(status="restricted", assets=[])
    if (resource_id is not _ALL_RESOURCES and asset_grants is not _PREAUTHORIZED
            and (organization, environment, resource_id) not in asset_grants):
        return dict(status="restricted", reason="restricted", assets=[])
    restricted = False
    groups = {}
    uncertain_peers = set()
    uncertain_matches = set()
    incomplete = False
    for claim in claims:
        if isinstance(claim, MappingProposal):
            continue
        if (claim.organization, claim.environment) != (organization, environment):
            continue
        if type(claim.collected_at) is int and claim.collected_at > known_at:
            continue
        valid_interval = (type(claim.valid_from) is int and type(claim.valid_until) is int
                          and claim.valid_from < claim.valid_until)
        if valid_interval and not claim.valid_from <= valid_at < claim.valid_until:
            continue
        resource = claim.resource
        identified = _identified(resource)
        if asset_grants is not _PREAUTHORIZED and (
                not identified or (organization, environment, resource) not in asset_grants):
            if claim.service == service:
                restricted = True
            continue
        if identified and resource_id is not _ALL_RESOURCES and resource != resource_id:
            continue
        if identified and provider_scope is not _ALL_PROVIDER_SCOPES and resource[0] != provider_scope:
            continue
        if identified and resource_kind is not _ALL_RESOURCE_KINDS and resource[1] != resource_kind:
            continue
        if not identified or not _present(claim.service):
            incomplete = True
            continue
        if not valid_interval:
            if claim.service == service:
                incomplete = True
            else:
                uncertain_peers.add(resource)
                if shared_with is not _ANY_PEER and claim.service == shared_with:
                    uncertain_matches.add(resource)
            continue
        if type(claim.collected_at) is not int:
            incomplete = True
            continue
        if claim.service == service:
            if deployment is not _ALL_DEPLOYMENTS and not _present(claim.deployment):
                incomplete = True
            elif (claim_kind is not _ALL_CLAIM_KINDS and claim.kind not in _CLAIM_KINDS
                  and (deployment is _ALL_DEPLOYMENTS or claim.deployment == deployment)):
                incomplete = True
            elif (claim_source is not _ALL_CLAIM_SOURCES and not _present(claim.source)
                  and (deployment is _ALL_DEPLOYMENTS or claim.deployment == deployment)
                  and (claim_kind is _ALL_CLAIM_KINDS or claim.kind == claim_kind)):
                incomplete = True
        groups.setdefault(claim.resource, []).append(claim)

    assets = []
    uncertain_selection = False
    for resource, peers in groups.items():
        links = (c for c in peers if c.service == service
                 and (deployment is _ALL_DEPLOYMENTS or c.deployment == deployment)
                 and (claim_kind is _ALL_CLAIM_KINDS or c.kind == claim_kind)
                 and (claim_source is _ALL_CLAIM_SOURCES or c.source == claim_source))
        uncertain_link = False
        for link in links:
            revision = link.mapping_revision if isinstance(link, RevisedAssetClaim) else None
            if filter_revision and _present(revision) and revision != claim_mapping_revision:
                continue
            if claim_owner is not _ALL_CLAIM_OWNERS and _present(link.owner) and link.owner != claim_owner:
                continue
            if ((filter_revision and not _present(revision))
                    or (claim_owner is not _ALL_CLAIM_OWNERS and not _present(link.owner))):
                uncertain_link = True
                continue
            break
        else:
            uncertain_selection |= uncertain_link
            continue
        if shared_with is not _ANY_PEER and not any(c.service == shared_with for c in peers):
            if resource in uncertain_matches:
                uncertain_selection = True
            continue
        if shared_only and not any(c.service != service for c in peers):
            if resource in uncertain_peers:
                uncertain_selection = True
            continue
        owners = {c.owner for c in peers if _present(c.owner)}
        missing = any(not all(map(_present, (c.deployment, c.owner, c.source)))
                      or c.kind not in _CLAIM_KINDS for c in peers)
        missing = missing or resource in uncertain_peers
        conflict = len(owners) > 1
        if require_revisions:
            # Versions belong to a service link, not to the shared asset.
            versions = {}
            for peer in peers:
                if not isinstance(peer, RevisedAssetClaim) or not all(map(
                        _present, (peer.catalog_revision, peer.mapping_revision))):
                    missing = True
                    continue
                key = (peer.service, peer.deployment)
                pair = (peer.catalog_revision, peer.mapping_revision)
                if versions.setdefault(key, pair) != pair:
                    conflict = True
        status = "conflict" if conflict else "partial" if missing or incomplete else "complete"
        if conflicts_only and not conflict:
            if missing:
                uncertain_selection = True
            continue
        assets.append(dict(resource=resource, claims=tuple(peers), status=status,
                           owner=next(iter(owners)) if status == "complete" else None))

    if any(a["status"] == "conflict" for a in assets):
        status = "conflict"
    elif incomplete or uncertain_selection or any(a["status"] == "partial" for a in assets):
        status = "partial"
    else:
        status = "complete" if assets else "unknown"
    if restricted:
        return dict(status="partial" if assets else "restricted", assets=assets,
                    reason="restricted")
    return dict(status=status, assets=assets)


@dataclass(frozen=True)
class CatalogSnapshot:
    """Authorized inventories for one scope and point in time."""
    organization: str
    environment: str
    valid_at: int
    collected_at: int
    discovered: tuple
    registered: tuple
    services: tuple


def query_catalog_coverage(claims, snapshot: CatalogSnapshot, *, organization,
                           environment, valid_at, known_at, coverage="unknown",
                           historical_coverage="unknown", require_revisions: bool = False,
                           asset_grants=_PREAUTHORIZED):
    """During an outage, 'complete' attests to both past inventories and links.

    The caller selects the last authorized snapshot. Freeze that comparison
    at collection time so later corrections cannot rewrite the saved result.
    Current asset grants apply even when the evidence is historical.
    """
    if not all(map(_present, (organization, environment))) or any(
            type(t) is not int for t in (valid_at, known_at)):
        raise ValueError("Expected a populated scope and integer time ticks")
    if coverage == "denied" or (asset_grants is not _PREAUTHORIZED and (
            not isinstance(asset_grants, (set, frozenset)) or not asset_grants)):
        return {"status": "restricted"}
    if not isinstance(snapshot, CatalogSnapshot):
        return dict(status="unknown", reason="snapshot_unavailable")
    if (snapshot.organization, snapshot.environment) != (
            organization, environment):
        return {"status": "restricted"}
    if (coverage == "outage" and type(snapshot.collected_at) is int
            and snapshot.collected_at > known_at):
        return dict(status="unknown", reason="not_yet_known")
    if (type(snapshot.valid_at) is not int or type(snapshot.collected_at) is not int
            or snapshot.valid_at > valid_at or snapshot.collected_at > known_at):
        return dict(status="unknown", reason="snapshot_unavailable")
    if (not all(isinstance(items, tuple) for items in (
            snapshot.services, snapshot.discovered, snapshot.registered))
            or not all(map(_present, snapshot.services))
            or not all(isinstance(key, tuple) and len(key) == 3 and all(map(_present, key))
                       for key in snapshot.discovered + snapshot.registered)):
        return dict(status="partial", reason="invalid_inventory")

    replay = (coverage == "outage" and historical_coverage == "complete"
              and snapshot.valid_at < valid_at)
    cutoff = snapshot.collected_at if replay else known_at
    discovered, registered = set(snapshot.discovered), set(snapshot.registered)
    inventory = discovered | registered
    hidden = set()
    if asset_grants is not _PREAUTHORIZED:
        hidden = {key for key in inventory
                  if (organization, environment, key) not in asset_grants}
    restricted = bool(hidden)
    rows = tuple(claims)
    links = {}
    unmapped = []
    incomplete = False
    for service in sorted(set(snapshot.services)):
        result = query_assets(rows, organization=organization, environment=environment,
                              service=service, valid_at=snapshot.valid_at, known_at=cutoff,
                              require_revisions=require_revisions, asset_grants=asset_grants)
        if result.get("reason") == "restricted" or result["status"] == "restricted":
            restricted = True
        if result["status"] in ("partial", "conflict"):
            incomplete = True
        if result["assets"]:
            links[service] = result["assets"]
        elif result["status"] == "unknown":
            unmapped.append(service)

    if restricted:
        if not links and not inventory - hidden:
            return {"status": "restricted"}
        if coverage != "complete" or snapshot.valid_at != valid_at:
            return dict(status="partial", reason="restricted", evidence_at=snapshot.valid_at,
                        historical_links=links)
        return dict(status="partial", reason="restricted", links=links)
    unregistered = sorted(discovered - registered)
    if replay and not incomplete:
        return dict(status="partial", reason="outage", evidence_at=snapshot.valid_at,
                    historical_links=links, historical_known_at=cutoff,
                    historical_unmapped=unmapped,
                    historical_unregistered=unregistered)
    if coverage != "complete" or snapshot.valid_at != valid_at:
        reason = coverage if coverage in ("outage", "missing_tags", "failed") else (
            "stale" if coverage == "complete" else "unknown_coverage")
        return dict(status="partial", reason=reason, evidence_at=snapshot.valid_at,
                    historical_links=links)
    if incomplete:
        return dict(status="partial", reason="uncertain_links", links=links)
    return dict(status="complete", links=links, unmapped=unmapped,
                unregistered=unregistered)


def _latest_changes(resources):
    snapshots = {}
    for resource, rows in resources.items():
        for row in rows:
            history = snapshots.setdefault(row.source, {})
            history.setdefault(row.collected_at, set()).add(resource)

    changes = {}
    for source, history in snapshots.items():
        ticks = sorted(history)
        latest = ticks[-1]
        if len(ticks) == 1:
            changes[source] = dict(latest_at=latest, previous_at=None,
                                   added=None, removed=None)
            continue
        previous = ticks[-2]
        changes[source] = dict(latest_at=latest, previous_at=previous,
                               added=sorted(history[latest] - history[previous]),
                               removed=sorted(history[previous] - history[latest]))
    return changes


def _valid_sources(sources):
    return (isinstance(sources, (set, frozenset)) and bool(sources)
            and all(map(_present, sources)))


def query_mapping_candidates(proposals, *, organization, environment, service,
                             deployment, valid_at, known_at, asset_grants=_PREAUTHORIZED,
                             expected_slot=_ALL_SLOTS, summarize_sources=False,
                             report_source_conflicts=False, collected_since=None,
                             proposal_sources=_ALL_PROPOSAL_SOURCES,
                             proposal_pairs=_ALL_PROPOSAL_PAIRS, proposal_source_since=None,
                             proposal_source_until=None, proposal_triples=_ALL_PROPOSAL_TRIPLES,
                             report_candidate_support=False, report_simultaneous_conflicts=False,
                             report_latest_conflicts=False, report_latest_changes=False,
                             report_latest_support=False, report_latest_disjoint=False,
                             report_latest_common=False, expected_sources=_NO_EXPECTED_SOURCES,
                             slot_expected_sources=_NO_EXPECTED_SOURCES, source_max_age=None,
                             candidate_max_age=None, candidate_expected_sources=_NO_EXPECTED_SOURCES,
                             candidate_min_sources=None, candidate_min_exclusive_sources=None,
                             candidate_min_latest_sources=None, report_latest_exclusive=False,
                             candidate_min_latest_exclusive_sources=None):
    """Apply grants before exact slot selection so hidden slots cannot be probed.

    Omit grants only for authorized proposals. A missing slot may belong to
    the requested group, so it still makes the result incomplete. Optionally
    report the last visible collection tick per source for each candidate.
    report_source_conflicts lists sources proposing multiple distinct
    visible resources in the same slot, regardless of repeated proposals.
    report_simultaneous_conflicts lists (source, collected_at) pairs that
    proposed distinct visible resources within one slot at the same tick.
    report_latest_conflicts compares the sets proposed at each source's
    own latest visible tick within the slot, keeping all ties.
    report_latest_common intersects all visible sources’ latest candidate sets
    per slot. A single source contributes its own set without implying agreement.
    expected_sources reports which requested sources are absent in each visible
    slot after filtering. Any gap makes the result incomplete without inferring why.
    slot_expected_sources adds required sources only for the named visible slots.
    candidate_expected_sources checks required sources separately for each visible resource.
    source_max_age marks a slot's sources stale when their latest visible
    collection across all candidates is more than this many ticks before known_at.
    candidate_max_age applies the same test independently to each candidate.
    report_latest_disjoint lists only source pairs with no common asset
    among those latest proposals.
    report_latest_changes compares each source's two latest visible ticks
    within a slot. Missing comparisons yield None, not an empty difference.
    report_latest_support partitions each candidate's sources by whether
    their latest visible proposals in this slot include that candidate.
    report_latest_exclusive lists only sources whose latest visible proposals
    in this slot identify exactly one distinct resource, that candidate.
    report_candidate_support separates sources unique to a candidate from
    those also proposing other visible resources in that slot.
    With collected_since, only proposals collected in (collected_since,
    known_at] contribute to candidates, source summaries and conflicts.
    After authorization, intersect the common window with each source's
    exclusive proposal_source_since and inclusive proposal_source_until
    bounds. Unlisted sources keep the common window.
    proposal_sources selects a nonempty set of exact source names after
    authorization. proposal_pairs further restricts complete (slot, source)
    pairs. proposal_triples matches (slot, source, collected_at) on one row.
    Missing provenance still marks the result incomplete.
    candidate_min_sources counts distinct visible sources per candidate.
    candidate_min_exclusive_sources counts only sources proposing no other
    visible candidate in the same slot.
    candidate_min_latest_sources counts each source once per candidate
    proposed at that source's latest visible tick in the slot, including ties.
    candidate_min_latest_exclusive_sources excludes ties across assets at
    that tick, even if a source repeated the same proposal multiple times.
    Falling short marks the result incomplete without resolving conflicts.
    """
    for name, minimum in (("candidate_min_sources", candidate_min_sources),
                          ("candidate_min_latest_sources", candidate_min_latest_sources),
                          ("candidate_min_latest_exclusive_sources", candidate_min_latest_exclusive_sources),
                          ("candidate_min_exclusive_sources", candidate_min_exclusive_sources)):
        if minimum is not None and (type(minimum) is not int or minimum < 1):
            raise ValueError(f"Expected a positive integer {name}")
    if source_max_age is not None and (type(source_max_age) is not int or source_max_age < 0):
        raise ValueError("Expected a nonnegative integer source_max_age")
    if candidate_max_age is not None and (type(candidate_max_age) is not int or candidate_max_age < 0):
        raise ValueError("Expected a nonnegative integer candidate_max_age")
    if type(summarize_sources) is not bool:
        raise ValueError("summarize_sources must be a boolean")
    if type(report_source_conflicts) is not bool:
        raise ValueError("report_source_conflicts must be a boolean")
    if type(report_simultaneous_conflicts) is not bool:
        raise ValueError("report_simultaneous_conflicts must be a boolean")
    if type(report_latest_conflicts) is not bool:
        raise ValueError("report_latest_conflicts must be a boolean")
    if type(report_latest_common) is not bool:
        raise ValueError("report_latest_common must be a boolean")
    if type(report_latest_disjoint) is not bool:
        raise ValueError("report_latest_disjoint must be a boolean")
    if type(report_latest_changes) is not bool:
        raise ValueError("report_latest_changes must be a boolean")
    if type(report_latest_exclusive) is not bool:
        raise ValueError("report_latest_exclusive must be a boolean")
    if type(report_latest_support) is not bool:
        raise ValueError("report_latest_support must be a boolean")
    if type(report_candidate_support) is not bool:
        raise ValueError("report_candidate_support must be a boolean")
    scope = (organization, environment, service, deployment)
    if not all(map(_present, scope)) or any(type(t) is not int for t in (valid_at, known_at)):
        raise ValueError("Expected a populated deployment scope and integer time ticks")
    if collected_since is not None and (
            type(collected_since) is not int or collected_since >= known_at):
        raise ValueError("Expected an integer collected_since before known_at")
    if proposal_source_since is not None and (
            not isinstance(proposal_source_since, Mapping)
            or any(not _present(source) or type(tick) is not int or tick >= known_at
                   for source, tick in proposal_source_since.items())):
        raise ValueError("Expected nonblank sources mapped to integer ticks before known_at")
    if proposal_source_until is not None and (
            not isinstance(proposal_source_until, Mapping)
            or any(not _present(source) or type(tick) is not int
                   for source, tick in proposal_source_until.items())):
        raise ValueError("Expected nonblank sources mapped to integer upper bounds")
    if expected_slot is not _ALL_SLOTS and not _present(expected_slot):
        raise ValueError("Expected a nonblank slot name")
    for sources, omitted in ((proposal_sources, _ALL_PROPOSAL_SOURCES),
                             (expected_sources, _NO_EXPECTED_SOURCES),
                             (candidate_expected_sources, _NO_EXPECTED_SOURCES)):
        if sources is not omitted and not _valid_sources(sources):
            raise ValueError("Expected a nonempty set of nonblank proposal sources")
    if slot_expected_sources is _NO_EXPECTED_SOURCES:
        slot_expected_sources = {}
    elif (not isinstance(slot_expected_sources, Mapping) or not slot_expected_sources
          or any(not _present(slot) or not _valid_sources(sources)
                 for slot, sources in slot_expected_sources.items())):
        raise ValueError("Expected nonblank slots mapped to nonempty sets of source names")
    common_sources = set() if expected_sources is _NO_EXPECTED_SOURCES else expected_sources
    if proposal_pairs is not _ALL_PROPOSAL_PAIRS and (
            not isinstance(proposal_pairs, (set, frozenset)) or not proposal_pairs
            or not all(isinstance(pair, tuple) and len(pair) == 2 and all(map(_present, pair))
                       for pair in proposal_pairs)):
        raise ValueError("Expected a nonempty set of (slot, source) pairs")
    if proposal_triples is not _ALL_PROPOSAL_TRIPLES and (
            not isinstance(proposal_triples, (set, frozenset)) or not proposal_triples
            or not all(isinstance(key, tuple) and len(key) == 3
                       and _present(key[0]) and _present(key[1]) and type(key[2]) is int
                       for key in proposal_triples)):
        raise ValueError("Expected a nonempty set of (slot, source, integer tick) triples")
    if asset_grants is not _PREAUTHORIZED and not isinstance(asset_grants, (set, frozenset)):
        return dict(status="restricted", reason="restricted", slots={}, incomplete=False)
    restricted = False
    groups = {}
    incomplete = False
    for row in proposals:
        if (row.organization, row.environment, row.service, row.deployment) != scope:
            continue
        if type(row.collected_at) is int and (
                row.collected_at > known_at
                or (collected_since is not None and row.collected_at <= collected_since)):
            continue
        valid_interval = (type(row.valid_from) is int and type(row.valid_until) is int
                          and row.valid_from < row.valid_until)
        if valid_interval and not row.valid_from <= valid_at < row.valid_until:
            continue
        valid_resource = (isinstance(row.resource, tuple) and len(row.resource) == 3
                          and all(map(_present, row.resource)))
        if asset_grants is not _PREAUTHORIZED and (
                not valid_resource or (organization, environment, row.resource) not in asset_grants):
            restricted = True
            continue
        if _present(row.source) and type(row.collected_at) is int:
            if (proposal_source_since is not None and row.source in proposal_source_since
                    and row.collected_at <= proposal_source_since[row.source]):
                continue
            if (proposal_source_until is not None and row.source in proposal_source_until
                    and row.collected_at > proposal_source_until[row.source]):
                continue
        if expected_slot is not _ALL_SLOTS and _present(row.slot) and row.slot != expected_slot:
            continue
        if (proposal_sources is not _ALL_PROPOSAL_SOURCES and _present(row.source)
                and row.source not in proposal_sources):
            continue
        if (proposal_pairs is not _ALL_PROPOSAL_PAIRS and _present(row.slot)
                and _present(row.source) and (row.slot, row.source) not in proposal_pairs):
            continue
        if (proposal_triples is not _ALL_PROPOSAL_TRIPLES and _present(row.slot)
                and _present(row.source) and type(row.collected_at) is int
                and (row.slot, row.source, row.collected_at) not in proposal_triples):
            continue
        if not valid_interval:
            incomplete = True
            continue
        if (type(row.collected_at) is not int or not _present(row.slot)
                or not _present(row.source) or not valid_resource):
            incomplete = True
            continue
        groups.setdefault(row.slot, {}).setdefault(row.resource, []).append(row)

    slots = {}
    need_latest_exclusive = report_latest_exclusive or candidate_min_latest_exclusive_sources is not None
    need_latest_support = (report_latest_support or need_latest_exclusive
                           or candidate_min_latest_sources is not None)
    need_latest_assets = (report_latest_conflicts or need_latest_support
                          or report_latest_disjoint or report_latest_common
                          or source_max_age is not None)
    need_support = report_candidate_support or candidate_min_exclusive_sources is not None
    for slot, resources in groups.items():
        if report_source_conflicts or need_support:
            resource_counts = Counter()
            for rows in resources.values():
                resource_counts.update({row.source for row in rows})
            conflicts = {source for source, count in resource_counts.items() if count > 1}
        candidates = []
        latest_ticks = {}
        latest_assets = {}
        for key, rows in resources.items():
            candidate = dict(resource=key, proposals=tuple(rows))
            if candidate_expected_sources is not _NO_EXPECTED_SOURCES:
                missing = sorted(candidate_expected_sources.difference(row.source for row in rows))
                candidate["missing_sources"] = missing
                if missing:
                    incomplete = True
            if summarize_sources or need_latest_assets or candidate_max_age is not None:
                latest = {}
                for row in rows:
                    latest[row.source] = max(row.collected_at, latest.get(row.source, row.collected_at))
            if candidate_max_age is not None:
                stale = sorted(source for source, tick in latest.items()
                               if known_at - tick > candidate_max_age)
                candidate["stale_sources"] = stale
                if stale:
                    incomplete = True
            if need_latest_assets:
                for source, tick in latest.items():
                    if source not in latest_ticks or tick > latest_ticks[source]:
                        latest_ticks[source] = tick
                        latest_assets[source] = {key}
                    elif tick == latest_ticks[source]:
                        latest_assets[source].add(key)
            if summarize_sources:
                candidate["latest_by_source"] = latest
            if need_support or candidate_min_sources is not None:
                sources = {row.source for row in rows}
            if candidate_min_sources is not None:
                candidate["source_count"] = len(sources)
                if len(sources) < candidate_min_sources:
                    incomplete = True
            if need_support:
                exclusive = sources - conflicts
            if candidate_min_exclusive_sources is not None:
                candidate["exclusive_source_count"] = len(exclusive)
                if len(exclusive) < candidate_min_exclusive_sources:
                    incomplete = True
            if report_candidate_support:
                candidate["exclusive_sources"] = sorted(exclusive)
                candidate["shared_sources"] = sorted(sources & conflicts)
            candidates.append(candidate)
        if need_latest_support:
            for candidate in candidates:
                sources = {row.source for row in candidate["proposals"]}
                current = {s for s in sources if candidate["resource"] in latest_assets[s]}
                if need_latest_exclusive:
                    unique = {s for s in current if len(latest_assets[s]) == 1}
                    if report_latest_exclusive:
                        candidate["latest_exclusive_sources"] = sorted(unique)
                    if candidate_min_latest_exclusive_sources is not None:
                        candidate["latest_exclusive_source_count"] = len(unique)
                        if len(unique) < candidate_min_latest_exclusive_sources:
                            incomplete = True
                if candidate_min_latest_sources is not None:
                    candidate["latest_source_count"] = len(current)
                    if len(current) < candidate_min_latest_sources:
                        incomplete = True
                if report_latest_support:
                    candidate["latest_sources"] = sorted(current)
                    candidate["historical_only_sources"] = sorted(sources - current)
        slots[slot] = dict(status="conflict" if len(resources) > 1 else "candidate",
                           candidates=candidates)
        if source_max_age is not None:
            stale = sorted(source for source, tick in latest_ticks.items()
                           if known_at - tick > source_max_age)
            slots[slot]["stale_sources"] = stale
            if stale:
                incomplete = True
        required = common_sources.union(slot_expected_sources.get(slot, ()))
        if required:
            visible = (row.source for rows in resources.values() for row in rows)
            missing = sorted(required.difference(visible))
            slots[slot]["missing_sources"] = missing
            if missing:
                incomplete = True
        if report_source_conflicts:
            slots[slot]["conflicting_sources"] = sorted(conflicts)
        if report_latest_changes:
            slots[slot]["latest_changes"] = _latest_changes(resources)
        if report_latest_conflicts:
            slots[slot]["latest_conflicts"] = [
                (a, b) for a, b in combinations(sorted(latest_assets), 2)
                if latest_assets[a] != latest_assets[b]]
        if report_latest_common:
            slots[slot]["latest_common"] = sorted(set.intersection(*latest_assets.values()))
        if report_latest_disjoint:
            slots[slot]["latest_disjoint"] = [
                (a, b) for a, b in combinations(sorted(latest_assets), 2)
                if latest_assets[a].isdisjoint(latest_assets[b])]
        if report_simultaneous_conflicts:
            counts = Counter()
            for rows in resources.values():
                counts.update({(row.source, row.collected_at) for row in rows})
            slots[slot]["simultaneous_conflicts"] = sorted(
                pair for pair, count in counts.items() if count > 1)
    if restricted:
        return dict(status="partial" if slots else "restricted", reason="restricted",
                    slots=slots, incomplete=incomplete)
    if any(group["status"] == "conflict" for group in slots.values()):
        status = "conflict"
    elif incomplete:
        status = "partial"
    else:
        status = "candidate" if slots else "unknown"
    return dict(status=status, slots=slots, incomplete=incomplete)


def _valid_asset_interval(claim):
    return (type(claim.valid_from) is int and type(claim.valid_until) is int
            and claim.valid_from < claim.valid_until)


def _outside_asset_window(claim, valid_at, known_at):
    return ((type(claim.collected_at) is int and claim.collected_at > known_at)
            or (_valid_asset_interval(claim) and not claim.valid_from <= valid_at < claim.valid_until))


def query_asset_impact(claims, *, organization, environment, resource,
                       valid_at, known_at, asset_grants):
    """Find candidate deployments without a starting service.

    As in query_assets, a grant covers all peers on exactly one scoped resource.
    None means the mapping inventory is unavailable. An empty iterable means
    no matching link in the supplied inventory, never proof of no impact.
    """
    if not (_present(organization) and _present(environment) and _identified(resource)):
        return dict(status="unknown", reason="missing_scope", candidates=[])
    if (not isinstance(asset_grants, (set, frozenset))
            or (organization, environment, resource) not in asset_grants):
        return dict(status="restricted", candidates=[])
    if type(valid_at) is not int or type(known_at) is not int:
        return dict(status="unknown", reason="missing_time", candidates=[])
    if claims is None:
        return dict(status="unknown", reason="missing_inventory", candidates=[])

    groups = {}
    owners = set()
    incomplete = False
    for claim in claims:
        if not isinstance(claim, AssetClaim) or (
                claim.organization, claim.environment, claim.resource
        ) != (organization, environment, resource):
            continue
        if _outside_asset_window(claim, valid_at, known_at):
            continue
        if not _valid_asset_interval(claim):
            incomplete = True
            continue
        if (type(claim.collected_at) is not int or claim.kind not in _CLAIM_KINDS
                or not all(map(_present, (claim.service, claim.deployment, claim.source)))):
            incomplete = True
            continue
        owner = claim.owner if _present(claim.owner) else None
        if owner is None:
            incomplete = True
        else:
            owners.add(owner)
        link = dict(assetOwner=owner, source=claim.source, kind=claim.kind,
                    validFrom=claim.valid_from, validUntil=claim.valid_until,
                    collectedAt=claim.collected_at)
        if isinstance(claim, RevisedAssetClaim):
            for key, value in (("catalogRevision", claim.catalog_revision),
                               ("mappingRevision", claim.mapping_revision)):
                if _present(value):
                    link[key] = value
                else:
                    incomplete = True
        groups.setdefault((claim.service, claim.deployment), []).append(link)

    candidates = [dict(service=service, deployment=deployment,
                       serviceOwnerStatus="unknown", evidence=links)
                  for (service, deployment), links in sorted(groups.items())]
    status = "partial" if incomplete else "candidates" if candidates else "unknown"
    result = dict(status=status, organization=organization, environment=environment,
                  resource=list(resource), validAt=valid_at, knownAt=known_at,
                  assetOwners=sorted(owners), ownerConflict=len(owners) > 1,
                  candidates=candidates)
    if incomplete or not candidates:
        result["reason"] = "incomplete_mapping" if incomplete else "no_matching_link"
    return result


def _registration_link_scope(scope, services, deployments, service_grants, deployment_grants):
    service_list = services if isinstance(services, tuple) else ()
    valid_services = {service for service in service_list if _present(service)}
    deployment_lists = deployments if isinstance(deployments, Mapping) else {}
    complete = (isinstance(services, tuple) and all(map(_present, service_list))
                and isinstance(deployments, Mapping) and deployments.keys() == valid_services)
    endpoints = set()
    services_with_complete_deployments = set()
    for service in valid_services:
        names = deployment_lists.get(service)
        if not isinstance(names, tuple):
            complete = False
            continue
        if all(map(_present, names)):
            services_with_complete_deployments.add(service)
        else:
            complete = False
        endpoints.update((service, name) for name in names if _present(name))

    reasons = set()
    if not complete:
        reasons.add("link_scope_incomplete")
    if not all(isinstance(grants, (set, frozenset)) for grants in (service_grants, deployment_grants)):
        return endpoints, set(), set(), reasons | {"links_restricted"}
    authorized_endpoints = {grant[2:] for grant in deployment_grants
                            if isinstance(grant, tuple) and len(grant) == 4
                            and grant[:2] == scope and grant[:3] in service_grants}
    restricted_services = {service for service in valid_services if (*scope, service) not in service_grants}
    restricted_services.update(service for service, _ in endpoints - authorized_endpoints)
    if restricted_services:
        reasons.add("links_restricted")
    fully_visible_services = services_with_complete_deployments - restricted_services
    return endpoints, authorized_endpoints, fully_visible_services, reasons


def _registration_claims(claims, scope, inventory, endpoints, authorized_endpoints,
                         fully_visible_services, scope_reasons, valid_at, known_at):
    by_resource = {}
    uncertain = set()
    reasons = set()
    if not isinstance(claims, (list, tuple)):
        return by_resource, uncertain, {"link_inventory_unavailable"}
    listed_deployments = {deployment for _, deployment in endpoints}
    for claim in claims:
        if isinstance(claim, MappingProposal):
            continue
        if not isinstance(claim, AssetClaim):
            if not scope_reasons:
                reasons.add("unidentified_link")
            continue
        claim_scope = claim.organization, claim.environment
        if any(_present(part) and part != expected for part, expected in zip(claim_scope, scope)):
            continue
        if _outside_asset_window(claim, valid_at, known_at):
            continue
        service, deployment = claim.service, claim.deployment
        endpoint = service, deployment
        identified_endpoint = _present(service) and _present(deployment)
        if _identified(claim.resource) and claim.resource not in inventory:
            continue
        if identified_endpoint and endpoint not in authorized_endpoints:
            if not scope_reasons:
                reasons.add("links_restricted")
            continue
        if not identified_endpoint:
            visible = (service in fully_visible_services if _present(service) else
                       not scope_reasons and bool(listed_deployments) and
                       (not _present(deployment) or deployment in listed_deployments))
            if not visible:
                # Missing scope does not prove exclusion. Avoid identifying a
                # restricted endpoint or attributing the claim to an asset.
                if not scope_reasons:
                    reasons.add("link_scope_incomplete")
                continue
        if not _identified(claim.resource):
            reasons.add("unidentified_link")
            continue
        # Check the claimed coverage across the entire readable inventory,
        # including discovered resources that have no registration result row.
        if identified_endpoint and endpoint not in endpoints:
            reasons.add("link_scope_incomplete")
        elif claim_scope != scope or not identified_endpoint:
            uncertain.add(claim.resource)
        else:
            by_resource.setdefault(claim.resource, []).append(claim)
    return by_resource, uncertain, reasons


def _registration_asset(resource, claims, uncertain, reasons, lookup):
    impact = query_asset_impact(claims, resource=resource, **lookup)
    candidates = impact["candidates"]
    links = [dict(service=row["service"], deployment=row["deployment"]) for row in candidates]
    revision_conflict = any(len({
        (link["catalogRevision"], link["mappingRevision"])
        for link in row["evidence"] if "catalogRevision" in link and "mappingRevision" in link
    }) > 1 for row in candidates)
    if impact["ownerConflict"] or revision_conflict:
        status, why = "conflict", {"conflicting_links"}
    elif uncertain or impact["status"] == "partial":
        status, why = ("partial" if links else "unknown"), reasons | {"incomplete_mapping"}
    elif links:
        status, why = "linked", set()
    elif reasons:
        status, why = "unknown", reasons
    else:
        status, why = "unlinked", {"no_matching_link"}
    return dict(resource=list(resource), status=status, reasons=sorted(why), links=links)


def query_catalog_registration_gaps(claims, snapshot: CatalogSnapshot, *, organization, environment,
                                    valid_at, known_at, asset_grants, deployments=None,
                                    service_grants=None, deployment_grants=None,
                                    inventory_coverage="unknown", link_coverage="unknown",
                                    max_inventory_age=None):
    """Reverse lookup on a caller-approved snapshot and a finite list or tuple of claims.

    For the requested scope and ticks, pass "complete" for each fully collected
    inventory and link coverage, or "denied" when access was revoked.
    Deployments maps each snapshot service to its full tuple of deployments;
    an explicit empty tuple covers a service with zero deployments. Supply current
    grants as sets of (org, env, resource), (org, env, service) and
    (org, env, service, deployment). Scope checks include granted discovered
    and registered assets. An applicable link without both endpoint grants
    limits coverage across all assets, including when the endpoint is absent
    from the supplied scope. A granted link outside the supplied scope marks
    that scope incomplete. Both diagnostics omit the endpoint and asset
    association. A link with no service identifier requires a possible
    deployment in the fully visible scope to report a mapping problem.
    Report other collection gaps through link_coverage.
    The snapshot must match valid_at and be known by known_at. Optionally bound
    the elapsed ticks since collection with max_inventory_age.

    Rows describe registered assets and their visible evidence. Only an asset
    with status unlinked has a confirmed absence. The top-level status reports
    coverage.
    """
    scope = organization, environment
    if not all(map(_present, scope)) or any(type(t) is not int for t in (valid_at, known_at)):
        raise ValueError("Expected a populated scope and integer time ticks")
    if max_inventory_age is not None and (type(max_inventory_age) is not int or max_inventory_age < 0):
        raise ValueError("Expected a nonnegative inventory age")
    if (inventory_coverage == "denied" or not isinstance(asset_grants, (set, frozenset))
            or not any(isinstance(grant, tuple) and len(grant) == 3 and grant[:2] == scope
                       and _identified(grant[2]) for grant in asset_grants)):
        return dict(status="restricted")
    if not isinstance(snapshot, CatalogSnapshot):
        return dict(status="unknown", reasons=["snapshot_unavailable"])
    if (snapshot.organization, snapshot.environment) != scope:
        return dict(status="restricted")
    if (type(snapshot.valid_at) is not int or type(snapshot.collected_at) is not int
            or snapshot.valid_at > valid_at or snapshot.collected_at > known_at):
        return dict(status="unknown", reasons=["snapshot_unavailable"])

    registered_list = snapshot.registered if isinstance(snapshot.registered, tuple) else ()
    registered = {resource for resource in registered_list if _identified(resource)}
    resources = {resource for resource in registered if (*scope, resource) in asset_grants}
    if registered and not resources:
        return dict(status="restricted")
    result = dict(organization=organization, environment=environment, validAt=valid_at, knownAt=known_at,
                  inventory=dict(validAt=snapshot.valid_at, collectedAt=snapshot.collected_at))
    if (snapshot.valid_at != valid_at
            or max_inventory_age is not None and known_at - snapshot.collected_at > max_inventory_age):
        return dict(result, status="partial", reasons=["stale_inventory"], assets=[])

    reasons = set()
    if inventory_coverage != "complete":
        reasons.add("inventory_coverage_incomplete")
    discovered_list = snapshot.discovered if isinstance(snapshot.discovered, tuple) else ()
    discovered = {resource for resource in discovered_list if _identified(resource)}
    if (not isinstance(snapshot.registered, tuple) or not all(map(_identified, registered_list))
            or not isinstance(snapshot.discovered, tuple) or not all(map(_identified, discovered_list))):
        reasons.add("invalid_inventory")
    inventory = resources | {resource for resource in discovered if (*scope, resource) in asset_grants}
    if inventory != registered | discovered:
        reasons.add("inventory_restricted")
    endpoints, authorized_endpoints, fully_visible_services, scope_reasons = _registration_link_scope(
        scope, snapshot.services, deployments, service_grants, deployment_grants)
    reasons.update(scope_reasons)
    if link_coverage == "denied":
        reasons.add("links_restricted")
        claims = ()
    elif link_coverage != "complete":
        reasons.add("link_coverage_incomplete")
    by_resource, uncertain, claim_reasons = _registration_claims(
        claims, scope, inventory, endpoints, authorized_endpoints, fully_visible_services,
        scope_reasons, valid_at, known_at)
    reasons.update(claim_reasons)

    lookup = dict(organization=organization, environment=environment, valid_at=valid_at,
                  known_at=known_at, asset_grants=asset_grants)
    assets = [_registration_asset(r, by_resource.get(r, ()), r in uncertain, reasons, lookup)
              for r in sorted(resources)]
    all_reasons = reasons | {reason for row in assets if row["status"] in ("partial", "unknown", "conflict")
                             for reason in row["reasons"]}
    return dict(result, status="partial" if all_reasons else "complete",
                reasons=sorted(all_reasons), assets=assets)


@dataclass(frozen=True)
class AssetReplacement:
    """A directed CMDB transition, with separate effective and knowledge clocks."""
    organization: str
    environment: str
    prior: Tuple[str, str, str]
    successor: Tuple[str, str, str]
    source: str
    effective_at: int
    collected_at: int


def query_asset_replacement_impact(claims, replacements, *, organization, environment,
                                   prior, successor, known_at, asset_grants,
                                   approved_sources, coverage="unknown"):
    """Trace a single handoff in a bounded inventory of integer time ticks.

    The caller grants both assets and scoped (organization, environment, source)
    feeds. Within those feeds a retiring asset and its successor must each have
    a unique handoff. Mapping candidates establish neither traffic nor cause.
    """
    scope = organization, environment
    if not isinstance(claims, (list, tuple)) or len(claims) > 200:
        return dict(status="unknown", reason="unsupported_inventory")
    if not (all(map(_present, scope)) and _identified(prior) and _identified(successor)
            and prior != successor and type(known_at) is int):
        return dict(status="unknown", reason="missing_scope_or_time")
    if (coverage == "denied" or not isinstance(asset_grants, (set, frozenset))
            or not all((*scope, asset) in asset_grants for asset in (prior, successor))
            or not isinstance(approved_sources, (set, frozenset)) or not approved_sources):
        return dict(status="restricted")
    if not isinstance(replacements, (list, tuple)) or len(replacements) > 200:
        return dict(status="unknown", reason="unsupported_replacements")

    transitions = set()
    evidence = set()
    for row in replacements:
        if not isinstance(row, AssetReplacement):
            return dict(status="unknown", reason="invalid_replacement")
        if ((row.organization, row.environment) != scope
                or (row.prior != prior and row.successor != successor)
                or not _present(row.source) or (*scope, row.source) not in approved_sources):
            continue
        if not (_identified(row.prior) and _identified(row.successor)):
            return dict(status="unknown", reason="invalid_replacement")
        if any((*scope, asset) not in asset_grants for asset in (row.prior, row.successor)):
            continue
        if type(row.collected_at) is int and row.collected_at > known_at:
            continue
        if type(row.collected_at) is not int or type(row.effective_at) is not int:
            return dict(status="unknown", reason="missing_time")
        if row.effective_at > known_at:
            continue
        transitions.add((row.prior, row.successor, row.effective_at))
        if (row.prior, row.successor) == (prior, successor):
            evidence.add((row.source, row.collected_at))
    if not evidence:
        return dict(status="unknown", reason="no_authorized_replacement")
    if len(transitions) != 1:
        return dict(status="conflict", reason="ambiguous_replacement")
    if not all(isinstance(row, AssetClaim) for row in claims):
        return dict(status="unknown", reason="unsupported_inventory")

    (_, _, effective_at), = transitions
    lookup = dict(organization=organization, environment=environment,
                  known_at=known_at, asset_grants=asset_grants)
    before = query_asset_impact(claims, resource=prior, valid_at=effective_at - 1, **lookup)
    after = query_asset_impact(claims, resource=successor, valid_at=effective_at, **lookup)
    complete = coverage == "complete" and before["status"] == after["status"] == "candidates"
    return dict(status="candidates" if complete else "partial", effectiveAt=effective_at,
                replacementEvidence=[dict(source=s, collectedAt=t) for s, t in sorted(evidence)],
                before=before, after=after, traffic="unknown", cause="unknown")


def _impact_members(snapshot):
    """Check the provenance of every member before using absence as a difference."""
    candidates = snapshot.get("candidates")
    if not isinstance(candidates, list) or not 1 <= len(candidates) <= 50:
        return None
    members, owners = {}, set()
    for row in candidates:
        if not isinstance(row, dict) or row.get("serviceOwnerStatus") != "unknown":
            return None
        service, deployment = row.get("service"), row.get("deployment")
        links = row.get("evidence")
        if not (_present(service) and _present(deployment) and isinstance(links, list)
                and 1 <= len(links) <= 20):
            return None
        sources = members.setdefault(service, {})
        if deployment in sources:
            return None
        sources[deployment] = set()
        for link in links:
            if not isinstance(link, dict) or not (
                    all(_present(link.get(key)) for key in ("source", "assetOwner"))
                    and link.get("kind") in _CLAIM_KINDS
                    and all(type(link.get(key)) is int
                            for key in ("validFrom", "validUntil", "collectedAt"))
                    and link["validFrom"] <= snapshot["validAt"] < link["validUntil"]
                    and link["collectedAt"] <= snapshot["knownAt"]):
                return None
            owners.add(link["assetOwner"])
            sources[deployment].add(link["source"])
    if (snapshot.get("assetOwners") != sorted(owners)
            or snapshot.get("ownerConflict") is not (len(owners) > 1)):
        return None
    return members


def compare_asset_changes(before, after, *, asset_grants):
    """Compare two query_asset_impact results. Differences concern listed candidates only."""
    pair = before, after
    if any(not isinstance(s, dict) for s in pair):
        return dict(status="unknown", reason="missing_snapshot")
    if any(s.get("status") == "restricted" for s in pair):
        return dict(status="restricted")
    if any(s.get("status") not in ("candidates", "partial") for s in pair):
        return dict(status="unknown", reason="missing_candidates")
    for s in pair:
        if not (_present(s.get("organization")) and _present(s.get("environment"))
                and isinstance(s.get("resource"), list) and _identified(tuple(s["resource"]))):
            return dict(status="unknown", reason="missing_scope")
    if any(before[key] != after[key] for key in ("organization", "environment", "resource")):
        return dict(status="mismatch", reason="asset_scope")
    scope = before["organization"], before["environment"], tuple(before["resource"])
    if not isinstance(asset_grants, (set, frozenset)) or scope not in asset_grants:
        return dict(status="restricted")
    if any(s["status"] == "partial" for s in pair):
        return dict(status="partial", reason="incomplete_mapping")
    if any(type(s.get(key)) is not int for s in pair for key in ("validAt", "knownAt")):
        return dict(status="unknown", reason="missing_time")
    if before["validAt"] >= after["validAt"] or before["knownAt"] > after["knownAt"]:
        return dict(status="mismatch", reason="time_order")
    old, new = map(_impact_members, pair)
    if old is None or new is None:
        return dict(status="partial", reason="invalid_or_excess_evidence")

    def deployments(members, name):
        return [dict(deployment=key, sources=sorted(values))
                for key, values in sorted(members.get(name, {}).items())]

    services = []
    for name in sorted(old.keys() | new.keys()):
        change = "added" if name not in old else "removed" if name not in new else "retained"
        services.append(dict(service=name, change=change, serviceOwnerStatus="unknown",
                             before=deployments(old, name), after=deployments(new, name)))
    return dict(status="compared", organization=scope[0], environment=scope[1],
                resource=list(scope[2]), validAt=[s["validAt"] for s in pair],
                knownAt=[s["knownAt"] for s in pair], services=services,
                assetOwners=[list(s["assetOwners"]) for s in pair],
                ownerConflict=[s["ownerConflict"] for s in pair],
                ownerClaimsChanged=before["assetOwners"] != after["assetOwners"])


def query_asset_knowledge_delta(claims, *, organization, environment, resource,
                                valid_at, known_before, known_after, asset_grants):
    """Compare knowledge of one effective instant in an append-only claim history.

    Collection time determines when a claim became known. A late claim does
    not establish a deployment change, a resource move or service ownership.
    """
    snapshot = query_asset_impact(claims, organization=organization, environment=environment,
                                  resource=resource, valid_at=valid_at, known_at=known_after,
                                  asset_grants=asset_grants)
    if snapshot["status"] != "candidates":
        return {key: snapshot[key] for key in ("status", "reason") if key in snapshot}
    if type(known_before) is not int:
        return dict(status="unknown", reason="missing_time")
    if known_before >= known_after:
        return dict(status="mismatch", reason="time_order")
    if _impact_members(snapshot) is None:
        return dict(status="partial", reason="invalid_or_excess_evidence")

    early_owners, late = set(), []
    for row in snapshot["candidates"]:
        for link in row["evidence"]:
            if link["collectedAt"] <= known_before:
                early_owners.add(link["assetOwner"])
            else:
                late.append(dict(link, service=row["service"], deployment=row["deployment"],
                                 serviceOwnerStatus="unknown"))
    result = dict(status="compared", organization=organization, environment=environment,
                  resource=list(resource), validAt=valid_at, knownAt=[known_before, known_after],
                  lateEvidence=sorted(late, key=lambda link: (link["source"], link["collectedAt"])),
                  assetOwners=[sorted(early_owners), snapshot["assetOwners"]],
                  ownerConflict=[len(early_owners) > 1 if early_owners else None,
                                 snapshot["ownerConflict"]])
    if not early_owners:
        result.update(status="partial", reason="no_earlier_evidence")
    return result


def query_ownership_dispute(delta, *, organization, environment, resource, asset_grants):
    """Pair late claims with differing prior owners in a knowledge delta.

    The delta retains only names for earlier owners. Even a later report by
    the same owner cannot identify the source of the earlier claim.
    """
    if not (_present(organization) and _present(environment) and _identified(resource)):
        return dict(status="unknown", reason="missing_scope")
    if (not isinstance(asset_grants, (set, frozenset))
            or (organization, environment, resource) not in asset_grants):
        return dict(status="restricted")
    if not isinstance(delta, dict):
        return dict(status="unknown", reason="missing_delta")
    if delta.get("status") == "restricted":
        return dict(status="restricted")
    if delta.get("status") != "compared":
        return dict(status="unknown", reason="incomplete_delta")
    if (delta.get("organization"), delta.get("environment"), delta.get("resource")) != (
            organization, environment, list(resource)):
        return dict(status="mismatch", reason="asset_scope")

    times, valid = delta.get("knownAt"), delta.get("validAt")
    owners, flags, late = (delta.get(key) for key in ("assetOwners", "ownerConflict", "lateEvidence"))
    invalid = dict(status="partial", reason="invalid_or_excess_evidence")
    if not (type(valid) is int and isinstance(times, list) and len(times) == 2
            and all(type(t) is int for t in times) and times[0] < times[1]
            and isinstance(owners, list) and len(owners) == 2
            and isinstance(flags, list) and len(flags) == 2
            and isinstance(late, list) and len(late) <= 1000):
        return invalid
    for group, conflict in zip(owners, flags):
        if not (isinstance(group, list) and 1 <= len(group) <= 1000
                and all(map(_present, group)) and group == sorted(set(group))
                and conflict is (len(group) > 1)):
            return invalid

    seen = set(owners[0])
    pairs = []
    for link in late:
        if not (isinstance(link, dict) and link.get("serviceOwnerStatus") == "unknown"
                and all(_present(link.get(k)) for k in ("assetOwner", "source", "service", "deployment"))
                and link.get("kind") in _CLAIM_KINDS
                and all(type(link.get(k)) is int for k in ("collectedAt", "validFrom", "validUntil"))
                and link["validFrom"] <= valid < link["validUntil"]
                and times[0] < link["collectedAt"] <= times[1]):
            return invalid
        seen.add(link["assetOwner"])
        claim = {k: link[k] for k in ("assetOwner", "source", "service", "deployment",
                                      "kind", "collectedAt", "serviceOwnerStatus")}
        for owner in owners[0]:
            if owner != claim["assetOwner"]:
                if len(pairs) >= 1000:
                    return invalid
                pairs.append(dict(earlier=dict(assetOwner=owner, source=None, sourceStatus="unknown"),
                                  late=claim))
    if sorted(seen) != owners[1]:
        return invalid
    result = dict(organization=organization, environment=environment, resource=list(resource),
                  validAt=valid, knownAt=list(times), pairs=pairs, priorConflict=flags[0])
    if pairs:
        return dict(result, status="partial", reason="earlier_source_unknown")
    return dict(result, status="no_new_dispute", reason="same_owner" if late else "no_late_claims")


@dataclass(frozen=True)
class AssetRetraction:
    """A publisher withdraws its own declared mapping revision, not the asset."""
    organization: str
    environment: str
    service: str
    deployment: str
    resource: Tuple[str, str, str]
    source: str
    catalog_revision: str
    mapping_revision: str
    collected_at: int


def query_asset_retractions(claims, retractions, *, organization, environment, resource,
                            service, deployment, valid_at, known_at, asset_grants,
                            source_grants, expected_sources):
    """Replay one declared link at valid_at with knowledge through known_at.

    The caller supplies complete histories for the selected publishers, or None
    for an unavailable feed. An empty iterable means a successful empty read.
    Source grants cover (organization, environment, publisher). The publisher's
    identity comes from the trusted adapter, never from a proposed target.
    """
    missing = [name for name, feed in (("claims", claims), ("retractions", retractions))
               if feed is None]
    if missing:
        return dict(status="unknown", reason="missing_inventory", missing=missing)
    if (not all(map(_present, (organization, environment, service, deployment)))
            or not _identified(resource) or not _valid_sources(expected_sources)):
        return dict(status="unknown", reason="missing_scope")
    if (not isinstance(asset_grants, (set, frozenset))
            or (organization, environment, resource) not in asset_grants
            or not isinstance(source_grants, (set, frozenset))
            or any((organization, environment, source) not in source_grants
                   for source in expected_sources)):
        return dict(status="restricted")
    if type(valid_at) is not int or type(known_at) is not int:
        return dict(status="unknown", reason="missing_time")

    scope = (organization, environment, service, deployment, resource)
    withdrawn = {}
    declarations = []
    for feed, record_type in ((retractions, AssetRetraction), (claims, AssetClaim)):
        for row in feed:
            if not isinstance(row, record_type):
                return dict(status="partial", reason="invalid_history")
            if (row.organization, row.environment, row.service, row.deployment, row.resource) != scope:
                continue
            if type(row.collected_at) is not int or not _present(row.source):
                return dict(status="partial", reason="invalid_history")
            if row.collected_at > known_at or row.source not in expected_sources:
                continue
            if isinstance(row, AssetClaim):
                if row.kind == "observed":
                    continue
                if (row.kind != "declared" or type(row.valid_from) is not int
                        or type(row.valid_until) is not int or row.valid_from >= row.valid_until):
                    return dict(status="partial", reason="invalid_mapping")
                if not row.valid_from <= valid_at < row.valid_until:
                    continue
                if not isinstance(row, RevisedAssetClaim) or not _present(row.owner):
                    return dict(status="partial", reason="incomplete_mapping")
            key = (row.source, row.catalog_revision, row.mapping_revision)
            if not all(map(_present, key)):
                return dict(status="partial", reason="missing_revision")
            if isinstance(row, AssetRetraction):
                # Reprocessing the same withdrawal cannot move its first known time.
                withdrawn[key] = min(row.collected_at, withdrawn.get(key, row.collected_at))
            else:
                declarations.append((key, row))

    active, history = [], []
    for key, claim in declarations:
        evidence = dict(source=claim.source, collectedAt=claim.collected_at,
                        catalogRevision=claim.catalog_revision, mappingRevision=claim.mapping_revision,
                        owner=claim.owner, validFrom=claim.valid_from, validUntil=claim.valid_until)
        if key in withdrawn:
            history.append(dict(claim=evidence, retraction=dict(
                source=claim.source, collectedAt=withdrawn[key])))
        else:
            active.append(evidence)
    versions = {(e["owner"], e["catalogRevision"], e["mappingRevision"]) for e in active}
    status = "conflict" if len(versions) > 1 else "candidate" if active else "unknown"
    return dict(status=status, organization=organization, environment=environment,
                service=service, deployment=deployment, resource=list(resource),
                validAt=valid_at, knownAt=known_at, active=active, withdrawn=history)
