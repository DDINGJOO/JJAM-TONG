"""Replay synthetic request placement against one pinned build manifest."""
from datetime import datetime

from experiments.evidence_model_lab.model import (
    ClaimLog, EntityKind, QueryRequest, QueryResult, RelationKind,
)
from jjamtong.tools.build_inventory.inventory import Snapshot


def replay(log: ClaimLog, baseline: Snapshot, request: QueryRequest) -> QueryResult:
    """Use the manifest digest as the request incarnation in this experiment."""
    if (request.subject.kind != EntityKind.REQUEST
            or request.relation != RelationKind.EXECUTED_IN_POD):
        raise ValueError("expected a request execution query")
    if not request.visibility_complete or request.subject not in request.allowed_refs:
        return log.query(request)  # Preserve the model's incomplete visibility response.
    if (baseline.tenant != request.tenant
            or request.subject.incarnation != baseline.manifest_sha256):
        return QueryResult("BASELINE_MISMATCH", (), (), ("BASELINE_MISMATCH",))

    # Snapshot validates both timestamps as canonical UTC strings.
    for stamp in (baseline.document["recordedAt"], baseline.verification["verifiedAt"]):
        if datetime.fromisoformat(stamp[:-1] + "+00:00") > request.known_at:
            return QueryResult("INCOMPLETE", (), (), ("BASELINE_NOT_YET_KNOWN",))
    return log.query(request)
