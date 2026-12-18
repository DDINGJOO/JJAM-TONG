"""Paired before/after bursts against one database and an identical listen backlog."""
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import load


def run(lab):
    with lab.serve(EvidenceWorkspace(lab.store, lab.tenant), capacity=8) as baseline:
        return {"baseline": load.run(baseline, stress=True), "current": load.run(lab, stress=True)}
