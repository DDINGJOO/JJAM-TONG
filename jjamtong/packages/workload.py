"""Identify workload executions and compare time-scoped deployment evidence."""

from dataclasses import dataclass
from typing import Iterable, Tuple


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
