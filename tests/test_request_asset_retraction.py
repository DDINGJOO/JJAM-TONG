from dataclasses import replace
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetRetraction, RevisedAssetClaim
from jjamtong.tools.evidence_web.flow_join import SyntheticContext, query_request_asset_retractions
from jjamtong.tools.evidence_web.workload_evidence import Execution, Link


class RequestRetractionTest(unittest.TestCase):
    def setUp(self):
        self.build = "b" * 64
        self.row = dict(traceSha256="d" * 64, startUnixNano="4000000001",
                        endUnixNano="5000000001", spanCount=2)
        self.collection = dict(sourceSha256="a" * 64, logSha256="c" * 64,
                               buildSha256=self.build, traces=[self.row], status="matched",
                               matchedSpans=2, rejectedBatches=0, mismatchedSpans=0, conflictingSpans=0)
        run = Execution("garden", "stage", "water", self.build, "rain", ("kubernetes", "east", "p3"))
        trace = dict(org=run.organization, environment=run.environment, service=run.service,
                     repository="pipes", commit="abc", build=self.build, module="tap", method="open",
                     run="night", index_digest="idx", analyzer_version="2", schema_version="1",
                     config="full", source="sensor", target_at=self.row["startUnixNano"],
                     collected_at="6", traceSha256=self.row["traceSha256"])
        self.context = SyntheticContext(trace, dict(trace, source="index"), run, 9,
                                        (Link(run, "observed", "monitor", 3, 7, 6),))
        resource = ("zone", "queue", "south")
        self.claim = RevisedAssetClaim("garden", "stage", "water", "rain", resource, "growers",
                                       "declared", "registry", 3, 5, 6, "v1", "r2")
        self.notice = AssetRetraction("garden", "stage", "water", "rain", resource,
                                      "registry", "v1", "r2", 9)
        self.args = dict(trace_sha256=self.row["traceSha256"], synthetic=self.context,
                         claims_by_build={self.build: [self.claim]}, resource=resource,
                         retractions_by_build={self.build: [self.notice]},
                         expected_sources={"registry", "audit"},
                         asset_grants={("garden", "stage", resource)},
                         source_grants={("garden", "stage", s) for s in ("registry", "audit")})

    def query(self, **changes):
        return query_request_asset_retractions(self.collection, **dict(self.args, **changes))

    def test_investigation_time_moves_without_moving_execution(self):
        before = self.query(synthetic=replace(self.context, known_at=8))
        after = self.query()
        self.assertEqual((before["status"], after["status"]), ("candidate", "unknown"))
        self.assertEqual((before["validAt"], after["validAt"]), (4, 4))
        self.assertEqual(after["observation"], self.row)
        self.assertEqual(after["withdrawn"], [
            dict(claim=before["active"][0], retraction=dict(source="registry", collectedAt=9))])

    def test_only_selected_partition_and_scope_can_withdraw(self):
        unrelated = [replace(self.notice, **change) for change in (
            dict(organization="hill"), dict(environment="lab"), dict(deployment="dry"))]
        out = self.query(retractions_by_build={self.build: unrelated, "e" * 64: [self.notice]})
        self.assertEqual((out["status"], out["withdrawn"]), ("candidate", []))
        self.assertEqual(self.query(retractions_by_build={"e" * 64: []})["missing"], ["retractions"])

    def test_missing_and_mismatched_observation(self):
        recorded = self.query(synthetic=None)
        self.assertEqual(recorded["observation"], self.row)
        self.assertEqual(recorded["reason"], "missing_scope")
        self.assertEqual(self.query(trace_sha256="a" * 64)["reason"], "request_not_observed")
        wrong = replace(self.context.execution, build="e" * 64)
        self.assertEqual(self.query(synthetic=replace(self.context, execution=wrong))["reason"],
                         "identity_mismatch")
        self.assertEqual(self.query(synthetic=replace(self.context, known_at=4))["reason"], "invalid_cutoff")
        self.collection.update(status="partial", rejectedBatches=1)
        self.assertEqual(self.query()["status"], "partial")

    def test_conflicts_and_permissions(self):
        other = replace(self.claim, owner="city", source="audit")
        self.assertEqual(self.query(claims_by_build={self.build: [self.claim, other]},
                                    retractions_by_build={self.build: []})["status"], "conflict")
        for key in ("asset_grants", "source_grants"):
            self.assertEqual(self.query(**{key: set()}), {"status": "restricted"})


if __name__ == "__main__":
    unittest.main()
