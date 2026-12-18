from dataclasses import replace
from hashlib import sha256
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim
from jjamtong.tools.evidence_web.flow_join import SyntheticContext, join_flow, query_join_asset_references
from jjamtong.tools.evidence_web.flow_store import FlowStore
from jjamtong.tools.evidence_web.workload_evidence import Execution, Link


def sample():
    row = dict(traceSha256="d"*64, startUnixNano="10000000001",
               endUnixNano="10999999999", spanCount=1)
    collection = dict(sourceSha256="a"*64, logSha256="b"*64, buildSha256="c"*64,
                      traces=[row], status="partial", matchedSpans=1, rejectedBatches=1,
                      mismatchedSpans=0, conflictingSpans=0)
    scope = ("north", "lab", "route")
    run = Execution(*scope, collection["buildSha256"], "blue", ("eks", "cluster", "pod"))
    trace = dict(org=scope[0], environment=scope[1], service=scope[2], repository="maps",
                 commit="abc", build=run.build, module="lib", method="go", run="R",
                 index_digest="I", analyzer_version="A", schema_version="V", config="C",
                 source="input", target_at=row["startUnixNano"], collected_at="11",
                 traceSha256=row["traceSha256"])
    asset = AssetClaim(*scope, "blue", ("west", "disk", "1"), "team",
                       "observed", "inventory", 9, 11, 11)
    context = SyntheticContext(trace, dict(trace, source="index"), run, 12,
                               (Link(run, "observed", "watch", 9, 11, 12),),
                               (asset, replace(asset, service="peer", source="hidden"),
                                replace(asset, deployment="green", source="other")))
    return collection, context, {("north", "lab", asset.resource)}


class AssetReferenceTest(unittest.TestCase):
    def test_direct_source_and_legacy_result(self):
        data, ctx, grants = sample()
        result = query_join_asset_references(data, synthetic=ctx, asset_grants=grants)
        self.assertEqual(dict(origin="synthetic", status="complete", collectionStatus="partial",
                              traceSha256="d"*64, buildSha256="c"*64,
                              deploymentSha256=sha256(b"blue").hexdigest(),
                              references=[dict(assetSha256=sha256(b'["west","disk","1"]').hexdigest(),
                                               sourceSha256=sha256(b"inventory").hexdigest(),
                                               kind="observed")]), result)
        with patch.object(FlowStore, "load", return_value=data):
            joined = join_flow("snapshot", "e"*64, "f"*64, synthetic=ctx)
        relation = joined["evidence"]["relations"][0]
        self.assertEqual(dict(status="complete", count=1, sharedCount=1), relation["assets"])
        self.assertEqual(relation["deployment"]["deploymentSha256"], result["deploymentSha256"])

    def test_unknown_and_restricted(self):
        data, ctx, grants = sample()
        self.assertEqual(dict(origin="recorded", status="unknown", reason="missing_scope"),
                         query_join_asset_references(data))
        asset = ctx.claims[0]
        extra = replace(asset, resource=("east", "host", "2"))
        for allowed in (None, set(), grants):
            result = query_join_asset_references(data, synthetic=replace(ctx, claims=(asset, extra)),
                                                 asset_grants=allowed)
            self.assertEqual(dict(origin="synthetic", status="restricted"), result)
        with self.assertRaises(ValueError):
            query_join_asset_references({}, synthetic=ctx, asset_grants=grants)

    def test_scope_request_time_and_deployment(self):
        data, ctx, grants = sample()
        for other in (replace(ctx, links=()), replace(ctx, claims=()),
                      replace(ctx, trace=dict(ctx.trace, traceSha256="e"*64)),
                      replace(ctx, analysis=dict(ctx.analysis, build="b"*64)),
                      replace(ctx, execution=replace(ctx.execution, deployment="green")),
                      replace(ctx, known_at=11)):
            result = query_join_asset_references(data, synthetic=other, asset_grants=grants)
            self.assertNotIn("references", result)
            self.assertNotEqual("complete", result["status"])
        for change in (dict(organization="south"), dict(environment="other"),
                       dict(service="peer"), dict(deployment="green"), dict(valid_until=10),
                       dict(collected_at=13), dict(source="")):
            other = replace(ctx, claims=(replace(ctx.claims[0], **change),))
            result = query_join_asset_references(data, synthetic=other, asset_grants=grants)
            self.assertNotIn("references", result)
            self.assertNotEqual("complete", result["status"])
