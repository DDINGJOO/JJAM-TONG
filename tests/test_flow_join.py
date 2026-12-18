from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim
from jjamtong.tools.evidence_web.flow_join import SyntheticContext, join_flow
from jjamtong.tools.evidence_web.flow_store import FlowStore
from jjamtong.tools.evidence_web.security_events import Scope
from jjamtong.tools.evidence_web.workload_evidence import Execution, Link


class JoinTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root / "snapshot"
        row = dict(traceSha256="d"*64, startUnixNano="10000000001",
                   endUnixNano="10999999999", spanCount=1)
        self.data = dict(sourceSha256="a"*64, logSha256="b"*64, buildSha256="c"*64,
                         traces=[row], status="partial", matchedSpans=1, rejectedBatches=1,
                         mismatchedSpans=0, conflictingSpans=0)
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                              previous=None, evidence=self.data)).encode()
        source = root / "input"
        source.write_bytes(raw)
        self.key = sha256(raw).hexdigest()
        self.digest = FlowStore(self.path).save(source, self.key)

        scope = Scope("north", "lab", "route")
        run = Execution(*scope, "c"*64, "blue", ("eks", "cluster", "pod"))
        trace = dict(org="north", environment="lab", service="route", repository="maps",
                     commit="abc", build=run.build, module="lib", method="go", run="R",
                     index_digest="I", analyzer_version="A", schema_version="V", config="C",
                     source="input", target_at=row["startUnixNano"], collected_at="11",
                     traceSha256=row["traceSha256"])
        asset = AssetClaim(*scope, "blue", ("west", "disk", "1"), "team",
                           "observed", "inventory", 9, 11, 11)
        event = dict(scope=scope, origin=dict(source="feed", reference="hidden",
                                             occurredAt=10, knownAt=11))
        self.grants = {scope: dict(original=True, current=True, mapped=True,
                                   references={("feed", "hidden")})}
        self.ctx = SyntheticContext(trace, dict(trace, source="index"), run, 12,
                                    (Link(run, "observed", "watch", 9, 11, 12),),
                                    (asset, replace(asset, service="peer"),
                                     replace(asset, environment="prod", owner="other")),
                                    (event,), "complete")

    def relation(self, ctx):
        out = join_flow(self.path, self.digest, self.key, synthetic=ctx, permissions=self.grants)
        self.assertEqual("synthetic", out["evidence"]["origin"])
        self.assertEqual(self.data, out["evidence"]["stored"])
        self.assertNotIn("hidden", json.dumps(out))
        return out["evidence"]["relations"][0]

    def test_missing_scope_and_damage(self):
        out = join_flow(self.path, self.digest, self.key)
        self.assertEqual("recorded", out["evidence"]["origin"])
        self.assertEqual(self.digest, out["previous"])
        row = out["evidence"]["relations"][0]
        self.assertEqual("missing_scope", row["deployment"]["reason"])
        self.assertEqual("unknown", row["assets"]["status"])
        self.assertNotIn("count", row["events"])
        with self.assertRaises(ValueError):
            join_flow(self.path, self.digest, "e"*64)
        self.path.write_bytes(b"{}")
        with self.assertRaises(ValueError):
            join_flow(self.path, self.digest, self.key)

    def test_shared_asset_and_current_access(self):
        row = self.relation(self.ctx)
        self.assertEqual("match", row["deployment"]["status"])
        self.assertEqual(dict(status="complete", count=1, sharedCount=1), row["assets"])
        self.assertEqual(dict(status="complete", count=1), row["events"])
        next(iter(self.grants.values()))["current"] = False
        self.assertEqual({"status": "restricted"}, self.relation(self.ctx)["events"])

    def test_same_name_other_build_or_scope(self):
        c = self.ctx
        for ctx in (replace(c, analysis=dict(c.analysis, build="e"*64)),
                    replace(c, execution=replace(c.execution, build="e"*64)),
                    replace(c, execution=replace(c.execution, organization="south")),
                    replace(c, execution=replace(c.execution, service="peer")),
                    replace(c, execution=replace(c.execution, environment="prod")),
                    replace(c, trace=dict(c.trace, traceSha256="f"*64)),
                    replace(c, trace=dict(c.trace, target_at="10000000002"))):
            row = self.relation(ctx)
            self.assertEqual("unknown", row["deployment"]["status"])
            self.assertNotIn("count", row["assets"])
            self.assertNotIn("count", row["events"])

    def test_late_and_expired(self):
        c = self.ctx
        for ctx in (replace(c, known_at=11),
                    replace(c, links=(replace(c.links[0], valid_until=10),)),
                    replace(c, analysis=dict(c.analysis, collected_at="13")),
                    replace(c, links=(replace(c.links[0], kind="declared"),))):
            row = self.relation(ctx)
            self.assertEqual("unknown", row["deployment"]["status"])
            self.assertNotIn("count", row["events"])
        self.assertEqual("unknown", self.relation(replace(c, claims=c.claims[2:]))["assets"]["status"])
