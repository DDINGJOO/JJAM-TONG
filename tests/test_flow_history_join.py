from dataclasses import replace
from hashlib import sha256
import json
import unittest

import test_flow_join
from jjamtong.tools.evidence_web.flow_join import join_history
from jjamtong.tools.evidence_web.flow_store import FlowStore


class HistoryJoinTest(unittest.TestCase):
    def setUp(self):
        fixture = test_flow_join.JoinTest()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.ctx, self.grants = fixture.ctx, fixture.grants
        self.root = fixture.path.parent
        self.data = dict(fixture.data, status="matched", rejectedBatches=0)
        self.analysis = "a" * 64
        self.save()
        self.pin = self.history["sampleSha256"]

    def save(self, status="reused"):
        delta = dict(added=[], removed=[], changed=[]) if status == "reused" else None
        refresh = dict(collection=self.data, status=status, previousBuildSha256="c"*64,
                       previousCount=1, currentCount=len(self.data["traces"]), delta=delta,
                       comparison="unknown", missing=["deployment", "beforeAfterSamples"])
        raw = json.dumps(dict(schema="jjamtong.flow.v1", stage="improve",
                              previous=self.analysis, evidence=refresh)).encode()
        source = self.root / "refresh"
        source.write_bytes(raw)
        digest = sha256(raw).hexdigest()
        target = self.root / digest
        stored = FlowStore(target).save_history(source, digest, self.analysis)
        self.args = target, stored, digest, self.analysis
        self.history = FlowStore(target).load_history(*self.args[1:])

    def relation(self, ctx):
        evidence = join_history(*self.args, synthetic=ctx, sample_sha256=self.pin,
                                permissions=self.grants)["evidence"]
        self.assertEqual("synthetic", evidence["origin"])
        self.assertNotIn("hidden", json.dumps(evidence))
        return evidence["relations"][0]

    def test_reuse_and_provenance(self):
        result = join_history(*self.args)
        evidence = result["evidence"]
        self.assertEqual(self.args[1], result["previous"])
        self.assertEqual(self.args[2], evidence["refreshSha256"])
        self.assertEqual(self.history, evidence["history"])
        self.assertEqual("recorded", evidence["origin"])
        row, = evidence["relations"]
        self.assertEqual("unknown", row["deployment"]["status"])
        self.assertEqual("unknown", row["assets"]["status"])
        self.assertEqual("unknown", evidence["history"]["refresh"]["comparison"])
        with self.assertRaises(ValueError):
            join_history(*self.args[:3], "f"*64)
        self.args[0].write_bytes(b"{}")
        with self.assertRaises(ValueError):
            join_history(*self.args)

    def test_valid_scope_and_denied_events(self):
        row = self.relation(self.ctx)
        self.assertEqual("match", row["deployment"]["status"])
        self.assertEqual(1, row["assets"]["count"])
        self.assertEqual(1, row["events"]["count"])
        next(iter(self.grants.values()))["current"] = False
        self.assertEqual({"status": "restricted"}, self.relation(self.ctx)["events"])
        for ctx in (replace(self.ctx, execution=replace(self.ctx.execution, environment="prod")),
                    replace(self.ctx, known_at=11)):
            row = self.relation(ctx)
            self.assertNotEqual("match", row["deployment"]["status"])
            self.assertNotIn("count", row["assets"])

    def test_stale_context_same_start_or_other_build(self):
        self.data["traces"][0]["endUnixNano"] = "10800000000"
        self.save()
        self.assertEqual("sample_mismatch", self.relation(self.ctx)["deployment"]["reason"])
        self.data["buildSha256"] = "e"*64
        self.save("different-build")
        self.assertNotIn("count", self.relation(self.ctx)["assets"])
        self.pin = self.history["sampleSha256"]
        self.assertEqual("identity_mismatch", self.relation(self.ctx)["deployment"]["reason"])

    def test_partial_keeps_distinct_rows(self):
        second = dict(self.data["traces"][0], traceSha256="b"*64)
        self.data["traces"].append(second)
        self.data.update(matchedSpans=2, rejectedBatches=1, status="partial")
        self.save("partial")
        evidence = join_history(*self.args)["evidence"]
        self.assertEqual("partial", evidence["history"]["refresh"]["status"])
        self.assertEqual(["d"*64, "b"*64], [r["traceSha256"] for r in evidence["relations"]])
        with self.assertRaises(ValueError):
            self.relation(self.ctx)
