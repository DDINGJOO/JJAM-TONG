import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.tools.evidence_web.agent_evidence import Scope
from jjamtong.tools.evidence_web.flow_analysis import analyze_pair


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def pin(data):
    return hashlib.sha256(encode(data)).hexdigest()


TRACE = "a" * 64


class PairAnalysisTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.record = self.root / "selection"
        self.left = self.write("left", 1)
        self.right = self.write("right", 2)
        self.select()

    def write(self, name, count, trace=TRACE, build="b"*64, rejected=0):
        row = dict(traceSha256=trace, startUnixNano="100", endUnixNano=str(100+count),
                   spanCount=count)
        stored = dict(buildSha256=build, sourceSha256="c"*64, logSha256="d"*64,
                      matchedSpans=count, mismatchedSpans=0, rejectedBatches=rejected,
                      conflictingSpans=0, status="partial" if rejected else "matched", traces=[row])
        gap = dict(reason="missing_scope", status="unknown")
        relation = dict(traceSha256=trace, observation="unknown", deployment=gap,
                        events=gap, assets=dict(status="unknown", reason="unverified_deployment"),
                        missing=["org", "environment", "service", "deployment", "resource"])
        store = dict(schema="jjamtong.flow.v1", stage="store", previous="e"*64, evidence=stored)
        evidence = dict(collectionSha256=store["previous"], stored=stored,
                        relations=[relation], origin="recorded")
        join = dict(schema=store["schema"], stage="join", previous=pin(store), evidence=evidence)
        path = self.root / name
        path.write_bytes(encode(join))
        return path, pin(join), Scope("org", "review", pin(join), build, 5)

    def select(self, trace=TRACE):
        data = dict(schema="jjamtong.pair.v1", firstSha256=self.left[1],
                    secondSha256=self.right[1], traceSha256=trace)
        self.record.write_bytes(encode(dict(data, checksum=pin(data))))

    def read(self, **options):
        a, b = self.left[2], self.right[2]
        args = dict(first_scope=a, second_scope=b, permissions={a: True, b: True},
                    request_permissions={(a, TRACE): True, (b, TRACE): True})
        return analyze_pair(self.record, *self.left[:2], *self.right[:2], **{**args, **options})

    def test_order_and_provenance(self):
        result = self.read()
        self.assertEqual(result["status"], "complete")
        for n, key, side in [(1, "first", self.left), (2, "second", self.right)]:
            self.assertEqual(result[key], dict(fileSha256=side[1], sourceSha256="c"*64,
                logSha256="d"*64, coverage="matched", observation=dict(traceSha256=TRACE,
                spanCount=n, startUnixNano="100", endUnixNano=str(100+n))))
        self.left, self.right = self.right, self.left
        self.assertEqual(self.read(), {"status": "invalid-evidence"})

    def test_gaps(self):
        self.right = self.write("different", 3, trace="f"*64)
        self.select()
        result = self.read()
        self.assertEqual(result["status"], "partial")
        self.assertIsNone(result["second"]["observation"])
        self.right = self.write("incomplete", 1, rejected=1)
        self.select()
        self.assertEqual(self.read()["second"]["coverage"], "partial")
        self.assertEqual(self.read()["status"], "partial")

    def test_revoked_and_cross_organization(self):
        denied = {"status": "authorization-restricted"}
        self.assertEqual(self.read(permissions={self.left[2]: True}), denied)
        self.assertEqual(self.read(request_permissions={(self.right[2], TRACE): True}), denied)
        self.select("f"*64)
        self.assertEqual(self.read(), denied)
        self.select()
        path, digest, scope = self.right
        self.right = path, digest, scope._replace(organization="other")
        self.assertEqual(self.read(), denied)

    def test_tamper_and_different_build(self):
        invalid = {"status": "invalid-evidence"}
        data = json.loads(self.record.read_bytes())
        self.record.write_bytes(encode(dict(data, checksum="0"*64)))
        self.assertEqual(self.read(), invalid)
        self.select()
        self.right[0].write_bytes(self.left[0].read_bytes())
        self.assertEqual(self.read(), invalid)
        self.right = self.write("other", 1, build="f"*64)
        self.select()
        self.assertEqual(self.read(), invalid)


if __name__ == "__main__":
    unittest.main()
