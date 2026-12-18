"""Compare an execution with caller-authorized synthetic deployment evidence."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Iterable, Optional, Tuple


@dataclass(frozen=True)
class Execution:
    organization: str
    environment: str
    service: str
    build: str
    deployment: str
    resource: Tuple[str, ...]


@dataclass(frozen=True)
class Link:
    execution: Execution
    kind: str
    source: str
    valid_from: int
    valid_until: int
    collected_at: int


def _present(*values):
    return all(isinstance(v, str) and v.strip() for v in values)


def _identified(resource):
    if not isinstance(resource, tuple) or not resource or not _present(*resource):
        return False
    if resource[0] in ("eks", "kubernetes"):
        return len(resource) == 3  # globally scoped cluster ID, Pod UID
    if resource[0] == "vm":
        return len(resource) == 4  # provider scope, instance ID, creation generation
    if resource[0] != "ecs" or len(resource) != 4:
        return False
    _, account, region, arn = resource
    parts = arn.split(":")
    if (len(parts) != 6 or parts[0] != "arn" or not parts[1].strip()
            or parts[2:5] != ["ecs", region, account]):
        return False
    path = parts[5].split("/")
    return len(path) in (2, 3) and path[0] == "task" and _present(*path[1:])


def _eligible(links, scope, valid_at, known_at, *, resource=None):
    """Yield visible links, marking incomplete evidence with None."""
    for link in links:
        target = link.execution
        if (target.organization, target.environment, target.service) != scope:
            continue
        if type(link.collected_at) is int and link.collected_at > known_at:
            continue
        # An unidentified resource could still belong to this request.
        if resource is not None and target.resource != resource and _identified(target.resource):
            continue
        if (type(link.valid_from) is not int or type(link.valid_until) is not int
                or link.valid_from >= link.valid_until):
            yield None
            continue
        if not link.valid_from <= valid_at < link.valid_until:
            continue
        if (type(link.collected_at) is not int or not _identified(target.resource)
                or not _present(target.build, target.deployment, link.source)
                or link.kind not in ("declared", "observed")):
            yield None
            continue
        yield link


_PREAUTHORIZED = object()
_ALL_REQUESTS = object()
_ALL_BUILDS = object()
_ALL_DEPLOYMENTS = object()
_ALL_DEPLOYMENT_RESOURCES = object()
_ALL_BUILD_RESOURCES = object()
_ALL_SOURCE_RESOURCES = object()
_ALL_DEPLOYMENT_BUILDS = object()
_ALL_DEPLOYMENT_SOURCES = object()
_ALL_DEPLOYMENT_BUILD_SOURCES = object()
_ALL_DEPLOYMENT_BUILD_RESOURCES = object()
_ALL_RESOURCES = object()
_ALL_PLATFORMS = object()
_ALL_CLUSTERS = object()
_ALL_ECS_ACCOUNTS = object()
_ALL_ECS_REGIONS = object()
_ALL_VM_SCOPES = object()
_ALL_VM_INSTANCES = object()
_ALL_SOURCES = object()


def _complete_execution(item):
    return (isinstance(item, Execution) and _identified(item.resource)
            and _present(item.organization, item.environment, item.service,
                         item.build, item.deployment))


def _execution_grants(execution_grants):
    if not isinstance(execution_grants, (list, tuple, set, frozenset)):
        raise ValueError("Expected an execution allowlist")
    if not all(map(_complete_execution, execution_grants)):
        raise ValueError("Expected fully identified executions")
    return frozenset(execution_grants)


def _granted_links(links, grants):
    return (link for link in links
            if _complete_execution(link.execution) and link.execution in grants)


def query_workload(links: Iterable[Link], execution: Execution, *,
                   valid_at: int, known_at: int, execution_grants=_PREAUTHORIZED) -> dict:
    """Only a complete observed link can confirm an exact execution."""
    if type(valid_at) is not int or type(known_at) is not int:
        raise ValueError("Expected integer time ticks")
    scope = execution.organization, execution.environment, execution.service
    if not _present(*scope):
        raise ValueError("Expected an explicit service scope")
    if not (_present(execution.build, execution.deployment)
            and _identified(execution.resource)):
        return dict(status="unknown", reason="execution_identity", evidence=[])

    if execution_grants is not _PREAUTHORIZED:
        grants = _execution_grants(execution_grants)
        if execution not in grants:
            return dict(status="restricted", reason="execution_scope", evidence=[])
        links = _granted_links(links, grants)

    evidence = []
    incomplete = mismatch = observed = False
    for link in _eligible(links, scope, valid_at, known_at):
        if link is None:
            incomplete = True
            continue
        if link.execution != execution:
            mismatch = True
            continue
        evidence.append(link)
        observed |= link.kind == "observed"

    if incomplete:
        return dict(status="partial", reason="incomplete_link", evidence=evidence)
    if observed:
        return dict(status="match", reason=None, evidence=evidence)
    reason = "declaration_only" if evidence else "identity_mismatch" if mismatch else "no_link"
    return dict(status="unknown", reason=reason, evidence=evidence)


def query_workload_page(links: Iterable[Link], *, organization, environment, service,
                        valid_at, known_at, grant_revision, limit, cursor=None,
                        execution_grants=_PREAUTHORIZED, kind=None, build=_ALL_BUILDS,
                        deployment=_ALL_DEPLOYMENTS, resource=_ALL_RESOURCES,
                        source=_ALL_SOURCES, platform=_ALL_PLATFORMS,
                        cluster_id=_ALL_CLUSTERS, ecs_account=_ALL_ECS_ACCOUNTS,
                        ecs_region=_ALL_ECS_REGIONS, vm_scope=_ALL_VM_SCOPES,
                        vm_instance_id=_ALL_VM_INSTANCES, collected_since=None,
                        deployment_resources=_ALL_DEPLOYMENT_RESOURCES,
                        build_resources=_ALL_BUILD_RESOURCES,
                        source_resources=_ALL_SOURCE_RESOURCES,
                        deployment_builds=_ALL_DEPLOYMENT_BUILDS,
                        deployment_sources=_ALL_DEPLOYMENT_SOURCES,
                        deployment_build_sources=_ALL_DEPLOYMENT_BUILD_SOURCES,
                        deployment_build_resources=_ALL_DEPLOYMENT_BUILD_RESOURCES):
    """Page authorized links valid at valid_at, optionally collected in (collected_since, known_at]."""
    if source is not _ALL_SOURCES and not _present(source):
        raise ValueError("Expected a nonblank source identifier")
    if resource is not _ALL_RESOURCES and not _identified(resource):
        raise ValueError("Expected a fully identified resource")
    if platform is not _ALL_PLATFORMS:
        if not _present(platform) or platform not in ("eks", "kubernetes", "ecs", "vm"):
            raise ValueError("Expected eks, kubernetes, ecs or vm")
        if resource is not _ALL_RESOURCES and resource[0] != platform:
            raise ValueError("Resource does not belong to the requested platform")
    if vm_scope is not _ALL_VM_SCOPES:
        if platform != "vm" or not _present(vm_scope):
            raise ValueError("Expected a nonblank provider scope with vm")
        if resource is not _ALL_RESOURCES and resource[1] != vm_scope:
            raise ValueError("Resource does not belong to the requested VM scope")
    if vm_instance_id is not _ALL_VM_INSTANCES:
        if vm_scope is _ALL_VM_SCOPES or not _present(vm_instance_id):
            raise ValueError("Expected a nonblank VM instance ID with a provider scope")
        if resource is not _ALL_RESOURCES and resource[2] != vm_instance_id:
            raise ValueError("Resource does not match the requested VM instance ID")
    if cluster_id is not _ALL_CLUSTERS:
        if platform not in ("eks", "kubernetes") or not _present(cluster_id):
            raise ValueError("Expected a cluster ID with eks or kubernetes")
        if resource is not _ALL_RESOURCES and resource[1] != cluster_id:
            raise ValueError("Resource does not belong to the requested cluster")
    if ecs_account is not _ALL_ECS_ACCOUNTS:
        if platform != "ecs" or not _present(ecs_account):
            raise ValueError("Expected a nonblank account with ecs")
        if resource is not _ALL_RESOURCES and resource[1] != ecs_account:
            raise ValueError("Resource does not belong to the requested ECS account")
    if ecs_region is not _ALL_ECS_REGIONS:
        if platform != "ecs" or not _present(ecs_region):
            raise ValueError("Expected a nonblank region with ecs")
        if resource is not _ALL_RESOURCES and resource[2] != ecs_region:
            raise ValueError("Resource does not belong to the requested ECS region")
    if build is not _ALL_BUILDS and not _present(build):
        raise ValueError("Expected a nonblank build identifier")
    if deployment is not _ALL_DEPLOYMENTS and not _present(deployment):
        raise ValueError("Expected a nonblank deployment identifier")

    def by_deployment(values, label, selected, all_values):
        if (not isinstance(values, (set, frozenset)) or not values
                or not all(isinstance(pair, tuple) and len(pair) == 2 and _present(*pair)
                           for pair in values)):
            raise ValueError(f"Expected a nonempty set of (deployment, {label}) pairs")
        grouped = {}
        for name, value in values:
            if ((deployment is _ALL_DEPLOYMENTS or deployment == name)
                    and (selected is all_values or selected == value)):
                grouped.setdefault(name, set()).add(value)
        return grouped

    builds = sources = None
    if deployment_builds is not _ALL_DEPLOYMENT_BUILDS:
        builds = by_deployment(deployment_builds, "build", build, _ALL_BUILDS)
        deployment_builds = frozenset(deployment_builds)
    if deployment_sources is not _ALL_DEPLOYMENT_SOURCES:
        sources = by_deployment(deployment_sources, "source", source, _ALL_SOURCES)
        deployment_sources = frozenset(deployment_sources)

    def compatible(group, name, value):
        return group is None or (name in group and (not _present(value) or value in group[name]))

    triples = None
    if deployment_build_sources is not _ALL_DEPLOYMENT_BUILD_SOURCES:
        if (not isinstance(deployment_build_sources, (set, frozenset)) or not deployment_build_sources
                or not all(isinstance(key, tuple) and len(key) == 3 and _present(*key)
                           for key in deployment_build_sources)):
            raise ValueError("Expected a nonempty set of (deployment, build, source) triples")
        deployment_build_sources = frozenset(deployment_build_sources)
        triples = {(name, version, provider) for name, version, provider in deployment_build_sources
                   if (deployment is _ALL_DEPLOYMENTS or deployment == name)
                   and (build is _ALL_BUILDS or build == version)
                   and (source is _ALL_SOURCES or source == provider)
                   and compatible(builds, name, version) and compatible(sources, name, provider)}

    resources = None

    def fits_resource(name, identity):
        return resources is None or (name in resources and (
            not _identified(identity) or identity in resources[name]))

    def fits_deployment(item, origin):
        if triples is not None:
            if _present(item.deployment, item.build, origin):
                return ((item.deployment, item.build, origin) in triples
                        and fits_resource(item.deployment, item.resource))
            # Grants omit the source. For gaps, all known fields must fit one triple.
            return any((not _present(item.deployment) or item.deployment == name)
                       and (not _present(item.build) or item.build == version)
                       and (not _present(origin) or origin == provider)
                       and fits_resource(name, item.resource)
                       for name, version, provider in triples)

        # A gap is relevant only if one deployment can satisfy all filters.
        names = builds if builds is not None else sources
        if resources is not None:
            names = resources
        if _present(item.deployment):
            names = (item.deployment,)
        return any(compatible(builds, name, item.build) and compatible(sources, name, origin)
                   and fits_resource(name, item.resource) for name in names)

    filter_combinations = builds is not None or sources is not None or triples is not None
    if kind not in (None, "declared", "observed"):
        raise ValueError("Expected declared or observed evidence")
    scope = organization, environment, service
    if not _present(*scope, grant_revision):
        raise ValueError("Expected a service scope and current grant revision")
    if (type(valid_at) is not int or type(known_at) is not int
            or type(limit) is not int or limit < 1):
        raise ValueError("Expected integer time ticks and a positive limit")
    if collected_since is not None and (
            type(collected_since) is not int or collected_since > known_at):
        raise ValueError("Expected integer collected_since at or before known_at")

    def matches_platform(identity):
        return ((platform is _ALL_PLATFORMS or identity[0] == platform)
                and (vm_scope is _ALL_VM_SCOPES or identity[1] == vm_scope)
                and (vm_instance_id is _ALL_VM_INSTANCES or identity[2] == vm_instance_id)
                and (cluster_id is _ALL_CLUSTERS or identity[1] == cluster_id)
                and (ecs_account is _ALL_ECS_ACCOUNTS or identity[1] == ecs_account)
                and (ecs_region is _ALL_ECS_REGIONS or identity[2] == ecs_region))

    def resource_pairs(values, label):
        if (not isinstance(values, (set, frozenset)) or not values
                or not all(isinstance(pair, tuple) and len(pair) == 2
                           and _present(pair[0]) and _identified(pair[1])
                           for pair in values)):
            raise ValueError(f"Expected a nonempty set of ({label}, resource) pairs")
        return frozenset(values)

    def selected_resource(identity):
        return (resource is _ALL_RESOURCES or resource == identity) and matches_platform(identity)

    if deployment_resources is not _ALL_DEPLOYMENT_RESOURCES:
        deployment_resources = resource_pairs(deployment_resources, "deployment")
        resources = {}
        for name, identity in deployment_resources:
            if ((deployment is _ALL_DEPLOYMENTS or deployment == name)
                    and selected_resource(identity)):
                resources.setdefault(name, set()).add(identity)
        filter_combinations = True

    pairs = None
    if build_resources is not _ALL_BUILD_RESOURCES:
        build_resources = resource_pairs(build_resources, "build")
        pairs = {(version, identity) for version, identity in build_resources
                 if (build is _ALL_BUILDS or build == version) and selected_resource(identity)}

    targets = None
    if deployment_build_resources is not _ALL_DEPLOYMENT_BUILD_RESOURCES:
        if (not isinstance(deployment_build_resources, (set, frozenset))
                or not deployment_build_resources
                or not all(isinstance(key, tuple) and len(key) == 3
                           and _present(*key[:2]) and _identified(key[2])
                           for key in deployment_build_resources)):
            raise ValueError("Expected a nonempty set of (deployment, build, resource) triples")
        deployment_build_resources = frozenset(deployment_build_resources)
        targets = {(name, version, identity)
                   for name, version, identity in deployment_build_resources
                   if (deployment is _ALL_DEPLOYMENTS or deployment == name)
                   and (build is _ALL_BUILDS or build == version)
                   and selected_resource(identity)
                   and (pairs is None or (version, identity) in pairs)}

    def fits_execution(item, origin):
        if targets is not None:
            if _complete_execution(item):
                return ((item.deployment, item.build, item.resource) in targets
                        and (not filter_combinations or fits_deployment(item, origin)))
            # Check all filters against one possible target, without repairing the evidence.
            return any((not _present(item.deployment) or item.deployment == name)
                       and (not _present(item.build) or item.build == version)
                       and (not _identified(item.resource) or item.resource == identity)
                       and (not filter_combinations or fits_deployment(
                           replace(item, deployment=name, build=version, resource=identity), origin))
                       for name, version, identity in targets)
        if pairs is None:
            return fits_deployment(item, origin)
        has_build = _present(item.build)
        has_resource = _identified(item.resource)
        if has_build and has_resource:
            return ((item.build, item.resource) in pairs
                    and (not filter_combinations or fits_deployment(item, origin)))
        # Only test feasibility. Never fill missing evidence in the returned link.
        return any((not has_build or item.build == version)
                   and (not has_resource or item.resource == identity)
                   and (not filter_combinations or fits_deployment(
                       replace(item, build=version, resource=identity), origin))
                   for version, identity in pairs)

    filter_links = filter_combinations or pairs is not None or targets is not None
    origins = None
    if source_resources is not _ALL_SOURCE_RESOURCES:
        source_resources = resource_pairs(source_resources, "source")
        origins = {(provider, identity) for provider, identity in source_resources
                   if (source is _ALL_SOURCES or provider == source) and selected_resource(identity)}

    def possible_link(item, origin=None):
        if origins is None:
            return not filter_links or fits_execution(item, origin)
        has_resource = _identified(item.resource)
        if has_resource and _present(origin):
            return ((origin, item.resource) in origins
                    and (not filter_links or fits_execution(item, origin)))
        # Grants lack a source. Test each feasible pair without filling gaps in returned rows.
        return any((not _present(origin) or origin == provider)
                   and (not has_resource or item.resource == identity)
                   and (not filter_links or fits_execution(replace(item, resource=identity), provider))
                   for provider, identity in origins)

    grants = None
    if execution_grants is not _PREAUTHORIZED:
        grants = _execution_grants(execution_grants)
        if cursor is None and not any(
                (item.organization, item.environment, item.service) == scope
                and (build is _ALL_BUILDS or item.build == build)
                and (deployment is _ALL_DEPLOYMENTS or item.deployment == deployment)
                and possible_link(item)
                and (resource is _ALL_RESOURCES or item.resource == resource)
                and matches_platform(item.resource)
                for item in grants):
            return dict(status="restricted", reason="execution_scope", evidence=[], cursor=None)
        links = _granted_links(links, grants)
    if collected_since is not None:
        # Undated links still need the scope and validity checks in _eligible.
        links = (link for link in links if type(link.collected_at) is not int
                 or link.collected_at > collected_since)
    if build is not _ALL_BUILDS:
        # Keep unidentified builds so eligible gaps still prevent a complete result.
        links = (link for link in links if link.execution.build == build
                 or not _present(link.execution.build))
    if deployment is not _ALL_DEPLOYMENTS:
        links = (link for link in links if link.execution.deployment == deployment
                 or not _present(link.execution.deployment))
    if filter_links or origins is not None:
        links = (link for link in links if possible_link(link.execution, link.source))
    if source is not _ALL_SOURCES:
        links = (link for link in links if link.source == source or not _present(link.source))
    if platform is not _ALL_PLATFORMS:
        links = (link for link in links if not _identified(link.execution.resource)
                 or matches_platform(link.execution.resource))
    snapshot = tuple(links)
    candidates = []
    incomplete = False
    selected = None if resource is _ALL_RESOURCES else resource
    for link in _eligible(snapshot, scope, valid_at, known_at, resource=selected):
        if link is None:
            incomplete = True
        elif kind is None or link.kind == kind:
            candidates.append(link)

    # Local consistency check only. Callers reapply grants on every read.
    context = (scope, valid_at, known_at, grant_revision, limit, snapshot)
    if collected_since is not None:
        context += (("collected_since", collected_since),)
    if kind is not None:
        context += (kind,)
    if build is not _ALL_BUILDS:
        context += (("build", build),)
    if deployment is not _ALL_DEPLOYMENTS:
        context += (("deployment", deployment),)
    if origins is not None:
        context += (("source_resources", sorted(source_resources)),)
    if pairs is not None:
        context += (("build_resources", sorted(build_resources)),)
    if resources is not None:
        context += (("deployment_resources", sorted(deployment_resources)),)
    if deployment_builds is not _ALL_DEPLOYMENT_BUILDS:
        context += (("deployment_builds", sorted(deployment_builds)),)
    if deployment_sources is not _ALL_DEPLOYMENT_SOURCES:
        context += (("deployment_sources", sorted(deployment_sources)),)
    if triples is not None:
        context += (("deployment_build_sources", sorted(deployment_build_sources)),)
    if targets is not None:
        context += (("deployment_build_resources", sorted(deployment_build_resources)),)
    if selected is not None:
        context += (("resource", selected),)
    if platform is not _ALL_PLATFORMS:
        context += (("platform", platform),)
    if vm_scope is not _ALL_VM_SCOPES:
        context += (("vm_scope", vm_scope),)
    if vm_instance_id is not _ALL_VM_INSTANCES:
        context += (("vm_instance_id", vm_instance_id),)
    if cluster_id is not _ALL_CLUSTERS:
        context += (("cluster_id", cluster_id),)
    if ecs_account is not _ALL_ECS_ACCOUNTS:
        context += (("ecs_account", ecs_account),)
    if ecs_region is not _ALL_ECS_REGIONS:
        context += (("ecs_region", ecs_region),)
    if source is not _ALL_SOURCES:
        context += (("source", source),)
    if grants is not None:
        context += (sorted(map(repr, grants)),)
    fingerprint = sha256(repr(context).encode()).hexdigest()
    start = 0
    if cursor is not None:
        if not isinstance(cursor, str):
            raise ValueError("Invalid continuation")
        for offset in range(limit, len(candidates), limit):
            if cursor == f"{fingerprint}.{offset}":
                start = offset
                break
        else:
            raise ValueError("Continuation does not match this query")

    end = start + limit
    more = end < len(candidates)
    status = "match" if candidates else "unknown"
    reason = None if candidates else "no_link"
    if incomplete:
        status, reason = "partial", "incomplete_link"
    if more:
        status, reason = "partial", "query_limit"
    return dict(status=status, reason=reason, evidence=candidates[start:end],
                cursor=f"{fingerprint}.{end}" if more else None)


@dataclass(frozen=True)
class Request:
    request_id: str
    occurred_at: int
    resource: Tuple[str, ...] = ()
    source: str = ""
    collected_at: Optional[int] = None
    container: str = ""


@dataclass(frozen=True)
class EcsImage(Link):
    """A container image linked to the build in execution, scoped to one task."""
    container: str
    revision: str
    digest: str


def _ecs_image(images, request, execution, known_at, grants):
    result = dict(status="unknown", reason="missing_container", evidence=[])
    if not _present(request.container):
        return result
    scope = execution.organization, execution.environment, execution.service
    relevant = (row for row in images if row.execution.resource == request.resource
                and (row.container == request.container or not _present(row.container)))
    incomplete = conflict = False
    identities = set()
    for row in relevant:
        # Keep the execution even when eligibility marks the evidence incomplete.
        eligible = next(_eligible((row,), scope, request.occurred_at, known_at), False)
        if eligible is False:
            continue
        if grants is not None and (not _complete_execution(row.execution)
                                   or row.execution not in grants):
            return dict(status="partial", reason="execution_scope", evidence=[])
        if eligible is None:
            incomplete = True
        elif row.kind == "observed":
            result["evidence"].append(row)
            if not _present(row.container, row.digest):
                incomplete = True
                continue
            conflict |= row.execution != execution
            identities.add(row.digest)
    if conflict or len(identities) > 1:
        result.update(status="conflict", reason="image_or_build_mismatch")
    elif incomplete:
        result.update(status="partial", reason="incomplete_image")
    elif identities:
        result.update(status="match", reason=None)
    else:
        result.update(reason="no_observed_image")
    return result


def _source_ticks(bounds, field):
    if bounds is None:
        return {}
    if not isinstance(bounds, Mapping) or not bounds:
        raise ValueError(f"Expected a nonempty {field} mapping")
    ticks = {}
    for source, tick in bounds.items():
        if not _present(source) or type(tick) is not int:
            raise ValueError(f"Expected nonblank sources and integer ticks for {field}")
        ticks[source] = tick
    return ticks


def _source_delays(bounds, field):
    if bounds is None:
        return {}
    if not isinstance(bounds, Mapping) or not bounds:
        raise ValueError(f"Expected a nonempty {field} mapping")
    delays = {}
    for source, delay in bounds.items():
        if not _present(source) or type(delay) is not int or delay < 0:
            raise ValueError("Expected nonblank sources and nonnegative integer delays")
        delays[source] = delay
    return delays


def query_workload_requests(requests: Iterable[Request], links: Iterable[Link], *,
                            organization, environment, service, known_at, ecs_images=None,
                            execution_grants=_PREAUTHORIZED, occurred_from=None,
                            occurred_until=None, request_ids=_ALL_REQUESTS,
                            request_pairs=_ALL_REQUESTS, request_sources=_ALL_REQUESTS,
                            request_triples=_ALL_REQUESTS, request_collected_since=None,
                            min_request_delay=None, max_request_delay=None,
                            request_source_max_delay=None, request_source_since=None,
                            request_source_until=None, request_source_min_delay=None,
                            request_source_occurred_from=None, request_source_occurred_until=None,
                            request_source_resources=_ALL_REQUESTS,
                            request_event_resources=_ALL_REQUESTS,
                            request_event_collections=_ALL_REQUESTS,
                            request_source_collections=_ALL_REQUESTS,
                            request_source_resource_collections=_ALL_REQUESTS):
    """Resolve pre-authorized requests from observed instances for one service.

    Select event ticks in [occurred_from, occurred_until), with either side
    unbounded by default. known_at independently limits visible evidence.
    request_source_occurred_from adds inclusive event starts for named sources.
    request_source_occurred_until adds exclusive ends to the same event window.
    Intersect nonempty sets of IDs, (ID, event tick) pairs and request sources.
    Triples bind each (ID, event tick) to its allowed observation sources.
    request_source_resources selects visible (source, full resource) pairs.
    request_event_resources selects visible (ID, event tick, full resource) triples.
    request_event_collections selects visible (ID, event tick, collection tick) triples.
    request_source_collections selects visible (source, collection tick) pairs.
    request_source_resource_collections binds each collection tick to both
    its observation source and full resource identity.
    request_collected_since excludes visible observations collected at or
    before that tick. Older links still resolve the execution at event time.
    request_source_since adds exclusive collection cutoffs for named sources.
    request_source_until adds inclusive upper bounds for requests only.
    Neither filter changes known_at for requests or execution links.
    min_request_delay and max_request_delay bound collection minus event
    ticks inclusively. Keep unresolved time and access restrictions visible.
    request_source_min_delay and request_source_max_delay intersect these
    bounds with inclusive limits for listed sources only.
    Only filter on sources of visible observations, never link sources. Preserve
    input order and repeated observations even when IDs are reused.
    """
    scope = organization, environment, service
    if not _present(*scope) or type(known_at) is not int:
        raise ValueError("Expected a service scope and integer knowledge cutoff")
    if request_collected_since is not None and (
            type(request_collected_since) is not int or request_collected_since >= known_at):
        raise ValueError("Expected integer request_collected_since before known_at")
    source_since = {}
    if request_source_since is not None:
        if not isinstance(request_source_since, Mapping) or not request_source_since:
            raise ValueError("Expected a nonempty request_source_since mapping")
        for source, tick in request_source_since.items():
            if not _present(source) or type(tick) is not int or tick >= known_at:
                raise ValueError("Expected nonblank sources and integer ticks before known_at")
            source_since[source] = tick
    source_until = _source_ticks(request_source_until, "request_source_until")
    event_starts = _source_ticks(request_source_occurred_from, "request_source_occurred_from")
    event_ends = _source_ticks(request_source_occurred_until, "request_source_occurred_until")
    if min_request_delay is not None and (
            type(min_request_delay) is not int or min_request_delay < 0):
        raise ValueError("Expected a nonnegative integer min_request_delay")
    if max_request_delay is not None:
        if type(max_request_delay) is not int or max_request_delay < 0:
            raise ValueError("Expected a nonnegative integer max_request_delay")
        if min_request_delay is not None and min_request_delay > max_request_delay:
            raise ValueError("min_request_delay exceeds max_request_delay")
    source_floors = _source_delays(request_source_min_delay, "request_source_min_delay")
    source_caps = _source_delays(request_source_max_delay, "request_source_max_delay")
    if request_ids is not _ALL_REQUESTS:
        if (not isinstance(request_ids, (set, frozenset)) or not request_ids
                or not all(_present(value) for value in request_ids)):
            raise ValueError("Expected a nonempty set of nonblank request IDs")
        request_ids = frozenset(request_ids)
    if request_sources is not _ALL_REQUESTS:
        if (not isinstance(request_sources, (set, frozenset)) or not request_sources
                or not all(_present(value) for value in request_sources)):
            raise ValueError("Expected a nonempty set of nonblank request sources")
        request_sources = frozenset(request_sources)
    if request_pairs is not _ALL_REQUESTS:
        if (not isinstance(request_pairs, (set, frozenset)) or not request_pairs
                or not all(isinstance(pair, tuple) and len(pair) == 2
                           and _present(pair[0]) and type(pair[1]) is int
                           for pair in request_pairs)):
            raise ValueError("Expected a nonempty set of (request ID, integer event time) pairs")
        request_pairs = frozenset(request_pairs)
    if request_source_resources is not _ALL_REQUESTS:
        if (not isinstance(request_source_resources, (set, frozenset)) or not request_source_resources
                or not all(isinstance(pair, tuple) and len(pair) == 2
                           and _present(pair[0]) and _identified(pair[1])
                           for pair in request_source_resources)):
            raise ValueError("Expected a nonempty set of (source, resource) pairs")
        request_source_resources = frozenset(request_source_resources)
    if request_event_resources is not _ALL_REQUESTS:
        if (not isinstance(request_event_resources, (set, frozenset)) or not request_event_resources
                or not all(isinstance(item, tuple) and len(item) == 3 and _present(item[0])
                           and type(item[1]) is int and _identified(item[2])
                           for item in request_event_resources)):
            raise ValueError("Expected a nonempty set of (request ID, integer event time, resource) triples")
        request_event_resources = frozenset(request_event_resources)
    if request_event_collections is not _ALL_REQUESTS:
        if (not isinstance(request_event_collections, (set, frozenset)) or not request_event_collections
                or not all(isinstance(item, tuple) and len(item) == 3 and _present(item[0])
                           and type(item[1]) is int and type(item[2]) is int
                           for item in request_event_collections)):
            raise ValueError("Expected a nonempty set of (request ID, integer event and collection times)")
        request_event_collections = frozenset(request_event_collections)
    if request_source_collections is not _ALL_REQUESTS:
        if (not isinstance(request_source_collections, (set, frozenset)) or not request_source_collections
                or not all(isinstance(pair, tuple) and len(pair) == 2
                           and _present(pair[0]) and type(pair[1]) is int
                           for pair in request_source_collections)):
            raise ValueError("Expected a nonempty set of (source, integer collection time) pairs")
        request_source_collections = frozenset(request_source_collections)
    if request_source_resource_collections is not _ALL_REQUESTS:
        selected = request_source_resource_collections
        if (not isinstance(selected, (set, frozenset)) or not selected
                or not all(isinstance(item, tuple) and len(item) == 3
                           and _present(item[0]) and _identified(item[1])
                           and type(item[2]) is int for item in selected)):
            raise ValueError("Expected a nonempty set of (source, resource, collection tick) triples")
        request_source_resource_collections = frozenset(selected)
    sources_by_event = {}
    if request_triples is not _ALL_REQUESTS:
        if not isinstance(request_triples, (set, frozenset)) or not request_triples:
            raise ValueError("Expected a nonempty set of request triples")
        for triple in request_triples:
            if (not isinstance(triple, tuple) or len(triple) != 3
                    or not _present(triple[0], triple[2]) or type(triple[1]) is not int):
                raise ValueError("Expected (request ID, integer event time, source)")
            sources_by_event.setdefault(triple[:2], set()).add(triple[2])
    if any(bound is not None and type(bound) is not int
           for bound in (occurred_from, occurred_until)):
        raise ValueError("Expected integer request time bounds")
    if occurred_from is not None and occurred_until is not None and occurred_from >= occurred_until:
        raise ValueError("Expected occurred_from before occurred_until")
    grants = None if execution_grants is _PREAUTHORIZED else _execution_grants(execution_grants)
    resources = {item.resource for item in grants or ()
                 if (item.organization, item.environment, item.service) == scope}
    snapshot = tuple(links)
    images = tuple(ecs_images) if ecs_images is not None else None
    results = []
    for request in requests:
        if not _present(request.request_id) or type(request.occurred_at) is not int:
            raise ValueError("Expected a request ID and integer event time")
        if request_ids is not _ALL_REQUESTS and request.request_id not in request_ids:
            continue
        event = request.request_id, request.occurred_at
        if request_pairs is not _ALL_REQUESTS and event not in request_pairs:
            continue
        if sources_by_event and event not in sources_by_event:
            continue
        if ((occurred_from is not None and request.occurred_at < occurred_from)
                or (occurred_until is not None and request.occurred_at >= occurred_until)):
            continue
        result = dict(request_id=request.request_id, occurred_at=request.occurred_at,
                      known_at=known_at, status="unknown", reason="no_observation",
                      observation=None, execution=None, evidence=[], pod_relation="unknown")
        results.append(result)
        collected = request.collected_at
        if (not _identified(request.resource) or not _present(request.source)
                or collected is None or (type(collected) is int and collected > known_at)):
            continue
        if grants is not None and request.resource not in resources:
            result.update(status="restricted", reason="execution_scope")
            continue
        if type(collected) is not int:
            result["reason"] = "invalid_collection_time"
            continue
        if collected < request.occurred_at:
            result["reason"] = "collection_before_event"
            continue
        if ((request_collected_since is not None and collected <= request_collected_since)
                or (request.source in event_starts and request.occurred_at < event_starts[request.source])
                or (request.source in event_ends and request.occurred_at >= event_ends[request.source])
                or (request.source in source_since and collected <= source_since[request.source])
                or collected > source_until.get(request.source, known_at)
                or (request_sources is not _ALL_REQUESTS and request.source not in request_sources)
                or (request_source_resources is not _ALL_REQUESTS
                    and (request.source, request.resource) not in request_source_resources)
                or (request_event_resources is not _ALL_REQUESTS
                    and (*event, request.resource) not in request_event_resources)
                or (request_event_collections is not _ALL_REQUESTS
                    and (*event, collected) not in request_event_collections)
                or (request_source_collections is not _ALL_REQUESTS
                    and (request.source, collected) not in request_source_collections)
                or (request_source_resource_collections is not _ALL_REQUESTS
                    and (request.source, request.resource, collected)
                    not in request_source_resource_collections)
                or (sources_by_event and request.source not in sources_by_event[event])):
            results.pop()
            continue
        result["observation"] = request
        delay = collected - request.occurred_at
        restricted = False
        incomplete = False
        observed = set()
        for link in _eligible(snapshot, scope, request.occurred_at, known_at, resource=request.resource):
            if link is None:
                incomplete = True
            elif grants is not None and link.execution not in grants:
                restricted = True
            else:
                result["evidence"].append(link)
                if link.kind == "observed":
                    observed.add(link.execution)
        if restricted:
            result.update(status="partial" if result["evidence"] else "restricted",
                          reason="execution_scope")
        elif ((min_request_delay is not None and delay < min_request_delay)
              or (max_request_delay is not None and delay > max_request_delay)
              or delay < source_floors.get(request.source, delay)
              or delay > source_caps.get(request.source, delay)):
            results.pop()
        elif len(observed) > 1:
            result.update(status="conflict", reason="multiple_executions")
        elif incomplete:
            result.update(status="partial", reason="incomplete_link")
        elif observed:
            result.update(status="match", reason=None, execution=observed.pop())
            if request.resource[0] in ("eks", "kubernetes"):
                result["pod_relation"] = "observed"
            elif request.resource[0] == "vm":
                result["pod_relation"] = "not_applicable"
            elif images is not None and request.resource[0] == "ecs":
                result["image"] = _ecs_image(images, request, result["execution"], known_at, grants)
                if result["image"]["reason"] == "execution_scope":
                    result.update(status="partial", reason="execution_scope", execution=None)
        else:
            result["reason"] = "declaration_only" if result["evidence"] else "no_link"
    return results


@dataclass(frozen=True)
class WorkloadSnapshot:
    """One service inventory. Slots are stable logical positions across snapshots."""
    organization: str
    environment: str
    service: str
    valid_at: int
    known_at: int
    slots: Mapping
    complete: bool = False


def query_resource_changes(before, after, *, execution_grants):
    """Compare observed assignments in two complete, authorized inventories.

    Created/deleted describe membership in the service inventory, not physical
    lifecycle events. Only an explicit, stable slot establishes replacement.
    """
    def unavailable(status, reason):
        return dict(status=status, reason=reason, changes=[])

    if not all(isinstance(s, WorkloadSnapshot) for s in (before, after)):
        return unavailable("unknown", "missing_snapshot")
    scope = before.organization, before.environment, before.service
    if not _present(*scope):
        return unavailable("unknown", "missing_scope")
    if scope != (after.organization, after.environment, after.service):
        return unavailable("mismatch", "service_scope")
    if (not all(type(t) is int for s in (before, after) for t in (s.valid_at, s.known_at))
            or before.valid_at >= after.valid_at or before.known_at > after.known_at
            or any(s.known_at < s.valid_at for s in (before, after))):
        return unavailable("unknown", "snapshot_time")
    grants = _execution_grants(execution_grants)
    if not any((g.organization, g.environment, g.service) == scope for g in grants):
        return unavailable("restricted", "execution_scope")
    inventories = []
    for snapshot in (before, after):
        if snapshot.complete is not True or not isinstance(snapshot.slots, Mapping):
            return unavailable("partial", "coverage")
        if len(snapshot.slots) > 100:
            return unavailable("partial", "inventory_limit")
        inventory = {}
        for slot, link in snapshot.slots.items():
            if (not _present(slot) or not isinstance(link, Link)
                    or not _complete_execution(link.execution)):
                return unavailable("partial", "incomplete_link")
            target = link.execution
            if target not in grants:
                return unavailable("restricted", "execution_scope")
            if (target.organization, target.environment, target.service) != scope:
                return unavailable("mismatch", "service_scope")
            if (link.kind != "observed" or not next(_eligible(
                    [link], scope, snapshot.valid_at, snapshot.known_at), None)):
                return unavailable("partial", "unobserved")
            if target.resource in inventory:
                return unavailable("partial", "ambiguous_assignment")
            inventory[target.resource] = dict(
                slot=slot, resource=list(target.resource), build=target.build,
                deployment=target.deployment, source=link.source, collectedAt=link.collected_at)
        inventories.append(inventory)

    old, new = inventories
    changes = []

    def record(kind, left, right):
        changes.append(dict(reference=f"R{len(changes) + 1}", kind=kind,
                            before=left, after=right))

    # A surviving resource moving between slots must not look like two replacements.
    for key in sorted(old.keys() & new.keys()):
        left, right = old.pop(key), new.pop(key)
        if left["slot"] != right["slot"] or left["deployment"] != right["deployment"]:
            record("moved", left, right)
        elif left["build"] != right["build"]:
            record("build_changed", left, right)
    removed = {row["slot"]: row for row in old.values()}
    added = {row["slot"]: row for row in new.values()}
    for slot in sorted(removed.keys() | added.keys()):
        left, right = removed.get(slot), added.get(slot)
        record("replaced" if left and right else "deleted" if left else "created", left, right)
    return dict(status="complete", organization=before.organization,
                environment=before.environment, service=before.service,
                validAt=[before.valid_at, after.valid_at], knownAt=[before.known_at, after.known_at],
                changes=changes)


@dataclass(frozen=True)
class Rollback:
    """An explicit rollback report with three observed execution intervals."""
    original: Link
    replacement: Link
    restored: Link
    source: str
    collected_at: int


@dataclass(frozen=True)
class RequestExecution:
    """Direct execution observation with an occurrence key unique in this rollback."""
    occurrence: str
    request: Request
    execution: Execution
    source: str
    collected_at: int


def query_rollback_requests(records, observations, *, known_at, execution_grants=(),
                            source_grants=(), complete=False):
    """Compare one rollback with its pre-scoped observations.

    Sequential runs accept (Execution, Request) pairs. Overlapping replacement
    and restoration require RequestExecution records for each sample. Their
    occurrence keys must be comparable across the authorized sources. Coverage
    applies to the supplied sample at the cutoff, never to incident recovery.
    """
    def unavailable(status, reason):
        return dict(status=status, reason=reason, phases=[])

    if type(known_at) is not int or not isinstance(records, (list, tuple)) or not records:
        return unavailable("unknown", "rollback_record")
    grants = _execution_grants(execution_grants)
    if not isinstance(source_grants, (tuple, list, set, frozenset)) or not all(
            _present(s) for s in source_grants):
        return unavailable("restricted", "source_scope")
    selected = None
    reports = []
    for record in records:
        if not isinstance(record, Rollback) or type(record.collected_at) is not int:
            return unavailable("unknown", "rollback_record")
        if record.collected_at > known_at:
            continue
        links = record.original, record.replacement, record.restored
        if not all(isinstance(link, Link) and _complete_execution(link.execution)
                   and _present(link.source) for link in links):
            return unavailable("partial", "incomplete_link")
        if (not _present(record.source) or record.source not in source_grants
                or any(link.source not in source_grants for link in links)):
            return unavailable("restricted", "source_scope")
        if any(link.execution not in grants for link in links):
            return unavailable("restricted", "execution_scope")
        runs = [link.execution for link in links]
        if len({(run.organization, run.environment, run.service) for run in runs}) != 1:
            return unavailable("mismatch", "service_scope")
        if (len({run.deployment for run in runs}) != 3
                or runs[0].build != runs[2].build):
            return unavailable("mismatch", "rollback_identity")
        if any(link.kind != "observed" or not all(type(t) is int for t in (
                link.valid_from, link.valid_until, link.collected_at))
               or link.valid_from >= link.valid_until
               or not link.valid_from <= link.collected_at <= known_at for link in links):
            return unavailable("partial", "unobserved_execution")
        if (links[0].valid_until > links[1].valid_from
                or links[1].valid_from >= links[2].valid_from
                or record.collected_at < links[2].valid_from):
            return unavailable("unknown", "rollback_time")
        if selected is not None and selected != links:
            return unavailable("conflict", "rollback_reports")
        selected = links
        reports.append(dict(source=record.source, collectedAt=record.collected_at))
    if selected is None:
        return unavailable("unknown", "rollback_record")
    if not isinstance(observations, (list, tuple)):
        return unavailable("partial", "missing_observations")

    phases = {}
    for name, link in zip(("original", "replacement", "restored"), selected):
        run = link.execution
        phases[run] = dict(phase=name, deployment=run.deployment, build=run.build,
                           resource=list(run.resource), source=link.source,
                           validFrom=link.valid_from, validUntil=link.valid_until,
                           collectedAt=link.collected_at, requests=[])
    partial = complete is not True
    overlap = selected[1].valid_until > selected[2].valid_from
    assignments = {}
    for item in observations:
        if overlap:
            if (not isinstance(item, RequestExecution) or not isinstance(item.request, Request)
                    or not _complete_execution(item.execution)
                    or not _present(item.occurrence, item.source)
                    or type(item.collected_at) is not int):
                partial = True
                continue
            run, request = item.execution, item.request
            if item.collected_at > known_at:
                partial = True
                continue
            if item.source not in source_grants or run not in grants:
                return unavailable("restricted", "direct_evidence_scope")
            if run not in phases:
                return unavailable("mismatch", "execution_identity")
        else:
            if (not isinstance(item, (list, tuple)) or len(item) != 2
                    or not _complete_execution(item[0]) or not isinstance(item[1], Request)):
                partial = True
                continue
            run, request = item
        if run not in phases:
            continue
        if type(request.collected_at) is int and request.collected_at > known_at:
            partial |= overlap
            continue
        if not _present(request.source, request.request_id) or type(request.occurred_at) is not int:
            partial = True
            continue
        if request.source not in source_grants:
            return unavailable("restricted", "source_scope")
        candidates = selected
        if overlap:
            if item.collected_at < request.occurred_at:
                partial = True
                continue
            identity = run, request.request_id, request.occurred_at, request.resource
            if assignments.setdefault(item.occurrence, identity) != identity:
                return unavailable("conflict", "direct_execution")
            # Narrow only with the explicit binding. Still check time and resource.
            candidates = [link for link in selected if link.execution == run]
        row, = query_workload_requests(
            [request], candidates, organization=run.organization, environment=run.environment,
            service=run.service, known_at=known_at, execution_grants=grants)
        if row["status"] != "match" or row["execution"] != run:
            partial = True
            continue
        sample = dict(
            requestId=request.request_id, occurredAt=request.occurred_at,
            collectedAt=request.collected_at, source=request.source)
        if overlap:
            sample.update(occurrence=item.occurrence, executionSource=item.source,
                          executionCollectedAt=item.collected_at)
        phases[run]["requests"].append(sample)
    run_scope = selected[0].execution
    return dict(status="partial" if partial else "complete", reason="coverage" if partial else None,
                organization=run_scope.organization, environment=run_scope.environment,
                service=run_scope.service, knownAt=known_at, reports=reports,
                phases=list(phases.values()))


@dataclass(frozen=True)
class RoutingDecision:
    """One request's explicit destination, never a routing policy or weight."""
    occurrence: str
    request_id: str
    occurred_at: int
    target: Execution
    source: str
    collected_at: int


def query_rollback_routing(records, observations, decisions, *, known_at,
                           execution_grants=(), source_grants=(), complete=False):
    """Recheck the rollback under current grants, then annotate direct observations.

    All three inputs must describe one rollback. Each phase identifies the actual
    execution. A route is comparable only for a destination active at request time
    in this rollback. Coverage describes the supplied sample, not traffic shares.
    """
    result = query_rollback_requests(records, observations, known_at=known_at,
                                     execution_grants=execution_grants,
                                     source_grants=source_grants, complete=complete)
    if not result["phases"]:
        return result
    replacement, restored = result["phases"][1:]
    if replacement["validUntil"] <= restored["validFrom"]:
        return dict(status="unsupported", reason="sequential_rollback", phases=[])

    samples = {}
    for phase in result["phases"]:
        for row in phase["requests"]:
            samples.setdefault(row["occurrence"], []).append((phase, row))
    targets = {Execution(result["organization"], result["environment"], result["service"],
                         p["build"], p["deployment"], tuple(p["resource"])): p
               for p in result["phases"]}
    routes = {}
    incomplete = not isinstance(decisions, (list, tuple))
    if incomplete:
        decisions = ()
    for decision in decisions:
        if (not isinstance(decision, RoutingDecision)
                or type(decision.collected_at) is not int or decision.collected_at > known_at
                or not _present(decision.occurrence, decision.request_id, decision.source)
                or type(decision.occurred_at) is not int
                or not _complete_execution(decision.target)):
            incomplete = True
            continue
        if decision.source not in source_grants or decision.target not in execution_grants:
            return dict(status="restricted", reason="routing_scope", phases=[])
        target = targets.get(decision.target)
        if target is None:
            return dict(status="mismatch", reason="routing_target", phases=[])
        if decision.occurrence not in samples:
            incomplete = True
            continue
        _, request = samples[decision.occurrence][0]
        tick = request["occurredAt"]
        if decision.request_id != request["requestId"] or decision.occurred_at != tick:
            return dict(status="conflict", reason="routing_occurrence", phases=[])
        if not target["validFrom"] <= tick < target["validUntil"] or decision.collected_at < tick:
            return dict(status="mismatch", reason="routing_time", phases=[])
        destination, sources = routes.setdefault(decision.occurrence, (target, []))
        if destination is not target:
            return dict(status="conflict", reason="routing_decisions", phases=[])
        sources.append(dict(source=decision.source, collectedAt=decision.collected_at))

    for occurrence, entries in samples.items():
        for phase, row in entries:
            if occurrence not in routes:
                row["routing"] = dict(status="unknown", reason="missing_decision")
                incomplete = True
                continue
            target, sources = routes[occurrence]
            row["routing"] = dict(status="match" if phase is target else "mismatch",
                                  deployment=target["deployment"], build=target["build"],
                                  resource=target["resource"], sources=sources)
    if incomplete:
        result.update(status="partial", reason="routing_coverage")
    return result
