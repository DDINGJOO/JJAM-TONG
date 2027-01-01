"""Immutable entity references and the metadata bridge for method-index v1."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import copy
import hashlib
import json


class EntityKind(str, Enum):
    REPOSITORY = "REPOSITORY"
    SOURCE_REVISION = "SOURCE_REVISION"
    MODULE = "MODULE"
    MODULE_BUILD = "MODULE_BUILD"
    ARTIFACT = "ARTIFACT"
    ANALYSIS_SNAPSHOT = "ANALYSIS_SNAPSHOT"
    SERVICE = "SERVICE"
    DEPLOYMENT = "DEPLOYMENT"
    WORKLOAD = "WORKLOAD"
    POD = "POD"
    RUNTIME = "RUNTIME"
    RESOURCE = "RESOURCE"
    REQUEST = "REQUEST"
    METHOD_VERSION = "METHOD_VERSION"


def validate_reference_text(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 512:
        raise ValueError(f"invalid {field}")


@dataclass(frozen=True, order=True)
class EntityRef:
    kind: EntityKind
    tenant: str
    provider: str
    native_id: str
    incarnation: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.kind, EntityKind):
            raise ValueError("unknown entity kind")
        for field in ("tenant", "provider", "native_id"):
            validate_reference_text(getattr(self, field), field)
        if not isinstance(self.incarnation, str) or (self.incarnation and (not self.incarnation.strip() or self.incarnation != self.incarnation.strip())) or len(self.incarnation) > 512:
            raise ValueError("invalid incarnation")

    def to_dict(self) -> dict:
        return {"kind": self.kind.value, "tenant": self.tenant, "provider": self.provider,
                "nativeId": self.native_id, "incarnation": self.incarnation}


@dataclass(frozen=True)
class V1Bridge:
    tenant: str
    build_identity: tuple[tuple[str, str], ...]
    analysis_run_id: str
    index_sha256: str
    config_sha256: str
    repository: EntityRef
    source_revision: EntityRef
    module: EntityRef
    module_build: EntityRef
    artifact: EntityRef
    analysis_snapshot: EntityRef

    def to_dict(self) -> dict:
        return {"tenant": self.tenant, "buildIdentity": dict(self.build_identity), "analysisRunId": self.analysis_run_id,
                "indexSha256": self.index_sha256, "configSha256": self.config_sha256,
                "refs": {"repository": self.repository.to_dict(), "sourceRevision": self.source_revision.to_dict(),
                         "module": self.module.to_dict(), "moduleBuild": self.module_build.to_dict(),
                         "artifact": self.artifact.to_dict(), "analysisSnapshot": self.analysis_snapshot.to_dict()},
                "limitations": ["metadata-only bridge", "no method inventory imported", "no service, deployment, workload, pod, runtime, or trace inferred"]}


def import_v1(index: dict, tenant: str, provider: str = "method-index-v1") -> V1Bridge:
    """Strictly validate a v1 index, then map only its immutable identity metadata."""
    from jjamtong.platform.evidence.contracts import prepare
    snapshot = copy.deepcopy(index)
    prepare(snapshot)
    validate_reference_text(tenant, "tenant")
    validate_reference_text(provider, "provider")
    identity = snapshot["buildIdentity"]
    fields = ("repository", "revision", "build", "module", "artifactSha256")
    bindings = tuple((field, identity[field]) for field in fields)
    def composite_id(*field_names: str) -> str:
        payload = {field: identity[field] for field in field_names}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return "sha256:" + hashlib.sha256(encoded).hexdigest()
    repository = EntityRef(EntityKind.REPOSITORY, tenant, provider, identity["repository"])
    revision = EntityRef(EntityKind.SOURCE_REVISION, tenant, provider, composite_id("repository", "revision"))
    module = EntityRef(EntityKind.MODULE, tenant, provider, composite_id("repository", "module"))
    build = EntityRef(EntityKind.MODULE_BUILD, tenant, provider, composite_id(*fields))
    artifact = EntityRef(EntityKind.ARTIFACT, tenant, provider, identity["artifactSha256"])
    analysis_snapshot = EntityRef(EntityKind.ANALYSIS_SNAPSHOT, tenant, provider, snapshot["analysisRunId"], snapshot["indexSha256"])
    return V1Bridge(tenant, bindings, snapshot["analysisRunId"], snapshot["indexSha256"], snapshot["configSha256"], repository, revision, module, build, artifact, analysis_snapshot)


def require_exact_bridge(bridge: V1Bridge, build_identity: dict, index_sha256: str, config_sha256: str) -> V1Bridge:
    if tuple((field, build_identity.get(field)) for field, _ in bridge.build_identity) != bridge.build_identity:
        raise ValueError("exact build identity mismatch")
    if bridge.index_sha256 != index_sha256 or bridge.config_sha256 != config_sha256:
        raise ValueError("exact analysis or configuration hash mismatch")
    return bridge


@dataclass(frozen=True, order=True)
class NodeIdentity:
    """A node identifier is local to a cluster and a single incarnation."""
    cluster: str
    native_id: str
    incarnation: str

    def __post_init__(self):
        for field in ("cluster", "native_id", "incarnation"):
            validate_reference_text(getattr(self, field), field)

    def to_dict(self):
        return dict(cluster=self.cluster, nativeId=self.native_id, incarnation=self.incarnation)
