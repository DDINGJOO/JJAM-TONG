from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.evidence_model_lab.model import (
    ClaimLog, EntityKind, EntityRef, QueryRequest, RelationKind,
)
from jjamtong.tools.build_inventory.inventory import capture
from jjamtong.tools.build_inventory.test_baseline import NOW, _module, _snapshot

from .replay import replay


class BaselineCutoffTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.base = _snapshot(self.root, [_module("nested/worker")])
        self.at = datetime.fromisoformat(NOW[:-1] + "+00:00")
        self.log = ClaimLog()

    def query(self, base, cutoff):
        subject = EntityRef(EntityKind.REQUEST, base.tenant, "sample", "req", base.manifest_sha256)
        return QueryRequest(base.tenant, subject, RelationKind.EXECUTED_IN_POD,
                            self.at, cutoff, frozenset({subject}), visibility_complete=True)

    def test_both_manifest_and_verification_must_be_known(self):
        later = self.at + timedelta(minutes=7)
        stamp = later.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        for recorded, verified in [(NOW, stamp), (stamp, NOW)]:
            with self.subTest(recorded=recorded, verified=verified):
                base = capture(dict(self.base.document, recordedAt=recorded), self.root,
                               self.base.tenant, verified_at=verified)
                before = self.query(base, later - timedelta(microseconds=1))
                result = replay(self.log, base, before)
                self.assertEqual((result.status, result.reasons, result.claims),
                                 ("INCOMPLETE", ("BASELINE_NOT_YET_KNOWN",), ()))
                result = replay(self.log, base, self.query(base, later))
                self.assertEqual(result.status, "NO_MATCH_IN_KNOWN_EVIDENCE")

    def test_shared_manifest_and_reused_build_label_do_not_select_a_baseline(self):
        request = self.query(self.base, self.at)
        foreign = replace(self.base, tenant="elsewhere")
        moved = _snapshot(self.root, [_module("relocated")])
        for candidate in (foreign, moved):
            with self.subTest(tenant=candidate.tenant):
                self.assertEqual(candidate.build, self.base.build)
                result = replay(self.log, candidate, request)
                self.assertEqual((result.status, result.claim_ids), ("BASELINE_MISMATCH", ()))
                hidden = replace(request, allowed_refs=frozenset())
                self.assertEqual(replay(self.log, candidate, hidden).reasons,
                                 ("INCOMPLETE_VISIBILITY",))
