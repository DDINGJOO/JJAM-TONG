"""Independent answers to a synthetic request-location investigation."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.evidence_model_lab.model import (
    Claim, ClaimLog, EntityKind, EntityRef, EvidenceMode, EvidenceRef, QueryRequest, RelationKind,
)
from jjamtong.tools.build_inventory.test_baseline import _module, _snapshot

from .replay import replay


INCIDENT = datetime(2026, 11, 15, 10, tzinfo=timezone.utc)
MISSING = "NO_MATCH_IN_KNOWN_EVIDENCE"


class ReplayTests(unittest.TestCase):
    def setUp(self):
        with TemporaryDirectory(dir=".") as root:
            self.baseline = _snapshot(Path(root).resolve(), [_module("edge")], build="blue")
            self.other = _snapshot(Path(root).resolve(), [_module("edge")], build="green")
        request = EntityRef(EntityKind.REQUEST, "tenant", "gateway", "42", self.baseline.manifest_sha256)
        self.other_request = replace(request, incarnation=self.other.manifest_sha256)
        self.first = EntityRef(EntityKind.POD, "tenant", "cluster", "edge", "uid-1")
        self.second = replace(self.first, incarnation="uid-2")
        self.query = QueryRequest(
            "tenant", request, RelationKind.EXECUTED_IN_POD, INCIDENT, INCIDENT + timedelta(minutes=6),
            frozenset((request, self.other_request, self.first, self.second)), visibility_complete=True,
        )
        self.log = ClaimLog()

    def test_replay_after_all_updates_preserves_each_earlier_answer(self):
        original = Claim(
            "initial", "tenant", self.query.subject, self.query.relation, self.first, EvidenceMode.OBSERVED,
            EvidenceRef("tenant", "collector", "stream", "record-1"),
            INCIDENT, INCIDENT + timedelta(minutes=5), valid_to=INCIDENT + timedelta(seconds=1),
        )
        corrected = replace(original, claim_id="revision", object=self.second, supersedes="initial",
                            evidence=replace(original.evidence, original_ref="record-2"),
                            known_at=INCIDENT + timedelta(minutes=8))
        withdrawn = replace(corrected, claim_id="withdrawal", supersedes=None, retracts="revision",
                            evidence=replace(original.evidence, original_ref="record-3"),
                            known_at=INCIDENT + timedelta(minutes=9))
        unrelated = replace(original, claim_id="green", subject=self.other_request, known_at=INCIDENT,
                            evidence=replace(original.evidence, original_ref="record-green"))
        for claim in (unrelated, original, corrected, withdrawn):
            self.log.append(claim)

        for seconds, status, ids, pods, refs in (
            (299, MISSING, (), (), ()),
            (300, "MATCH", ("initial",), (self.first,), ("record-1",)),
            (479, "MATCH", ("initial",), (self.first,), ("record-1",)),
            (480, "MATCH", ("revision",), (self.second,), ("record-2",)),
            (539, "MATCH", ("revision",), (self.second,), ("record-2",)),
            (540, MISSING, (), (), ()),
        ):
            with self.subTest(seconds=seconds):
                query = replace(self.query, known_at=INCIDENT + timedelta(seconds=seconds))
                result = replay(self.log, self.baseline, query)
                self.assertEqual((result.status, result.claim_ids, result.object_refs), (status, ids, pods))
                self.assertEqual(tuple(c.evidence.original_ref for c in result.claims), refs)

        expired = replace(self.query, valid_at=INCIDENT + timedelta(seconds=1))
        self.assertEqual(replay(self.log, self.baseline, expired).status, MISSING)
        green = replay(self.log, self.other, replace(self.query, subject=self.other_request))
        self.assertEqual(green.claim_ids, ("green",))

    def test_uncollected_and_wrong_baseline_are_distinct(self):
        for baseline, expected in ((self.baseline, MISSING), (self.other, "BASELINE_MISMATCH")):
            with self.subTest(build=baseline.build):
                result = replay(self.log, baseline, self.query)
                self.assertEqual((result.status, result.claim_ids, result.claims), (expected, (), ()))
