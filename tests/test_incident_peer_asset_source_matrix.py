from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_incident_peer_asset_neighbors import peer_asset_neighbor_sample
from jjamtong.tools.evidence_web.flow_join import (
    query_incident_peer_asset_neighbors, query_incident_peer_asset_source_matrix,
)


def digest(value):
    return sha256(value.encode()).hexdigest()


class PeerAssetSourceMatrixTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = peer_asset_neighbor_sample()
        self.ctx = self.kw["synthetic"]
        self.peer, self.other = self.ctx.claims[-2:]

    def inputs(self, *claims, until=15):
        peer = replace(self.peer, valid_from=9, valid_until=until)
        ctx = replace(self.ctx, claims=self.ctx.claims[:-2] + (peer,) + claims)
        args = dict(self.kw, synthetic=ctx)
        return dict(args, neighbors=query_incident_peer_asset_neighbors(self.data, **args))

    def query(self, args, **changes):
        return query_incident_peer_asset_source_matrix(self.data, **dict(args, **changes))

    def test_group_and_prioritize_observations(self):
        seen = replace(self.other, valid_from=10, valid_until=16)
        plan = replace(seen, kind="declared", source="plan", valid_from=7, valid_until=11)
        second = replace(seen, service="worker")
        third = replace(plan, deployment="planned")
        args = self.inputs(plan, seen, second, seen, third)
        result = self.query(args)
        self.assertEqual(result, self.query(self.inputs(third, second, seen, plan)))
        self.assertEqual(("complete", 3, "unknown", "unknown"),
                         tuple(result[k] for k in ("status", "count", "usage", "propagation")))
        rows = result["rows"]
        self.assertEqual([True, True, False], [r["observed"] for r in rows])
        self.assertEqual(sorted([digest(seen.service), digest(second.service)]),
                         [r["serviceSha256"] for r in rows[:2]])
        target, = [r for r in rows[:2] if r["serviceSha256"] == digest(seen.service)]
        self.assertCountEqual(target["intervals"], [
            dict(sourceSha256=digest("inventory"), kind="observed", validFrom=10, validUntil=15),
            dict(sourceSha256=digest("plan"), kind="declared", validFrom=9, validUntil=11)])
        self.assertEqual(digest("planned"), rows[-1]["deploymentSha256"])
        self.assertNotIn("consumer", str(result))

    def test_complete_zero_and_gaps(self):
        excluded = [replace(self.other, **change) for change in (
            dict(valid_until=10), dict(valid_from=11, valid_until=16), dict(collected_at=13),
            dict(organization="other"), dict(environment="dev"))]
        args = self.inputs(*excluded)
        empty = self.query(args)
        self.assertEqual(("complete", 0, []), (empty["status"], empty["count"], empty["rows"]))
        gap = self.query(args, neighbor_coverage="unknown")
        self.assertEqual("partial", gap["status"])
        self.assertNotIn("rows", gap)
        self.assertEqual("missing_scope", query_incident_peer_asset_source_matrix(self.data)["reason"])

    def test_no_rows_from_mixed_or_revoked_inputs(self):
        args = self.inputs(self.other, replace(self.other, deployment="other"))
        for key in ("asset_grants", "execution_grants", "request_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"),
                             self.query(args, **{key: set()}))
        for key, field in (("neighbors", "buildSha256"), ("assets", "buildSha256"),
                           ("request", "referenceSha256"), ("asset", "assetSha256")):
            self.assertNotIn("rows", self.query(args, **{key: dict(args[key], **{field: "f"*64})}))
        stale = self.inputs(self.other)["neighbors"]
        self.assertNotIn("rows", self.query(args, neighbors=stale))
        self.assertNotIn("rows", self.query(args, synthetic=replace(
            self.ctx, claims=self.ctx.claims[:-1] + (replace(self.other, environment="dev"),))))

    def test_window_limit_within_candidate_limit(self):
        # Two deployments with 26 windows each stay below the per-deployment limit.
        claims = [replace(self.other, deployment=name, valid_from=9, valid_until=end)
                  for name in ("a", "b") for end in range(11, 37)]
        args = self.inputs(*claims, until=40)
        self.assertEqual(dict(origin="synthetic", status="partial", reason="matrix_limit"),
                         self.query(args))
