"""Join one verified store with optional, separately labelled synthetic evidence."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json

from .catalog_assets import AssetClaim, query_asset_retractions, query_assets
from .flow_store import FlowStore, _validate
from .observation_evidence import compare_observation
from .security_events import Scope, query_security_events
from .workload_evidence import Execution, Link, Request, query_workload, query_workload_page, query_workload_requests


@dataclass(frozen=True)
class SyntheticContext:
    """Preauthorized observations, links and claims. Event grants are separate.

    Observation collection times are decimal UTC seconds. Trace and analysis build fields and Execution.build use the stored build
    digest. The trace target is the exact start in nanoseconds. Link, asset,
    event and knowledge times are UTC seconds. Events are contextual only.
    """
    trace: dict
    analysis: dict
    execution: Execution
    known_at: int
    links: tuple = ()
    claims: tuple = ()
    events: tuple = ()
    event_coverage: str = "unknown"


def _gap(reason):
    return {"status": "unknown", "reason": reason}


def _deployment(row, build, context):
    result = dict(traceSha256=row["traceSha256"], deployment=_gap("missing_scope"),
                  assets=_gap("unverified_deployment"), events=_gap("missing_scope"))
    if context is None:
        result["observation"] = "unknown"
        result["missing"] = ["org", "environment", "service", "deployment", "resource"]
        return result

    trace = context.trace
    execution = context.execution
    comparison = compare_observation(trace, context.analysis)
    result["observation"] = comparison["status"]
    if comparison["status"] != "candidate":
        result["deployment"] = _gap("observation_" + comparison["status"])
        result["events"] = _gap("unverified_observation")
        return result

    scope = Scope(trace["org"], trace["environment"], trace["service"])
    if (trace.get("traceSha256") != row["traceSha256"] or
            trace["target_at"] != row["startUnixNano"] or
            trace["build"] != build or execution.build != build or
            scope != (execution.organization, execution.environment, execution.service)):
        result["deployment"] = _gap("identity_mismatch")
        result["events"] = _gap("identity_mismatch")
        return result

    start = int(row["startUnixNano"]) // 10**9
    end = int(row["endUnixNano"]) // 10**9
    cutoff = context.known_at
    if type(cutoff) is not int or cutoff < end:
        result["deployment"] = _gap("invalid_cutoff")
        result["events"] = _gap("invalid_cutoff")
        return result

    for observation in (trace, context.analysis):
        collected = observation["collected_at"]
        if (not collected.isascii() or not collected.isdigit() or len(collected) > 20
                or int(collected) > cutoff or (observation is trace and int(collected) < end)):
            result["deployment"] = _gap("observation_time")
            result["events"] = _gap("observation_time")
            return result

    workload = query_workload(context.links, execution, valid_at=start, known_at=cutoff)
    result["deployment"] = dict(status=workload["status"], reason=workload["reason"])
    if workload["status"] != "match":
        result["events"] = _gap("unverified_deployment")
        return result

    result["deployment"]["deploymentSha256"] = sha256(execution.deployment.encode()).hexdigest()
    return result


def _relations(row, build, context, permissions):
    result = _deployment(row, build, context)
    if result["deployment"]["status"] != "match":
        return result
    execution = context.execution
    scope = Scope(execution.organization, execution.environment, execution.service)
    start = int(row["startUnixNano"]) // 10**9
    end = int(row["endUnixNano"]) // 10**9
    cutoff = context.known_at
    catalog = query_assets(context.claims, organization=scope.organization,
                           environment=scope.environment, service=scope.service,
                           deployment=execution.deployment, valid_at=start, known_at=cutoff)
    result["assets"] = dict(status=catalog["status"], count=len(catalog["assets"]),
                            sharedCount=sum(any(c.service != scope.service for c in a["claims"])
                                            for a in catalog["assets"]))
    # Same service and overlapping seconds do not establish event causation.
    events = query_security_events(context.events, permissions, scope, start, end + 1,
                                   cutoff, coverage=context.event_coverage)
    result["events"] = {k: events[k] for k in ("status", "reason", "count") if k in events}
    return result


def _asset_digest(resource):
    return sha256(json.dumps(resource, separators=(",", ":")).encode()).hexdigest()


def query_request_asset_retractions(collection, *, trace_sha256, synthetic=None,
                                    resource=None, claims_by_build=None, retractions_by_build=None,
                                    asset_grants=None, source_grants=None, expected_sources=None):
    """Replay declared asset evidence at request start using synthetic.known_at.

    Supply an authorized verified collection and preauthorized execution context.
    Trusted adapters partition complete histories by build digest. A missing
    partition is unavailable, whereas an empty list is a completed empty read.
    A withdrawn declaration proves neither deletion nor impact on the request.
    """
    _validate(collection)
    origin = "recorded" if synthetic is None else "synthetic"
    row = next((item for item in collection["traces"] if item["traceSha256"] == trace_sha256), None)
    if row is None:
        return dict(origin=origin, **_gap("request_not_observed"))
    build = collection["buildSha256"]
    result = dict(origin=origin, observation=dict(row), buildSha256=build,
                  collectionStatus=collection["status"])
    deployment = _deployment(row, build, synthetic)["deployment"]
    if deployment["status"] != "match":
        return dict(result, **deployment)
    if collection["status"] != "matched":
        return dict(result, status="partial", reason="incomplete_collection")

    run = synthetic.execution
    catalog = query_asset_retractions(
        claims_by_build.get(build) if isinstance(claims_by_build, dict) else None,
        retractions_by_build.get(build) if isinstance(retractions_by_build, dict) else None,
        organization=run.organization, environment=run.environment, service=run.service,
        deployment=run.deployment, resource=resource, valid_at=int(row["startUnixNano"]) // 10**9,
        known_at=synthetic.known_at, asset_grants=asset_grants, source_grants=source_grants,
        expected_sources=expected_sources)
    if catalog["status"] == "restricted":
        return catalog
    return dict(result, **catalog)


def query_join_asset_references(collection, *, synthetic=None, asset_grants=None):
    """Read a trusted collect result or verified FlowStore.load summary.

    The caller authorizes the observation and execution separately. Asset grants
    follow query_assets. Recheck identifiers with SHA-256 of compact ASCII JSON
    for the resource tuple and SHA-256 of UTF-8 for its source. Matches apply
    at request start and do not establish that the request used the asset.
    """
    return _join_references(collection, synthetic, asset_grants, include_conflicts=False)


def _join_references(collection, synthetic, asset_grants, *, include_conflicts):
    _validate(collection)
    if synthetic is None:
        return dict(origin="recorded", **_gap("missing_scope"))
    rows = collection["traces"]
    if len(rows) != 1:
        return dict(origin="synthetic", **_gap("single_request_required"))
    row = rows[0]
    deployment = _deployment(row, collection["buildSha256"], synthetic)["deployment"]
    if deployment["status"] != "match":
        return dict(origin="synthetic", **deployment)
    run = synthetic.execution
    catalog = query_assets(synthetic.claims, organization=run.organization,
                           environment=run.environment, service=run.service,
                           deployment=run.deployment, valid_at=int(row["startUnixNano"]) // 10**9,
                           known_at=synthetic.known_at, asset_grants=asset_grants)
    result = _deployment_asset_references(catalog, run, include_conflicts=include_conflicts)
    if "references" in result:
        result.update(collectionStatus=collection["status"], traceSha256=row["traceSha256"],
                      buildSha256=collection["buildSha256"],
                      deploymentSha256=deployment["deploymentSha256"])
    return result


def _deployment_asset_references(catalog, run, *, include_conflicts=False, exclude=None):
    if catalog.get("reason") == "restricted" or catalog["status"] == "restricted":
        return dict(origin="synthetic", status="restricted")
    if catalog["status"] != "complete" and not (include_conflicts and catalog["status"] == "conflict"):
        return dict(origin="synthetic", status=catalog["status"], reason="unverified_assets")
    refs = set()
    for asset in catalog["assets"]:
        if asset["resource"] == exclude:
            continue
        resource = _asset_digest(asset["resource"])
        for claim in asset["claims"]:
            if claim.service == run.service and claim.deployment == run.deployment:
                if not (isinstance(claim.source, str) and claim.source.strip()
                        and claim.kind in ("declared", "observed")):
                    return dict(origin="synthetic", **_gap("unverified_source"))
                refs.add((resource, sha256(claim.source.encode()).hexdigest(), claim.kind))
                if len(refs) > 50:
                    return dict(origin="synthetic", status="partial", reason="reference_limit")
    return dict(origin="synthetic", status=catalog["status"],
                references=[dict(assetSha256=a, sourceSha256=s, kind=k)
                            for a, s, k in sorted(refs)])


def query_request_asset_incidents(collection, *, synthetic=None, asset_grants=None,
                                  selection=None, permissions=None):
    """Reopen one reference plus its trace, build and deployment digests.

    Synthetic events must carry scope, resource, build and deployment alongside
    the SIEM origin. Integer UTC occurrence instants must lie within the closed
    request interval. The asset link applies at request start only. A temporal
    match establishes neither asset use nor causation.
    """
    return _request_incidents(collection, synthetic, asset_grants, selection, permissions,
                              check_validity=False)


def query_incident_asset_validity(collection, *, synthetic=None, asset_grants=None,
                                  selection=None, permissions=None):
    """Recheck the selected mapping and observed deployment at each occurrence.

    A match describes the selected source and link kind at that instant only.
    It implies neither continuous validity nor actual usage or causation.
    """
    return _request_incidents(collection, synthetic, asset_grants, selection, permissions,
                              check_validity=True)


def query_incident_knowledge_delta(collection, *, previous_known_at, synthetic=None,
                                   asset_grants=None, selection=None, permissions=None):
    """Replay one authorized history at two UTC cutoffs, using current grants.

    Only knowledge time changes. A comparison describes the mapping at the
    fixed occurrence, never asset usage or a causal relationship.
    """
    def replay(context):
        return query_incident_asset_validity(collection, synthetic=context,
                                             asset_grants=asset_grants, selection=selection,
                                             permissions=permissions)

    current = replay(synthetic)
    if "references" not in current:
        return current
    if type(previous_known_at) is not int or previous_known_at >= synthetic.known_at:
        return dict(origin="synthetic", **_gap("invalid_cutoff"))
    run = synthetic.execution
    scope = Scope(run.organization, run.environment, run.service)
    if "knownAt" not in permissions[scope].get("fields", {"knownAt"}):
        return dict(origin="synthetic", status="restricted")
    if current["status"] == "truncated":
        return dict(origin="synthetic", status="partial", reason="reference_limit")
    previous = replay(replace(synthetic, known_at=previous_known_at))
    if "references" not in previous:
        return previous
    if previous["status"] == "truncated":
        return dict(origin="synthetic", status="partial", reason="reference_limit")

    def identity(row):
        return row["sourceSha256"], row["referenceSha256"], row["occurredAt"]

    prior = {identity(row): row["validity"] for row in previous["references"]}
    changes = []
    for row in current["references"]:
        before = prior.pop(identity(row), None)
        change = "newly_known"
        if before is not None:
            change = "unchanged" if before == row["validity"] else "changed"
        changes.append(dict(row, previousValidity=before, change=change))
    if prior:
        return dict(origin="synthetic", **_gap("incomparable_history"))
    status = "partial" if "partial" in (previous["status"], current["status"]) else "complete"
    return dict(current, status=status, previousKnownAt=previous_known_at,
                knownAt=synthetic.known_at, references=changes)


def query_incident_asset_owners(collection, *, synthetic=None, asset_grants=None,
                                selection=None, permissions=None):
    """Report asset claims at occurrence using the investigation cutoff.

    Recheck the selected mapping, then include only claims on the same service
    and deployment. Peer disagreement can block attribution but never supplies
    a contact. Digests describe claims, not actual responsibility.
    """
    return _request_incidents(collection, synthetic, asset_grants, selection, permissions,
                              check_validity=True, owners=True)


def query_incident_shared_impact(collection, *, synthetic=None, asset_grants=None,
                                 selection=None, permissions=None, peer_coverage="unknown"):
    """List peer service claims per event, without inferring outage propagation.

    Asset grants cover all peers on a resource. Only the caller can attest
    inventory completeness at the requested instants and knowledge cutoff.
    A peer claim does not attest its running build or actual asset use.
    """
    return _request_incidents(collection, synthetic, asset_grants, selection, permissions,
                              check_validity=True, peers=True, complete_peers=peer_coverage == "complete")


def query_incident_peer_workload(collection, *, synthetic=None, asset_grants=None,
                                 selection=None, permissions=None, incident=None,
                                 candidate=None, execution_grants=()):
    """Recheck a selected peer before reading its currently authorized links.

    A match describes an observed deployment within the grant set. Neither
    asset use nor propagation follows from overlapping deployment times.
    """
    shared = query_incident_shared_impact(collection, synthetic=synthetic, selection=selection,
                                          asset_grants=asset_grants, permissions=permissions)
    if "references" not in shared:
        return shared
    keys = ("sourceSha256", "referenceSha256", "occurredAt")
    if not (isinstance(incident, dict) and type(incident.get("occurredAt")) is int
            and any(incident == {k: ref[k] for k in keys}
                    and candidate in ref["sharing"].get("candidates", ())
                    for ref in shared["references"])):
        return dict(origin="synthetic", **_gap("unverified_peer"))

    run = synthetic.execution
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(execution_grants, (tuple, list, set, frozenset)):
        return restricted
    peer = next((item for item in execution_grants if isinstance(item, Execution)
                 and (item.organization, item.environment) == (run.organization, run.environment)
                 and isinstance(item.service, str) and isinstance(item.deployment, str)
                 and sha256(item.service.encode()).hexdigest() == candidate["serviceSha256"]
                 and sha256(item.deployment.encode()).hexdigest() == candidate["deploymentSha256"]), None)
    if peer is None:
        return restricted
    page = query_workload_page(
        synthetic.links, organization=run.organization, environment=run.environment,
        service=peer.service, deployment=peer.deployment, valid_at=incident["occurredAt"],
        known_at=synthetic.known_at, execution_grants=execution_grants,
        grant_revision="single-read", limit=50)
    if page["status"] == "restricted":
        return restricted
    evidence = []
    for link in page["evidence"]:
        build = link.execution.build
        if len(build) != 64 or any(c not in "0123456789abcdef" for c in build):
            return dict(origin="synthetic", **_gap("invalid_build"))
        evidence.append(dict(buildSha256=build, workloadSha256=_asset_digest(link.execution.resource),
                             sourceSha256=sha256(link.source.encode()).hexdigest(),
                             kind=link.kind, collectedAt=link.collected_at))
    status, reason = page["status"], page["reason"]
    if status == "match":
        if len({row["buildSha256"] for row in evidence}) > 1:
            status, reason = "conflict", "multiple_builds"
        elif not any(row["kind"] == "observed" for row in evidence):
            status, reason = "unknown", "declaration_only"
    return dict(origin="synthetic", selection=shared["selection"], incident=dict(incident),
                candidate=dict(candidate), knownAt=synthetic.known_at, propagation="unknown",
                collectionStatus=shared["collectionStatus"], sharingStatus=shared["status"],
                status=status, reason=reason, evidence=evidence)


def _shared_evidence(asset, run):
    return _candidate_evidence(c for c in asset["claims"] if c.service != run.service)


def _candidate_evidence(claims):
    def digest(value):
        return sha256(value.encode()).hexdigest()

    peers = set()
    for claim in claims:
        peers.add((digest(claim.service), digest(claim.deployment), digest(claim.source), claim.kind))
        if len(peers) > 50:
            return dict(status="partial", reason="candidate_limit")
    return dict(status="complete", candidates=[
        dict(serviceSha256=s, deploymentSha256=d, sourceSha256=src, kind=k)
        for s, d, src, k in sorted(peers)])


def _owner_evidence(asset, run):
    claims = set()
    for claim in asset["claims"]:
        if claim.service != run.service or claim.deployment != run.deployment:
            continue
        if (not all(isinstance(v, str) and v.strip() for v in (claim.owner, claim.source))
                or claim.kind not in ("observed", "declared")):
            return _gap("missing_claim")
        claims.add((sha256(claim.owner.encode()).hexdigest(),
                    sha256(claim.source.encode()).hexdigest(), claim.kind))
        if len(claims) > 50:
            return dict(status="partial", reason="claim_limit")
    return dict(status="conflict" if asset["status"] == "conflict" else "reported",
                claims=[dict(ownerSha256=o, sourceSha256=s, kind=k)
                        for o, s, k in sorted(claims)])


def _incident_validity(context, resource, selection, grants, instant, *, owners=False, peers=False):
    run = context.execution
    workload = query_workload(context.links, run, valid_at=instant, known_at=context.known_at)
    if workload["status"] != "match":
        return _gap("unverified_deployment")
    catalog = query_assets(context.claims, organization=run.organization,
                           environment=run.environment, service=run.service,
                           deployment=run.deployment, valid_at=instant, known_at=context.known_at,
                           asset_grants=grants, resource_id=resource, claim_kind=selection["kind"])
    if catalog.get("reason") == "restricted" or catalog["status"] == "restricted":
        return dict(status="restricted")
    if catalog["status"] != "complete" and not (owners and catalog["status"] == "conflict"):
        return dict(status=catalog["status"], reason="unverified_assets")
    for asset in catalog["assets"]:
        for claim in asset["claims"]:
            if (claim.service == run.service and claim.deployment == run.deployment
                    and claim.kind == selection["kind"]
                    and isinstance(claim.source, str) and claim.source.strip()
                    and sha256(claim.source.encode()).hexdigest() == selection["sourceSha256"]):
                if owners:
                    return dict(status="match", ownership=_owner_evidence(asset, run))
                if peers:
                    return dict(status="match", sharing=_shared_evidence(asset, run))
                return dict(status="match")
    return _gap("unverified_source")


def _deployment_events(context, permissions, scope, run, resource, start, end, coverage):
    incomplete = False

    def candidates():
        nonlocal incomplete
        for event in context.events:
            owner = event.get("scope")
            if (not isinstance(owner, tuple) or len(owner) != 3
                    or not all(isinstance(v, str) and v.strip() for v in owner)):
                incomplete = True
                continue
            if owner != scope:
                continue
            version = (event.get("build"), event.get("deployment"))
            if not all(isinstance(v, str) and v.strip() for v in version):
                incomplete = True
            elif version == (run.build, run.deployment):
                yield event

    events = query_security_events(candidates(), permissions or {}, scope, start, end,
                                   context.known_at, coverage=coverage,
                                   deduplicate=True, order_by="source", per_pair_limit=1,
                                   limit=50, _resource=resource)
    if "events" not in events:
        return events
    if incomplete:
        return dict(status="partial", reason="missing_identity")
    return events


def _peer_target(synthetic, current, execution_grants):
    candidate = current["candidate"]
    run = synthetic.execution
    observed = [row for row in current["evidence"] if row["kind"] == "observed"]
    peer = next(g for g in execution_grants if isinstance(g, Execution)
                and (g.organization, g.environment) == (run.organization, run.environment)
                and isinstance(g.service, str) and isinstance(g.deployment, str)
                and sha256(g.service.encode()).hexdigest() == candidate["serviceSha256"]
                and sha256(g.deployment.encode()).hexdigest() == candidate["deploymentSha256"]
                and g.build == observed[0]["buildSha256"])
    scope = Scope(peer.organization, peer.environment, peer.service)
    asset = next(c.resource for c in synthetic.claims
                 if (c.organization, c.environment, c.service, c.deployment) == (*scope, peer.deployment)
                 and _asset_digest(c.resource) == current["selection"]["assetSha256"])
    return peer, asset


def query_incident_peer_events(collection, *, workload=None, peer_coverage="unknown",
                               synthetic=None, permissions=None, execution_grants=(),
                               asset_grants=None):
    """Replay a pinned peer snapshot and find distinct events in the same UTC second.

    Coverage for the peer is independent of the original service. An event
    identifies the deployment and shared asset, not an individual pod or cause.
    """
    pins = workload if isinstance(workload, dict) else {}
    current = query_incident_peer_workload(
        collection, synthetic=synthetic, permissions=permissions, execution_grants=execution_grants,
        asset_grants=asset_grants, selection=pins.get("selection"), incident=pins.get("incident"),
        candidate=pins.get("candidate"))
    if current["status"] != "match":
        return {k: current[k] for k in ("origin", "status", "reason") if k in current}
    if current != pins or type(pins["knownAt"]) is not int:
        return dict(origin="synthetic", **_gap("stale_workload"))
    candidate = current["candidate"]
    if candidate["kind"] != "observed":
        return dict(origin="synthetic", **_gap("declaration_only"))
    peer, asset = _peer_target(synthetic, current, execution_grants)
    scope = Scope(peer.organization, peer.environment, peer.service)
    fields = permissions.get(scope, {}).get("fields", {"occurredAt"})
    if not isinstance(fields, (set, frozenset)) or "occurredAt" not in fields:
        return dict(origin="synthetic", status="restricted")
    incident = current["incident"]
    instant = incident["occurredAt"]
    page = _deployment_events(synthetic, permissions, scope, peer, asset, instant, instant + 1,
                              peer_coverage)
    if "events" not in page:
        return dict(origin="synthetic", **page)
    references = []
    for event in page["events"]:
        ref = dict(sourceSha256=sha256(event["source"].encode()).hexdigest(),
                   referenceSha256=sha256(event["reference"].encode()).hexdigest(),
                   occurredAt=event["occurredAt"])
        if ref != incident:
            references.append(ref)
    return dict(origin="synthetic", status=page["status"], workload=current,
                match="temporal_only", propagation="unknown", count=len(references),
                references=references)


def _selected_peer_event(collection, incident, workload, peer_coverage, synthetic, permissions,
                         execution_grants, asset_grants):
    page = query_incident_peer_events(
        collection, workload=workload, peer_coverage=peer_coverage, synthetic=synthetic,
        permissions=permissions, execution_grants=execution_grants, asset_grants=asset_grants)
    if "references" not in page or page["status"] != "complete":
        return {k: page[k] for k in ("origin", "status", "reason") if k in page}
    if (not isinstance(incident, dict) or type(incident.get("occurredAt")) is not int
            or incident not in page["references"]):
        return dict(origin="synthetic", **_gap("unverified_peer_event"))

    return page


def query_incident_peer_requests(collection, *, incident=None, workload=None,
                                 peer_coverage="unknown", synthetic=None, permissions=None,
                                 execution_grants=(), asset_grants=None, requests=None,
                                 request_grants=(), request_coverage="unknown"):
    """Match (Execution, Request) observations in the selected peer event second.

    Current request grants are exact executions. Coverage is a separate caller
    assertion for those executions at the pinned knowledge cutoff.
    """
    page = _selected_peer_event(collection, incident, workload, peer_coverage, synthetic,
                                permissions, execution_grants, asset_grants)
    if "workload" not in page:
        return page
    current = page["workload"]
    peer, _ = _peer_target(synthetic, current, execution_grants)
    resources = {link["workloadSha256"] for link in current["evidence"] if link["kind"] == "observed"}
    targets = {g for g in execution_grants if isinstance(g, Execution)
               and replace(g, resource=peer.resource) == peer and _asset_digest(g.resource) in resources}
    if not isinstance(request_grants, (set, frozenset)) or not targets.issubset(request_grants):
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="gap")
    if request_coverage != "complete" or not isinstance(requests, (list, tuple)):
        return gap
    instant = incident["occurredAt"]
    selected = []
    for pair in requests:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
            return gap
        execution, request = pair
        if execution not in targets:
            continue
        if (not isinstance(request, Request) or request.resource != execution.resource
                or type(request.occurred_at) is not int or not isinstance(request.request_id, str)
                or not request.request_id.strip()):
            return gap
        if request.occurred_at == instant:
            selected.append(request)
            if len(selected) > 50:
                return dict(origin="synthetic", status="partial", reason="request_limit")
    rows = query_workload_requests(
        selected, synthetic.links, organization=peer.organization, environment=peer.environment,
        service=peer.service, known_at=current["knownAt"], occurred_from=instant,
        occurred_until=instant + 1, execution_grants=execution_grants)
    references = []
    for request, row in zip(selected, rows):
        if row["reason"] == "execution_scope":
            return dict(origin="synthetic", status="restricted")
        if row["status"] != "match" or row["execution"] not in targets:
            return gap
        references.append(dict(referenceSha256=sha256(request.request_id.encode()).hexdigest(),
                               sourceSha256=sha256(request.source.encode()).hexdigest(),
                               workloadSha256=_asset_digest(request.resource),
                               occurredAt=instant, collectedAt=request.collected_at))
    return dict(origin="synthetic", status="complete", incident=dict(incident),
                knownAt=current["knownAt"], candidate=current["candidate"],
                buildSha256=peer.build, match="temporal_only", propagation="unknown",
                count=len(references), references=references)


def query_incident_peer_request_assets(collection, *, snapshot=None, request=None,
                                       asset_coverage="unknown", **context):
    """Replay a pinned request page with current grants before expanding its deployment.

    Asset coverage concerns the peer deployment at occurrence and knowledge time.
    Catalog claims link deployments to resources, never individual requests to usage.
    """
    page = query_incident_peer_requests(collection, **context)
    if "references" not in page:
        return page
    if (page != snapshot or not isinstance(request, dict)
            or type(request.get("occurredAt")) is not int
            or type(request.get("collectedAt")) is not int
            or page["references"].count(request) != 1):
        return dict(origin="synthetic", **_gap("unverified_request"))
    if asset_coverage != "complete":
        return dict(origin="synthetic", status="partial", reason="gap")

    synthetic = context["synthetic"]
    peer, shared = _peer_target(synthetic, context["workload"], context["execution_grants"])
    catalog = query_assets(synthetic.claims, organization=peer.organization,
                           environment=peer.environment, service=peer.service,
                           deployment=peer.deployment, valid_at=request["occurredAt"],
                           known_at=page["knownAt"], asset_grants=context["asset_grants"])
    result = _deployment_asset_references(catalog, peer, exclude=shared)
    if "references" in result:
        result.update(request=dict(request), incident=page["incident"], knownAt=page["knownAt"],
                      candidate=page["candidate"], buildSha256=peer.build, usage="unknown",
                      sharedAssetSha256=_asset_digest(shared), count=len(result["references"]))
    return result


def _peer_asset_claims(page, asset, context):
    synthetic = context["synthetic"]
    peer, _ = _peer_target(synthetic, context["workload"], context["execution_grants"])
    catalog = query_assets(synthetic.claims, organization=peer.organization,
                           environment=peer.environment, service=peer.service,
                           deployment=peer.deployment, valid_at=page["request"]["occurredAt"],
                           known_at=page["knownAt"], asset_grants=context["asset_grants"])
    for item in catalog["assets"]:
        if _asset_digest(item["resource"]) == asset["assetSha256"]:
            return peer, item["claims"]
    return peer, ()


def query_incident_peer_asset_neighbors(collection, *, assets=None, asset=None,
                                        neighbor_coverage="unknown", **context):
    """Expand one authorized catalog reference beyond the two known deployments."""
    page = query_incident_peer_request_assets(collection, **context)
    if "references" not in page:
        return page
    if (page != assets or type(assets["count"]) is not int
            or page["references"].count(asset) != 1):
        return dict(origin="synthetic", **_gap("unverified_asset"))
    if neighbor_coverage != "complete":
        return dict(origin="synthetic", status="partial", reason="gap")

    peer, claims = _peer_asset_claims(page, asset, context)
    known = {(run.service, run.deployment) for run in (context["synthetic"].execution, peer)}
    if claims:
        result = _candidate_evidence(c for c in claims
                                     if (c.service, c.deployment) not in known)
        if "candidates" not in result:
            return dict(origin="synthetic", **result)
        return dict(origin="synthetic", **result, count=len(result["candidates"]),
                    asset=dict(asset), request=page["request"], incident=page["incident"],
                    candidate=page["candidate"], buildSha256=page["buildSha256"],
                    knownAt=page["knownAt"], usage="unknown", propagation="unknown")
    return dict(origin="synthetic", **_gap("unverified_asset"))


def query_incident_peer_asset_overlap(collection, *, neighbors=None, neighbor=None, **context):
    """Intersect the selected peer link with each source for one verified deployment.

    Catalog validity is half-open. Only claims visible at the pinned cutoff and
    valid at request time participate. A link does not establish actual usage.
    """
    page = query_incident_peer_asset_neighbors(collection, **context)
    if "candidates" not in page:
        return page
    if (page != neighbors or type(neighbors["count"]) is not int
            or page["candidates"].count(neighbor) != 1):
        return dict(origin="synthetic", **_gap("unverified_neighbor"))
    return _peer_overlap(page, neighbor, *_peer_asset_claims(page, page["asset"], context))


def _peer_overlap(page, neighbor, peer, claims):
    asset = page["asset"]
    links, others = set(), set()
    for claim in claims:
        source = sha256(claim.source.encode()).hexdigest()
        interval = (claim.valid_from, claim.valid_until)
        if (claim.service, claim.deployment) == (peer.service, peer.deployment):
            if (source, claim.kind) == (asset["sourceSha256"], asset["kind"]):
                links.add(interval)
        elif (sha256(claim.service.encode()).hexdigest() == neighbor["serviceSha256"]
              and sha256(claim.deployment.encode()).hexdigest() == neighbor["deploymentSha256"]):
            if claim.kind not in ("declared", "observed") or not claim.source.strip():
                return dict(origin="synthetic", **_gap("unverified_source"))
            others.add((source, claim.kind, *interval))
        if len(links) > 50 or len(others) > 50:
            return dict(origin="synthetic", status="partial", reason="claim_limit")
    windows = {(src, kind, max(start, left), min(end, right))
               for start, end in links for src, kind, left, right in others}
    if not windows:
        return dict(origin="synthetic", **_gap("unverified_overlap"))
    if len(windows) > 50:
        return dict(origin="synthetic", status="partial", reason="overlap_limit")
    pins = {k: page[k] for k in ("asset", "request", "incident", "candidate", "buildSha256",
                                 "knownAt", "usage", "propagation")}
    return dict(origin="synthetic", status="complete", neighbor=dict(neighbor), **pins,
                count=len(windows), intervals=[
                    dict(sourceSha256=src, kind=kind, validFrom=start, validUntil=end)
                    for src, kind, start, end in sorted(windows)])


def query_incident_peer_asset_source_matrix(collection, *, neighbors=None, **context):
    """Compare source windows for a replayed asset, grouping by service and deployment."""
    page = query_incident_peer_asset_neighbors(collection, **context)
    if "candidates" not in page:
        return page
    if page != neighbors or type(neighbors["count"]) is not int:
        return dict(origin="synthetic", **_gap("unverified_neighbor"))

    # One authorized catalog snapshot for every row. Each overlap already
    # includes all sources belonging to the selected deployment.
    peer, claims = _peer_asset_claims(page, page["asset"], context)
    rows = {}
    total = 0
    for candidate in page["candidates"]:
        key = candidate["serviceSha256"], candidate["deploymentSha256"]
        if key in rows:
            continue
        overlap = _peer_overlap(page, candidate, peer, claims)
        if "intervals" not in overlap:
            return overlap
        intervals = overlap["intervals"]
        total += len(intervals)
        if total > 50:
            return dict(origin="synthetic", status="partial", reason="matrix_limit")
        rows[key] = dict(serviceSha256=key[0], deploymentSha256=key[1],
                         observed=any(i["kind"] == "observed" for i in intervals),
                         intervals=intervals)
    ordered = sorted(rows.values(), key=lambda row: (
        not row["observed"], row["serviceSha256"], row["deploymentSha256"]))
    pins = {k: v for k, v in page.items() if k not in ("candidates", "count")}
    return dict(**pins, count=len(ordered), rows=ordered)


@dataclass(frozen=True)
class DeploymentTeamClaim:
    """Synthetic deployment assignment scoped to an investigation's request build."""
    organization: str
    environment: str
    service: str
    deployment: str
    request_build: str
    team: str
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


def query_incident_peer_asset_matrix_owners(collection, *, matrix=None, row=None,
                                             team_claims=(), team_grants=(), **context):
    """Replay before disclosing deployment teams. Asset ownership grants no team access.

    A grant names (organization, environment, service, deployment, request build).
    The neighbor's own running build and actual resource use remain unknown.
    """
    page = query_incident_peer_asset_source_matrix(collection, **context)
    if "rows" not in page:
        return page
    # JSON equality also distinguishes booleans from numeric window boundaries.
    if (page != matrix or row not in page["rows"]
            or json.dumps(page, sort_keys=True) != json.dumps(matrix, sort_keys=True)
            or json.dumps(page["rows"][page["rows"].index(row)], sort_keys=True)
            != json.dumps(row, sort_keys=True)):
        return dict(origin="synthetic", **_gap("unverified_matrix_row"))

    peer, links = _peer_asset_claims(page, page["asset"], context)
    link = next(c for c in links
                if sha256(c.service.encode()).hexdigest() == row["serviceSha256"]
                and sha256(c.deployment.encode()).hexdigest() == row["deploymentSha256"])
    scope = (peer.organization, peer.environment, link.service, link.deployment, page["buildSha256"])
    if not team_grants or scope not in team_grants:
        return dict(origin="synthetic", status="restricted")
    pins = {k: v for k, v in page.items() if k not in ("rows", "count", "status")}
    return _deployment_teams_at(team_claims, scope, page["request"]["occurredAt"],
                                dict(**pins, row=row))


def _deployment_teams_at(team_claims, scope, instant, pins):
    evidence = set()
    for claim in team_claims:
        if not isinstance(claim, DeploymentTeamClaim):
            return dict(origin="synthetic", **_gap("invalid_team_claim"))
        if (claim.organization, claim.environment, claim.service, claim.deployment,
                claim.request_build) != scope:
            continue
        if (not all(type(t) is int for t in (claim.valid_from, claim.valid_until, claim.collected_at))
                or claim.valid_from >= claim.valid_until):
            return dict(origin="synthetic", **_gap("invalid_team_claim"))
        if claim.collected_at > pins["knownAt"] or not claim.valid_from <= instant < claim.valid_until:
            continue
        if not all(isinstance(v, str) and v.strip() for v in (claim.team, claim.source)):
            return dict(origin="synthetic", **_gap("invalid_team_claim"))
        evidence.add((sha256(claim.team.encode()).hexdigest(), sha256(claim.source.encode()).hexdigest(),
                      claim.valid_from, claim.valid_until, claim.collected_at))
        if len(evidence) > 50:
            return dict(origin="synthetic", status="partial", reason="claim_limit")
    if not evidence:
        return dict(origin="synthetic", **_gap("missing_team_at_cutoff"))
    return dict(**pins,
                status="reported" if len({item[0] for item in evidence}) == 1 else "conflict",
                deploymentTeams=[dict(teamSha256=t, sourceSha256=s, validFrom=a,
                                      validUntil=b, collectedAt=c)
                                 for t, s, a, b, c in sorted(evidence)])


def query_incident_peer_owners(collection, *, incident=None, workload=None,
                                peer_coverage="unknown", synthetic=None, permissions=None,
                                execution_grants=(), asset_grants=None):
    """Recheck both events before returning asset claims for the peer deployment.

    Conflicting inventory cannot authenticate the prior shared link. In that
    case withhold attribution, including claims on the original deployment.
    """
    page = _selected_peer_event(collection, incident, workload, peer_coverage, synthetic,
                                permissions, execution_grants, asset_grants)
    if "workload" not in page:
        return page
    current = page["workload"]
    peer, resource = _peer_target(synthetic, current, execution_grants)
    catalog = query_assets(synthetic.claims, organization=peer.organization,
                           environment=peer.environment, service=peer.service,
                           deployment=peer.deployment, resource_id=resource,
                           valid_at=incident["occurredAt"], known_at=current["knownAt"],
                           asset_grants=asset_grants)
    if catalog.get("reason") == "restricted" or catalog["status"] == "restricted":
        return dict(origin="synthetic", status="restricted")
    if catalog["status"] != "complete":
        return dict(origin="synthetic", status=catalog["status"], reason="unverified_assets")
    if not catalog["assets"]:
        return dict(origin="synthetic", **_gap("missing_claim"))
    ownership = _owner_evidence(catalog["assets"][0], peer)
    return dict(origin="synthetic", incident=dict(incident), knownAt=current["knownAt"],
                candidate=current["candidate"], assetSha256=current["selection"]["assetSha256"],
                buildSha256=peer.build, propagation="unknown", **ownership)


def _request_incidents(collection, synthetic, asset_grants, selection, permissions, *,
                       check_validity, owners=False, peers=False, complete_peers=False):
    joined = _join_references(collection, synthetic, asset_grants, include_conflicts=owners)
    if "references" not in joined:
        return joined
    pins = {k: joined[k] for k in ("traceSha256", "buildSha256", "deploymentSha256")}
    if not any(selection == dict(ref, **pins) for ref in joined["references"]):
        return dict(origin="synthetic", **_gap("unverified_reference"))
    run = synthetic.execution
    scope = Scope(run.organization, run.environment, run.service)
    if check_validity:
        fields = (permissions or {}).get(scope, {}).get("fields", {"occurredAt"})
        if not isinstance(fields, (set, frozenset)) or "occurredAt" not in fields:
            return dict(origin="synthetic", status="restricted")
    resource = next(c.resource for c in synthetic.claims
                    if (c.organization, c.environment, c.service) == scope
                    and c.deployment == run.deployment and isinstance(c.resource, tuple)
                    and all(isinstance(part, str) for part in c.resource)
                    and _asset_digest(c.resource) == selection["assetSha256"])
    row = collection["traces"][0]
    start = -(-int(row["startUnixNano"]) // 10**9)
    end = int(row["endUnixNano"]) // 10**9 + 1
    if start >= end:
        return dict(origin="synthetic", **_gap("insufficient_time_precision"))

    events = _deployment_events(synthetic, permissions, scope, run, resource, start, end,
                                synthetic.event_coverage)
    if "events" not in events:
        return dict(origin="synthetic", **events)
    references = [dict(sourceSha256=sha256(e["source"].encode()).hexdigest(),
                       referenceSha256=sha256(e["reference"].encode()).hexdigest())
                  for e in events["events"]]
    status = events["status"]
    if check_validity:
        for ref, event in zip(references, events["events"]):
            validity = _incident_validity(synthetic, resource, selection, asset_grants,
                                          event["occurredAt"], owners=owners, peers=peers)
            if validity["status"] == "restricted":
                return dict(origin="synthetic", status="restricted")
            if owners:
                ref["ownership"] = validity.pop("ownership", _gap("unverified_link"))
                if ref["ownership"]["status"] != "reported" and status == "complete":
                    status = "partial"
            if peers:
                sharing = validity.pop("sharing", _gap("unverified_link"))
                if not complete_peers and sharing["status"] == "complete":
                    sharing.update(status="partial", reason="unknown_inventory")
                if sharing["status"] != "complete" and status == "complete":
                    status = "partial"
                ref["sharing"] = dict(sharing, propagation="unknown")
            if validity["status"] != "match" and status == "complete":
                status = "partial"
            ref.update(occurredAt=event["occurredAt"], validity=validity)
    if owners and joined["status"] == "conflict" and status == "complete":
        status = "partial"
    return dict(origin="synthetic", status=status, collectionStatus=joined["collectionStatus"],
                **({"knownAt": synthetic.known_at} if owners else {}),
                selection=dict(selection), match="temporal_only", count=len(references),
                references=references)


def join_flow(path, store_sha256, collection_sha256, *, synthetic=None, permissions=None):
    """Preserve collection gaps. A synthetic context applies to one trace only."""
    stored = FlowStore(path).load(store_sha256, collection_sha256)
    if synthetic is not None and len(stored["traces"]) != 1:
        raise ValueError("Synthetic comparison requires one request")
    relations = [_relations(row, stored["buildSha256"], synthetic, permissions or {})
                 for row in stored["traces"]]
    evidence = dict(origin="recorded" if synthetic is None else "synthetic",
                    collectionSha256=collection_sha256, stored=stored, relations=relations)
    return dict(schema="jjamtong.flow.v1", stage="join", previous=store_sha256,
                evidence=evidence)


def join_history(path, store_sha256, refresh_sha256, analysis_sha256, *,
                 synthetic=None, sample_sha256=None, permissions=None):
    """Join only current rows. Pin synthetic context to its original sample.

    The sample digest covers build, trace identities, bounds and span counts.
    Processing history stays separate and cannot supply deployment evidence.
    """
    history = FlowStore(path).load_history(store_sha256, refresh_sha256, analysis_sha256)
    return _join_history(history, store_sha256, refresh_sha256, synthetic, sample_sha256, permissions)


def join_canonical_history(path, store_sha256, refresh_sha256, analysis_sha256, *,
                           synthetic=None, sample_sha256=None, permissions=None):
    """Verify the compact, sorted refresh against independent pins before joining.

    Use join_history for legacy encodings with a trusted store digest.
    """
    history = FlowStore(path).load_canonical_history(store_sha256, refresh_sha256, analysis_sha256)
    return _join_history(history, store_sha256, refresh_sha256, synthetic, sample_sha256, permissions)


def _join_history(history, store_sha256, refresh_sha256, synthetic, sample_sha256, permissions):
    current = history["refresh"]["collection"]
    rows = current["traces"]
    if synthetic is not None and len(rows) != 1:
        raise ValueError("Synthetic comparison requires one request")

    if synthetic is not None and sample_sha256 != history["sampleSha256"]:
        relations = [dict(traceSha256=rows[0]["traceSha256"], observation="unknown",
                          deployment=_gap("sample_mismatch"), assets=_gap("sample_mismatch"),
                          events=_gap("sample_mismatch"))]
    else:
        relations = [_relations(row, current["buildSha256"], synthetic, permissions or {})
                     for row in rows]
    evidence = dict(origin="recorded" if synthetic is None else "synthetic",
                    refreshSha256=refresh_sha256, history=history, relations=relations)
    return dict(schema="jjamtong.flow.v1", stage="improve", previous=store_sha256,
                evidence=evidence)


def query_peer_matrix_execution_builds(collection, *, owners=None, build_coverage="unknown", **context):
    """Replay the selected team's row and report only authorized execution evidence.

    Coverage applies to the granted executions at the request and knowledge times.
    A declared build is never counted as a running build.
    """
    selected = query_incident_peer_asset_matrix_owners(collection, **context)
    if "row" not in selected:
        return selected
    if selected != owners or json.dumps(selected, sort_keys=True) != json.dumps(owners, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_owners"))
    run = context["synthetic"].execution
    row = selected["row"]
    grants = context["execution_grants"]
    target = next((g for g in grants
                   if (g.organization, g.environment) == (run.organization, run.environment)
                   and sha256(g.service.encode()).hexdigest() == row["serviceSha256"]
                   and sha256(g.deployment.encode()).hexdigest() == row["deploymentSha256"]), None)
    if target is None:
        return dict(origin="synthetic", status="restricted")
    if build_coverage != "complete":
        return dict(origin="synthetic", status="partial", reason="gap")
    page = query_workload_page(
        context["synthetic"].links, organization=run.organization, environment=run.environment,
        service=target.service, deployment=target.deployment, valid_at=selected["request"]["occurredAt"],
        known_at=selected["knownAt"], execution_grants=grants, grant_revision="single-read", limit=50)
    if page["status"] != "match":
        return dict(origin="synthetic", status=page["status"], reason=page["reason"])
    observed = set()
    evidence = []
    for link in page["evidence"]:
        build = link.execution.build
        if len(build) != 64 or any(c not in "0123456789abcdef" for c in build):
            return dict(origin="synthetic", **_gap("invalid_build"))
        if link.kind == "observed":
            observed.add(build)
        evidence.append(dict(buildSha256=build, kind=link.kind,
                             sourceSha256=sha256(link.source.encode()).hexdigest(),
                             workloadSha256=_asset_digest(link.execution.resource),
                             validFrom=link.valid_from, validUntil=link.valid_until,
                             collectedAt=link.collected_at))
    pins = {k: selected[k] for k in ("origin", "asset", "request", "row", "knownAt",
                                    "usage", "propagation", "incident", "candidate")}
    return dict(**pins, requestBuildSha256=selected["buildSha256"], evidence=evidence,
                observedBuilds=sorted(observed),
                status="multiple" if len(observed) > 1 else "match" if observed else "unknown",
                reason=None if observed else "declaration_only")


def _history_executions(context, row, workload):
    ctx = context["synthetic"]
    return {g for g in context["execution_grants"]
            if (g.organization, g.environment) == (ctx.execution.organization, ctx.execution.environment)
            and sha256(g.service.encode()).hexdigest() == row["serviceSha256"]
            and sha256(g.deployment.encode()).hexdigest() == row["deploymentSha256"]
            and _asset_digest(g.resource) == workload}


def query_peer_workload_build_history(collection, *, builds=None, observation=None,
                                      start=None, end=None, history_coverage="unknown", **context):
    """Compare granted builds on one resource generation in [start, end).

    Replay the point-in-time selection first. Window coverage is independent of
    coverage at the request. An empty interval never establishes a replacement.
    """
    page = query_peer_matrix_execution_builds(collection, **context)
    if "evidence" not in page:
        return page
    if (page != builds or json.dumps(page, sort_keys=True) != json.dumps(builds, sort_keys=True)
            or observation not in page["evidence"] or observation["kind"] != "observed"
            or json.dumps(observation, sort_keys=True) not in
            {json.dumps(item, sort_keys=True) for item in page["evidence"]}):
        return dict(origin="synthetic", **_gap("unverified_observation"))
    if type(start) is not int or type(end) is not int or start >= end:
        return dict(origin="synthetic", **_gap("invalid_window"))
    if history_coverage != "complete":
        return dict(origin="synthetic", status="partial", reason="gap")
    ctx = context["synthetic"]
    visible = _history_executions(context, page["row"], observation["workloadSha256"])
    intervals = set()
    for link in ctx.links:
        if link.execution not in visible:
            continue
        if type(link.collected_at) is int and link.collected_at > page["knownAt"]:
            continue
        if (type(link.valid_from) is not int or type(link.valid_until) is not int
                or link.valid_from >= link.valid_until):
            return dict(origin="synthetic", status="partial", reason="invalid_interval")
        left, right = max(start, link.valid_from), min(end, link.valid_until)
        if left >= right:
            continue
        build = link.execution.build
        if (type(link.collected_at) is not int or link.kind not in ("declared", "observed")
                or not isinstance(link.source, str) or not link.source.strip()
                or len(build) != 64 or any(c not in "0123456789abcdef" for c in build)):
            return dict(origin="synthetic", status="partial", reason="incomplete_link")
        intervals.add((left, right, build, link.kind, sha256(link.source.encode()).hexdigest(),
                       link.collected_at))
        if len(intervals) > 50:
            return dict(origin="synthetic", status="partial", reason="history_limit")

    evidence = [dict(validFrom=a, validUntil=b, buildSha256=build, kind=kind,
                     sourceSha256=source, collectedAt=at)
                for a, b, build, kind, source, at in sorted(intervals)]
    bounds = sorted({start, end} | {t for item in intervals for t in item[:2]})
    segments = []
    previous = []
    for left, right in zip(bounds, bounds[1:]):
        active = {item[2:4] for item in intervals if item[0] <= left < item[1]}
        observed = sorted({build for build, kind in active if kind == "observed"})
        if not observed:
            state = "declaration_only" if active else "unobserved"
        elif len(observed) > 1:
            state = "overlap"
        elif len(previous) == 1 and observed != previous:
            state = "replacement"
        else:
            state = "observed"
        segments.append(dict(start=left, end=right, state=state, observedBuilds=observed))
        previous = observed
    pins = {k: v for k, v in page.items() if k not in ("status", "reason", "evidence", "observedBuilds")}
    confirmed = any(s["observedBuilds"] for s in segments)
    return dict(**pins, observation=observation, start=start, end=end, evidence=evidence,
                segments=segments, status="match" if confirmed else "unknown",
                reason=None if confirmed else "declaration_only" if evidence else "no_link")


def query_peer_segment_requests(collection, *, history=None, segment=None, segment_requests=None,
                                segment_grants=(), segment_coverage="unknown", **context):
    """Read explicitly execution-bound observations, never infer a build from time alone.

    The incident request and its grants in context only authorize history replay.
    Segment coverage and request grants concern the selected executions separately.
    """
    page = query_peer_workload_build_history(collection, **context)
    if "segments" not in page:
        return page
    if (history != page or segment not in page["segments"]
            or json.dumps(history, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(segment, sort_keys=True) !=
            json.dumps(page["segments"][page["segments"].index(segment)], sort_keys=True)):
        return dict(origin="synthetic", **_gap("unverified_segment"))
    if not segment["observedBuilds"]:
        return dict(origin="synthetic", **_gap(segment["state"]))

    workload = page["observation"]["workloadSha256"]
    targets = [g for g in _history_executions(context, page["row"], workload)
               if g.build in segment["observedBuilds"]]
    if not isinstance(segment_grants, (set, frozenset)) or not set(targets).issubset(segment_grants):
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="gap")
    if segment_coverage != "complete" or not isinstance(segment_requests, (list, tuple)):
        return gap
    references = []
    for pair in segment_requests:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
            return gap
        run, request = pair
        if run not in targets:
            continue
        if not isinstance(request, Request) or type(request.occurred_at) is not int:
            return gap
        if not segment["start"] <= request.occurred_at < segment["end"]:
            continue
        if type(request.collected_at) is not int or request.collected_at < request.occurred_at:
            return gap
        if request.collected_at > page["knownAt"]:
            continue
        if (request.resource != run.resource or not isinstance(request.request_id, str)
                or not request.request_id.strip() or not isinstance(request.source, str)
                or not request.source.strip()):
            return gap
        if len(references) == 50:
            return dict(origin="synthetic", status="partial", reason="request_limit")
        references.append(dict(buildSha256=run.build, occurredAt=request.occurred_at,
                               collectedAt=request.collected_at,
                               referenceSha256=sha256(request.request_id.encode()).hexdigest(),
                               sourceSha256=sha256(request.source.encode()).hexdigest()))
    return dict(origin="synthetic", status="complete", propagation="unknown", usage="unknown",
                segment=segment, row=page["row"], workloadSha256=workload, knownAt=page["knownAt"],
                count=len(references), references=references)


def _segment_request_execution(collection, requests_page, selected_request, context):
    page = query_peer_segment_requests(collection, **context)
    if "references" not in page:
        return page, None
    if (requests_page != page or selected_request not in page["references"]
            or json.dumps(requests_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_request, sort_keys=True) != json.dumps(
                page["references"][page["references"].index(selected_request)], sort_keys=True)):
        return dict(origin="synthetic", **_gap("unverified_segment_request")), None
    run = next(g for g in _history_executions(context, page["row"], page["workloadSha256"])
               if g.build == selected_request["buildSha256"])
    return page, run


def query_peer_segment_request_teams(collection, *, requests_page=None, selected_request=None,
                                     assignment_claims=(), assignment_grants=(),
                                     assignment_coverage="unknown", **context):
    """Replay the exact execution-bound request before reading its deployment roster.

    Team grants apply to the selected execution build, independently of the
    incident's build and asset grants. A roster interval is not proof of use.
    """
    page, run = _segment_request_execution(collection, requests_page, selected_request, context)
    if run is None:
        return page
    scope = (run.organization, run.environment, run.service, run.deployment, run.build)
    if not isinstance(assignment_grants, (set, frozenset)) or scope not in assignment_grants:
        return dict(origin="synthetic", status="restricted")
    if assignment_coverage != "complete" or not isinstance(assignment_claims, (list, tuple)):
        return dict(origin="synthetic", status="partial", reason="gap")
    pins = {k: v for k, v in page.items() if k not in ("status", "references", "count")}
    return _deployment_teams_at(assignment_claims, scope, selected_request["occurredAt"],
                                dict(**pins, request=selected_request))


def query_peer_segment_request_assets(collection, *, requests_page=None, selected_request=None,
                                      catalog_links=None, catalog_coverage="unknown", **context):
    """Compare execution-bound catalog claims with the replayed shared asset.

    Each pair binds one claim to a build and workload generation. Coverage
    concerns that execution at the selected instant, never actual asset use.
    """
    page, run = _segment_request_execution(collection, requests_page, selected_request, context)
    if run is None:
        return page
    gap = dict(origin="synthetic", status="partial", reason="gap")
    if catalog_coverage != "complete" or not isinstance(catalog_links, (list, tuple)):
        return gap
    claims = []
    for pair in catalog_links:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
            return gap
        execution, claim = pair
        if execution != run:
            continue
        if (not isinstance(claim, AssetClaim) or
                (claim.organization, claim.environment, claim.service, claim.deployment) !=
                (run.organization, run.environment, run.service, run.deployment)):
            return gap
        claims.append(claim)
    catalog = query_assets(claims, organization=run.organization, environment=run.environment,
                           service=run.service, deployment=run.deployment,
                           valid_at=selected_request["occurredAt"], known_at=page["knownAt"],
                           asset_grants=context["asset_grants"])
    if catalog.get("reason") == "restricted" or catalog["status"] == "restricted":
        return dict(origin="synthetic", status="restricted")
    if catalog["status"] == "partial":
        return gap
    shared = context["asset"]["assetSha256"]
    links = set()
    for asset in catalog["assets"]:
        digest = _asset_digest(asset["resource"])
        for claim in asset["claims"]:
            if (claim.kind not in ("declared", "observed") or not isinstance(claim.source, str)
                    or not claim.source.strip() or not isinstance(claim.owner, str) or not claim.owner.strip()):
                return gap
            links.add((digest, sha256(claim.source.encode()).hexdigest(), claim.kind,
                       claim.valid_from, claim.valid_until, claim.collected_at, asset["status"]))
            if len(links) > 50:
                return dict(origin="synthetic", status="partial", reason="reference_limit")
    pins = {k: v for k, v in page.items() if k not in ("status", "references", "count")}
    return dict(**pins, request=dict(selected_request), sharedAssetSha256=shared,
                sharedLinked=any(link[0] == shared for link in links),
                status=catalog["status"] if links else "empty", count=len(links),
                references=[dict(assetSha256=digest, sourceSha256=source, kind=kind,
                                 validFrom=start, validUntil=end, collectedAt=collected,
                                 ownership=status)
                            for digest, source, kind, start, end, collected, status in sorted(links)])


def query_peer_segment_asset_contacts(collection, *, assets_page=None, teams_page=None,
                                      selected_asset=None, owner_claims=None, owner_grants=(),
                                      owner_coverage="unknown", catalog_links=None,
                                      catalog_coverage="unknown", assignment_claims=(),
                                      assignment_grants=(), assignment_coverage="unknown", **context):
    """Replay both selections, then check a separate ownership register.

    Grants bind an execution generation and the selected asset digest.
    A matching roster entry is a contact hint, never proof of use or title.
    """
    assets = query_peer_segment_request_assets(collection, catalog_links=catalog_links,
                                               catalog_coverage=catalog_coverage, **context)
    if "references" not in assets:
        return assets
    teams = query_peer_segment_request_teams(collection, assignment_claims=assignment_claims,
                                            assignment_grants=assignment_grants,
                                            assignment_coverage=assignment_coverage, **context)
    if "deploymentTeams" not in teams:
        return teams
    if (json.dumps(assets_page, sort_keys=True) != json.dumps(assets, sort_keys=True)
            or json.dumps(teams_page, sort_keys=True) != json.dumps(teams, sort_keys=True)
            or json.dumps(selected_asset, sort_keys=True) not in
            {json.dumps(ref, sort_keys=True) for ref in assets["references"]}):
        return dict(origin="synthetic", **_gap("unverified_asset_contact"))
    run = next(g for g in _history_executions(context, assets["row"], assets["workloadSha256"])
               if g.build == assets["request"]["buildSha256"])
    digest = selected_asset["assetSha256"]
    if not isinstance(owner_grants, (set, frozenset)) or (run, digest) not in owner_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="gap")
    if owner_coverage != "complete" or not isinstance(owner_claims, (list, tuple)):
        return gap
    records = set()
    for pair in owner_claims:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
            return gap
        execution, claim = pair
        if execution != run:
            continue
        if not isinstance(claim, AssetClaim):
            return gap
        if (claim.organization, claim.environment, claim.service, claim.deployment) != (
                run.organization, run.environment, run.service, run.deployment):
            continue
        if (not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                or not all(isinstance(v, str) and v.strip() for v in claim.resource)):
            return gap
        if _asset_digest(claim.resource) != digest:
            continue
        if (not all(type(t) is int for t in (claim.valid_from, claim.valid_until, claim.collected_at))
                or claim.valid_from >= claim.valid_until):
            return gap
        if (claim.collected_at > assets["knownAt"]
                or not claim.valid_from <= assets["request"]["occurredAt"] < claim.valid_until):
            continue
        if (claim.kind not in ("declared", "observed")
                or not all(isinstance(v, str) and v.strip() for v in (claim.source, claim.owner))):
            return gap
        records.add((sha256(claim.owner.encode()).hexdigest(), sha256(claim.source.encode()).hexdigest(),
                     claim.kind, claim.valid_from, claim.valid_until, claim.collected_at))
        if len(records) > 50:
            return dict(origin="synthetic", status="partial", reason="claim_limit")
    owners = {record[0] for record in records}
    roster = {item["teamSha256"] for item in teams["deploymentTeams"]}
    return dict(teams, deploymentStatus=teams["status"], selectedAsset=dict(selected_asset),
                status="conflict" if len(owners) > 1 else "reported" if owners else "unknown",
                reason=None if owners else "missing_owner_at_cutoff", actualOwnership="unknown",
                confirmWith=sorted(roster if len(owners) != 1 or len(roster) != 1 else roster - owners),
                ownerClaims=[dict(ownerSha256=o, sourceSha256=s, kind=k, validFrom=a, validUntil=b,
                                  collectedAt=c) for o, s, k, a, b, c in sorted(records)])


@dataclass(frozen=True)
class SyntheticAssetEvent:
    execution: Execution
    asset: tuple
    source: str
    reference: str
    valid_from: int
    valid_until: int
    known_at: int


def query_peer_segment_asset_events(collection, *, contacts_page=None, asset_events=None,
                                    event_grants=None, event_coverage="unknown", **context):
    """Replay the selection and check a fresh source/reference grant per run and asset.

    Only synthetic intervals active at request time and known at the original
    cutoff qualify. Neither the contact roster nor catalog access grants event access.
    """
    page = query_peer_segment_asset_contacts(collection, **context)
    if "selectedAsset" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(contacts_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_asset_events"))
    run = next(g for g in _history_executions(context, page["row"], page["workloadSha256"])
               if g.build == page["request"]["buildSha256"])
    digest = page["selectedAsset"]["assetSha256"]
    allowed = event_grants.get((run, digest)) if isinstance(event_grants, dict) else None
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(allowed, (set, frozenset)) or not allowed:
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="gap")
    if event_coverage != "complete" or not isinstance(asset_events, (tuple, list)):
        return gap
    at = page["request"]["occurredAt"]
    records = {}
    for event in asset_events:
        if not isinstance(event, SyntheticAssetEvent) or not isinstance(event.execution, Execution):
            return gap
        if event.execution != run:
            continue
        if (not isinstance(event.asset, tuple) or len(event.asset) != 3
                or not all(isinstance(x, str) and x.strip() for x in event.asset)):
            return gap
        if _asset_digest(event.asset) != digest:
            continue
        times = (event.valid_from, event.valid_until, event.known_at)
        if (not all(type(t) is int for t in times) or event.valid_from >= event.valid_until
                or event.known_at < event.valid_from):
            return gap
        if event.known_at > page["knownAt"] or not event.valid_from <= at < event.valid_until:
            continue
        key = (event.source, event.reference)
        if not all(isinstance(s, str) and s.strip() for s in key):
            return gap
        if key not in allowed:
            return restricted
        if records.setdefault(key, times) != times:
            return dict(origin="synthetic", status="partial", reason="conflicting_event")
        if len(records) > 50:
            return dict(origin="synthetic", status="partial", reason="event_limit")
    pins = {k: page[k] for k in ("origin", "knownAt", "request", "row", "workloadSha256",
                                 "segment", "selectedAsset", "usage", "propagation")}
    return dict(**pins, status="complete" if records else "empty", causation="unknown",
                count=len(records), references=[
                    dict(sourceSha256=sha256(source.encode()).hexdigest(),
                         referenceSha256=sha256(ref.encode()).hexdigest(),
                         validFrom=start, validUntil=end, knownAt=known)
                    for (source, ref), (start, end, known) in sorted(records.items())])


@dataclass(frozen=True)
class SyntheticBuildManifest:
    """One synthetic build inventory with (name, version) pairs."""
    execution: Execution
    source: str
    known_at: int
    components: tuple


def query_peer_segment_asset_components(collection, *, events_page=None, selected_event=None,
                                        manifests=None, manifest_grants=(),
                                        manifest_coverage="unknown", **context):
    """Bind one replayed event to its request's inventory, never to runtime use."""
    page = query_peer_segment_asset_events(collection, **context)
    if "references" not in page:
        return page
    if (json.dumps(page, sort_keys=True) != json.dumps(events_page, sort_keys=True)
            or json.dumps(selected_event, sort_keys=True) not in
            {json.dumps(ref, sort_keys=True) for ref in page["references"]}):
        return dict(origin="synthetic", **_gap("unverified_component_event"))
    run = next(g for g in _history_executions(context, page["row"], page["workloadSha256"])
               if g.build == page["request"]["buildSha256"])
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(manifest_grants, (set, frozenset)) or run not in manifest_grants:
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="manifest_gap")
    if manifest_coverage != "complete" or not isinstance(manifests, (tuple, list)):
        return gap
    records = set()
    sources = set()
    late = False
    for manifest in manifests:
        if not isinstance(manifest, SyntheticBuildManifest) or not isinstance(manifest.execution, Execution):
            return gap
        if manifest.execution != run:
            continue
        if type(manifest.known_at) is not int or manifest.known_at < 0:
            return gap
        if manifest.known_at > page["knownAt"]:
            late = True
            continue
        if (not isinstance(manifest.source, str) or not manifest.source.strip()
                or not isinstance(manifest.components, tuple)):
            return gap
        source = sha256(manifest.source.encode()).hexdigest()
        sources.add((source, manifest.known_at))
        if len(sources) > 50:
            return dict(origin="synthetic", status="partial", reason="manifest_limit")
        for item in manifest.components:
            if (not isinstance(item, tuple) or len(item) != 2
                    or not all(isinstance(s, str) and s.strip() for s in item)):
                return gap
            name, version = item
            records.add((sha256(name.encode()).hexdigest(), sha256(version.encode()).hexdigest(),
                         source, manifest.known_at))
            if len(records) > 50:
                return dict(origin="synthetic", status="partial", reason="component_limit")
    if not sources:
        return dict(origin="synthetic", **_gap("late_manifest" if late else "missing_manifest"))
    pins = {k: v for k, v in page.items() if k not in ("status", "count", "references")}
    return dict(**pins, selectedEvent=dict(selected_event), execution="unknown",
                status="complete" if records else "empty", count=len(records),
                manifests=[dict(sourceSha256=s, knownAt=t) for s, t in sorted(sources)],
                components=[dict(nameSha256=n, versionSha256=v, sourceSha256=s, knownAt=t)
                            for n, v, s, t in sorted(records)])


def query_component_deployment_impact(collection, *, components_page=None, selected_component=None,
                                      impact_links=None, impact_manifests=None, impact_assets=None,
                                      impact_grants=(), impact_asset_grants=(),
                                      impact_coverage="unknown", **context):
    """Find other observed deployments in an explicitly covered synthetic inventory.

    Each run grant covers the workload and its build inventory. Asset grants
    are independent, and each claim must also be bound to the exact run.
    """
    page = query_peer_segment_asset_components(collection, **context)
    if "components" not in page:
        return page
    if (json.dumps(page, sort_keys=True) != json.dumps(components_page, sort_keys=True)
            or json.dumps(selected_component, sort_keys=True) not in
            {json.dumps(item, sort_keys=True) for item in page["components"]}):
        return dict(origin="synthetic", **_gap("unverified_component"))
    restricted = dict(origin="synthetic", status="restricted")
    if not all(isinstance(g, (set, frozenset)) and g for g in (impact_grants, impact_asset_grants)):
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="impact_gap")
    if (impact_coverage != "complete" or not all(isinstance(items, (tuple, list))
            for items in (impact_links, impact_manifests, impact_assets))):
        return gap
    origin = context["synthetic"].execution
    at, cutoff = page["request"]["occurredAt"], page["knownAt"]
    target = selected_component["nameSha256"], selected_component["versionSha256"]
    records = set()

    def digest(value):
        return sha256(value.encode()).hexdigest()

    for link in impact_links:
        if not isinstance(link, Link) or not isinstance(link.execution, Execution):
            return gap
        run = link.execution
        if (run.organization, run.environment) != (origin.organization, origin.environment):
            continue
        if not all(isinstance(s, str) and s.strip() for s in (run.service, run.deployment, run.build)):
            return gap
        if (digest(run.service), digest(run.deployment)) == (
                page["row"]["serviceSha256"], page["row"]["deploymentSha256"]):
            continue
        if not isinstance(run.resource, tuple) or not all(isinstance(s, str) for s in run.resource):
            return gap
        if run not in impact_grants:
            return restricted
        if type(link.collected_at) is int and link.collected_at > cutoff:
            return dict(gap, reason="late_link")
        workload = query_workload((link,), run, valid_at=at, known_at=cutoff)
        if workload["reason"] == "no_link":
            continue
        if workload["status"] != "match":
            return gap
        inventories = []
        for manifest in impact_manifests:
            if not isinstance(manifest, SyntheticBuildManifest):
                return gap
            if manifest.execution == run:
                inventories.append(manifest)
        if not inventories:
            return dict(gap, reason="missing_manifest")
        for manifest in inventories:
            if (type(manifest.known_at) is not int or manifest.known_at < 0
                    or not isinstance(manifest.source, str) or not manifest.source.strip()
                    or not isinstance(manifest.components, tuple)):
                return gap
            if manifest.known_at > cutoff:
                return dict(gap, reason="late_manifest")
            matches = False
            for item in manifest.components:
                if (not isinstance(item, tuple) or len(item) != 2
                        or not all(isinstance(s, str) and s.strip() for s in item)):
                    return gap
                matches |= (digest(item[0]), digest(item[1])) == target
            if not matches:
                continue
            claims = []
            for pair in impact_assets:
                if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
                    return gap
                if pair[0] != run:
                    continue
                claim = pair[1]
                if (not isinstance(claim, AssetClaim) or
                        (claim.organization, claim.environment, claim.service, claim.deployment) !=
                        (run.organization, run.environment, run.service, run.deployment)):
                    return gap
                if (claim.kind not in ("declared", "observed") or
                        not all(isinstance(s, str) and s.strip() for s in (claim.source, claim.owner))):
                    return gap
                if type(claim.collected_at) is int and claim.collected_at > cutoff:
                    return dict(gap, reason="late_asset")
                claims.append(claim)
            catalog = query_assets(claims, organization=run.organization, environment=run.environment,
                                   service=run.service, deployment=run.deployment, valid_at=at,
                                   known_at=cutoff, asset_grants=impact_asset_grants)
            if catalog["status"] == "restricted" or catalog.get("reason") == "restricted":
                return restricted
            if catalog["status"] == "partial" or not catalog["assets"]:
                return dict(gap, reason="missing_asset")
            for asset in catalog["assets"]:
                for claim in asset["claims"]:
                    records.add((digest(run.service), digest(run.deployment), digest(run.build),
                                 _asset_digest(run.resource), _asset_digest(asset["resource"]),
                                 digest(link.source), link.collected_at, digest(manifest.source),
                                 manifest.known_at, digest(claim.source), claim.collected_at, claim.kind))
                    if len(records) > 50:
                        return dict(gap, reason="impact_limit")
    keys = ("serviceSha256", "deploymentSha256", "buildIdentitySha256", "workloadSha256",
            "assetSha256", "linkSourceSha256", "linkKnownAt", "manifestSourceSha256",
            "manifestKnownAt", "assetSourceSha256", "assetKnownAt", "assetKind")
    return dict(origin="synthetic", selectedEvent=page["selectedEvent"],
                selectedComponent=dict(selected_component), knownAt=cutoff, validAt=at,
                execution="unknown", propagation="unknown", causation="unknown",
                status="complete" if records else "empty", count=len(records),
                references=[dict(zip(keys, record)) for record in sorted(records)])


def _impact_link(context, page, selected_impact):
    def digest(value):
        return sha256(value.encode()).hexdigest()

    origin = context["synthetic"].execution
    links = set()
    for link in context["impact_links"]:
        run = link.execution
        if (run.organization, run.environment) != (origin.organization, origin.environment):
            continue
        if (digest(run.service) != selected_impact["serviceSha256"]
                or digest(run.deployment) != selected_impact["deploymentSha256"]
                or digest(run.build) != selected_impact["buildIdentitySha256"]
                or _asset_digest(run.resource) != selected_impact["workloadSha256"]):
            continue
        if (link.valid_from <= page["validAt"] < link.valid_until
                and link.collected_at == selected_impact["linkKnownAt"]
                and digest(link.source) == selected_impact["linkSourceSha256"]):
            links.add(link)
    return next(iter(links)) if len(links) == 1 else None


def query_component_impact_requests(collection, *, impact_page=None, selected_impact=None,
                                    impact_requests=None, impact_request_grants=(),
                                    impact_request_coverage="unknown", **context):
    """Replay a deployment candidate and intersect its observation with the event.

    Request grants independently cover (Execution, Request) pairs for that run.
    A shared asset or a matching inventory alone never establishes execution.
    """
    page = query_component_deployment_impact(collection, **context)
    if "selectedComponent" not in page:
        return page
    unverified = dict(origin="synthetic", **_gap("unverified_impact"))
    if (json.dumps(impact_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_impact, sort_keys=True) not in
            {json.dumps(item, sort_keys=True) for item in page["references"]}):
        return unverified

    def digest(value):
        return sha256(value.encode()).hexdigest()

    link = _impact_link(context, page, selected_impact)
    if link is None:
        return unverified
    target = link.execution
    if not isinstance(impact_request_grants, (set, frozenset)) or target not in impact_request_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="request_gap")
    if impact_request_coverage != "complete" or not isinstance(impact_requests, (tuple, list)):
        return gap

    event = page["selectedEvent"]
    start = max(event["validFrom"], link.valid_from)
    end = min(event["validUntil"], link.valid_until)
    records = {}
    for pair in impact_requests:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
            return gap
        run, request = pair
        if run != target:
            continue
        if not isinstance(request, Request) or type(request.occurred_at) is not int:
            return gap
        if not start <= request.occurred_at < end:
            continue
        if (request.resource != target.resource or type(request.collected_at) is not int
                or request.collected_at < request.occurred_at
                or not all(isinstance(s, str) and s.strip() for s in (request.source, request.request_id))):
            return gap
        if request.collected_at > page["knownAt"]:
            return dict(gap, reason="late_request")
        key = digest(request.source), digest(request.request_id)
        times = request.occurred_at, request.collected_at
        if records.setdefault(key, times) != times:
            return dict(gap, reason="conflicting_request")
        if len(records) > 50:
            return dict(gap, reason="request_limit")
    pins = {k: page[k] for k in ("origin", "selectedEvent", "selectedComponent", "knownAt",
                                 "validAt", "execution", "propagation", "causation")}
    return dict(**pins, selectedImpact=dict(selected_impact), start=start, end=end,
                status="complete" if records else "empty", count=len(records),
                references=[dict(sourceSha256=s, referenceSha256=r, occurredAt=t, collectedAt=c)
                            for (s, r), (t, c) in sorted(records.items())])


@dataclass(frozen=True)
class RequestSegment:
    """Synthetic span with UTC nanosecond bounds and UTC second collection time."""
    execution: Execution
    request: Request
    source: str
    reference: str
    start_ns: int
    end_ns: int
    collected_at: int


def query_component_request_segments(collection, *, impact_requests_page=None, impact_request=None,
                                     trace_segments=None, trace_grants=(), trace_coverage="unknown",
                                     **context):
    """Replay the exact deployment and request before ranking authorized observations."""
    page = query_component_impact_requests(collection, **context)
    if "selectedImpact" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_impact_request"))
    if (json.dumps(impact_requests_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(impact_request, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return mismatch
    target = _impact_link(context, page, page["selectedImpact"]).execution

    def digest(text):
        return sha256(text.encode()).hexdigest()

    requests = {r for run, r in context["impact_requests"]
                if run == target and r.occurred_at == impact_request["occurredAt"]
                and r.collected_at == impact_request["collectedAt"]
                and digest(r.source) == impact_request["sourceSha256"]
                and digest(r.request_id) == impact_request["referenceSha256"]}
    if len(requests) != 1:
        return mismatch
    request, = requests
    if not isinstance(trace_grants, (set, frozenset)) or (target, request) not in trace_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="trace_gap")
    if not isinstance(trace_segments, (list, tuple)):
        return gap
    if trace_coverage != "complete":
        return dict(gap, reason="incomplete_trace") if trace_coverage == "partial" else gap

    records = {}
    for span in trace_segments:
        if not isinstance(span, RequestSegment) or not isinstance(span.execution, Execution):
            return gap
        if span.execution != target:
            continue
        if not isinstance(span.request, Request):
            return gap
        if span.request != request:
            if (span.request.source, span.request.request_id) == (request.source, request.request_id):
                return mismatch
            continue
        if (not all(isinstance(s, str) and s.strip() for s in (span.source, span.reference))
                or not all(type(n) is int for n in (span.start_ns, span.end_ns, span.collected_at))
                or not request.occurred_at * 10**9 <= span.start_ns <= span.end_ns
                or span.end_ns > span.collected_at * 10**9):
            return dict(gap, reason="incomplete_trace")
        if span.collected_at > page["knownAt"]:
            return dict(gap, reason="late_segment")
        key = digest(span.source), digest(span.reference)
        if records.setdefault(key, span) != span:
            return dict(gap, reason="conflicting_segment")
        if len(records) > 50:
            return dict(gap, reason="segment_limit")
    longest = max((s.end_ns - s.start_ns for s in records.values()), default=None)
    rows = [dict(sourceSha256=source, referenceSha256=ref, startUnixNano=str(s.start_ns),
                 endUnixNano=str(s.end_ns), durationNs=str(s.end_ns - s.start_ns),
                 collectedAt=s.collected_at, longest=s.end_ns - s.start_ns == longest)
            for (source, ref), s in sorted(records.items())]
    pins = {k: page[k] for k in ("origin", "selectedEvent", "selectedComponent", "selectedImpact",
                                 "knownAt", "validAt", "start", "end", "execution", "propagation",
                                 "causation")}
    return dict(**pins, selectedRequest=dict(impact_request), count=len(rows), references=rows,
                status="complete" if rows else "empty")


@dataclass(frozen=True)
class SegmentMethod:
    segment: RequestSegment
    module: str
    method: str
    source: str
    collected_at: int
    kind: str


@dataclass(frozen=True)
class MethodLocation:
    execution: Execution
    module: str
    method: str
    location: str
    source: str
    known_at: int


def _selected_span(context, page, selected_segment):
    def digest(value):
        return sha256(value.encode()).hexdigest()

    run = _impact_link(context, page, page["selectedImpact"]).execution
    request = page["selectedRequest"]
    matches = {s for s in context["trace_segments"] if s.execution == run
               and digest(s.request.source) == request["sourceSha256"]
               and digest(s.request.request_id) == request["referenceSha256"]
               and digest(s.source) == selected_segment["sourceSha256"]
               and digest(s.reference) == selected_segment["referenceSha256"]}
    return next(iter(matches)) if len(matches) == 1 else None


def query_component_segment_methods(collection, *, segments_page=None, selected_segment=None,
                                    methods=None, method_grants=(), method_coverage="unknown",
                                    locations=(), **context):
    """Resolve only observed methods. A segment grant also covers its supplied source mappings."""
    page = query_component_request_segments(collection, **context)
    if "selectedRequest" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_segment"))
    if (json.dumps(segments_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_segment, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return mismatch

    def digest(value):
        return sha256(value.encode()).hexdigest()

    span = _selected_span(context, page, selected_segment)
    if span is None:
        return mismatch
    run = span.execution
    if not isinstance(method_grants, (set, frozenset)) or span not in method_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="method_gap")
    if method_coverage != "complete" or not isinstance(methods, (tuple, list)):
        return gap

    observations = set()
    for item in methods:
        if not isinstance(item, SegmentMethod):
            return gap
        if item.segment != span or item.kind == "static":
            continue
        if (item.kind != "observed" or not all(isinstance(s, str) and s.strip()
                                               for s in (item.module, item.method, item.source))
                or type(item.collected_at) is not int or item.collected_at > page["knownAt"]
                or item.collected_at * 10**9 < span.start_ns):
            return gap
        observations.add((item.module, item.method, item.source, item.collected_at))
        if len(observations) > 50:
            return dict(gap, reason="method_limit")

    mappings = {}
    if locations is not None:
        if not isinstance(locations, (tuple, list)):
            return dict(gap, reason="mapping_gap")
        for loc in locations:
            if not isinstance(loc, MethodLocation):
                return dict(gap, reason="mapping_gap")
            if loc.execution != run:
                continue
            if (type(loc.known_at) is not int or not all(isinstance(s, str) and s.strip()
                    for s in (loc.module, loc.method, loc.location, loc.source))):
                return dict(gap, reason="mapping_gap")
            if loc.known_at <= page["knownAt"]:
                mappings.setdefault((loc.module, loc.method), set()).add(
                    (digest(loc.location), digest(loc.source), loc.known_at))
    rows = []
    for module, method, source, collected in sorted(observations):
        refs = mappings.get((module, method), set())
        if len(refs) > 50:
            return dict(gap, reason="mapping_limit")
        count = len({ref[0] for ref in refs})
        rows.append(dict(moduleSha256=digest(module), methodSha256=digest(method),
                         sourceSha256=digest(source), collectedAt=collected,
                         mapping="unknown" if not count else "matched" if count == 1 else "conflict",
                         locations=[dict(locationSha256=h, sourceSha256=s, knownAt=t)
                                    for h, s, t in sorted(refs)]))
    status = "complete" if rows else "empty"
    if any(row["mapping"] != "matched" for row in rows):
        status = "partial"
    return dict(page, selectedSegment=dict(selected_segment), status=status,
                references=rows, count=len(rows))


@dataclass(frozen=True)
class DirectCall:
    """Explicit edge to a single observed callee, independent of source mappings."""
    callee: SegmentMethod
    caller_module: str
    caller_method: str
    source: str
    collected_at: int
    kind: str


def _matching_methods(context, span, selected_method):
    def digest(value):
        return sha256(value.encode()).hexdigest()

    matches = {m for m in context["methods"] if m.segment == span and m.kind == "observed"
               and digest(m.module) == selected_method["moduleSha256"]
               and digest(m.method) == selected_method["methodSha256"]
               and digest(m.source) == selected_method["sourceSha256"]
               and m.collected_at == selected_method["collectedAt"]}
    return matches


def query_component_method_callers(collection, *, methods_page=None, selected_method=None,
                                   calls=None, call_grants=(), call_coverage="unknown", **context):
    """Replay the method selection and return only authorized direct call evidence."""
    page = query_component_segment_methods(collection, **context)
    if "selectedSegment" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_method"))
    if (json.dumps(methods_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_method, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return mismatch

    def digest(value):
        return sha256(value.encode()).hexdigest()

    span = _selected_span(context, page, page["selectedSegment"])
    matches = _matching_methods(context, span, selected_method)
    if len(matches) != 1:
        return mismatch
    callee, = matches
    if not isinstance(call_grants, (set, frozenset)) or callee not in call_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="call_gap")
    if call_coverage != "complete" or not isinstance(calls, (list, tuple)):
        return gap
    records = set()
    for edge in calls:
        if not isinstance(edge, DirectCall) or not isinstance(edge.callee, SegmentMethod):
            return gap
        if edge.callee != callee or edge.kind == "static":
            continue
        if (edge.kind != "observed" or not all(isinstance(s, str) and s.strip()
                for s in (edge.caller_module, edge.caller_method, edge.source))
                or type(edge.collected_at) is not int or edge.collected_at > page["knownAt"]
                or edge.collected_at * 10**9 < span.start_ns):
            return gap
        records.add((digest(edge.caller_module), digest(edge.caller_method),
                     digest(edge.source), edge.collected_at))
        if len(records) > 50:
            return dict(gap, reason="call_limit")
    rows = [dict(moduleSha256=m, methodSha256=f, sourceSha256=s, collectedAt=t)
            for m, f, s, t in sorted(records)]
    return dict(page, selectedMethod=dict(selected_method), references=rows, count=len(rows),
                status="complete" if rows else "empty")


@dataclass(frozen=True)
class CallSite:
    """Observed source position of a specific direct edge, not a declaration."""
    edge: DirectCall
    location: str
    source: str
    collected_at: int
    kind: str


def _call_evidence_digest(value):
    return sha256(value.encode()).hexdigest()


def _selected_edge(context, page, selected_caller):
    span = _selected_span(context, page, page["selectedSegment"])
    callees = _matching_methods(context, span, page["selectedMethod"])
    if len(callees) != 1:
        return None
    callee, = callees
    matches = {edge for edge in context["calls"] if edge.callee == callee and edge.kind == "observed"
               and _call_evidence_digest(edge.caller_module) == selected_caller["moduleSha256"]
               and _call_evidence_digest(edge.caller_method) == selected_caller["methodSha256"]
               and _call_evidence_digest(edge.source) == selected_caller["sourceSha256"]
               and edge.collected_at == selected_caller["collectedAt"]}
    return next(iter(matches)) if len(matches) == 1 else None


def query_component_caller_sites(collection, *, callers_page=None, selected_caller=None,
                                 sites=None, site_grants=(), site_coverage="unknown", **context):
    """Revalidate caller and callee provenance before reading edge-specific positions."""
    page = query_component_method_callers(collection, **context)
    if "selectedMethod" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_caller"))
    if (json.dumps(callers_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_caller, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return mismatch

    edge = _selected_edge(context, page, selected_caller)
    if edge is None:
        return mismatch
    span = edge.callee.segment
    if not isinstance(site_grants, (set, frozenset)) or edge not in site_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="site_gap")
    if site_coverage != "complete" or not isinstance(sites, (list, tuple)):
        return gap
    records = set()
    for site in sites:
        if not isinstance(site, CallSite) or not isinstance(site.edge, DirectCall):
            return gap
        if site.edge != edge or site.kind == "static":
            continue
        if (site.kind != "observed" or type(site.collected_at) is not int
                or site.collected_at * 10**9 < span.start_ns
                or not all(isinstance(s, str) and s.strip() for s in (site.location, site.source))):
            return gap
        if site.collected_at > page["knownAt"]:
            return dict(gap, reason="site_late")
        records.add((_call_evidence_digest(site.location), _call_evidence_digest(site.source), site.collected_at))
        if len(records) > 50:
            return dict(gap, reason="site_limit")
    rows = [dict(locationSha256=h, sourceSha256=s, collectedAt=t) for h, s, t in sorted(records)]
    return dict(page, selectedCaller=dict(selected_caller), references=rows, count=len(rows),
                status="complete" if rows else "empty")


@dataclass(frozen=True)
class SyntheticChangeManifest:
    """Explicit membership in one execution's build, independent of branch state."""
    execution: Execution
    source: str
    collected_at: int
    changes: tuple


@dataclass(frozen=True)
class SiteChange:
    site: CallSite
    change: str
    source: str
    collected_at: int


def query_component_site_changes(collection, *, sites_page=None, selected_site=None,
                                 change_manifest=None, site_changes=None, change_grants=(),
                                 change_coverage="unknown", **context):
    """A site grant for changes covers the build manifest and that site's provenance."""
    page = query_component_caller_sites(collection, **context)
    if "selectedCaller" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_site"))
    if (json.dumps(sites_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_site, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return mismatch

    edge = _selected_edge(context, page, page["selectedCaller"])
    matches = {site for site in context["sites"] if site.edge == edge and site.kind == "observed"
               and _call_evidence_digest(site.location) == selected_site["locationSha256"]
               and _call_evidence_digest(site.source) == selected_site["sourceSha256"]
               and site.collected_at == selected_site["collectedAt"]}
    if len(matches) != 1:
        return mismatch
    site, = matches
    if not isinstance(change_grants, (set, frozenset)) or site not in change_grants:
        return dict(origin="synthetic", status="restricted")
    manifest = change_manifest
    gap = dict(origin="synthetic", status="partial", reason="change_gap")
    if (not isinstance(manifest, SyntheticChangeManifest)
            or manifest.execution != site.edge.callee.segment.execution
            or not isinstance(manifest.source, str) or not manifest.source.strip()
            or type(manifest.collected_at) is not int or manifest.collected_at < 0
            or not isinstance(manifest.changes, tuple)
            or not all(isinstance(c, str) and c.strip() for c in manifest.changes)):
        return dict(gap, reason="change_manifest_gap")
    if manifest.collected_at > page["knownAt"]:
        return dict(gap, reason="change_manifest_late")
    if change_coverage != "complete" or not isinstance(site_changes, (list, tuple)):
        return gap
    included = set(manifest.changes)
    records = set()
    for item in site_changes:
        if not isinstance(item, SiteChange) or not isinstance(item.site, CallSite):
            return gap
        if item.site != site:
            continue
        if not isinstance(item.change, str) or not item.change.strip():
            return gap
        if item.change not in included:
            continue
        if (not isinstance(item.source, str) or not item.source.strip()
                or type(item.collected_at) is not int or item.collected_at < 0):
            return gap
        if item.collected_at > page["knownAt"]:
            return dict(gap, reason="change_late")
        records.add((_call_evidence_digest(item.change), _call_evidence_digest(item.source), item.collected_at))
        if len(records) > 50:
            return dict(gap, reason="change_limit")
    rows = [dict(changeSha256=c, sourceSha256=s, collectedAt=t) for c, s, t in sorted(records)]
    return dict(page, selectedSite=dict(selected_site), references=rows, count=len(rows),
                changeManifest=dict(sourceSha256=_call_evidence_digest(manifest.source), collectedAt=manifest.collected_at),
                status="complete" if rows else "empty")


@dataclass(frozen=True)
class ChangeDeployment:
    """One repository-scoped inventory record. Claims are bound to this exact run."""
    repository: str
    link: Link
    manifest: SyntheticChangeManifest
    claims: tuple


def query_component_change_deployments(collection, *, changes_page=None, selected_change=None,
                                       repository=None, deployments=None, deployment_grants=(),
                                       deployment_asset_grants=(), deployment_coverage="unknown", **context):
    """Replay a site change and check other builds at the selected request time.

    A (repository, execution) grant covers the repository binding and build inventory.
    Asset visibility is checked independently for each destination.
    """
    page = query_component_site_changes(collection, **context)
    if "selectedSite" not in page:
        return page
    if (json.dumps(changes_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_change, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return dict(origin="synthetic", **_gap("unverified_change"))

    origin = context["change_manifest"].execution
    restricted = dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="deployment_gap")
    if not isinstance(repository, str) or not repository.strip():
        return dict(gap, reason="repository_gap")
    if (not all(isinstance(g, (set, frozenset)) and g for g in (deployment_grants, deployment_asset_grants))
            or (repository, origin) not in deployment_grants):
        return restricted
    if deployment_coverage != "complete" or not isinstance(deployments, (list, tuple)):
        return gap
    at, cutoff = page["selectedRequest"]["occurredAt"], page["knownAt"]
    return _deployment_rows(page, origin, repository, deployments, deployment_grants,
                            deployment_asset_grants, selected_change, at, cutoff, require_change=True)


def _deployment_rows(page, origin, repository, deployments, deployment_grants,
                     deployment_asset_grants, selected_change, at, cutoff, *, require_change):
    restricted = dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="deployment_gap")
    digest = _call_evidence_digest
    records = set()
    for item in deployments:
        if (not isinstance(item, ChangeDeployment) or not isinstance(item.link, Link)
                or not isinstance(item.link.execution, Execution)
                or not isinstance(item.repository, str) or not item.repository.strip()):
            return gap
        link, manifest = item.link, item.manifest
        run = link.execution
        if (item.repository != repository or (require_change and run.build == origin.build) or
                (run.organization, run.environment) != (origin.organization, origin.environment)):
            continue
        if (not isinstance(run.resource, tuple) or not all(isinstance(s, str) and s.strip()
                for s in (run.service, run.build, run.deployment, *run.resource))):
            return gap
        if (repository, run) not in deployment_grants:
            return restricted
        if type(link.collected_at) is int and link.collected_at > cutoff:
            return dict(gap, reason="late_link")
        workload = query_workload((link,), run, valid_at=at, known_at=cutoff)
        if workload["reason"] == "no_link":
            continue
        if workload["status"] != "match":
            return gap
        if (not isinstance(manifest, SyntheticChangeManifest) or manifest.execution != run
                or type(manifest.collected_at) is not int or manifest.collected_at < 0
                or not isinstance(manifest.changes, tuple)
                or not all(isinstance(s, str) and s.strip() for s in (manifest.source, *manifest.changes))):
            return dict(gap, reason="missing_manifest")
        if manifest.collected_at > cutoff:
            return dict(gap, reason="late_manifest")
        if require_change and not any(digest(c) == selected_change["changeSha256"] for c in manifest.changes):
            continue
        if not isinstance(item.claims, tuple) or not item.claims:
            return dict(gap, reason="missing_asset")
        for claim in item.claims:
            if (not isinstance(claim, AssetClaim) or claim.kind not in ("observed", "declared")
                    or not all(isinstance(s, str) and s.strip() for s in (claim.source, claim.owner))
                    or (claim.organization, claim.environment, claim.service, claim.deployment) !=
                    (run.organization, run.environment, run.service, run.deployment)):
                return gap
            if type(claim.collected_at) is int and claim.collected_at > cutoff:
                return dict(gap, reason="late_asset")
        catalog = query_assets(item.claims, organization=run.organization, environment=run.environment,
                               service=run.service, deployment=run.deployment, valid_at=at,
                               known_at=cutoff, asset_grants=deployment_asset_grants)
        if catalog["status"] == "restricted" or catalog.get("reason") == "restricted":
            return restricted
        if catalog["status"] in ("partial", "conflict"):
            return dict(gap, reason="asset_gap")
        for asset in catalog["assets"]:
            for claim in asset["claims"]:
                records.add((digest(run.service), digest(run.deployment), digest(run.build),
                             _asset_digest(run.resource), _asset_digest(asset["resource"]),
                             digest(link.source), link.collected_at, digest(manifest.source),
                             manifest.collected_at, digest(claim.source), claim.collected_at, claim.kind))
                if len(records) > 50:
                    return dict(gap, reason="deployment_limit")
    keys = ("serviceSha256", "deploymentSha256", "buildIdentitySha256", "workloadSha256",
            "assetSha256", "linkSourceSha256", "linkKnownAt", "manifestSourceSha256",
            "manifestKnownAt", "assetSourceSha256", "assetKnownAt", "assetKind")
    return dict(page, selectedChange=dict(selected_change), repositorySha256=digest(repository),
                deploymentAt=at, status="complete" if records else "empty", count=len(records),
                references=[dict(zip(keys, record)) for record in sorted(records)])


@dataclass(frozen=True)
class ChangeReplacement:
    """A direct successor. The successor link starts at the effective replacement time."""
    previous: Execution
    successor: ChangeDeployment


def query_component_change_replacement(collection, *, deployments_page=None, selected_deployment=None,
                                       replacements=None, replacement_coverage="unknown", **context):
    """Replay the chosen deployment and compare its first explicit successor by the same cutoff."""
    page = query_component_change_deployments(collection, **context)
    if "selectedChange" not in page:
        return page
    gap = dict(origin="synthetic", status="partial", reason="replacement_gap")
    if (json.dumps(deployments_page, sort_keys=True) != json.dumps(page, sort_keys=True)
            or json.dumps(selected_deployment, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return dict(origin="synthetic", **_gap("unverified_deployment"))
    if replacement_coverage != "complete" or not isinstance(replacements, (tuple, list)):
        return gap

    origin = context["change_manifest"].execution
    before = selected_deployment
    repo = context["repository"]
    at, cutoff = page["deploymentAt"], page["knownAt"]
    digest = _call_evidence_digest
    first = successor = None
    conflict = False
    for event in replacements:
        if (not isinstance(event, ChangeReplacement) or not isinstance(event.previous, Execution)
                or not isinstance(event.successor, ChangeDeployment)
                or not isinstance(event.successor.link, Link)
                or not isinstance(event.successor.link.execution, Execution)):
            return gap
        prior, item = event.previous, event.successor
        run = item.link.execution
        if (item.repository != repo or (prior.organization, prior.environment) !=
                (origin.organization, origin.environment)
                or prior not in (x.link.execution for x in context["deployments"] if x.repository == repo)
                or digest(prior.service) != before["serviceSha256"]
                or digest(prior.deployment) != before["deploymentSha256"]
                or digest(prior.build) != before["buildIdentitySha256"]
                or _asset_digest(prior.resource) != before["workloadSha256"]
                or (run.organization, run.environment, run.service) !=
                   (prior.organization, prior.environment, prior.service)):
            continue
        if (not isinstance(run.resource, tuple) or not all(isinstance(x, str) and x.strip()
                for x in (run.deployment, run.build, *run.resource))):
            return gap
        if (repo, prior) not in context["deployment_grants"] or (repo, run) not in context["deployment_grants"]:
            return dict(origin="synthetic", status="restricted")
        start = item.link.valid_from
        if type(start) is not int or start <= at or run.build == prior.build:
            return gap
        if first is None or start < first:
            first, successor, conflict = start, item, False
        elif first == start and item != successor:
            conflict = True
    if first is None:
        return dict(origin="synthetic", status="empty", reason="no_replacement")
    if first > cutoff:
        return dict(gap, reason="late_replacement")
    if conflict:
        return dict(origin="synthetic", status="conflict", reason="ambiguous_replacement")
    result = _deployment_rows(page, origin, repo, [successor], context["deployment_grants"],
                              context["deployment_asset_grants"], page["selectedChange"],
                              first, cutoff, require_change=False)
    if result["status"] == "empty":
        return dict(gap, reason="missing_asset")
    if result["status"] != "complete":
        return result
    retained = any(digest(c) == page["selectedChange"]["changeSha256"] for c in successor.manifest.changes)
    return dict(page, selectedDeployment=dict(before), replacementAt=first,
                changeState="retained" if retained else "excluded", rollbackIntent="unknown",
                incidentResolution="unknown", count=result["count"], references=result["references"])


@dataclass(frozen=True)
class ChangeRequestOutcome:
    execution: Execution
    operation: str
    request: Request
    outcome: str


def query_change_request_outcomes(collection, *, replacement_page=None, operation=None,
                                  outcomes=None, outcome_grants=(), outcome_coverage="unknown", **context):
    """Compare one operation in two half-open link windows, split at the replayed transition.

    Each grant covers an (execution, operation) pair. Request IDs are source-local.
    Complete coverage applies to both windows through the knowledge cutoff.
    """
    page = query_component_change_replacement(collection, **context)
    if "replacementAt" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(replacement_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_replacement"))
    gap = dict(origin="synthetic", status="partial", reason="outcome_gap")
    digest = _call_evidence_digest
    prior = page["selectedDeployment"]
    at, cutoff = page["replacementAt"], page["knownAt"]
    origin = context["change_manifest"].execution
    links = {d.link for d in context["deployments"]
             if d.repository == context["repository"]
             and (d.link.execution.organization, d.link.execution.environment) ==
                 (origin.organization, origin.environment)
             and digest(d.link.execution.service) == prior["serviceSha256"]
             and digest(d.link.execution.deployment) == prior["deploymentSha256"]
             and digest(d.link.execution.build) == prior["buildIdentitySha256"]
             and _asset_digest(d.link.execution.resource) == prior["workloadSha256"]
             and digest(d.link.source) == prior["linkSourceSha256"]
             and d.link.collected_at == prior["linkKnownAt"]
             and d.link.valid_from <= page["deploymentAt"] < d.link.valid_until}
    if len(links) != 1 or not isinstance(operation, str) or not operation.strip():
        return gap
    before = links.pop()
    after = next(e.successor.link for e in context["replacements"]
                 if e.previous == before.execution and e.successor.repository == context["repository"]
                 and e.successor.link.valid_from == at
                 and e.successor.link.execution.organization == origin.organization
                 and e.successor.link.execution.environment == origin.environment
                 and e.successor.link.execution.service == before.execution.service)
    if (not isinstance(outcome_grants, (set, frozenset))
            or any((link.execution, operation) not in outcome_grants for link in (before, after))):
        return dict(origin="synthetic", status="restricted")
    if outcome_coverage != "complete" or not isinstance(outcomes, (tuple, list)):
        return gap
    windows = {"before": (before, min(before.valid_until, at)),
               "after": (after, min(after.valid_until, cutoff + 1))}
    records = {}
    for item in outcomes:
        if not isinstance(item, ChangeRequestOutcome) or not isinstance(item.execution, Execution):
            return gap
        if item.operation != operation or item.execution not in (before.execution, after.execution):
            continue
        side = "before" if item.execution == before.execution else "after"
        link, end = windows[side]
        req = item.request
        if not isinstance(req, Request) or type(req.occurred_at) is not int:
            return gap
        if not link.valid_from <= req.occurred_at < end:
            continue
        if (req.resource != item.execution.resource or type(req.collected_at) is not int
                or req.collected_at < req.occurred_at or item.outcome not in ("success", "failure")
                or not all(isinstance(s, str) and s.strip() for s in (req.source, req.request_id))):
            return gap
        if req.collected_at > cutoff:
            return dict(gap, reason="late_outcome")
        key = digest(req.source), digest(req.request_id)
        value = side, req.occurred_at, req.collected_at, item.outcome
        if records.setdefault(key, value) != value:
            return dict(origin="synthetic", status="conflict", reason="conflicting_outcome")
        if len(records) > 50:
            return dict(gap, reason="outcome_limit")
    result = dict(page, operationSha256=digest(operation), status="complete" if records else "empty")
    for side, (link, end) in windows.items():
        rows = [dict(sourceSha256=s, referenceSha256=r, occurredAt=t, collectedAt=c, outcome=o)
                for (s, r), (which, t, c, o) in sorted(records.items()) if which == side]
        failures = sum(row["outcome"] == "failure" for row in rows)
        result[side] = dict(start=link.valid_from, end=end, success=len(rows)-failures,
                            failure=failures, references=rows)
    return result


@dataclass(frozen=True)
class DownstreamFailure:
    """An observed failed child call in the same time tick as its parent request."""
    parent: ChangeRequestOutcome
    target: Execution
    call: Request


def query_change_failure_downstream(collection, *, outcomes_page=None, selected_failure=None,
                                     failures=None, mappings=None, failure_grants=(),
                                     target_grants=(), asset_permissions=(),
                                     failure_coverage="unknown", **context):
    """Replay one failure. Each mapping binds one observed execution to a single asset slot.

    Parent grants cover call enumeration, target and asset grants cover each binding.
    No temporal inference across ticks or inference of fault causation.
    """
    page = query_change_request_outcomes(collection, **context)
    if "before" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_failure"))
    if json.dumps(page, sort_keys=True) != json.dumps(outcomes_page, sort_keys=True):
        return mismatch
    side = next((s for s in ("before", "after") for row in page[s]["references"]
                 if row["outcome"] == "failure" and
                 json.dumps(row, sort_keys=True) == json.dumps(selected_failure, sort_keys=True)), None)
    if not side:
        return mismatch
    digest = _call_evidence_digest
    at, cutoff = selected_failure["occurredAt"], page["knownAt"]
    deployment = page["selectedDeployment"] if side == "before" else page["references"][0]
    origin = context["change_manifest"].execution
    parent = next(item for item in context["outcomes"]
                  if item.operation == context["operation"] and item.outcome == "failure"
                  and (item.execution.organization, item.execution.environment) ==
                      (origin.organization, origin.environment)
                  and digest(item.execution.service) == deployment["serviceSha256"]
                  and digest(item.execution.deployment) == deployment["deploymentSha256"]
                  and digest(item.execution.build) == deployment["buildIdentitySha256"]
                  and _asset_digest(item.execution.resource) == deployment["workloadSha256"]
                  and item.request.occurred_at == at
                  and digest(item.request.source) == selected_failure["sourceSha256"]
                  and digest(item.request.request_id) == selected_failure["referenceSha256"])
    restricted = dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="downstream_gap")
    if (not all(isinstance(g, (set, frozenset)) for g in
                (failure_grants, target_grants, asset_permissions))
            or (parent.execution, parent.operation) not in failure_grants):
        return restricted
    if (failure_coverage != "complete" or not isinstance(failures, (tuple, list))
            or not isinstance(mappings, (tuple, list))):
        return gap
    records = {}
    conflict = dict(origin="synthetic", status="conflict", reason="ambiguous_mapping")
    for failure in failures:
        if not isinstance(failure, DownstreamFailure):
            return gap
        if failure.parent != parent:
            continue
        run, call = failure.target, failure.call
        if not isinstance(run, Execution) or not isinstance(call, Request):
            return gap
        if (run.organization, run.environment) != (origin.organization, origin.environment):
            continue
        if (type(call.occurred_at) is not int or call.occurred_at != at
                or type(call.collected_at) is not int or call.collected_at < at
                or call.resource != run.resource or not isinstance(run.resource, tuple)
                or not all(isinstance(s, str) and s.strip() for s in
                           (call.source, call.request_id, run.service, run.build, run.deployment, *run.resource))):
            return gap
        if run not in target_grants:
            return restricted
        if call.collected_at > cutoff:
            return dict(gap, reason="late_call")
        matches = []
        for mapping in mappings:
            if not isinstance(mapping, tuple) or len(mapping) != 2:
                return gap
            link, claim = mapping
            if not isinstance(link, Link) or not isinstance(link.execution, Execution):
                return gap
            if link.execution != run:
                continue
            if (not isinstance(claim, AssetClaim) or claim.kind not in ("observed", "declared")
                    or (claim.organization, claim.environment, claim.service, claim.deployment) !=
                       (run.organization, run.environment, run.service, run.deployment)
                    or not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                    or not all(isinstance(s, str) and s.strip() for s in (claim.source, *claim.resource))
                    or any(type(v) is not int or v < 0 for row in mapping
                           for v in (row.valid_from, row.valid_until, row.collected_at))
                    or any(row.valid_from >= row.valid_until for row in mapping)):
                return gap
            if not all(row.valid_from <= at < row.valid_until for row in mapping):
                continue
            if (run.organization, run.environment, claim.resource) not in asset_permissions:
                return restricted
            if max(link.collected_at, claim.collected_at) > cutoff:
                return dict(gap, reason="late_mapping")
            if query_workload([link], run, valid_at=at, known_at=cutoff)["status"] != "match":
                return gap
            if mapping not in matches:
                matches.append(mapping)
        if not matches:
            return dict(gap, reason="missing_mapping")
        if len(matches) > 1:
            return conflict
        link, claim = matches[0]
        key = digest(call.source), digest(call.request_id)
        record = dict(callSourceSha256=key[0], callSha256=key[1], occurredAt=at,
                      collectedAt=call.collected_at, serviceSha256=digest(run.service),
                      buildIdentitySha256=digest(run.build), deploymentSha256=digest(run.deployment),
                      workloadSha256=_asset_digest(run.resource), linkSourceSha256=digest(link.source),
                      linkKnownAt=link.collected_at, assetSha256=_asset_digest(claim.resource),
                      assetSourceSha256=digest(claim.source), assetKnownAt=claim.collected_at,
                      assetKind=claim.kind)
        if records.setdefault(key, record) != record:
            return conflict
        if len(records) > 50:
            return dict(gap, reason="downstream_limit")
    return dict(origin="synthetic", status="complete" if records else "empty",
                selectedFailure=dict(selected_failure), side=side, knownAt=cutoff, causation="unknown",
                operationSha256=page["operationSha256"], count=len(records),
                references=[records[k] for k in sorted(records)])


def _downstream_register(rows, coverage, run, call, cutoff, *, owners):
    """Rows pair an execution with a service assignment or an asset claim."""
    gap = dict(status="partial", reason="contact_gap")
    if coverage != "complete" or not isinstance(rows, (list, tuple)):
        return gap
    digest = _call_evidence_digest
    records = set()
    for pair in rows:
        if not isinstance(pair, tuple) or len(pair) != 2 or not isinstance(pair[0], Execution):
            return gap
        execution, claim = pair
        if execution != run:
            continue
        if not isinstance(claim, AssetClaim if owners else DeploymentTeamClaim):
            return gap
        if (claim.organization, claim.environment, claim.service, claim.deployment) != (
                run.organization, run.environment, run.service, run.deployment):
            return dict(gap, reason="contact_scope_mismatch")
        if owners:
            if (not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                    or not all(isinstance(v, str) and v.strip() for v in claim.resource)
                    or claim.kind not in ("declared", "observed")):
                return gap
            if _asset_digest(claim.resource) != call["assetSha256"]:
                continue
            subject, kind = claim.owner, claim.kind
        else:
            if claim.request_build != run.build:
                return dict(gap, reason="contact_scope_mismatch")
            subject, kind = claim.team, ""
        start, end, seen = claim.valid_from, claim.valid_until, claim.collected_at
        if not all(type(t) is int and t >= 0 for t in (start, end, seen)) or start >= end:
            return gap
        if not start <= call["occurredAt"] < end:
            continue
        if seen > cutoff:
            return dict(gap, reason="late_contact")
        if not all(isinstance(v, str) and v.strip() for v in (subject, claim.source)):
            return gap
        records.add((digest(subject), digest(claim.source), start, end, seen, kind))
        if len(records) > 50:
            return dict(gap, reason="contact_limit")
    status = "conflict" if len({row[0] for row in records}) > 1 else "reported" if records else "empty"
    return dict(status=status, count=len(records), references=[
        dict(sourceSha256=source, validFrom=start, validUntil=end, collectedAt=seen,
             **(dict(ownerSha256=subject, kind=kind) if owners else dict(teamSha256=subject)))
        for subject, source, start, end, seen, kind in sorted(records)])


def query_downstream_contacts(collection, *, downstream_page=None, selected_call=None,
                              contact_execution=None, service_assignments=None, asset_owners=None,
                              service_coverage="unknown", ownership_coverage="unknown",
                              service_permissions=(), ownership_permissions=(), **context):
    """Replay the selected failure before disclosing either authorized register."""
    page = query_change_failure_downstream(collection, **context)
    if "selectedFailure" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_call"))
    if (json.dumps(page, sort_keys=True) != json.dumps(downstream_page, sort_keys=True)
            or json.dumps(selected_call, sort_keys=True) not in
            {json.dumps(row, sort_keys=True) for row in page["references"]}):
        return mismatch
    run = contact_execution
    origin = context["change_manifest"].execution
    digest = _call_evidence_digest
    if (not isinstance(run, Execution)
            or (run.organization, run.environment) != (origin.organization, origin.environment)
            or not isinstance(run.resource, tuple)
            or not all(isinstance(v, str) and v.strip() for v in
                       (run.service, run.build, run.deployment, *run.resource))
            or run not in context["target_grants"]
            or (digest(run.service), digest(run.build), digest(run.deployment), _asset_digest(run.resource))
            != tuple(selected_call[k+"Sha256"] for k in ("service", "buildIdentity", "deployment", "workload"))):
        return dict(origin="synthetic", **_gap("contact_scope_mismatch"))
    if (not isinstance(service_permissions, (set, frozenset)) or run not in service_permissions
            or not isinstance(ownership_permissions, (set, frozenset))
            or (run, selected_call["assetSha256"]) not in ownership_permissions):
        return dict(origin="synthetic", status="restricted")
    teams = _downstream_register(service_assignments, service_coverage, run, selected_call,
                                 page["knownAt"], owners=False)
    owners = _downstream_register(asset_owners, ownership_coverage, run, selected_call,
                                  page["knownAt"], owners=True)
    statuses = {teams["status"], owners["status"]}
    status = next((s for s in ("partial", "conflict") if s in statuses),
                  "empty" if statuses == {"empty"} else "complete")
    pins = {key: page[key] for key in ("origin", "selectedFailure", "side", "knownAt",
                                       "operationSha256", "causation")}
    return dict(**pins, status=status, selectedCall=dict(selected_call), serviceTeams=teams,
                assetOwners=owners, actualOwnership="unknown")


@dataclass(frozen=True)
class AssetUse:
    """Caller-supplied asset incarnation for an execution-bound catalog claim."""
    link: Link
    claim: AssetClaim
    generation: str


def query_downstream_shared_users(collection, *, downstream_contacts_page=None, selected_use=None,
                                  shared_uses=None, shared_coverage="unknown",
                                  shared_grants=(), **context):
    """Enumerate peer mappings at the failed call, never infer propagated failures.

    The native asset identifier alone cannot establish an incarnation. Require an
    explicit generation for the original mapping and grants for that generation.
    """
    contacts = query_downstream_contacts(collection, **context)
    if "selectedCall" not in contacts:
        return contacts
    mismatch = dict(origin="synthetic", **_gap("unverified_shared_selection"))
    gap = dict(origin="synthetic", status="partial", reason="shared_mapping_gap")
    restricted = dict(origin="synthetic", status="restricted")
    if json.dumps(contacts, sort_keys=True) != json.dumps(downstream_contacts_page, sort_keys=True):
        return mismatch
    if not isinstance(selected_use, AssetUse):
        return gap
    call, cutoff = contacts["selectedCall"], contacts["knownAt"]
    at, digest = call["occurredAt"], _call_evidence_digest
    link, asset, generation = selected_use.link, selected_use.claim, selected_use.generation
    target = context["contact_execution"]
    if not isinstance(generation, str) or not generation.strip():
        return gap
    if ((link, asset) not in context["mappings"] or link.execution != target
            or _asset_digest(asset.resource) != call["assetSha256"]
            or digest(asset.source) != call["assetSourceSha256"]
            or digest(link.source) != call["linkSourceSha256"]
            or not all(r.valid_from <= at < r.valid_until for r in (link, asset))):
        return mismatch
    if (not isinstance(shared_grants, (set, frozenset))
            or (target, asset.resource, generation) not in shared_grants):
        return restricted
    if shared_coverage != "complete" or not isinstance(shared_uses, (tuple, list)):
        return gap
    bindings, records = {}, {}
    for use in shared_uses:
        if (not isinstance(use, AssetUse) or not isinstance(use.link, Link)
                or not isinstance(use.link.execution, Execution) or not isinstance(use.claim, AssetClaim)):
            return gap
        other, claim = use.link, use.claim
        run = other.execution
        if (run.organization, run.environment) != (target.organization, target.environment):
            continue
        if (not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                or not isinstance(run.resource, tuple)
                or not all(isinstance(s, str) and s.strip() for s in
                           (run.service, run.build, run.deployment, *run.resource,
                            *claim.resource, use.generation))):
            return gap
        if claim.resource != asset.resource or use.generation != generation or run.service == target.service:
            continue
        if (claim.organization, claim.environment, claim.service, claim.deployment) != (
                run.organization, run.environment, run.service, run.deployment):
            return gap
        if any(any(type(t) is not int or t < 0 for t in (r.valid_from, r.valid_until, r.collected_at))
               or r.valid_from >= r.valid_until for r in (other, claim)):
            return gap
        if not all(r.valid_from <= at < r.valid_until for r in (other, claim)):
            continue
        if (run, asset.resource, generation) not in shared_grants:
            return restricted
        if max(other.collected_at, claim.collected_at) > cutoff:
            return dict(gap, reason="late_shared_mapping")
        if (not isinstance(claim.source, str) or not claim.source.strip()
                or claim.kind not in ("declared", "observed")
                or query_workload([other], run, valid_at=at, known_at=cutoff)["status"] != "match"):
            return gap
        key = run.service, run.deployment, run.resource
        if bindings.setdefault(key, run.build) != run.build:
            return dict(origin="synthetic", status="conflict", reason="ambiguous_shared_build")
        row = dict(serviceSha256=digest(run.service), buildIdentitySha256=digest(run.build),
                   deploymentSha256=digest(run.deployment), workloadSha256=_asset_digest(run.resource),
                   linkSourceSha256=digest(other.source), linkKnownAt=other.collected_at,
                   assetSourceSha256=digest(claim.source), assetKnownAt=claim.collected_at,
                   assetKind=claim.kind, validFrom=max(other.valid_from, claim.valid_from),
                   validUntil=min(other.valid_until, claim.valid_until))
        records[json.dumps(row, sort_keys=True)] = row
        if len(records) > 50:
            return dict(gap, reason="shared_limit")
    pins = {k: contacts[k] for k in ("origin", "selectedFailure", "selectedCall", "side",
                                     "knownAt", "operationSha256", "causation")}
    return dict(**pins, status="complete" if records else "empty", propagation="unknown",
                generationSha256=digest(generation), count=len(records),
                references=[records[k] for k in sorted(records)])


def query_shared_user_outcomes(collection, *, shared_page=None, selected_peer=None, peer_run=None,
                               peer_outcomes=None, peer_outcome_coverage="unknown", peer_grants=(), **context):
    """Count all authorized operations on a replayed peer at the failed call's time tick.

    A peer grant covers the execution, shared asset and incarnation. Source-local
    request IDs identify replays. Concurrent failures do not establish propagation.
    """
    page = query_downstream_shared_users(collection, **context)
    if "generationSha256" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_peer"))
    if (json.dumps(page, sort_keys=True) != json.dumps(shared_page, sort_keys=True)
            or not isinstance(peer_run, Execution)):
        return mismatch
    row = next((r for r in page["references"]
                if json.dumps(r, sort_keys=True) == json.dumps(selected_peer, sort_keys=True)), None)
    use = context["selected_use"]
    target = use.link.execution
    digest = _call_evidence_digest
    if (row is None or (peer_run.organization, peer_run.environment) != (target.organization, target.environment)
            or not isinstance(peer_run.resource, tuple)
            or not all(isinstance(v, str) and v.strip() for v in
                       (peer_run.service, peer_run.build, peer_run.deployment, *peer_run.resource))
            or (digest(peer_run.service), digest(peer_run.build), digest(peer_run.deployment),
                _asset_digest(peer_run.resource)) != tuple(row[k+"Sha256"] for k in
                                                          ("service", "buildIdentity", "deployment", "workload"))):
        return mismatch
    if (not isinstance(peer_grants, (set, frozenset))
            or (peer_run, use.claim.resource, use.generation) not in peer_grants):
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="peer_outcome_gap")
    if peer_outcome_coverage != "complete" or not isinstance(peer_outcomes, (tuple, list)):
        return gap
    at = page["selectedCall"]["occurredAt"]
    records, duplicates = {}, 0
    for item in peer_outcomes:
        if not isinstance(item, ChangeRequestOutcome) or not isinstance(item.execution, Execution):
            return gap
        if item.execution != peer_run:
            continue
        req = item.request
        if not isinstance(req, Request) or type(req.occurred_at) is not int:
            return gap
        if req.occurred_at != at or not row["validFrom"] <= req.occurred_at < row["validUntil"]:
            continue
        if (req.resource != peer_run.resource or type(req.collected_at) is not int
                or req.collected_at < at or item.outcome not in ("success", "failure")
                or not all(isinstance(s, str) and s.strip() for s in (item.operation, req.source, req.request_id))):
            return gap
        if req.collected_at > page["knownAt"]:
            return dict(gap, reason="late_peer_outcome")
        key = digest(req.source), digest(req.request_id)
        value = digest(item.operation), req.collected_at, item.outcome
        if key in records:
            if records[key] != value:
                return dict(origin="synthetic", status="conflict", reason="conflicting_peer_outcome")
            duplicates += 1
        records[key] = value
        if len(records) > 50:
            return dict(gap, reason="peer_outcome_limit")
    rows = [dict(sourceSha256=s, referenceSha256=r, operationSha256=op, occurredAt=at,
                 collectedAt=c, outcome=o) for (s, r), (op, c, o) in sorted(records.items())]
    failures = sum(r["outcome"] == "failure" for r in rows)
    return dict(page, selectedPeer=row, status="complete" if rows else "empty", count=len(rows),
                success=len(rows)-failures, failure=failures, duplicates=duplicates, references=rows)


@dataclass(frozen=True)
class SharedAssetEvent(SyntheticAssetEvent):
    """Synthetic event scoped to an explicit asset incarnation."""
    generation: str


def query_shared_failure_events(collection, *, peer_outcomes_page=None, selected_peer_failure=None,
                                shared_events=None, shared_event_grants=None,
                                shared_event_coverage="unknown", **context):
    """Return time overlaps only, after replaying the peer and checking fresh event access."""
    page = query_shared_user_outcomes(collection, **context)
    if "selectedPeer" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_peer_failure"))
    if json.dumps(page, sort_keys=True) != json.dumps(peer_outcomes_page, sort_keys=True):
        return mismatch
    failure = next((r for r in page["references"] if r["outcome"] == "failure"
                    and json.dumps(r, sort_keys=True) == json.dumps(selected_peer_failure, sort_keys=True)), None)
    if failure is None:
        return mismatch
    run, use = context["peer_run"], context["selected_use"]
    scope = run, use.claim.resource, use.generation
    grants = shared_event_grants.get(scope) if isinstance(shared_event_grants, dict) else None
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(grants, (set, frozenset)) or not grants:
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="shared_event_gap")
    if shared_event_coverage != "complete" or not isinstance(shared_events, (list, tuple)):
        return gap
    records = {}
    at = failure["occurredAt"]  # Replay already checked both mapping intervals at this tick.
    for event in shared_events:
        if not isinstance(event, SharedAssetEvent) or not isinstance(event.execution, Execution):
            return gap
        if event.execution != run:
            continue
        if (not isinstance(event.asset, tuple) or len(event.asset) != 3
                or not all(isinstance(v, str) and v.strip() for v in (*event.asset, event.generation))):
            return gap
        if event.asset != use.claim.resource or event.generation != use.generation:
            continue
        times = event.valid_from, event.valid_until, event.known_at
        if (any(type(t) is not int or t < 0 for t in times) or event.valid_from >= event.valid_until
                or event.known_at < event.valid_from):
            return gap
        if not event.valid_from <= at < event.valid_until:
            continue
        key = event.source, event.reference
        if not all(isinstance(s, str) and s.strip() for s in key):
            return gap
        if key not in grants:
            return restricted
        if event.known_at > page["knownAt"]:
            return dict(gap, reason="late_shared_event")
        if records.setdefault(key, times) != times:
            return dict(origin="synthetic", status="conflict", reason="conflicting_shared_event")
        if len(records) > 50:
            return dict(gap, reason="shared_event_limit")
    pins = {k: page[k] for k in ("origin", "selectedFailure", "selectedCall", "selectedPeer",
                                 "generationSha256", "side", "knownAt", "operationSha256",
                                 "causation", "propagation")}
    digest = _call_evidence_digest
    return dict(**pins, selectedPeerFailure=failure, status="complete" if records else "empty",
                count=len(records), references=[
                    dict(sourceSha256=digest(source), referenceSha256=digest(ref),
                         validFrom=start, validUntil=end, knownAt=known)
                    for (source, ref), (start, end, known) in sorted(records.items())])


@dataclass(frozen=True)
class AssetTeamPeriod:
    """Asset ownership survives a deployment ending, but not a generation change."""
    organization: str
    environment: str
    asset: tuple
    generation: str
    team: str
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


def _asset_team_at(periods, at, cutoff):
    records = set()
    for period in periods:
        if not period.valid_from <= at < period.valid_until:
            continue
        if period.collected_at > cutoff:
            return dict(status="partial", reason="late_asset_team", at=at)
        records.add((period.team, period.source, period.valid_from, period.valid_until, period.collected_at))
        if len(records) > 50:
            return dict(status="partial", reason="asset_team_limit", at=at)
    if not records:
        return dict(status="partial", reason="missing_asset_team", at=at)
    teams = {r[0] for r in records}
    if len(teams) != 1:
        return dict(status="conflict", reason="conflicting_asset_team", at=at)
    return dict(status="reported", at=at, teamSha256=_call_evidence_digest(teams.pop()),
                references=[dict(sourceSha256=_call_evidence_digest(source), validFrom=start,
                                 validUntil=end, collectedAt=seen)
                            for _, source, start, end, seen in sorted(records)])


def query_shared_event_owner_change(collection, *, shared_events_page=None, selected_shared_event=None,
                                    team_history=None, team_history_grants=(),
                                    team_history_coverage="unknown", **context):
    """Compare reported asset teams at the failure and investigation ticks."""
    page = query_shared_failure_events(collection, **context)
    if "selectedPeerFailure" not in page:
        return page
    event = next((r for r in page["references"]
                  if json.dumps(r, sort_keys=True) == json.dumps(selected_shared_event, sort_keys=True)), None)
    if event is None or json.dumps(page, sort_keys=True) != json.dumps(shared_events_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_shared_event"))
    run, use = context["peer_run"], context["selected_use"]
    if (not isinstance(team_history_grants, (set, frozenset))
            or (run, use.claim.resource, use.generation) not in team_history_grants):
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="asset_team_gap")
    if team_history_coverage != "complete" or not isinstance(team_history, (tuple, list)):
        return gap
    periods = []
    for p in team_history:
        if not isinstance(p, AssetTeamPeriod):
            return gap
        if (p.organization, p.environment, p.asset, p.generation) != (
                run.organization, run.environment, use.claim.resource, use.generation):
            continue
        if (not all(isinstance(v, str) and v.strip() for v in (p.team, p.source))
                or any(type(t) is not int or t < 0 for t in (p.valid_from, p.valid_until, p.collected_at))
                or p.valid_until <= p.valid_from):
            return gap
        periods.append(p)
    cutoff = page["knownAt"]
    before = _asset_team_at(periods, page["selectedPeerFailure"]["occurredAt"], cutoff)
    now = _asset_team_at(periods, cutoff, cutoff)
    states = {before["status"], now["status"]}
    status = next((s for s in ("conflict", "partial") if s in states), "complete")
    pins = {k: v for k, v in page.items() if k not in ("status", "count", "references")}
    return dict(**pins, selectedEvent=event, status=status, atFailure=before, atInvestigation=now,
                changed=before["teamSha256"] != now["teamSha256"] if status == "complete" else None)


def query_shared_event_service_handoff(collection, *, owner_change_page=None, service_uses=None,
                                       service_history_coverage="unknown", service_grants=(), **context):
    """Compare one replayed failure binding with the service's authorized current bindings.

    A deployment has one immutable build. Multiple current assets for one deployment
    do not identify a unique destination. Missing history never proves removal.
    """
    page = query_shared_event_owner_change(collection, **context)
    if "selectedEvent" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(owner_change_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_owner_selection"))
    peer, original = context["peer_run"], context["selected_use"]
    scope = peer.organization, peer.environment, peer.service
    restricted = dict(origin="synthetic", status="restricted")
    if (not isinstance(service_grants, (set, frozenset))
            or (peer, original.claim.resource, original.generation) not in service_grants):
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="service_history_gap")
    if page["selectedPeer"]["assetKind"] != "observed":
        return dict(gap, reason="unobserved_asset", assetKind=page["selectedPeer"]["assetKind"])
    if service_history_coverage != "complete" or not isinstance(service_uses, (list, tuple)):
        return gap
    at, digest = page["knownAt"], _call_evidence_digest
    builds, generations, records = {peer.deployment: peer.build}, {}, {}
    conflict = dict(origin="synthetic", status="conflict", reason="conflicting_service_history")
    for use in service_uses:
        if (not isinstance(use, AssetUse) or not isinstance(use.link, Link)
                or not isinstance(use.link.execution, Execution) or not isinstance(use.claim, AssetClaim)):
            return gap
        link, claim, run = use.link, use.claim, use.link.execution
        if (run.organization, run.environment, run.service) != scope:
            continue
        if ((claim.organization, claim.environment, claim.service, claim.deployment) != (*scope, run.deployment)
                or any(any(type(t) is not int or t < 0 for t in (r.valid_from, r.valid_until, r.collected_at))
                       or r.valid_from >= r.valid_until for r in (link, claim))):
            return gap
        if not all(r.valid_from <= at < r.valid_until for r in (link, claim)):
            continue
        if (not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                or not isinstance(run.resource, tuple) or claim.kind not in ("declared", "observed")
                or not all(isinstance(s, str) and s.strip() for s in
                           (*claim.resource, *run.resource, run.build, run.deployment, use.generation, claim.source))):
            return gap
        if (run, claim.resource, use.generation) not in service_grants:
            return restricted
        if claim.kind == "declared":
            return dict(gap, reason="unobserved_asset", assetKind=claim.kind)
        if max(link.collected_at, claim.collected_at) > at:
            return dict(gap, reason="late_service_history")
        if query_workload([link], run, valid_at=at, known_at=at)["status"] != "match":
            return gap
        if (builds.setdefault(run.deployment, run.build) != run.build
                or generations.setdefault(claim.resource, use.generation) != use.generation):
            return conflict
        row = dict(assetKind=claim.kind, deploymentSha256=digest(run.deployment), buildIdentitySha256=digest(run.build),
                   workloadSha256=_asset_digest(run.resource), assetSha256=_asset_digest(claim.resource),
                   generationSha256=digest(use.generation), linkSourceSha256=digest(link.source),
                   assetSourceSha256=digest(claim.source), linkKnownAt=link.collected_at,
                   assetKnownAt=claim.collected_at, validFrom=max(link.valid_from, claim.valid_from),
                   validUntil=min(link.valid_until, claim.valid_until))
        records[json.dumps(row, sort_keys=True)] = row
        if len(records) > 50:
            return dict(gap, reason="service_history_limit")
    if not records:
        return gap
    if len({r["deploymentSha256"] for r in records.values()}) > 1:
        change = "concurrent"
    elif len(generations) > 1:
        return dict(gap, reason="ambiguous_destination")
    elif original.claim.resource not in generations:
        change = "moved"
    elif generations[original.claim.resource] != original.generation:
        change = "replaced"
    else:
        change = "retained"
    return dict(origin="synthetic", status="complete", change=change, serviceTeam="unknown",
                selectedEvent=page["selectedEvent"], selectedPeerFailure=page["selectedPeerFailure"],
                atFailure=dict(page["selectedPeer"], assetSha256=_asset_digest(original.claim.resource),
                               generationSha256=page["generationSha256"]),
                knownAt=at, atInvestigation=[records[k] for k in sorted(records)])


@dataclass(frozen=True)
class ServiceOutcome(ChangeRequestOutcome):
    asset: tuple
    generation: str


def query_shared_service_recurrence(collection, *, handoff_page=None, followups=None,
                                    followup_coverage="unknown", followup_grants=(), **context):
    """Replay the selected failure and count later observations on current bindings only.

    Complete coverage applies to the selected operation on each authorized binding
    through knownAt. A source-local request is counted once across all deployments.
    """
    page = query_shared_event_service_handoff(collection, **context)
    if "atInvestigation" not in page or page["status"] != "complete":
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(handoff_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_service_handoff"))
    failure, cutoff = page["selectedPeerFailure"], page["knownAt"]
    digest = _call_evidence_digest
    restricted = dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="followup_gap")
    conflict = dict(origin="synthetic", status="conflict", reason="conflicting_followup")
    peer = context["peer_run"]
    destinations, windows = {}, {}
    for use in context["service_uses"]:
        run = use.link.execution
        if (run.organization, run.environment, run.service) != (peer.organization, peer.environment, peer.service):
            continue
        if not all(r.valid_from <= cutoff < r.valid_until for r in (use.claim, use.link)):
            continue
        key = run, use.claim.resource, use.generation
        if not isinstance(followup_grants, (set, frozenset)) or key not in followup_grants:
            return restricted
        start = max(use.claim.valid_from, use.link.valid_from)
        windows[key] = min(windows.get(key, start), start)
        destinations[run.deployment] = dict(deploymentSha256=digest(run.deployment),
                                            buildIdentitySha256=digest(run.build),
                                            successes=0, failures=0, references=[])
    if followup_coverage != "complete" or not isinstance(followups, (tuple, list)):
        return gap
    seen = {}
    for item in followups:
        if not isinstance(item, ServiceOutcome) or not isinstance(item.execution, Execution):
            return gap
        run, req = item.execution, item.request
        if (run.organization, run.environment, run.service) != (peer.organization, peer.environment, peer.service):
            continue
        if not all(isinstance(s, str) and s.strip() for s in (item.operation, run.deployment)):
            return gap
        if digest(item.operation) != failure["operationSha256"] or run.deployment not in destinations:
            continue
        if not isinstance(req, Request) or type(req.occurred_at) is not int or req.occurred_at < 0:
            return gap
        if not failure["occurredAt"] < req.occurred_at <= cutoff:
            continue
        if (not isinstance(item.asset, tuple) or len(item.asset) != 3 or not isinstance(run.resource, tuple)
                or not all(isinstance(s, str) and s.strip() for s in
                           (*item.asset, *run.resource, run.build, item.generation, req.source, req.request_id))
                or type(req.collected_at) is not int or req.collected_at < req.occurred_at
                or item.outcome not in ("success", "failure")):
            return gap
        key = run, item.asset, item.generation
        if req.resource != run.resource or key not in windows:
            return dict(gap, reason="unmatched_followup_binding")
        if req.occurred_at < windows[key]:
            continue
        if req.collected_at > cutoff:
            return dict(gap, reason="late_followup")
        source, ref = digest(req.source), digest(req.request_id)
        if (source, ref) == (failure["sourceSha256"], failure["referenceSha256"]):
            return conflict
        if (source, ref) in seen:
            if seen[source, ref] != item:
                return conflict
            continue
        if len(seen) >= 50:
            return dict(gap, reason="followup_limit")
        seen[source, ref] = item
        row = destinations[run.deployment]
        row["failures" if item.outcome == "failure" else "successes"] += 1
        row["references"].append(dict(sourceSha256=source, referenceSha256=ref, outcome=item.outcome,
                                      occurredAt=req.occurred_at, collectedAt=req.collected_at,
                                      workloadSha256=_asset_digest(run.resource),
                                      assetSha256=_asset_digest(item.asset), generationSha256=digest(item.generation)))
    rows = sorted(destinations.values(), key=lambda r: r["deploymentSha256"])
    for row in rows:
        row["references"].sort(key=lambda r: (r["occurredAt"], r["sourceSha256"], r["referenceSha256"]))
    return dict(origin="synthetic", status="complete" if seen else "empty", causation="unknown",
                selectedPeerFailure=failure, selectedEvent=page["selectedEvent"], knownAt=cutoff,
                deployments=rows)


@dataclass(frozen=True)
class DependencyCall:
    """A direct child of a specific failed request, regardless of child outcome."""
    parent: ChangeRequestOutcome
    target: Execution
    call: Request


def query_recurrence_dependency_change(collection, *, recurrence_page=None, selected_recurrence=None,
                                       direct_calls=None, dependency_uses=None, dependency_coverage="unknown",
                                       parent_grants=(), dependency_grants=(), **context):
    """Compare authorized same-tick direct calls by service, preserving each binding and source."""
    page = query_shared_service_recurrence(collection, **context)
    if "deployments" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_recurrence"))
    destination = next((row for row in page["deployments"] for r in row["references"]
                        if r["outcome"] == "failure" and
                        json.dumps(r, sort_keys=True) == json.dumps(selected_recurrence, sort_keys=True)), None)
    if destination is None or json.dumps(page, sort_keys=True) != json.dumps(recurrence_page, sort_keys=True):
        return mismatch
    digest = _call_evidence_digest
    original, cutoff = page["selectedPeerFailure"], page["knownAt"]
    peer = context["peer_run"]

    def selected(item, selection):
        run, req = item.execution, item.request
        if selection is original:
            if run != peer:
                return False
        elif ((run.organization, run.environment, run.service) != (peer.organization, peer.environment, peer.service)
              or digest(run.deployment) != destination["deploymentSha256"]
              or digest(item.operation) != original["operationSha256"]):
            return False
        if (not isinstance(req, Request) or req.occurred_at != selection["occurredAt"]
                or item.outcome != "failure" or req.collected_at != selection["collectedAt"]
                or digest(item.operation) != original["operationSha256"]
                or digest(req.source) != selection["sourceSha256"]
                or digest(req.request_id) != selection["referenceSha256"]):
            return False
        return selection is original or (
            digest(run.build) == destination["buildIdentitySha256"]
            and _asset_digest(run.resource) == selection["workloadSha256"]
            and _asset_digest(item.asset) == selection["assetSha256"]
            and digest(item.generation) == selection["generationSha256"])

    parents = [next((item for item in items if selected(item, selection)), None)
               for items, selection in ((context["peer_outcomes"], original),
                                        (context["followups"], selected_recurrence))]
    if None in parents:
        return mismatch
    restricted = dict(origin="synthetic", status="restricted")
    if (not isinstance(parent_grants, (set, frozenset)) or not isinstance(dependency_grants, (set, frozenset))
            or not all(p in parent_grants for p in parents)):
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="dependency_gap")
    conflict = dict(origin="synthetic", status="conflict", reason="ambiguous_dependency")
    if (dependency_coverage != "complete" or not isinstance(direct_calls, (list, tuple))
            or not isinstance(dependency_uses, (list, tuple))):
        return gap
    services, seen = {}, {}
    for edge in direct_calls:
        if not isinstance(edge, DependencyCall):
            return gap
        if edge.parent not in parents:
            continue
        run, call = edge.target, edge.call
        if not isinstance(run, Execution) or not isinstance(call, Request):
            return gap
        if (run.organization, run.environment) != (peer.organization, peer.environment):
            continue
        at = edge.parent.request.occurred_at
        if (type(call.occurred_at) is not int or call.occurred_at != at or call.resource != run.resource
                or type(call.collected_at) is not int or call.collected_at < at or not isinstance(run.resource, tuple)
                or not all(isinstance(s, str) and s.strip() for s in
                           (call.source, call.request_id, run.service, run.build, run.deployment, *run.resource))):
            return gap
        if call.collected_at > cutoff:
            return dict(gap, reason="late_dependency_call")
        matches = []
        for use in dependency_uses:
            if not isinstance(use, AssetUse) or not isinstance(use.link, Link):
                return gap
            link, claim = use.link, use.claim
            if link.execution != run:
                continue
            if (not isinstance(claim, AssetClaim) or
                    (claim.organization, claim.environment, claim.service, claim.deployment) !=
                    (run.organization, run.environment, run.service, run.deployment)
                    or any(type(t) is not int or t < 0 for x in (link, claim)
                           for t in (x.valid_from, x.valid_until, x.collected_at))
                    or any(x.valid_from >= x.valid_until for x in (link, claim))):
                return gap
            if not all(x.valid_from <= at < x.valid_until for x in (link, claim)):
                continue
            if (not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                    or not all(isinstance(s, str) and s.strip() for s in
                               (use.generation, claim.source, *claim.resource))):
                return gap
            if (run, claim.resource, use.generation) not in dependency_grants:
                return restricted
            if max(link.collected_at, claim.collected_at) > cutoff:
                return dict(gap, reason="late_dependency_mapping")
            if (link.kind != "observed" or claim.kind != "observed"
                    or query_workload([link], run, valid_at=at, known_at=cutoff)["status"] != "match"):
                return gap
            if use not in matches:
                matches.append(use)
        if not matches:
            return dict(gap, reason="missing_dependency_mapping")
        if len(matches) != 1:
            return conflict
        use, = matches
        key = digest(call.source), digest(call.request_id)
        if key in seen:
            if seen[key] != edge:
                return conflict
            continue
        if len(seen) >= 50:
            return dict(gap, reason="dependency_limit")
        seen[key] = edge
        group = services.setdefault(digest(run.service), dict(before=[], after=[]))
        group["before" if edge.parent == parents[0] else "after"].append(dict(
            callSourceSha256=key[0], callSha256=key[1], occurredAt=at, collectedAt=call.collected_at,
            deploymentSha256=digest(run.deployment), buildIdentitySha256=digest(run.build),
            workloadSha256=_asset_digest(run.resource), assetSha256=_asset_digest(use.claim.resource),
            generationSha256=digest(use.generation), linkSourceSha256=digest(use.link.source),
            assetSourceSha256=digest(use.claim.source)))
    rows = []
    for service, group in sorted(services.items()):
        for calls in group.values():
            calls.sort(key=lambda r: (r["callSourceSha256"], r["callSha256"]))
        before, after = group["before"], group["after"]
        row = dict(serviceSha256=service, **group,
                   observation="both" if before and after else "before_only" if before else "after_only")
        if before and after:
            fields = ("deployment", "buildIdentity", "workload", "asset", "generation")
            row["changed"] = [f for f in fields if {r[f+"Sha256"] for r in before} !=
                              {r[f+"Sha256"] for r in after}]
            row["bindingsChanged"] = ({tuple(r[f+"Sha256"] for f in fields) for r in before} !=
                                      {tuple(r[f+"Sha256"] for f in fields) for r in after})
        rows.append(row)
    return dict(origin="synthetic", status="complete" if rows else "empty", causation="unknown",
                selectedPeerFailure=original, selectedRecurrence=selected_recurrence, knownAt=cutoff,
                services=rows)


@dataclass(frozen=True)
class DependencyInventory:
    """Synthetic inventory of (qualified package namespace, name, version) triples."""
    execution: Execution
    source: str
    known_at: int
    components: tuple
    complete: bool


def query_dependency_component_delta(collection, *, dependency_page=None, service_sha256=None,
                                     before_call=None, after_call=None, inventories=None,
                                     inventory_grants=(), **context):
    """Replay two authorized calls before comparing complete, build-bound package sets."""
    page = query_recurrence_dependency_change(collection, **context)
    if "services" not in page:
        return page
    mismatch = dict(origin="synthetic", **_gap("unverified_dependency_pair"))
    group = next((row for row in page["services"] if row["observation"] == "both"
                  and row["serviceSha256"] == service_sha256), None)

    def canonical(value):
        return json.dumps(value, sort_keys=True)

    if group is None or canonical(page) != canonical(dependency_page):
        return mismatch
    peer = context["peer_run"]
    digest = _call_evidence_digest
    runs = {}
    for side, call in (("before", before_call), ("after", after_call)):
        if canonical(call) not in map(canonical, group[side]):
            return mismatch
        matches = {run for edge in context["direct_calls"] for run in (edge.target,)
                   if isinstance(run, Execution) and isinstance(edge.call, Request)
                   and edge.parent in context["parent_grants"]
                   and (run.organization, run.environment) == (peer.organization, peer.environment)
                   and digest(run.service) == service_sha256
                   and digest(run.deployment) == call["deploymentSha256"]
                   and digest(run.build) == call["buildIdentitySha256"]
                   and _asset_digest(run.resource) == call["workloadSha256"]
                   and digest(edge.call.source) == call["callSourceSha256"]
                   and digest(edge.call.request_id) == call["callSha256"]}
        if len(matches) != 1:
            return mismatch
        runs[side], = matches
    result = _inventory_sets(runs, inventories, inventory_grants, page["knownAt"])
    if "status" in result:
        return result
    packages, provenance = result["packages"], result["provenance"]
    rows = []
    for key in sorted(packages["before"].keys() | packages["after"].keys()):
        before, after = (sorted(packages[side].get(key, ())) for side in ("before", "after"))
        change = ("added" if not before else "removed" if not after else
                  "unchanged" if before == after else "version_changed")
        rows.append(dict(namespaceSha256=key[0], nameSha256=key[1], change=change,
                         beforeVersionsSha256=before, afterVersionsSha256=after))
    return dict(origin="synthetic", status="complete" if rows else "empty", causation="unknown",
                execution="unknown", knownAt=page["knownAt"], serviceSha256=service_sha256,
                selectedPeerFailure=page["selectedPeerFailure"], selectedRecurrence=page["selectedRecurrence"],
                beforeCall=before_call, afterCall=after_call, inventories=provenance, components=rows)


@dataclass(frozen=True)
class DependencyDeclarations:
    """One complete synthetic graph. None is the build root, other nodes are inventory triples."""
    inventory: DependencyInventory
    source: str
    known_at: int
    edges: tuple
    complete: bool


def query_dependency_component_paths(collection, *, delta_page=None, selected_dependency_component=None,
                                     declarations=None, declaration_grants=(), **context):
    """Enumerate bounded simple declaration paths, without inferring runtime use."""
    selected_component = selected_dependency_component
    delta = query_dependency_component_delta(collection, **context)
    if "components" not in delta:
        return delta
    if (not isinstance(selected_component, dict) or selected_component.get("change") != "version_changed"
            or selected_component not in delta["components"]
            or json.dumps(delta, sort_keys=True) != json.dumps(delta_page, sort_keys=True)):
        return dict(origin="synthetic", **_gap("unverified_component"))
    gap = dict(origin="synthetic", status="partial", reason="declaration_gap")
    if not isinstance(declarations, (list, tuple)) or len(declarations) > 50:
        return gap
    digest = _call_evidence_digest
    peer = context["peer_run"]
    sides = {}
    for side in ("before", "after"):
        call = delta[side+"Call"]
        inventories = [item for item in context["inventories"] if
                       (item.execution.organization, item.execution.environment) == (peer.organization, peer.environment)
                       and digest(item.execution.service) == delta["serviceSha256"]
                       and digest(item.execution.build) == call["buildIdentitySha256"]
                       and digest(item.execution.deployment) == call["deploymentSha256"]
                       and _asset_digest(item.execution.resource) == call["workloadSha256"]]
        if (not isinstance(declaration_grants, (set, frozenset)) or not inventories
                or inventories[0].execution not in declaration_grants):
            return dict(origin="synthetic", status="restricted")
        graph, sources = None, set()
        for entry in declarations:
            if not isinstance(entry, DependencyDeclarations):
                return gap
            if entry.inventory not in inventories:
                continue
            if (entry.complete is not True or not isinstance(entry.source, str) or not entry.source.strip()
                    or type(entry.known_at) is not int or entry.known_at < 0
                    or not isinstance(entry.edges, tuple) or len(entry.edges) > 100):
                return gap
            if entry.known_at > delta["knownAt"]:
                return dict(gap, reason="late_declarations")
            edges = set()
            for edge in entry.edges:
                if (not isinstance(edge, tuple) or len(edge) != 2
                        or edge[0] is not None and edge[0] not in entry.inventory.components
                        or edge[1] not in entry.inventory.components):
                    return gap
                edges.add(edge)
            if graph is not None and graph != edges:
                return dict(origin="synthetic", status="conflict", reason="conflicting_declarations")
            graph = edges
            sources.add((digest(entry.source), entry.known_at))
        if graph is None:
            return dict(gap, reason="missing_declarations")
        children = {}
        for parent, child in graph:
            children.setdefault(parent, []).append(child)
        stack = [(None, ())]
        visited, paths, versions, cycle = 0, [], set(), False
        while stack:
            node, path = stack.pop()
            for child in sorted(children.get(node, ())):
                visited += 1
                if visited > 256:
                    return dict(gap, reason="path_limit")
                if child in path:
                    cycle = True
                    continue
                chain = path + (child,)
                stack.append((child, chain))
                if (digest(child[0]), digest(child[1])) != (selected_component["namespaceSha256"],
                                                           selected_component["nameSha256"]):
                    continue
                versions.add(digest(child[2]))
                paths.append(dict(kind="direct" if len(chain) == 1 else "transitive", nodes=[
                    dict(namespaceSha256=digest(ns), nameSha256=digest(name), versionSha256=digest(version))
                    for ns, name, version in chain]))
                if len(paths) > 50:
                    return dict(gap, reason="path_limit")
        if versions != set(selected_component[side+"VersionsSha256"]):
            return dict(gap, reason="unresolved_path")
        sides[side] = dict(call=call, paths=paths, cycleDetected=cycle, inventories=delta["inventories"][side],
                           declarations=[dict(sourceSha256=s, knownAt=t) for s, t in sorted(sources)])
    return dict(origin="synthetic", status="complete", execution="unknown", causation="unknown",
                selectedComponent=selected_component, serviceSha256=delta["serviceSha256"],
                selectedPeerFailure=delta["selectedPeerFailure"], selectedRecurrence=delta["selectedRecurrence"],
                knownAt=delta["knownAt"], **sides)


def query_dependency_root_changes(collection, *, paths_page=None, **context):
    """Compare first-hop version pairs only after replaying both authorized graphs."""
    page = query_dependency_component_paths(collection, **context)
    if "before" not in page or "after" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(paths_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_paths"))

    # Preserve each root-to-target pairing. Separate version sets lose this relation.
    roots, sides = {}, {}
    for side in ("before", "after"):
        graph = page[side]
        sides[side] = {key: value for key, value in graph.items() if key != "paths"}
        counts = {}
        for path in graph["paths"]:
            root, target = path["nodes"][0], path["nodes"][-1]
            identity = root["namespaceSha256"], root["nameSha256"]
            pair = (root["versionSha256"], target["versionSha256"], path["kind"])
            pairs = counts.setdefault(identity, {})
            pairs[pair] = pairs.get(pair, 0) + 1
        for identity, pairs in counts.items():
            row = roots.setdefault(identity, dict(namespaceSha256=identity[0], nameSha256=identity[1],
                                                  before=[], after=[]))
            row[side] = [dict(rootVersionSha256=root, reachedVersionSha256=target, kind=kind, pathCount=count)
                         for (root, target, kind), count in sorted(pairs.items())]
    for row in roots.values():
        row["observation"] = ("after_only" if not row["before"] else
                              "before_only" if not row["after"] else "both")
        if row["observation"] == "both":
            row["changed"] = row["before"] != row["after"]
    return dict(page, **sides, roots=[roots[key] for key in sorted(roots)])


def query_dependency_edge_changes(collection, *, roots_page=None, selected_dependency_root=None,
                                  paths_page=None, **context):
    """Count simple paths containing each directed package pair under a verified root."""
    page = query_dependency_root_changes(collection, paths_page=paths_page, **context)
    if "roots" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(roots_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_roots"))
    root = next((row for row in page["roots"] if json.dumps(row, sort_keys=True)
                 == json.dumps(selected_dependency_root, sort_keys=True)), None)
    if root is None:
        return dict(origin="synthetic", **_gap("unverified_root"))

    def identity(node):
        return node["namespaceSha256"], node["nameSha256"]

    def package(node):
        return identity(node) + (node["versionSha256"],)

    pairs = {}
    for side in ("before", "after"):
        for path in paths_page[side]["paths"]:
            nodes = path["nodes"]
            if identity(nodes[0]) != identity(root):
                continue
            # A direct declaration has no adjacent package pair. Its count remains on the root.
            for parent, child in zip(nodes, nodes[1:]):
                key = package(parent), package(child)
                row = pairs.setdefault(key, dict(parent=parent, child=child, before=0, after=0))
                row[side] += 1
    for row in pairs.values():
        row["observation"] = ("after_only" if not row["before"] else
                              "before_only" if not row["after"] else "both")
    del page["roots"]
    return dict(page, selectedRoot=root, edges=[pairs[key] for key in sorted(pairs)])


def query_dependency_edge_impact(collection, *, edges_page=None, selected_dependency_edge=None,
                                 paths_page=None, **context):
    """Remove one directed pair from the verified simple paths across *all* roots.

    Selection is scoped to a root, but another root may share the same segment.
    Counts apply only to declared paths to each version, never to runtime use.
    """
    page = query_dependency_edge_changes(collection, paths_page=paths_page, **context)
    if "edges" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(edges_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_edges"))
    edge = next((row for row in page["edges"] if json.dumps(row, sort_keys=True)
                 == json.dumps(selected_dependency_edge, sort_keys=True)), None)
    if edge is None:
        return dict(origin="synthetic", **_gap("unverified_edge"))

    pair = (edge["parent"], edge["child"])
    for side in ("before", "after"):
        versions = {}
        for path in paths_page[side]["paths"]:
            nodes = path["nodes"]
            version = nodes[-1]["versionSha256"]
            root = nodes[0]
            key = (root["namespaceSha256"], root["nameSha256"], root["versionSha256"], path["kind"])
            rows = versions.setdefault(version, {})
            counts = rows.setdefault(key, dict(root=root, kind=path["kind"], through=0, bypass=0))
            counts["through" if pair in zip(nodes, nodes[1:]) else "bypass"] += 1

        results = []
        for version, rows in sorted(versions.items()):
            through = sum(row["through"] for row in rows.values())
            bypass = sum(row["bypass"] for row in rows.values())
            results.append(dict(reachedVersionSha256=version, through=through, bypass=bypass,
                                remainingDeclaredPath=bypass > 0, roots=[rows[k] for k in sorted(rows)]))
        page[side]["versions"] = results
    del page["edges"]
    return dict(page, selectedEdge=edge, runtimeImpact="unknown")


def query_dependency_version_assets(collection, *, edge_impact_page=None, reached_version_sha256=None,
                                    **context):
    """Locate the selected component version only on builds with a surviving declared path."""
    page = query_dependency_edge_impact(collection, **context)
    if "selectedEdge" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(edge_impact_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_impact"))

    # The replay validated the request, mapping interval, grants and build for each call.
    # Keep both calls even when the same asset was used by distinct deployments.
    observed = []
    for side in ("before", "after"):
        graph = page[side]
        version = next((row for row in graph["versions"]
                        if row["reachedVersionSha256"] == reached_version_sha256), None)
        if version is None:
            page[side] = dict(status="not_observed")
            continue
        observed.append(side)
        if not version["remainingDeclaredPath"]:
            page[side] = dict(status="no_bypass", through=version["through"], bypass=0)
            continue
        page[side] = dict(status="linked", through=version["through"], bypass=version["bypass"],
                          call=graph["call"], inventories=graph["inventories"],
                          declarations=graph["declarations"])
    if not observed:
        return dict(origin="synthetic", **_gap("unverified_version"))
    return dict(page, reachedVersionSha256=reached_version_sha256,
                observation="both" if len(observed) == 2 else observed[0]+"_only")


def query_dependency_common_edges(collection, *, paths_page=None, **context):
    """Find individual directed package cuts across all declared roots per target version."""
    page = query_dependency_component_paths(collection, **context)
    if "before" not in page or "after" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(paths_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_paths"))

    versions = set()
    for side in ("before", "after"):
        graph = page[side]
        groups = {}
        for path in graph.pop("paths"):
            nodes = path["nodes"]
            groups.setdefault(nodes[-1]["versionSha256"], []).append(nodes)
        versions.update(groups)
        graph["versions"] = {}
        for version, chains in groups.items():
            # Preserve order from the first simple path. A direct declaration
            # contributes an empty set, even when transitive routes also exist.
            common = list(zip(chains[0], chains[0][1:]))
            for chain in chains[1:]:
                pairs = list(zip(chain, chain[1:]))
                common = [edge for edge in common if edge in pairs]
            direct = any(len(chain) == 1 for chain in chains)
            graph["versions"][version] = dict(
                status="direct" if direct else "common" if common else "no_common_edge",
                pathCount=len(chains), commonEdges=[dict(parent=a, child=b) for a, b in common])
    for side in ("before", "after"):
        rows = page[side]["versions"]
        page[side]["versions"] = [dict(reachedVersionSha256=v, **rows.get(v, {"status": "not_observed"}))
                                  for v in sorted(versions)]
    return dict(page, runtimeImpact="unknown")


def query_dependency_cut_assets(collection, *, common_page=None, selected_side=None,
                                reached_version_sha256=None, selected_cut=None, paths_page=None, **context):
    """Trace an authenticated common edge across versions on both failure builds."""
    page = query_dependency_common_edges(collection, paths_page=paths_page, **context)
    if "before" not in page or "after" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(common_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_common_edges"))
    if selected_side not in ("before", "after"):
        return dict(origin="synthetic", **_gap("unverified_cut"))
    edge = next((pair for row in page[selected_side]["versions"]
                 if row["reachedVersionSha256"] == reached_version_sha256
                 for pair in row.get("commonEdges", ()) if pair == selected_cut), None)
    if edge is None:
        return dict(origin="synthetic", **_gap("unverified_cut"))

    # Each side carries only its own replayed call, deployment, asset and sources.
    # A direct declaration bypasses every package pair, including a cut on another build.
    pair = edge["parent"], edge["child"]
    for side in ("before", "after"):
        through = {}
        for path in paths_page[side]["paths"]:
            nodes = path["nodes"]
            version = nodes[-1]["versionSha256"]
            if pair in zip(nodes, nodes[1:]):
                through[version] = through.get(version, 0) + 1
        for row in page[side]["versions"]:
            if row["status"] == "not_observed":
                continue
            count = through.get(row["reachedVersionSha256"], 0)
            bypass = row["pathCount"] - count
            row.pop("commonEdges")
            row.update(declarationStatus=row["status"], through=count, bypass=bypass,
                       status="required" if not bypass else "partial_bypass" if count else "not_traversed")
    return dict(page, selectedCut=edge, selectedSide=selected_side, selectedVersionSha256=reached_version_sha256)


def query_dependency_cut_contacts(collection, *, cut_page=None, cut_teams=None, cut_owners=None,
                                  cut_coverage="unknown", cut_team_grants=(), cut_owner_grants=(), **context):
    """Resolve historical contacts only for builds with a mandatory edge.

    Owner rows are (execution, resource generation, claim). A shared resource
    does not imply a shared contact. Grants apply separately to each role.
    """
    page = query_dependency_cut_assets(collection, **context)
    if "selectedCut" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(cut_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_cut_assets"))
    restricted = dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="contact_gap")
    peer = context["peer_run"]
    digest = _call_evidence_digest
    selected = {}
    for side in ("before", "after"):
        versions = [row["reachedVersionSha256"] for row in page[side]["versions"]
                    if row["status"] == "required"]
        if not versions:
            continue
        call = page[side]["call"]
        runs = {item.execution for item in context["inventories"] for run in (item.execution,)
                if (run.organization, run.environment) == (peer.organization, peer.environment)
                and digest(run.service) == page["serviceSha256"]
                and digest(run.build) == call["buildIdentitySha256"]
                and digest(run.deployment) == call["deploymentSha256"]
                and _asset_digest(run.resource) == call["workloadSha256"]}
        if len(runs) != 1:
            return gap
        run, = runs
        if (not isinstance(cut_team_grants, (set, frozenset)) or run not in cut_team_grants
                or not isinstance(cut_owner_grants, (set, frozenset))
                or (run, call["assetSha256"], call["generationSha256"]) not in cut_owner_grants):
            return restricted
        selected[side] = run, call, versions

    if (cut_coverage != "complete" or any(not isinstance(rows, (list, tuple)) or len(rows) > 100
                                         for rows in (cut_teams, cut_owners))):
        return gap
    contacts = {}
    for side, (run, call, versions) in selected.items():
        owners = []
        for row in cut_owners:
            if (not isinstance(row, tuple) or len(row) != 3 or not isinstance(row[0], Execution)
                    or not isinstance(row[1], str) or not row[1].strip()):
                return gap
            if row[0] == run and digest(row[1]) == call["generationSha256"]:
                owners.append((run, row[2]))
        teams = _downstream_register(cut_teams, cut_coverage, run, call, page["knownAt"], owners=False)
        assets = _downstream_register(owners, cut_coverage, run, call, page["knownAt"], owners=True)
        if "conflict" in (teams["status"], assets["status"]):
            return dict(origin="synthetic", status="conflict", reason="conflicting_cut_contacts")
        for register in (teams, assets):
            if register["status"] != "reported":
                return dict(gap, reason=register.get("reason", "contact_gap"))
        contacts[side] = dict(call=call, requiredVersions=versions,
                              serviceTeams=teams["references"], assetOwners=assets["references"])

    def change(role, field):
        if len(contacts) != 2:
            return "unknown"
        return ("unchanged" if contacts["before"][role][0][field] == contacts["after"][role][0][field]
                else "changed")

    return dict(origin="synthetic", status="complete", knownAt=page["knownAt"], contacts=contacts,
                selectedCut=page["selectedCut"], serviceSha256=page["serviceSha256"],
                serviceTeamChange=change("serviceTeams", "teamSha256"),
                assetOwnerChange=change("assetOwners", "ownerSha256"),
                execution="unknown", causation="unknown", runtimeImpact="unknown", actualOwnership="unknown")


def query_dependency_cut_sibling_deployments(collection, *, cut_contacts_page=None,
                                             sibling_uses=None, sibling_coverage="unknown",
                                             sibling_grants=(), **context):
    """Find other deployments of a mandatory version's build, without inferring requests."""
    page = query_dependency_cut_contacts(collection, **context)
    if "contacts" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(cut_contacts_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_cut_contacts"))
    gap = dict(origin="synthetic", status="partial", reason="sibling_mapping_gap")
    conflict = dict(origin="synthetic", status="conflict", reason="ambiguous_sibling_mapping")
    if (sibling_coverage != "complete" or not isinstance(sibling_uses, (tuple, list))
            or len(sibling_uses) > 100):
        return gap

    peer, digest = context["peer_run"], _call_evidence_digest
    version = context["cut_page"]["selectedVersionSha256"]
    sides = {}
    for side, contact in page["contacts"].items():
        if version not in contact["requiredVersions"]:
            continue
        call = contact["call"]
        at, cutoff = call["occurredAt"], page["knownAt"]
        candidates, other_builds = {}, set()
        workloads = {call["workloadSha256"]: call["deploymentSha256"]}
        generations = {call["assetSha256"]: call["generationSha256"]}
        for use in sibling_uses:
            if (not isinstance(use, AssetUse) or not isinstance(use.link, Link)
                    or not isinstance(use.link.execution, Execution) or not isinstance(use.claim, AssetClaim)):
                return gap
            link, asset, run = use.link, use.claim, use.link.execution
            if (run.organization, run.environment) != (peer.organization, peer.environment):
                continue
            if not all(isinstance(s, str) and s.strip() for s in (run.service, run.build, run.deployment)):
                return gap
            if digest(run.service) != page["serviceSha256"] or digest(run.deployment) == call["deploymentSha256"]:
                continue
            if (any(type(t) is not int or t < 0 for x in (link, asset)
                    for t in (x.valid_from, x.valid_until, x.collected_at))
                    or any(x.valid_from >= x.valid_until for x in (link, asset))):
                return gap
            if not all(x.valid_from <= at < x.valid_until for x in (link, asset)):
                continue
            if digest(run.build) != call["buildIdentitySha256"]:
                if max(link.collected_at, asset.collected_at) <= cutoff:
                    other_builds.add(run.deployment)
                continue
            if (not isinstance(run.resource, tuple) or not isinstance(asset.resource, tuple)
                    or len(asset.resource) != 3 or not all(isinstance(s, str) and s.strip()
                        for s in (use.generation, link.source, asset.source, *run.resource, *asset.resource))
                    or (asset.organization, asset.environment, asset.service, asset.deployment) !=
                       (run.organization, run.environment, run.service, run.deployment)):
                return gap
            if (not isinstance(sibling_grants, (set, frozenset))
                    or (run, asset.resource, use.generation) not in sibling_grants):
                return dict(origin="synthetic", status="restricted")
            if max(link.collected_at, asset.collected_at) > cutoff:
                return dict(gap, reason="late_sibling_mapping")
            if (asset.kind != "observed" or link.kind != "observed"
                    or query_workload([link], run, valid_at=at, known_at=cutoff)["status"] != "match"):
                return gap
            ref, generation = _asset_digest(asset.resource), digest(use.generation)
            if generations.setdefault(ref, generation) != generation:
                return conflict
            row = dict(deploymentSha256=digest(run.deployment), workloadSha256=_asset_digest(run.resource),
                       assetSha256=ref, generationSha256=generation, linkSourceSha256=digest(link.source),
                       assetSourceSha256=digest(asset.source), sharedWithObserved=ref == call["assetSha256"],
                       status="inspection_candidate", request="unknown")
            if workloads.setdefault(row["workloadSha256"], row["deploymentSha256"]) != row["deploymentSha256"]:
                return conflict
            if candidates.setdefault(run.deployment, row) != row:
                return conflict
        if other_builds & candidates.keys():
            return conflict
        sides[side] = dict(observedCall=call, candidates=[candidates[k] for k in sorted(candidates)])
    return dict(origin="synthetic", status="complete" if any(s["candidates"] for s in sides.values()) else "empty",
                serviceSha256=page["serviceSha256"], selectedVersionSha256=version, selectedCut=page["selectedCut"],
                knownAt=page["knownAt"], sides=sides, execution="unknown", causation="unknown")


def query_dependency_cut_sibling_requests(collection, *, sibling_page=None, sibling_requests=None,
                                          sibling_request_grants=(), sibling_request_coverage="unknown",
                                          **context):
    """Group the failed parent's operation by event time within each authorized candidate binding."""
    return _sibling_requests(collection, {}, sibling_page=sibling_page, sibling_requests=sibling_requests,
                             sibling_request_grants=sibling_request_grants,
                             sibling_request_coverage=sibling_request_coverage, **context)


def _sibling_requests(collection, bindings_by_ref, /, *, sibling_page=None, sibling_requests=None,
                      sibling_request_grants=(), sibling_request_coverage="unknown", **context):
    page = query_dependency_cut_sibling_deployments(collection, **context)
    if "sides" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(sibling_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_sibling_deployments"))
    gap = dict(origin="synthetic", status="partial", reason="sibling_request_gap")
    conflict = dict(origin="synthetic", status="conflict", reason="conflicting_sibling_request")
    if (sibling_request_coverage != "complete" or not isinstance(sibling_requests, (tuple, list))
            or len(sibling_requests) > 100):
        return gap
    operation = context["recurrence_page"]["selectedPeerFailure"]["operationSha256"]
    digest, peer, cutoff = _call_evidence_digest, context["peer_run"], page["knownAt"]
    rows, seen = [], bindings_by_ref
    for side, group in page["sides"].items():
        call = group["observedCall"]
        at = call["occurredAt"]
        for candidate in group["candidates"]:
            bindings = []
            for use in context["sibling_uses"]:
                run = use.link.execution
                if ((run.organization, run.environment) != (peer.organization, peer.environment)
                        or digest(run.service) != page["serviceSha256"]
                        or digest(run.deployment) != candidate["deploymentSha256"]
                        or digest(run.build) != call["buildIdentitySha256"]
                        or not all(x.valid_from <= at < x.valid_until for x in (use.link, use.claim))):
                    continue
                bindings.append(use)
            if not bindings or any(use != bindings[0] for use in bindings):
                return dict(gap, reason="ambiguous_sibling_window")
            use = bindings[0]
            run, asset = use.link.execution, use.claim
            if (not isinstance(sibling_request_grants, (set, frozenset))
                    or (run, asset.resource, use.generation, operation) not in sibling_request_grants):
                return dict(origin="synthetic", status="restricted")
            start = max(use.link.valid_from, asset.valid_from)
            end = min(use.link.valid_until, asset.valid_until, cutoff + 1)
            references = {}
            for item in sibling_requests:
                if not isinstance(item, ServiceOutcome):
                    return gap
                if item.execution != run:
                    continue
                if not isinstance(item.operation, str) or not item.operation.strip():
                    return gap
                if digest(item.operation) != operation:
                    continue
                req = item.request
                if not isinstance(req, Request) or type(req.occurred_at) is not int or req.occurred_at < 0:
                    return gap
                if not start <= req.occurred_at < end:
                    continue
                if (req.resource != run.resource or item.asset != asset.resource
                        or item.generation != use.generation):
                    return dict(gap, reason="unmatched_sibling_binding")
                if (type(req.collected_at) is not int or req.collected_at < req.occurred_at
                        or item.outcome not in ("success", "failure")
                        or not all(isinstance(s, str) and s.strip() for s in (req.source, req.request_id))):
                    return gap
                if req.collected_at > cutoff:
                    return dict(gap, reason="late_sibling_request")
                key = digest(req.source), digest(req.request_id)
                if seen.setdefault(key, item) != item:
                    return conflict
                period = "before" if req.occurred_at < at else "at" if req.occurred_at == at else "after"
                references[key] = dict(sourceSha256=key[0], referenceSha256=key[1], outcome=item.outcome,
                                       occurredAt=req.occurred_at, collectedAt=req.collected_at, period=period)
            ordered = sorted(references.values(), key=lambda r: (r["occurredAt"], r["sourceSha256"], r["referenceSha256"]))
            rows.append(dict(side=side, failureAt=at, startInclusive=start, endExclusive=end,
                             deploymentSha256=candidate["deploymentSha256"], workloadSha256=candidate["workloadSha256"],
                             assetSha256=candidate["assetSha256"], generationSha256=candidate["generationSha256"],
                             buildIdentitySha256=call["buildIdentitySha256"], references=ordered))
    return dict(origin="synthetic", status="complete" if seen else "empty", serviceSha256=page["serviceSha256"],
                operationSha256=operation, knownAt=cutoff, deployments=rows, execution="unknown", causation="unknown")


@dataclass(frozen=True)
class SiblingRequestSpan(RequestSegment):
    asset: tuple
    generation: str
    operation: str
    error: bool


def query_cut_sibling_request_spans(collection, *, sibling_requests_page=None, sibling_spans=None,
                                    sibling_span_grants=(), sibling_span_coverage="unknown", **context):
    """Compare observed calls without inferring span errors from the enclosing request outcome."""
    return _sibling_spans(collection, {}, sibling_requests_page=sibling_requests_page, sibling_spans=sibling_spans,
                          sibling_span_grants=sibling_span_grants, sibling_span_coverage=sibling_span_coverage, **context)


def _sibling_spans(collection, seen, /, *, sibling_requests_page=None, sibling_spans=None,
                   sibling_span_grants=(), sibling_span_coverage="unknown", **context):
    bindings = {}
    page = _sibling_requests(collection, bindings, **context)
    if "deployments" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(sibling_requests_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_sibling_requests"))
    if any(not isinstance(sibling_span_grants, (set, frozenset))
           or (item.execution, item.asset, item.generation, item.request) not in sibling_span_grants
           for item in bindings.values()):
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="sibling_span_gap")
    if (sibling_span_coverage != "complete" or not isinstance(sibling_spans, (list, tuple))
            or len(sibling_spans) > 100):
        return gap
    digest = _call_evidence_digest
    groups = {key: [] for key in bindings}
    for span in sibling_spans:
        if not isinstance(span, SiblingRequestSpan) or not isinstance(span.request, Request):
            return gap
        req = span.request
        if not all(isinstance(s, str) and s.strip() for s in (req.source, req.request_id)):
            return gap
        key = digest(req.source), digest(req.request_id)
        item = bindings.get(key)
        if item is None or span.execution != item.execution:
            continue
        if req != item.request or span.asset != item.asset or span.generation != item.generation:
            return dict(gap, reason="unmatched_span_binding")
        if (not all(isinstance(s, str) and s.strip() for s in (span.source, span.reference, span.operation))
                or type(span.error) is not bool
                or not all(type(n) is int for n in (span.start_ns, span.end_ns, span.collected_at))
                or not req.occurred_at * 10**9 <= span.start_ns <= span.end_ns <= span.collected_at * 10**9):
            return gap
        if span.collected_at > page["knownAt"]:
            return dict(gap, reason="late_sibling_span")
        pin = digest(span.source), digest(span.reference)
        if pin in seen:
            if seen[pin] != span:
                return dict(origin="synthetic", status="conflict", reason="conflicting_sibling_span")
            continue
        seen[pin] = span
        groups[key].append(dict(sourceSha256=pin[0], referenceSha256=pin[1], operationSha256=digest(span.operation),
                                error=span.error, startUnixNano=str(span.start_ns), endUnixNano=str(span.end_ns),
                                collectedAt=span.collected_at))
    for row in page["deployments"]:
        for ref in row["references"]:
            calls = groups[ref["sourceSha256"], ref["referenceSha256"]]
            if any(int(c["endUnixNano"]) >= row["endExclusive"] * 10**9 for c in calls):
                return dict(gap, reason="unmatched_span_binding")
            ref["spans"] = sorted(calls, key=lambda c: (int(c["startUnixNano"]), c["sourceSha256"], c["referenceSha256"]))
            ref["spanStatus"] = "complete" if calls else "empty"
    return dict(page, status="complete" if seen else "empty")


def query_cut_sibling_span_events(collection, *, sibling_spans_page=None, sibling_events=None,
                                  sibling_event_grants=None, sibling_event_coverage="unknown", **context):
    """Match closed nanosecond call bounds to half-open synthetic event intervals in seconds.

    A zero-duration span is an observed instant. An overlap is not evidence of causation.
    """
    return _sibling_events(collection, {}, sibling_spans_page=sibling_spans_page, sibling_events=sibling_events,
                           sibling_event_grants=sibling_event_grants, sibling_event_coverage=sibling_event_coverage,
                           **context)


def _sibling_events(collection, matched, /, *, sibling_spans_page=None, sibling_events=None,
                    sibling_event_grants=None, sibling_event_coverage="unknown", **context):
    spans = {}
    page = _sibling_spans(collection, spans, **context)
    if "deployments" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(sibling_spans_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_sibling_spans"))
    if not spans:
        return dict(origin="synthetic", **_gap("missing_sibling_spans"))
    scopes = {(s.execution, s.asset, s.generation) for s in spans.values()}
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(sibling_event_grants, dict) or any(
            not isinstance(sibling_event_grants.get(scope), (set, frozenset))
            or not sibling_event_grants[scope] for scope in scopes):
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="sibling_event_gap")
    if (sibling_event_coverage != "complete" or not isinstance(sibling_events, (tuple, list))
            or len(sibling_events) > 100):
        return gap
    records, groups = {}, {pin: [] for pin in spans}
    digest, count = _call_evidence_digest, 0
    for event in sibling_events:
        if not isinstance(event, SharedAssetEvent) or not isinstance(event.execution, Execution):
            return gap
        if not any(event.execution == run for run, _, _ in scopes):
            continue
        if (not isinstance(event.asset, tuple) or len(event.asset) != 3
                or not all(isinstance(v, str) and v.strip() for v in (*event.asset, event.generation))):
            return gap
        scope = event.execution, event.asset, event.generation
        if scope not in scopes:
            return dict(gap, reason="unmatched_event_binding")
        start, end, known = event.valid_from, event.valid_until, event.known_at
        key = event.source, event.reference
        if (not all(type(t) is int and t >= 0 for t in (start, end, known))
                or start >= end or known < start or not all(isinstance(v, str) and v.strip() for v in key)):
            return gap
        if key not in sibling_event_grants[scope]:
            return restricted
        if known > page["knownAt"]:
            return dict(gap, reason="late_sibling_event")
        if key in records:
            if records[key] != event:
                return dict(origin="synthetic", status="conflict", reason="conflicting_sibling_event")
            continue
        records[key] = event
        pins = [pin for pin, s in spans.items() if (s.execution, s.asset, s.generation) == scope
                and start * 10**9 <= s.end_ns and s.start_ns < end * 10**9]
        if not pins:
            continue
        count += len(pins)
        if count > 100:
            return dict(gap, reason="sibling_event_limit")
        matched[digest(event.source), digest(event.reference)] = event
        for pin in pins:
            groups[pin].append(dict(sourceSha256=digest(event.source), referenceSha256=digest(event.reference),
                                    validFrom=start, validUntil=end, knownAt=known))
    for row in page["deployments"]:
        for request in row["references"]:
            for call in request["spans"]:
                matches = groups[call["sourceSha256"], call["referenceSha256"]]
                call["events"] = sorted(matches, key=lambda e: (e["validFrom"], e["sourceSha256"], e["referenceSha256"]))
    return dict(page, status="complete" if count else "empty", relation="time_overlap")


def query_cut_span_event_consumers(collection, **context):
    return _event_consumers(collection, {}, **context)


def _event_consumers(collection, observed, /, *, sibling_events_page=None, event_pin=None,
                                   consumer_uses=None, consumer_requests=None, consumer_grants=(),
                                   consumer_request_grants=(), consumer_coverage="unknown", **context):
    """Replay an event and separate peer mappings from requests during their intersection.

    Grants cover an execution, asset and incarnation. Coverage must include both
    the mapping history and outcomes. No requests means no observed outcome.
    """
    matched = {}
    page = _sibling_events(collection, matched, **context)
    if "deployments" not in page:
        return page
    if (json.dumps(page, sort_keys=True) != json.dumps(sibling_events_page, sort_keys=True)
            or not isinstance(event_pin, tuple) or not all(isinstance(v, str) for v in event_pin)
            or event_pin not in matched):
        return dict(origin="synthetic", **_gap("unverified_span_event"))
    event = matched[event_pin]
    target, cutoff = event.execution, page["knownAt"]
    restricted = dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="consumer_history_gap")
    conflict = dict(origin="synthetic", status="conflict", reason="conflicting_consumer_history")
    if (not isinstance(consumer_grants, (set, frozenset))
            or (target, event.asset, event.generation) not in consumer_grants):
        return restricted
    if consumer_coverage != "complete" or any(
            not isinstance(items, (list, tuple)) or len(items) > 100 for items in (consumer_uses, consumer_requests)):
        return gap
    digest = _call_evidence_digest
    builds, rows = {}, {}
    for use in consumer_uses:
        if (not isinstance(use, AssetUse) or not isinstance(use.link, Link)
                or not isinstance(use.link.execution, Execution) or not isinstance(use.claim, AssetClaim)):
            return gap
        link, claim, run = use.link, use.claim, use.link.execution
        if (run.organization, run.environment) != (target.organization, target.environment) or run.service == target.service:
            continue
        if not isinstance(use.generation, str) or not use.generation.strip() or not isinstance(claim.resource, tuple):
            return gap
        if claim.resource != event.asset or use.generation != event.generation:
            continue
        if ((claim.organization, claim.environment, claim.service, claim.deployment) != (
                run.organization, run.environment, run.service, run.deployment)
                or any(any(type(t) is not int or t < 0 for t in (r.valid_from, r.valid_until, r.collected_at))
                       or r.valid_from >= r.valid_until for r in (link, claim))):
            return gap
        start = max(event.valid_from, link.valid_from, claim.valid_from)
        end = min(event.valid_until, link.valid_until, claim.valid_until)
        if start >= end:
            continue
        if (not isinstance(run.resource, tuple) or not all(isinstance(v, str) and v.strip()
                for v in (run.service, run.deployment, run.build, *run.resource, claim.source))):
            return gap
        scope = run, event.asset, event.generation
        if (scope not in consumer_grants or not isinstance(consumer_request_grants, (set, frozenset))
                or scope not in consumer_request_grants):
            return restricted
        if max(link.collected_at, claim.collected_at) > cutoff:
            return dict(gap, reason="late_consumer_mapping")
        if (claim.kind != "observed" or start > cutoff
                or query_workload([link], run, valid_at=start, known_at=cutoff)["status"] != "match"):
            return gap
        if builds.setdefault((run.service, run.deployment), run.build) != run.build:
            return conflict
        row = rows.setdefault(run, dict(serviceSha256=digest(run.service), deploymentSha256=digest(run.deployment),
                                        buildIdentitySha256=digest(run.build), workloadSha256=_asset_digest(run.resource),
                                        mappings=[], requests=[], failureObserved=False))
        mapping = dict(validFrom=start, validUntil=end, linkSourceSha256=digest(link.source),
                       assetSourceSha256=digest(claim.source), linkKnownAt=link.collected_at, assetKnownAt=claim.collected_at)
        if mapping not in row["mappings"]:
            row["mappings"].append(mapping)
    seen = {}
    for item in consumer_requests:
        if not isinstance(item, ServiceOutcome) or not isinstance(item.execution, Execution):
            return gap
        run, req = item.execution, item.request
        if run not in tuple(rows) or item.asset != event.asset or item.generation != event.generation:
            continue
        if (not isinstance(req, Request) or type(req.occurred_at) is not int
                or not all(isinstance(v, str) and v.strip() for v in (req.source, req.request_id, item.operation))):
            return gap
        key = digest(req.source), digest(req.request_id)
        if seen.setdefault(key, item) != item:
            return conflict
        row = rows[run]
        if not any(m["validFrom"] <= req.occurred_at < m["validUntil"] for m in row["mappings"]):
            continue
        if (req.resource != run.resource or item.outcome not in ("success", "failure")
                or type(req.collected_at) is not int or req.collected_at < req.occurred_at):
            return gap
        if req.collected_at > cutoff:
            return dict(gap, reason="late_consumer_request")
        ref = dict(sourceSha256=key[0], referenceSha256=key[1], operationSha256=digest(item.operation),
                   outcome=item.outcome, occurredAt=req.occurred_at, collectedAt=req.collected_at)
        if ref not in row["requests"]:
            row["requests"].append(ref)
        observed[key] = item
        row["failureObserved"] |= item.outcome == "failure"
    for row in rows.values():
        row["mappings"].sort(key=lambda m: json.dumps(m, sort_keys=True))
        row["requests"].sort(key=lambda r: (r["occurredAt"], r["sourceSha256"], r["referenceSha256"]))
    return dict(origin="synthetic", status="complete" if rows else "empty", propagation="unknown", knownAt=cutoff,
                selectedEvent=dict(sourceSha256=event_pin[0], referenceSha256=event_pin[1], knownAt=event.known_at,
                                   validFrom=event.valid_from, validUntil=event.valid_until),
                assetSha256=_asset_digest(event.asset), generationSha256=digest(event.generation),
                consumers=sorted(rows.values(), key=lambda r: (r["serviceSha256"], r["deploymentSha256"], r["workloadSha256"])))


def query_cut_consumer_recovery(collection, **context):
    return _consumer_recovery(collection, {}, **context)


def _consumer_recovery(collection, observed, /, *, consumers_page=None, failure_pin=None,
                                followup_at=None, followup_use=None, followup_requests=None,
                                consumer_followup_grants=(), consumer_followup_coverage="unknown", **context):
    """Compare one failed request with later outcomes on a continuously observed binding.

    The caller attests complete mapping and operation coverage through followup_at
    (inclusive). A success is an observation, never a service recovery verdict.
    """
    page = _event_consumers(collection, observed, **context)
    if "consumers" not in page:
        return page
    unknown = dict(origin="synthetic", **_gap("unverified_consumer_failure"))
    if json.dumps(page, sort_keys=True) != json.dumps(consumers_page, sort_keys=True):
        return unknown
    selected = next(((row, ref) for row in page["consumers"] for ref in row["requests"]
                     if ref["outcome"] == "failure" and
                     (ref["sourceSha256"], ref["referenceSha256"]) == failure_pin), None)
    if selected is None:
        return unknown
    row, failure = selected
    digest = _call_evidence_digest
    failed = observed[failure_pin]
    run = failed.execution
    end = page["selectedEvent"]["validUntil"]
    cutoff = page["knownAt"] if followup_at is None else followup_at
    gap = dict(origin="synthetic", status="partial", reason="followup_gap")
    if type(cutoff) is not int or cutoff < page["knownAt"]:
        return gap
    if cutoff < end:
        return dict(gap, reason="event_not_ended")
    grant = run, failed.asset, failed.generation, failure["operationSha256"]
    if not isinstance(consumer_followup_grants, (set, frozenset)) or grant not in consumer_followup_grants:
        return dict(origin="synthetic", status="restricted")
    if (consumer_followup_coverage != "complete" or not isinstance(followup_use, AssetUse)
            or not isinstance(followup_use.link, Link) or not isinstance(followup_use.claim, AssetClaim)
            or not isinstance(followup_requests, (tuple, list)) or len(followup_requests) > 100):
        return gap
    link, claim = followup_use.link, followup_use.claim
    if (not isinstance(link.execution, Execution)
            or (link.execution.organization, link.execution.environment, link.execution.service) !=
            (run.organization, run.environment, run.service)
            or (claim.organization, claim.environment, claim.service, claim.deployment) !=
            (run.organization, run.environment, run.service, link.execution.deployment)):
        return gap
    if (link.execution != run or claim.resource != failed.asset or followup_use.generation != failed.generation):
        return dict(gap, reason="changed_binding")
    for record in (link, claim):
        if (record.kind != "observed" or not isinstance(record.source, str) or not record.source.strip()
                or not all(type(t) is int and t >= 0 for t in
                           (record.valid_from, record.valid_until, record.collected_at))
                or not record.valid_from <= failure["occurredAt"] <= cutoff < record.valid_until):
            return gap
        if record.collected_at > cutoff:
            return dict(gap, reason="late_followup")
    refs = {}
    previous = {(r["sourceSha256"], r["referenceSha256"]) for peer in page["consumers"] for r in peer["requests"]}
    conflict = dict(origin="synthetic", status="conflict", reason="conflicting_followup")
    for item in followup_requests:
        if not isinstance(item, ServiceOutcome):
            return gap
        if (item.execution, item.asset, item.generation, item.operation) != (
                run, failed.asset, failed.generation, failed.operation):
            continue
        req = item.request
        if not isinstance(req, Request) or type(req.occurred_at) is not int:
            return gap
        if not end <= req.occurred_at <= cutoff:
            continue
        if (req.resource != run.resource or item.outcome not in ("success", "failure")
                or not all(isinstance(s, str) and s.strip() for s in (req.source, req.request_id))
                or type(req.collected_at) is not int or req.collected_at < req.occurred_at):
            return gap
        if req.collected_at > cutoff:
            return dict(gap, reason="late_followup")
        key = digest(req.source), digest(req.request_id)
        ref = dict(sourceSha256=key[0], referenceSha256=key[1], occurredAt=req.occurred_at,
                   collectedAt=req.collected_at, outcome=item.outcome)
        if key in previous or refs.setdefault(key, ref) != ref:
            return conflict
    ordered = sorted(refs.values(), key=lambda r: (r["occurredAt"], r["sourceSha256"], r["referenceSha256"]))
    first = next((r for r in ordered if r["outcome"] == "success"), None)
    relapse = next((r for r in ordered if first and r["outcome"] == "failure"
                    and r["occurredAt"] > first["occurredAt"]), None)
    return dict(origin="synthetic", status="complete" if ordered else "empty", recovery="unknown",
                causation="unknown", selectedEvent=page["selectedEvent"], selectedFailure=failure,
                assetSha256=page["assetSha256"], generationSha256=page["generationSha256"],
                binding={k: row[k] for k in ("serviceSha256", "buildIdentitySha256", "deploymentSha256", "workloadSha256")},
                linkSourceSha256=digest(link.source), assetSourceSha256=digest(claim.source),
                knownAt=cutoff, firstSuccess=first, subsequentFailure=relapse, observedCount=len(ordered))


def query_cut_consumer_successor(collection, *, consumer_replacement_page=None, retired_use=None,
                                 successor_uses=None, successor_requests=None, successor_grants=(),
                                 successor_coverage="unknown", **context):
    """Replay a changed binding, then inspect an independently evidenced contiguous handoff.

    Coverage attests a complete transition list and operation history up to the
    follow-up cutoff. The prior replacement notice alone identifies no successor.
    """
    observed = {}
    replay = _consumer_recovery(collection, observed, **context)
    if replay.get("reason") != "changed_binding":
        return replay if "binding" not in replay else dict(origin="synthetic", **_gap("missing_replacement"))
    if replay != consumer_replacement_page:
        return dict(origin="synthetic", **_gap("unverified_replacement"))
    gap = dict(origin="synthetic", status="partial", reason="successor_gap")
    late = dict(gap, reason="late_successor")
    conflict = dict(origin="synthetic", status="conflict", reason="ambiguous_successor")
    if successor_coverage != "complete" or any(not isinstance(items, (tuple, list)) or len(items) > 100
                                               for items in (successor_uses, successor_requests)):
        return gap
    digest = _call_evidence_digest
    page, pin, cutoff = context["consumers_page"], context["failure_pin"], context.get("followup_at")
    if cutoff is None:
        cutoff = page["knownAt"]
    row, failure = next((r, f) for r in page["consumers"] for f in r["requests"]
                        if (f["sourceSha256"], f["referenceSha256"]) == pin)
    failed = observed[pin]
    if (not isinstance(retired_use, AssetUse) or not isinstance(retired_use.link, Link)
            or retired_use.link.execution != failed.execution):
        return gap
    old = failed.execution
    scope = old.organization, old.environment, old.service
    switch = retired_use.link.valid_until
    if type(switch) is not int or not page["selectedEvent"]["validUntil"] <= switch <= cutoff:
        return gap
    bindings = []
    for i, use in enumerate([retired_use, *successor_uses]):
        if (not isinstance(use, AssetUse) or not isinstance(use.link, Link)
                or not isinstance(use.link.execution, Execution) or not isinstance(use.claim, AssetClaim)):
            return gap
        link, claim, run = use.link, use.claim, use.link.execution
        if ((run.organization, run.environment, run.service) != scope
                or (claim.organization, claim.environment, claim.service, claim.deployment) != (*scope, run.deployment)):
            return dict(gap, reason="successor_scope_mismatch")
        start, end = (switch, cutoff) if i else (failure["occurredAt"], switch - 1)
        for record in (link, claim):
            if (record.kind != "observed" or not isinstance(record.source, str) or not record.source.strip()
                    or not all(type(t) is int and t >= 0 for t in
                               (record.valid_from, record.valid_until, record.collected_at))
                    or not record.valid_from <= start <= end < record.valid_until):
                return gap
            if record.collected_at > cutoff:
                return late
        if (not isinstance(claim.resource, tuple) or len(claim.resource) != 3
                or not all(isinstance(s, str) and s.strip() for s in (*claim.resource, use.generation))
                or query_workload([link], run, valid_at=start, known_at=cutoff)["status"] != "match"):
            return gap
        if not i:
            if ((claim.resource, use.generation) != (failed.asset, failed.generation)
                    or not any(m["linkSourceSha256"] == digest(link.source)
                               and m["assetSourceSha256"] == digest(claim.source)
                               and m["validFrom"] <= start < m["validUntil"] for m in row["mappings"])):
                return gap
        else:
            grant = run, claim.resource, use.generation, failure["operationSha256"]
            if not isinstance(successor_grants, (set, frozenset)) or grant not in successor_grants:
                return dict(origin="synthetic", status="restricted")
            if link.valid_from != switch or run.deployment == old.deployment:
                return gap
        bindings.append(dict(deploymentSha256=digest(run.deployment), buildIdentitySha256=digest(run.build),
                             workloadSha256=_asset_digest(run.resource), assetSha256=_asset_digest(claim.resource),
                             generationSha256=digest(use.generation), linkSourceSha256=digest(link.source),
                             assetSourceSha256=digest(claim.source), linkKnownAt=link.collected_at,
                             assetKnownAt=claim.collected_at))
    if not successor_uses:
        return gap
    if len(successor_uses) != 1:
        return conflict
    use = successor_uses[0]
    run, claim = use.link.execution, use.claim
    refs = {}
    prior = {(f["sourceSha256"], f["referenceSha256"]) for r in page["consumers"] for f in r["requests"]}
    for item in successor_requests:
        if not isinstance(item, ServiceOutcome):
            return gap
        if (item.execution, item.asset, item.generation, item.operation) != (
                run, claim.resource, use.generation, failed.operation):
            continue
        req = item.request
        if not isinstance(req, Request) or type(req.occurred_at) is not int:
            return gap
        if not switch <= req.occurred_at <= cutoff:
            continue
        if (req.resource != run.resource or item.outcome not in ("failure", "success")
                or not all(isinstance(s, str) and s.strip() for s in (req.source, req.request_id))
                or type(req.collected_at) is not int or req.collected_at < req.occurred_at):
            return gap
        if req.collected_at > cutoff:
            return late
        key = digest(req.source), digest(req.request_id)
        record = dict(sourceSha256=key[0], referenceSha256=key[1], occurredAt=req.occurred_at,
                      collectedAt=req.collected_at, outcome=item.outcome)
        if key in prior or refs.setdefault(key, record) != record:
            return dict(conflict, reason="conflicting_successor_request")
    earliest = min((r["occurredAt"] for r in refs.values()), default=None)
    first = [r for r in refs.values() if r["occurredAt"] == earliest]
    if len(first) > 1:
        return dict(conflict, reason="ambiguous_first_request")
    return dict(origin="synthetic", status="complete" if first else "empty", recovery="unknown",
                causation="unknown", selectedEvent=page["selectedEvent"], selectedFailure=failure,
                knownAt=cutoff, serviceSha256=row["serviceSha256"], retired=dict(bindings[0], validUntil=switch),
                successor=dict(bindings[1], validFrom=switch), firstRequest=first[0] if first else None)


def _generation_owners(side, use, binding, request, known_at, grants, coverage, claims):
    run = use.link.execution
    grant = run, binding["assetSha256"], binding["generationSha256"]
    if not isinstance(grants, (set, frozenset)) or grant not in grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="contact_gap")
    if (coverage != "complete" or not isinstance(claims, (list, tuple))
            or len(claims) > 100):
        return gap
    owners = []
    for row in claims:
        if (not isinstance(row, tuple) or len(row) != 3 or not isinstance(row[0], Execution)
                or not isinstance(row[1], str) or not row[1].strip()):
            return gap
        if row[:2] == (run, use.generation):
            owners.append((run, row[2]))
    call = dict(binding, occurredAt=request["occurredAt"])
    register = _downstream_register(owners, coverage, run, call, known_at, owners=True)
    if register["status"] == "conflict":
        return dict(origin="synthetic", status="conflict", reason=f"conflicting_{side}_owners")
    if register["status"] != "reported":
        return dict(gap, reason=register.get("reason", f"missing_{side}_owner"))
    return register


def query_cut_successor_owners(collection, *, successor_page=None, successor_owners=None,
                               successor_owner_grants=(), successor_owner_coverage="unknown", **context):
    """Look up asset claims at the first successor request only if that request failed.

    Rows bind an execution and asset generation to an AssetClaim. A claim
    identifies neither the service team nor a verified recipient for notification.
    """
    page = query_cut_consumer_successor(collection, **context)
    if "successor" not in page:
        return page
    if page != successor_page:
        return dict(origin="synthetic", **_gap("unverified_successor"))
    first = page["firstRequest"]
    if not first or first["outcome"] != "failure":
        return dict(origin="synthetic", status="empty", reason="no_first_request_failure")
    use, = context["successor_uses"]
    binding = page["successor"]
    register = _generation_owners("successor", use, binding, first, page["knownAt"],
                                  successor_owner_grants, successor_owner_coverage, successor_owners)
    if register["status"] != "reported":
        return register
    return dict(origin="synthetic", status="reported", serviceSha256=page["serviceSha256"],
                knownAt=page["knownAt"], successor=binding, firstRequest=first,
                assetOwners=register["references"], actualOwnership="unknown", serviceTeam="unknown")


def query_cut_successor_teams(collection, *, successor_owners_page=None, successor_teams=None,
                              successor_team_grants=(), successor_team_coverage="unknown", **context):
    """Compare reported identifiers at the first failure, without inferring a notification target."""
    page = query_cut_successor_owners(collection, **context)
    if "assetOwners" not in page:
        return page
    run = context["successor_uses"][0].link.execution
    if not isinstance(successor_team_grants, (set, frozenset)) or run not in successor_team_grants:
        return dict(origin="synthetic", status="restricted")
    if json.dumps(page, sort_keys=True) != json.dumps(successor_owners_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_successor_owners"))

    gap = dict(origin="synthetic", status="partial", reason="contact_gap")
    if not isinstance(successor_teams, (list, tuple)) or len(successor_teams) > 100:
        return gap
    register = _downstream_register(successor_teams, successor_team_coverage, run,
                                    page["firstRequest"], page["knownAt"], owners=False)
    if register["status"] == "conflict":
        return dict(origin="synthetic", status="conflict", reason="conflicting_successor_teams")
    if register["status"] != "reported":
        return dict(gap, reason=register.get("reason", "missing_successor_team"))

    teams = register["references"]
    same = teams[0]["teamSha256"] == page["assetOwners"][0]["ownerSha256"]
    return dict(page, serviceTeam="reported", serviceTeams=teams,
                identifierComparison="same" if same else "different")


def query_cut_successor_handoff(collection, *, successor_teams_page=None, retired_teams=None,
                                retired_team_grants=(), retired_team_coverage="unknown", **context):
    """Compare assignments at two observed failures, not the time or execution of a handoff."""
    page = query_cut_successor_teams(collection, **context)
    if "serviceTeams" not in page:
        return page
    run = context["retired_use"].link.execution
    if not isinstance(retired_team_grants, (set, frozenset)) or run not in retired_team_grants:
        return dict(origin="synthetic", status="restricted")
    if json.dumps(page, sort_keys=True) != json.dumps(successor_teams_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_successor_teams"))

    transition = context["successor_page"]
    gap = dict(origin="synthetic", status="partial", reason="contact_gap")
    if not isinstance(retired_teams, (list, tuple)) or len(retired_teams) > 100:
        return gap
    register = _downstream_register(retired_teams, retired_team_coverage, run,
                                    transition["selectedFailure"], page["knownAt"], owners=False)
    if register["status"] == "conflict":
        return dict(origin="synthetic", status="conflict", reason="conflicting_retired_teams")
    if register["status"] != "reported":
        return dict(gap, reason=register.get("reason", "missing_retired_team"))

    before, after = register["references"], page["serviceTeams"]
    same = before[0]["teamSha256"] == after[0]["teamSha256"]
    return dict(origin="synthetic", status="reported", knownAt=page["knownAt"],
                serviceSha256=page["serviceSha256"], selectedFailure=transition["selectedFailure"],
                retired=transition["retired"], retiredTeams=before, firstRequest=page["firstRequest"],
                successor=page["successor"], successorTeams=after, teamComparison="same" if same else "changed",
                actualHandoff="unknown", causation="unknown")


def query_cut_successor_owner_change(collection, *, successor_handoff_page=None, retired_owners=None,
                                     retired_owner_grants=(), retired_owner_coverage="unknown", **context):
    """Compare the two registers independently at the selected failures."""
    page = query_cut_successor_handoff(collection, **context)
    if "teamComparison" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(successor_handoff_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_handoff"))
    register = _generation_owners("retired", context["retired_use"], page["retired"],
                                  page["selectedFailure"], page["knownAt"], retired_owner_grants,
                                  retired_owner_coverage, retired_owners)
    if register["status"] != "reported":
        return register
    before = register["references"]
    after = context["successor_teams_page"]["assetOwners"]
    same = before[0]["ownerSha256"] == after[0]["ownerSha256"]
    return dict(page, retiredOwners=before, successorOwners=after, actualOwnership="unknown",
                ownerComparison="same" if same else "changed")


@dataclass(frozen=True)
class ClassifiedAssetEvent:
    """Event type in the named source's vocabulary, as known at a separate cutoff."""
    event: SharedAssetEvent
    event_type: str
    type_source: str
    classified_at: int


def query_cut_successor_event_recurrence(collection, *, successor_owner_change_page=None, selected_classification=None,
                                         successor_events=None, classification_grants=(),
                                         recurrence_coverage="unknown", **context):
    """Compare types at two failures. Grants cover the complete event register for each binding."""
    page = query_cut_successor_owner_change(collection, **context)
    if "ownerComparison" not in page:
        return page

    def unknown(reason):
        return dict(origin="synthetic", **_gap(reason))

    if json.dumps(page, sort_keys=True) != json.dumps(successor_owner_change_page, sort_keys=True):
        return unknown("unverified_owner_change")
    old, new = context["retired_use"], context["successor_uses"][0]
    if (old.claim.resource, old.generation) == (new.claim.resource, new.generation):
        return unknown("unchanged_asset_generation")
    if not isinstance(selected_classification, ClassifiedAssetEvent):
        return unknown("missing_event_type")
    selected = selected_classification.event
    digest = _call_evidence_digest
    if (not isinstance(selected, SharedAssetEvent) or selected not in context["sibling_events"]
            or (selected.asset, selected.generation) != (old.claim.resource, old.generation)
            or not all(isinstance(v, str) for v in (selected.source, selected.reference))
            or (digest(selected.source), digest(selected.reference)) != context["event_pin"]
            or (selected.valid_from, selected.valid_until, selected.known_at) != tuple(
                context["successor_page"]["selectedEvent"][key] for key in ("validFrom", "validUntil", "knownAt"))
            or not any(selected.execution == span.execution for span in context["sibling_spans"])):
        return unknown("unverified_selected_event")
    scopes = {(selected.execution, selected.asset, selected.generation),
              (new.link.execution, new.claim.resource, new.generation)}
    if not isinstance(classification_grants, (set, frozenset)) or not scopes <= classification_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="recurrence_gap")
    if (recurrence_coverage != "complete" or not isinstance(successor_events, (list, tuple))
            or len(successor_events) > 100):
        return gap
    previous = {(e.source, e.reference) for e in context["sibling_events"]
                if isinstance(e, SharedAssetEvent) and e.asset == old.claim.resource and e.generation == old.generation
                and isinstance(e.source, str) and isinstance(e.reference, str)}
    records, matches = {}, []
    for index, row in enumerate([selected_classification, *successor_events]):
        if not isinstance(row, ClassifiedAssetEvent) or not isinstance(row.event, SharedAssetEvent):
            return gap
        event = row.event
        if index and (event.execution, event.asset, event.generation) != (
                new.link.execution, new.claim.resource, new.generation):
            return dict(gap, reason="event_binding_mismatch")
        if not all(isinstance(v, str) and v.strip() for v in (event.source, event.reference)):
            return gap
        key = event.source, event.reference
        if index and key in previous:
            return unknown("reused_retired_event")
        if key in records:
            if records[key] != row:
                return dict(origin="synthetic", status="conflict", reason="conflicting_event_type")
            continue
        records[key] = row
        start, end, known = event.valid_from, event.valid_until, event.known_at
        if (not all(type(t) is int and t >= 0 for t in (start, end, known, row.classified_at))
                or start >= end or known < start or row.classified_at < known):
            return gap
        if row.classified_at > page["knownAt"]:
            return dict(gap, reason="late_event_type")
        request = page["firstRequest" if index else "selectedFailure"]
        if not start <= request["occurredAt"] < end:
            if not index:
                return unknown("unverified_selected_event")
            continue
        if not all(isinstance(v, str) and v.strip() for v in (row.event_type, row.type_source)):
            return unknown("missing_event_type")
        if row.type_source != selected_classification.type_source:
            return unknown("incomparable_event_types")
        matches.append(dict(sourceSha256=digest(event.source), referenceSha256=digest(event.reference),
                            typeSha256=digest(row.event_type), typeSourceSha256=digest(row.type_source),
                            validFrom=start, validUntil=end, knownAt=known, classifiedAt=row.classified_at))
    before, *after = matches
    same = any(e["typeSha256"] == before["typeSha256"] for e in after)
    return dict(origin="synthetic", status="complete" if after else "empty", knownAt=page["knownAt"],
                serviceSha256=page["serviceSha256"], retired=page["retired"], successor=page["successor"],
                selectedFailure=page["selectedFailure"], firstRequest=page["firstRequest"],
                selectedEvent=before, successorEvents=after, typeComparison="same" if same else
                ("different" if after else "none"), sameEvent="unknown", causation="unknown")


@dataclass(frozen=True)
class EventCollectionWindow:
    """A complete synthetic register for one generation and vocabulary, in whole UTC seconds."""
    execution: Execution
    asset: tuple
    generation: str
    type_source: str
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


def query_cut_successor_event_intervals(collection, *, event_recurrence_page=None, collection_windows=None,
                                        other_retired_events=None, **context):
    """Include both failure seconds. Only explicit collection windows support negative evidence."""
    page = query_cut_successor_event_recurrence(collection, **context)
    if "typeComparison" not in page:
        return page
    if json.dumps(page, sort_keys=True) != json.dumps(event_recurrence_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_recurrence"))
    gap = dict(origin="synthetic", status="partial", reason="interval_gap")
    if any(not isinstance(rows, (list, tuple)) or len(rows) > 100
           for rows in (collection_windows, other_retired_events)):
        return gap
    selected = context["selected_classification"]
    old, new = selected.event, context["successor_uses"][0]
    scopes = [(old.execution, old.asset, old.generation), (new.link.execution, new.claim.resource, new.generation)]
    switch = page["retired"]["validUntil"]
    bounds = [(page["selectedFailure"]["occurredAt"], switch), (switch, page["firstRequest"]["occurredAt"] + 1)]
    windows, events = [[], []], [[], []]
    digest = _call_evidence_digest
    for row in collection_windows:
        if not isinstance(row, EventCollectionWindow):
            return gap
        scope = row.execution, row.asset, row.generation
        if scope not in scopes or row.type_source != selected.type_source:
            return dict(gap, reason="collection_binding_mismatch")
        if (not isinstance(row.source, str) or not row.source.strip()
                or not all(type(t) is int for t in (row.valid_from, row.valid_until, row.collected_at))
                or not 0 <= row.valid_from < row.valid_until <= row.collected_at + 1
                or row.collected_at > page["knownAt"]):
            return gap
        windows[scopes.index(scope)].append(row)
    seen = {}
    for i, rows in enumerate(([selected, *other_retired_events], context["successor_events"])):
        for row in rows:
            if not isinstance(row, ClassifiedAssetEvent) or not isinstance(row.event, SharedAssetEvent):
                return gap
            e = row.event
            if (e.execution, e.asset, e.generation) != scopes[i]:
                return dict(gap, reason="event_binding_mismatch")
            if (not all(isinstance(s, str) and s.strip() for s in (e.source, e.reference, row.event_type))
                    or row.type_source != selected.type_source):
                return dict(gap, reason="incomparable_event_types")
            if (not all(type(t) is int for t in (e.valid_from, e.valid_until, e.known_at, row.classified_at))
                    or not 0 <= e.valid_from < e.valid_until or not e.valid_from <= e.known_at <= row.classified_at):
                return gap
            if row.classified_at > page["knownAt"]:
                return dict(gap, reason="late_event_type")
            key = e.source, e.reference
            if key in seen:
                if seen[key] != row:
                    return dict(origin="synthetic", status="conflict", reason="conflicting_event_type")
                continue
            seen[key] = row
            events[i].append(row)

    intervals, sources = [], []
    for i, (start, end) in enumerate(bounds):
        side = ("retired", "successor")[i]
        points = sorted({start, end} | {t for record in windows[i] + [r.event for r in events[i]]
                                        for t in (record.valid_from, record.valid_until) if start < t < end})
        refs = []
        for row in events[i]:
            e = row.event
            if e.valid_until <= start or end <= e.valid_from:
                continue
            refs.append((e, len(sources), row.event_type == selected.event_type))
            sources.append(dict(sourceSha256=digest(e.source), referenceSha256=digest(e.reference),
                                typeSha256=digest(row.event_type), classifiedAt=row.classified_at))
        for left, right in zip(points, points[1:]):
            coverage = sorted({digest(w.source) for w in windows[i] if w.valid_from <= left < w.valid_until})
            active = [(index, same) for e, index, same in refs if e.valid_from <= left < e.valid_until]
            status = "observed" if any(same for _, same in active) else ("unobserved" if coverage else "gap")
            intervals.append(dict(side=side, validFrom=left, validUntil=right, status=status,
                                  coverageSources=coverage, eventIndexes=[index for index, _ in active]))
    complete = all(r["coverageSources"] for r in intervals)
    return dict(origin="synthetic", status="complete" if complete else "partial", knownAt=page["knownAt"],
                recurrenceSha256=digest(json.dumps(page, sort_keys=True)), typeSha256=page["selectedEvent"]["typeSha256"],
                typeSourceSha256=page["selectedEvent"]["typeSourceSha256"], intervals=intervals, events=sources,
                sameEvent="unknown", recovery="unknown", causation="unknown")


@dataclass(frozen=True)
class RequestCollectionWindow:
    """Complete service request register on one observed binding, in UTC seconds."""
    execution: Execution
    asset: tuple
    generation: str
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


def query_cut_interval_request_outcomes(collection, *, event_intervals_page=None, interval_requests=None,
                                        request_windows=None, interval_request_grants=(), **context):
    """Compare service requests with event intervals. Each grant covers all operations on one binding."""
    page = query_cut_successor_event_intervals(collection, **context)
    if "intervals" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(event_intervals_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_event_intervals"))
    recurrence = context["event_recurrence_page"]
    uses = {"retired": context["retired_use"], "successor": context["successor_uses"][0]}
    scopes = {(u.link.execution, u.claim.resource, u.generation): side for side, u in uses.items()}
    if not isinstance(interval_request_grants, (set, frozenset)) or not scopes.keys() <= interval_request_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="request_register_gap")
    if any(not isinstance(rows, (tuple, list)) or len(rows) > 100 for rows in (request_windows, interval_requests)):
        return gap
    digest = _call_evidence_digest
    cutoff = page["knownAt"]
    windows = {"retired": [], "successor": []}
    records = {}
    mismatch = dict(gap, reason="request_binding_mismatch")
    for row in request_windows:
        if not isinstance(row, RequestCollectionWindow):
            return gap
        scope = row.execution, row.asset, row.generation
        if (not all(type(t) is int for t in (row.valid_from, row.valid_until, row.collected_at))
                or not 0 <= row.valid_from < row.valid_until <= row.collected_at + 1
                or row.collected_at > cutoff or not isinstance(row.source, str) or not row.source.strip()):
            return gap
        side = next((side for key, side in scopes.items() if scope == key), None)
        if side is None:
            return mismatch
        windows[side].append(row)

    intervals = page["intervals"]
    refs = [[] for _ in intervals]
    for row in interval_requests:
        if not isinstance(row, ServiceOutcome) or not isinstance(row.request, Request):
            return gap
        req = row.request
        if (not all(isinstance(s, str) and s.strip() for s in (req.source, req.request_id, row.operation))
                or row.outcome not in ("success", "failure")
                or type(req.occurred_at) is not int or type(req.collected_at) is not int
                or not 0 <= req.occurred_at <= req.collected_at):
            return gap
        if req.collected_at > cutoff:
            return dict(gap, reason="late_interval_request")
        index = next((i for i, r in enumerate(intervals) if r["validFrom"] <= req.occurred_at < r["validUntil"]), None)
        if index is None:
            return dict(gap, reason="request_outside_intervals")
        use = uses[intervals[index]["side"]]
        if (row.execution, row.asset, row.generation, req.resource) != (
                use.link.execution, use.claim.resource, use.generation, use.link.execution.resource):
            return mismatch
        key = digest(req.source), digest(req.request_id)
        if key in records:
            if records[key] != row:
                return dict(origin="synthetic", status="conflict", reason="conflicting_interval_request")
            continue
        records[key] = row
        refs[index].append(dict(sourceSha256=key[0], referenceSha256=key[1], operationSha256=digest(row.operation),
                                occurredAt=req.occurred_at, collectedAt=req.collected_at, outcome=row.outcome))

    for name, index in (("selectedFailure", 0), ("firstRequest", -1)):
        anchor = recurrence[name]
        if not any(all(ref[k] == anchor[k] for k in ("sourceSha256", "referenceSha256", "occurredAt",
                                                    "collectedAt", "outcome"))
                   and ref["operationSha256"] == recurrence["selectedFailure"]["operationSha256"]
                   for ref in refs[index]):
            return dict(origin="synthetic", **_gap("unverified_request_anchor"))

    results = []
    for interval, requests in zip(intervals, refs):
        side, left, right = interval["side"], interval["validFrom"], interval["validUntil"]
        cursor, sources = left, set()
        for window in sorted(windows[side], key=lambda w: w.valid_from):
            if window.valid_from >= right or window.valid_until <= left:
                continue
            sources.add(digest(window.source))
            if window.valid_from <= cursor:
                cursor = max(cursor, window.valid_until)
        status = ("complete" if requests else "empty") if cursor >= right else "gap"
        results.append(dict(side=side, generationSha256=recurrence[side]["generationSha256"],
                            validFrom=left, validUntil=right, eventStatus=interval["status"], status=status,
                            coverageSources=sorted(sources), requests=requests))
    partial = page["status"] != "complete" or any(r["status"] == "gap" for r in results)
    return dict(origin="synthetic", status="partial" if partial else "complete", knownAt=cutoff,
                serviceSha256=recurrence["serviceSha256"], intervalsSha256=digest(encoded), intervals=results,
                recovery="unknown", causation="unknown")


@dataclass(frozen=True)
class IntervalRetryEvidence:
    """A source assertion about a specific pair, not a classification of the whole operation."""
    prior: ServiceOutcome
    following: ServiceOutcome
    relation: str
    source: str
    reference: str
    known_at: int


def query_cut_interval_retry_lineage(collection, *, request_outcomes_page=None, retry_pair=None,
                                     retry_records=None, retry_grants=(), **context):
    """Replay the register first. Separate relation grants cover both endpoint bindings.

    Only strictly ordered observations can form edges. This rules out cycles even
    across generations. Independent means independent of this particular failure.
    """
    page = query_cut_interval_request_outcomes(collection, **context)
    if "intervals" not in page:
        return page
    grants = context["interval_request_grants"]
    bindings = {(r.execution, r.asset, r.generation) for r in context["interval_requests"]}
    if not isinstance(retry_grants, (set, frozenset)) or not bindings <= retry_grants & grants:
        return dict(origin="synthetic", status="restricted")
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(request_outcomes_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_request_outcomes"))
    unknown = dict(origin="synthetic", **_gap("missing_retry_evidence"))
    if (not isinstance(retry_records, (list, tuple)) or len(retry_records) > 100
            or not isinstance(retry_pair, (tuple, list)) or len(retry_pair) != 2):
        return unknown
    digest = _call_evidence_digest
    requests = context["interval_requests"]

    def endpoints(prior, following):
        if (not isinstance(prior, ServiceOutcome) or not isinstance(following, ServiceOutcome)
                or prior not in requests or following not in requests
                or prior.outcome != "failure" or prior.operation != following.operation
                or prior.request.occurred_at >= following.request.occurred_at):
            return None
        return tuple((row.request.source, row.request.request_id) for row in (prior, following))

    mismatch = dict(unknown, reason="retry_endpoint_mismatch")
    selected = endpoints(*retry_pair)
    if not selected:
        return mismatch
    conflict = dict(origin="synthetic", status="conflict", reason="conflicting_retry_evidence")
    sources, relations, parents = {}, {}, {}
    for row in retry_records:
        if (not isinstance(row, IntervalRetryEvidence) or row.relation not in ("retry", "independent")
                or not all(isinstance(v, str) and v.strip() for v in (row.source, row.reference))
                or type(row.known_at) is not int):
            return unknown
        pair = endpoints(row.prior, row.following)
        if not pair or row.known_at < max(row.prior.request.collected_at, row.following.request.collected_at):
            return mismatch
        if row.known_at > page["knownAt"]:
            return dict(unknown, reason="late_retry_evidence")
        identity = row.source, row.reference
        if (sources.setdefault(identity, row) != row or relations.setdefault(pair, row.relation) != row.relation
                or (row.relation == "retry" and parents.setdefault(pair[1], pair[0]) != pair[0])):
            return conflict
    if selected not in relations:
        return unknown
    evidence = [dict(sourceSha256=digest(source), referenceSha256=digest(ref), knownAt=row.known_at)
                for (source, ref), row in sorted(sources.items()) if (row.prior, row.following) == tuple(retry_pair)]

    def endpoint(row):
        return dict(sourceSha256=digest(row.request.source), referenceSha256=digest(row.request.request_id),
                    generationSha256=digest(row.generation), occurredAt=row.request.occurred_at, outcome=row.outcome)

    prior, following = retry_pair
    return dict(origin="synthetic", status=page["status"], requestOutcomesSha256=digest(encoded),
                knownAt=page["knownAt"], prior=endpoint(prior), following=endpoint(following),
                relation=relations[selected], evidence=evidence, recovery="unknown", causation="unknown")


@dataclass(frozen=True)
class RetryExecutionMapping:
    """One observed request-to-execution mapping in a preauthorized register."""
    request: Request
    use: AssetUse


def query_cut_retry_execution_paths(collection, *, lineage_page=None, execution_mappings=None,
                                    retry_execution_grants=(), execution_coverage="unknown", **context):
    """Replay both registers, then require a unique mapping per retry endpoint."""
    lineage = query_cut_interval_retry_lineage(collection, **context)
    if "relation" not in lineage:
        return lineage
    encoded = json.dumps(lineage, sort_keys=True)
    if encoded != json.dumps(lineage_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_retry_lineage"))
    if lineage["relation"] != "retry":
        return dict(origin="synthetic", **_gap("independent_request"))
    pair = context["retry_pair"]
    grants = {(row.execution, row.asset, row.generation) for row in pair}
    if not isinstance(retry_execution_grants, (set, frozenset)) or not grants <= retry_execution_grants:
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="execution_mapping_gap")
    if (execution_coverage != "complete" or not isinstance(execution_mappings, (list, tuple))
            or len(execution_mappings) > 100):
        return gap
    by_request = {}
    for mapping in execution_mappings:
        if not isinstance(mapping, RetryExecutionMapping) or not isinstance(mapping.request, Request):
            return gap
        req = mapping.request
        if not all(isinstance(v, str) and v.strip() for v in (req.source, req.request_id)):
            return gap
        key = req.source, req.request_id
        if by_request.setdefault(key, mapping) != mapping:
            return dict(origin="synthetic", status="conflict", reason="ambiguous_execution_path")

    # The replay above validated the exact scope, observed links, asset claims,
    # and knowledge times. Reject even a plausible substitute for either use.
    uses = (context["retired_use"], context["successor_uses"][0])
    paths = {}
    digest = _call_evidence_digest
    for name, row in zip(("prior", "following"), pair):
        req = row.request
        mapping = by_request.get((req.source, req.request_id))
        if mapping is None:
            return gap
        use = mapping.use
        if (mapping.request != req or use not in uses
                or (use.link.execution, use.claim.resource, use.generation) !=
                (row.execution, row.asset, row.generation)
                or any(not r.valid_from <= req.occurred_at < r.valid_until for r in (use.link, use.claim))):
            return dict(origin="synthetic", **_gap("execution_binding_mismatch"))
        run = row.execution
        paths[name] = dict(**lineage[name], collectedAt=req.collected_at,
                           buildIdentitySha256=digest(run.build), deploymentSha256=digest(run.deployment),
                           workloadSha256=_asset_digest(run.resource), assetSha256=_asset_digest(row.asset),
                           linkSourceSha256=digest(use.link.source), assetSourceSha256=digest(use.claim.source),
                           linkKnownAt=use.link.collected_at, assetKnownAt=use.claim.collected_at,
                           validFrom=max(use.link.valid_from, use.claim.valid_from),
                           validUntil=min(use.link.valid_until, use.claim.valid_until))
    before, after = pair
    return dict(origin="synthetic", status=lineage["status"], knownAt=lineage["knownAt"],
                lineageSha256=digest(encoded), serviceSha256=context["request_outcomes_page"]["serviceSha256"],
                buildChanged=before.execution.build != after.execution.build,
                deploymentChanged=before.execution.deployment != after.execution.deployment,
                assetChanged=(before.asset, before.generation) != (after.asset, after.generation),
                recovery="unknown", causation="unknown", **paths)


def _inventory_sets(runs, inventories, inventory_grants, known_at):
    """Compare only complete, authorized inventories available by the cutoff."""
    if not isinstance(inventory_grants, (set, frozenset)) or not set(runs.values()) <= inventory_grants:
        return dict(origin="synthetic", status="restricted")
    digest = _call_evidence_digest
    gap = dict(origin="synthetic", status="partial", reason="inventory_gap")
    if not isinstance(inventories, (list, tuple)) or len(inventories) > 50:
        return gap
    packages, provenance = {}, {}
    for side, run in runs.items():
        sources = set()
        for item in inventories:
            if not isinstance(item, DependencyInventory) or not isinstance(item.execution, Execution):
                return gap
            if item.execution != run:
                continue
            if (type(item.known_at) is not int or item.known_at < 0
                    or not isinstance(item.source, str) or not item.source.strip()
                    or item.complete is not True or not isinstance(item.components, tuple)
                    or len(item.components) > 50):
                return gap
            if item.known_at > known_at:
                return dict(gap, reason="late_inventory")
            versions = {}
            for triple in item.components:
                if (not isinstance(triple, tuple) or len(triple) != 3
                        or not all(isinstance(s, str) and s.strip() for s in triple)):
                    return gap
                namespace, name, version = map(digest, triple)
                versions.setdefault((namespace, name), set()).add(version)
            if side in packages and packages[side] != versions:
                return dict(origin="synthetic", status="conflict", reason="conflicting_inventory")
            packages[side] = versions
            sources.add((digest(item.source), item.known_at))
        if not sources:
            return dict(gap, reason="missing_inventory")
        provenance[side] = [dict(sourceSha256=s, knownAt=t) for s, t in sorted(sources)]
    return dict(packages=packages, provenance=provenance)


def query_cut_retry_component_versions(collection, *, execution_paths_page=None, retry_package=None,
                                       retry_inventories=None, retry_inventory_grants=(), **context):
    """Compare a qualified package across replayed retry executions, without inferring use."""
    page = query_cut_retry_execution_paths(collection, **context)
    if "lineageSha256" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(execution_paths_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_execution_paths"))
    if (not isinstance(retry_package, tuple) or len(retry_package) != 2
            or not all(isinstance(v, str) and v.strip() for v in retry_package)):
        return dict(origin="synthetic", **_gap("missing_package_identity"))
    runs = {side: endpoint.execution for side, endpoint in zip(("prior", "following"), context["retry_pair"])}
    result = _inventory_sets(runs, retry_inventories, retry_inventory_grants, page["knownAt"])
    if "status" in result:
        return result
    packages = result["packages"]
    if not page["buildChanged"] and packages["prior"] != packages["following"]:
        return dict(origin="synthetic", status="conflict", reason="conflicting_inventory")
    digest = _call_evidence_digest
    key = tuple(map(digest, retry_package))
    sides = {}
    for side in runs:
        versions = sorted(packages[side].get(key, ()))
        sides[side] = dict(referenceSha256=page[side]["referenceSha256"],
                           buildIdentitySha256=page[side]["buildIdentitySha256"],
                           included=bool(versions), versionsSha256=versions,
                           inventories=result["provenance"][side])
    before, after = (sides[k]["versionsSha256"] for k in ("prior", "following"))
    change = ("absent" if not before and not after else "added" if not before else
              "removed" if not after else "unchanged" if before == after else "version_changed")
    return dict(origin="synthetic", status=page["status"], knownAt=page["knownAt"],
                executionPathsSha256=digest(encoded), namespaceSha256=key[0], nameSha256=key[1],
                buildChanged=page["buildChanged"], assetChanged=page["assetChanged"], change=change,
                execution="unknown", causation="unknown", recovery="unknown", **sides)


@dataclass(frozen=True)
class RetryComponentCall:
    """One package invocation attributed by a source to a specific request."""
    parent: ServiceOutcome
    component: tuple
    started_at: int
    ended_at: int
    source: str
    reference: str
    known_at: int


def query_cut_retry_component_calls(collection, *, component_versions_page=None,
                                    retry_component_calls=None, component_call_grants=(),
                                    component_call_coverage="unknown", **context):
    """Replay inventories before reading the pair's scoped call register.

    Coverage describes the supplied register, never all possible execution.
    Invocation intervals are half-open and must fit inside the observed binding.
    """
    page = query_cut_retry_component_versions(collection, **context)
    if "executionPathsSha256" not in page:
        return page
    pair = context["retry_pair"]
    if not isinstance(component_call_grants, (set, frozenset)) or not all(
            (r.execution, r.asset, r.generation) in component_call_grants for r in pair):
        return dict(origin="synthetic", status="restricted")
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(component_versions_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_component_versions"))
    gap = dict(origin="synthetic", status="partial", reason="component_call_gap")
    if (component_call_coverage != "complete" or not isinstance(retry_component_calls, (list, tuple))
            or len(retry_component_calls) > 100):
        return gap
    digest = _call_evidence_digest
    calls = {"prior": [], "following": []}
    seen = {}
    for call in retry_component_calls:
        if (not isinstance(call, RetryComponentCall) or not isinstance(call.parent, ServiceOutcome)
                or not isinstance(call.component, tuple) or len(call.component) != 3
                or not all(isinstance(v, str) and v.strip() for v in (*call.component, call.source, call.reference))
                or not all(type(t) is int for t in (call.started_at, call.ended_at, call.known_at))):
            return gap
        if call.parent not in pair or call.component[:2] != context["retry_package"]:
            return dict(gap, reason="component_call_binding_mismatch")
        side = "prior" if call.parent == pair[0] else "following"
        path = context["execution_paths_page"][side]
        version = digest(call.component[2])
        if version not in page[side]["versionsSha256"]:
            return dict(gap, reason="component_version_mismatch")
        if call.known_at > page["knownAt"]:
            return dict(gap, reason="late_component_call")
        if not (path["occurredAt"] <= call.started_at < call.ended_at <= path["validUntil"]
                and call.ended_at <= call.known_at):
            return dict(gap, reason="component_call_time_mismatch")
        key = call.source, call.reference
        if key in seen:
            if seen[key] != call:
                return dict(origin="synthetic", status="conflict", reason="conflicting_component_call")
            continue
        seen[key] = call
        calls[side].append(dict(versionSha256=version, startedAt=call.started_at, endedAt=call.ended_at,
                                sourceSha256=digest(call.source), referenceSha256=digest(call.reference),
                                knownAt=call.known_at))
    sides = {}
    for side, rows in calls.items():
        rows.sort(key=lambda r: (r["startedAt"], r["sourceSha256"], r["referenceSha256"]))
        sides[side] = dict(referenceSha256=page[side]["referenceSha256"], included=page[side]["included"],
                           observation="observed" if rows else "unobserved", calls=rows)
    return dict(origin="synthetic", status=page["status"], knownAt=page["knownAt"],
                componentVersionsSha256=digest(encoded), causation="unknown", recovery="unknown", **sides)


@dataclass(frozen=True)
class RetryComponentAccess:
    """A reported access, with explicit invocation and scoped target incarnation."""
    call: RetryComponentCall
    organization: str
    environment: str
    asset: tuple
    generation: str
    started_at: int
    ended_at: int
    source: str
    reference: str
    known_at: int


def query_cut_retry_component_targets(collection, *, component_calls_page=None,
                                      component_accesses=None, component_target_grants=(),
                                      component_access_coverage="unknown", **context):
    """Replay calls and compare directly observed targets, without inferring ownership."""
    page = query_cut_retry_component_calls(collection, **context)
    if "componentVersionsSha256" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(component_calls_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_component_calls"))
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(component_target_grants, (set, frozenset)) or not component_target_grants:
        return restricted
    gap = dict(origin="synthetic", status="partial", reason="component_access_gap")
    if (component_access_coverage != "complete" or not isinstance(component_accesses, (tuple, list))
            or len(component_accesses) > 100):
        return gap
    digest = _call_evidence_digest
    rows = {"prior": [], "following": []}
    targets = {side: set() for side in rows}
    seen = {}
    for item in component_accesses:
        if (not isinstance(item, RetryComponentAccess) or not isinstance(item.call, RetryComponentCall)
                or not isinstance(item.asset, tuple) or len(item.asset) != 3
                or not all(isinstance(s, str) and s.strip() for s in
                           (*item.asset, item.generation, item.source, item.reference))
                or not all(type(t) is int for t in (item.started_at, item.ended_at, item.known_at))):
            return gap
        call = item.call
        if call not in context["retry_component_calls"]:
            return dict(gap, reason="component_access_binding_mismatch")
        run = call.parent.execution
        if ((item.organization, item.environment) != (run.organization, run.environment)
                or (run, item.asset, item.generation) not in component_target_grants):
            return restricted
        if not (call.started_at <= item.started_at < item.ended_at <= call.ended_at
                and item.ended_at <= item.known_at <= page["knownAt"]):
            return dict(gap, reason="component_access_time_mismatch")
        key = item.source, item.reference
        if key in seen:
            if seen[key] != item:
                return dict(origin="synthetic", status="conflict", reason="conflicting_component_access")
            continue
        seen[key] = item
        side = "prior" if call.parent == context["retry_pair"][0] else "following"
        targets[side].add((item.asset, item.generation))
        rows[side].append(dict(callSourceSha256=digest(call.source), callReferenceSha256=digest(call.reference),
                               assetSha256=_asset_digest(item.asset), generationSha256=digest(item.generation),
                               startedAt=item.started_at, endedAt=item.ended_at, knownAt=item.known_at,
                               sourceSha256=digest(item.source), referenceSha256=digest(item.reference)))
    sides = {}
    for side, accesses in rows.items():
        accesses.sort(key=lambda r: (r["startedAt"], r["sourceSha256"], r["referenceSha256"]))
        sides[side] = dict(referenceSha256=page[side]["referenceSha256"], accesses=accesses,
                           observation="observed" if accesses else "unobserved")
    left, right = targets.values()
    relation = ("unknown" if not left or not right else "shared" if left == right else
                "overlap" if left & right else "replaced")
    return dict(origin="synthetic", status=page["status"], knownAt=page["knownAt"],
                componentCallsSha256=digest(encoded), relation=relation,
                causation="unknown", recovery="unknown", **sides)


@dataclass(frozen=True)
class ComponentTargetOwner:
    """Synthetic asset team assignment, independent of the calling service."""
    organization: str
    environment: str
    asset: tuple
    generation: str
    team: str
    source: str
    valid_from: int
    valid_until: int
    known_at: int


def _access_owner(access, claims, cutoff, role="target"):
    rows = [r for r in claims if r.valid_from < access.ended_at and access.started_at < r.valid_until]
    if not rows:
        return dict(status="unregistered")
    if any(r.known_at > cutoff for r in rows):
        return dict(status="partial", reason=f"late_{role}_owner")
    if any(r.valid_from > access.started_at or r.valid_until < access.ended_at for r in rows):
        return dict(status="partial", reason="owner_boundary_during_access")
    if len({r.team for r in rows}) != 1:
        return dict(status="conflict", reason=f"conflicting_{role}_owners")
    digest = _call_evidence_digest
    sources = sorted({(r.valid_from, r.valid_until, r.known_at, digest(r.source)) for r in rows})
    return dict(status="reported", teamSha256=digest(rows[0].team), claims=[
        dict(validFrom=start, validUntil=end, knownAt=known, sourceSha256=source)
        for start, end, known, source in sources])


def query_cut_retry_component_target_owners(collection, *, component_targets_page=None,
                                            target_owners=None, target_owner_grants=(),
                                            target_owner_coverage="unknown", **context):
    """Require full-interval claims for every access before comparing asset teams."""
    page = query_cut_retry_component_targets(collection, **context)
    if "componentCallsSha256" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(component_targets_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_component_targets"))
    restricted = dict(origin="synthetic", status="restricted")
    if not isinstance(target_owner_grants, (set, frozenset)) or not target_owner_grants:
        return restricted
    digest = _call_evidence_digest
    accesses, history = {}, {}
    for item in context["component_accesses"]:
        if (item.call.parent.execution, item.asset, item.generation) not in target_owner_grants:
            return restricted
        key = item.organization, item.environment, item.asset, item.generation
        history[key] = []
        accesses[digest(item.source), digest(item.reference)] = item, key
    gap = dict(origin="synthetic", status="partial", reason="target_owner_gap")
    if (target_owner_coverage != "complete" or not isinstance(target_owners, (list, tuple))
            or len(target_owners) > 100):
        return gap
    for row in target_owners:
        if (not isinstance(row, ComponentTargetOwner) or not isinstance(row.asset, tuple)
                or len(row.asset) != 3 or not all(isinstance(s, str) and s.strip() for s in
                    (row.organization, row.environment, *row.asset, row.generation, row.team, row.source))
                or not all(type(t) is int and t >= 0 for t in (row.valid_from, row.valid_until, row.known_at))
                or row.valid_from >= row.valid_until):
            return gap
        key = row.organization, row.environment, row.asset, row.generation
        if key not in history:
            return dict(gap, reason="target_owner_scope_mismatch")
        history[key].append(row)
    sides, assignments = {}, {}
    for side in ("prior", "following"):
        owners, teams = [], {}
        for row in page[side]["accesses"]:
            item, key = accesses[row["sourceSha256"], row["referenceSha256"]]
            owner = _access_owner(item, history[key], page["knownAt"])
            if owner["status"] in ("partial", "conflict"):
                return dict(origin="synthetic", **owner)
            teams.setdefault(key, set()).add(owner.get("teamSha256"))
            owners.append(dict(accessSourceSha256=row["sourceSha256"],
                               accessReferenceSha256=row["referenceSha256"], **owner))
        assignments[side] = teams
        sides[side] = dict(observation=page[side]["observation"], owners=owners)
    left, right = assignments.values()
    relation = "unknown"
    if page["relation"] == "replaced":
        relation = "target_replaced"
    elif left and left.keys() == right.keys() and all(
            len(teams) == 1 and None not in teams for teams in (*left.values(), *right.values())):
        relation = "same_team" if left == right else "team_changed"
    return dict(origin="synthetic", status=page["status"], knownAt=page["knownAt"],
                componentTargetsSha256=digest(encoded), relation=relation,
                serviceTeam="unknown", causation="unknown", recovery="unknown", **sides)


@dataclass(frozen=True)
class RetryDeploymentOwner:
    """The execution includes the running build, deployment and workload generation."""
    execution: Execution
    team: str
    source: str
    valid_from: int
    valid_until: int
    known_at: int


def query_cut_retry_component_target_teams(collection, *, component_owners_page=None,
                                           deployment_owners=None, deployment_owner_grants=(),
                                           deployment_owner_coverage="unknown", **context):
    """Compare service and asset teams for each access, without assigning fault."""
    page = query_cut_retry_component_target_owners(collection, **context)
    if "componentTargetsSha256" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(component_owners_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_component_owners"))
    history = {row.execution: [] for row in context["retry_pair"]}
    if (not isinstance(deployment_owner_grants, (set, frozenset))
            or not history.keys() <= deployment_owner_grants):
        return dict(origin="synthetic", status="restricted")
    gap = dict(origin="synthetic", status="partial", reason="deployment_owner_gap")
    if (deployment_owner_coverage != "complete" or not isinstance(deployment_owners, (list, tuple))
            or len(deployment_owners) > 100):
        return gap
    for row in deployment_owners:
        if (not isinstance(row, RetryDeploymentOwner) or not isinstance(row.execution, Execution)
                or not all(isinstance(s, str) and s.strip() for s in (row.source, row.team))
                or not all(type(t) is int and t >= 0 for t in (row.valid_from, row.valid_until, row.known_at))
                or row.valid_from >= row.valid_until):
            return gap
        if row.execution not in tuple(history):
            return dict(gap, reason="deployment_owner_scope_mismatch")
        history[row.execution].append(row)

    digest = _call_evidence_digest
    accesses = {(digest(a.source), digest(a.reference)): a for a in context["component_accesses"]}
    sides = {}
    for side, request in zip(("prior", "following"), context["retry_pair"]):
        run = request.execution
        teams = []
        for owner in page[side]["owners"]:
            access = accesses[owner["accessSourceSha256"], owner["accessReferenceSha256"]]
            service = _access_owner(access, history[run], page["knownAt"], "deployment")
            if service["status"] in ("partial", "conflict"):
                return dict(origin="synthetic", **service)
            relation = "unknown"
            if owner["status"] == service["status"] == "reported":
                relation = "same_team" if owner["teamSha256"] == service["teamSha256"] else "different_teams"
            teams.append(dict(assetOwner=owner, deploymentOwner=service, relation=relation,
                              callSourceSha256=digest(access.call.source),
                              callReferenceSha256=digest(access.call.reference)))
        sides[side] = dict(observation=page[side]["observation"], teams=teams,
                           requestReferenceSha256=context["component_targets_page"][side]["referenceSha256"],
                           serviceSha256=digest(run.service), buildIdentitySha256=digest(run.build),
                           deploymentSha256=digest(run.deployment), workloadSha256=_asset_digest(run.resource))
    return dict(origin="synthetic", status=page["status"], knownAt=page["knownAt"],
                componentOwnersSha256=digest(encoded), causation="unknown", recovery="unknown", **sides)


@dataclass(frozen=True)
class RetryTeamTransfer:
    """Direct handover for one historical access and role, with its full execution scope."""
    access: RetryComponentAccess
    role: str
    predecessor: str
    successor: str
    source: str
    valid_from: int
    valid_until: int
    known_at: int


def query_cut_retry_target_team_successors(collection, *, component_teams_page=None,
                                           investigation_at=None, transfers=None,
                                           transfer_grants=(), transfer_coverage="unknown", **context):
    """Resolve direct successors as of the investigation, never infer continuity from silence."""
    page = query_cut_retry_component_target_teams(collection, **context)
    if "componentOwnersSha256" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    if encoded != json.dumps(component_teams_page, sort_keys=True):
        return dict(origin="synthetic", **_gap("unverified_component_teams"))
    roles = ("deployment", "asset")
    digest = _call_evidence_digest
    accesses = {}
    for item in context["component_accesses"]:
        if not isinstance(transfer_grants, (set, frozenset)) or any(
                (item.call.parent.execution, item.asset, item.generation, role) not in transfer_grants
                for role in roles):
            return dict(origin="synthetic", status="restricted")
        accesses[digest(item.source), digest(item.reference)] = item
    gap = dict(origin="synthetic", status="partial", reason="transfer_gap")
    if (type(investigation_at) is not int or investigation_at < page["knownAt"]
            or transfer_coverage != "complete" or not isinstance(transfers, (list, tuple))
            or len(transfers) > 100):
        return gap
    active = {}
    for row in transfers:
        if (not isinstance(row, RetryTeamTransfer) or row.role not in roles
                or not all(isinstance(s, str) and s.strip() for s in (row.predecessor, row.successor, row.source))
                or row.predecessor == row.successor
                or not all(type(t) is int and t >= 0 for t in (row.valid_from, row.valid_until, row.known_at))
                or row.valid_from >= row.valid_until):
            return gap
        if row.access not in accesses.values() or row.valid_from < row.access.ended_at:
            return dict(gap, reason="transfer_scope_mismatch")
        if row.valid_from <= investigation_at < row.valid_until:
            if row.known_at > investigation_at:
                return dict(gap, reason="late_transfer")
            key = digest(row.access.source), digest(row.access.reference), row.role
            if key in active:
                return dict(origin="synthetic", status="conflict", reason="overlapping_transfers")
            active[key] = row

    sides = {}
    for side in ("prior", "following"):
        rows = []
        for team in page[side]["teams"]:
            owner = team["assetOwner"]
            result = dict(accessSourceSha256=owner["accessSourceSha256"],
                          accessReferenceSha256=owner["accessReferenceSha256"],
                          callReferenceSha256=team["callReferenceSha256"],
                          callSourceSha256=team["callSourceSha256"])
            for role in roles:
                previous = team[role + "Owner"].get("teamSha256")
                transfer = active.get((owner["accessSourceSha256"], owner["accessReferenceSha256"], role))
                if transfer is None:
                    result[role] = dict(status="unregistered" if previous else "unknown")
                elif digest(transfer.predecessor) != previous:
                    return dict(gap, reason="predecessor_mismatch")
                else:
                    result[role] = dict(status="reported", predecessorSha256=previous,
                                        teamSha256=digest(transfer.successor), sourceSha256=digest(transfer.source),
                                        validFrom=transfer.valid_from, validUntil=transfer.valid_until,
                                        knownAt=transfer.known_at)
            rows.append(result)
        sides[side] = dict(requestReferenceSha256=page[side]["requestReferenceSha256"],
                           observation=page[side]["observation"], successors=rows)
    return dict(origin="synthetic", status=page["status"], investigationAt=investigation_at,
                componentTeamsSha256=digest(encoded), causation="unknown", recovery="unknown", **sides)


@dataclass(frozen=True)
class RetryDutyShift:
    """A team's role-specific duty group for an exact observed access, not an individual."""
    access: RetryComponentAccess
    role: str
    team: str
    group: str
    source: str
    valid_from: int
    valid_until: int
    known_at: int


def query_cut_retry_successor_duty(collection, *, successors_page=None, duty_shifts=None,
                                   duty_grants=(), duty_coverage="unknown", **context):
    """Look up a group only after replaying the handover and checking current read grants."""
    page = query_cut_retry_target_team_successors(collection, **context)
    if "componentTeamsSha256" not in page:
        return page
    encoded = json.dumps(page, sort_keys=True)
    try:
        verified = encoded == json.dumps(successors_page, sort_keys=True)
    except (TypeError, ValueError, RecursionError):
        verified = False
    if not verified:
        return dict(origin="synthetic", **_gap("unverified_successors"))

    digest = _call_evidence_digest
    accesses = {(digest(a.source), digest(a.reference)): a for a in context["component_accesses"]}
    roles = ("deployment", "asset")
    expected = {}
    for side in ("prior", "following"):
        for entry in page[side]["successors"]:
            key = entry["accessSourceSha256"], entry["accessReferenceSha256"]
            access = accesses[key]
            for role in roles:
                handover = entry[role]
                if handover["status"] != "reported":
                    continue
                team = handover["teamSha256"]
                grant = (access.call.parent.execution, access.asset, access.generation, role, team)
                if not isinstance(duty_grants, (set, frozenset)) or grant not in duty_grants:
                    return dict(origin="synthetic", status="restricted")
                expected[key, role] = team

    at = page["investigationAt"]
    gap = dict(origin="synthetic", status="partial", reason="duty_gap")
    if duty_coverage != "complete" or not isinstance(duty_shifts, (list, tuple)) or len(duty_shifts) > 100:
        return gap
    active = {}
    for shift in duty_shifts:
        if (not isinstance(shift, RetryDutyShift) or shift.role not in roles
                or not all(isinstance(s, str) and s.strip() for s in (shift.team, shift.group, shift.source))
                or not all(type(t) is int and t >= 0 for t in (shift.valid_from, shift.valid_until, shift.known_at))
                or shift.valid_from >= shift.valid_until):
            return gap
        if shift.access not in accesses.values():
            return dict(gap, reason="duty_scope_mismatch")
        key = digest(shift.access.source), digest(shift.access.reference)
        if expected.get((key, shift.role)) != digest(shift.team):
            return dict(gap, reason="duty_scope_mismatch")
        if shift.valid_from <= at < shift.valid_until:
            if shift.known_at > at:
                return dict(gap, reason="late_duty")
            if (key, shift.role) in active:
                return dict(origin="synthetic", status="conflict", reason="overlapping_duties")
            active[key, shift.role] = dict(status="reported", teamSha256=digest(shift.team),
                                           groupSha256=digest(shift.group), sourceSha256=digest(shift.source),
                                           validFrom=shift.valid_from, validUntil=shift.valid_until,
                                           knownAt=shift.known_at)
    if active.keys() != expected.keys():
        return gap

    sides = {}
    for side in ("prior", "following"):
        duties = []
        for entry in page[side]["successors"]:
            key = entry["accessSourceSha256"], entry["accessReferenceSha256"]
            result = {k: entry[k] for k in ("accessSourceSha256", "accessReferenceSha256",
                                            "callSourceSha256", "callReferenceSha256")}
            for role in roles:
                result[role] = active.get((key, role), dict(status=entry[role]["status"]))
            duties.append(result)
        sides[side] = dict(requestReferenceSha256=page[side]["requestReferenceSha256"],
                           observation=page[side]["observation"], duties=duties)
    return dict(origin="synthetic", status=page["status"], investigationAt=at,
                successorsSha256=digest(encoded), causation="unknown", recovery="unknown", **sides)


def query_rollback_route_assets(records, observations=(), decisions=(), *, occurrence,
                                known_at, execution_grants=(), source_grants=(), complete=False,
                                uses=(), claims=(), use_grants=()):
    """Compare catalog evidence for one routing decision and its observed execution.

    Supply the original rollback inputs, explicit AssetUse bindings and the
    independent catalog. A grant covers one execution, asset and incarnation.
    A mapping describes the deployment, never actual asset use or impact.
    """
    from .workload_evidence import query_rollback_routing

    page = query_rollback_routing(records, observations, decisions, known_at=known_at,
                                  execution_grants=execution_grants, source_grants=source_grants,
                                  complete=complete)
    if not page["phases"]:
        return dict(status=page["status"], reason=page["reason"])
    matches = [(phase, row) for phase in page["phases"] for row in phase["requests"]
               if row["occurrence"] == occurrence]
    if len(matches) != 1:
        return _gap("unique_occurrence_required")
    phase, row = matches[0]
    route = row["routing"]
    if route["status"] not in ("match", "mismatch"):
        return _gap("missing_decision")
    at = row["occurredAt"]

    def side(endpoint):
        run = Execution(page["organization"], page["environment"], page["service"],
                        endpoint["build"], endpoint["deployment"], tuple(endpoint["resource"]))
        return _rollback_assets_at(run, at, known_at, uses, claims, use_grants, source_grants)

    target, actual = side(route), side(phase)
    return dict(status=page["status"] if target["status"] == actual["status"] == "complete"
                else "partial", occurrence=occurrence, occurredAt=at, knownAt=known_at,
                routing=route["status"], target=target, actual=actual)


def _rollback_assets_at(run, at, cutoff, uses, claims, grants, sources):
    gap = _gap("unverified_mapping")
    restricted = dict(status="restricted")
    if (not isinstance(uses, (list, tuple)) or not isinstance(claims, (list, tuple))
            or not all(isinstance(c, AssetClaim) for c in claims)):
        return gap
    generations, mappings = {}, []
    for use in uses:
        if not isinstance(use, AssetUse) or not isinstance(use.link, Link):
            return gap
        link, claim = use.link, use.claim
        if link.execution != run:
            continue
        if (not isinstance(claim, AssetClaim) or not isinstance(claim.resource, tuple)
                or len(claim.resource) != 3 or not all(isinstance(s, str) and s.strip()
                    for s in (*claim.resource, use.generation, claim.source, link.source))
                or (claim.organization, claim.environment, claim.service, claim.deployment)
                != (run.organization, run.environment, run.service, run.deployment)):
            return gap
        if any(type(t) is not int for r in (link, claim)
               for t in (r.valid_from, r.valid_until, r.collected_at)):
            return gap
        if any(r.collected_at > cutoff or not r.valid_from <= at < r.valid_until
               for r in (link, claim)):
            continue
        if (not isinstance(grants, (set, frozenset))
                or (run, claim.resource, use.generation) not in grants
                or link.source not in sources or claim.source not in sources):
            return restricted
        if link.kind != "observed" or claim.kind != "observed":
            return gap
        catalog = query_assets([c for c in claims if c.resource == claim.resource],
                               organization=run.organization, environment=run.environment,
                               service=run.service, deployment=run.deployment, valid_at=at,
                               known_at=cutoff, claim_kind="observed", resource_id=claim.resource,
                               asset_grants={(run.organization, run.environment, claim.resource)})
        if (catalog["status"] == "conflict"
                or generations.setdefault(claim.resource, use.generation) != use.generation):
            return _gap("conflicting_mapping")
        if catalog["status"] != "complete" or claim not in catalog["assets"][0]["claims"]:
            return gap
        mappings.append(dict(asset=list(claim.resource), generation=use.generation,
                             linkSource=link.source, linkFrom=link.valid_from,
                             linkUntil=link.valid_until, linkCollectedAt=link.collected_at,
                             catalogSource=claim.source, validFrom=claim.valid_from,
                             validUntil=claim.valid_until, collectedAt=claim.collected_at))
    if not mappings:
        return gap
    return dict(status="complete", deployment=run.deployment, build=run.build,
                resource=list(run.resource), mappings=mappings)
