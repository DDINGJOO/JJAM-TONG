import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from jjamtong.tools.evidence_web.flow_analysis import Scope, change_brief


class ChangeBriefTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "view.json"
        self.scope = Scope("shop", "east", "orders", "v2", 12)
        common = dict(organization="shop", environment="east", resource=["cloud", "zone", "disk"],
                      validAt=12, knownAt=15)
        self.request = dict(common, service="orders", deployment="blue", build="v2",
                            source="trace", reference="Q7")
        link = dict(source="registry", kind="declared", assetOwner="team",
                    validFrom=10, validUntil=14, collectedAt=14)
        self.impact = dict(common, status="candidates", assetOwners=["team"], ownerConflict=False,
                           candidates=[dict(service=s, deployment=d, serviceOwnerStatus="unknown",
                                            evidence=[link]) for s, d in
                                       [("archive", "cold"), ("orders", "blue")]])
        side = dict(slot="disk", resource=common["resource"], deployment="blue", build="v2",
                    source="inventory", collectedAt=15)
        row = dict(reference="R1", kind="created", before=None, after=side)
        self.data = dict(organization="shop", environment="east", service="orders", status="complete",
                         validAt=[8, 12], knownAt=[9, 15], changes=[row])
        control = dict(self.data, changes=[dict(row, after=dict(side, related=dict(
            request=self.request, impact=self.impact)))])
        self.screen = dict(inputSha256="a"*64, references=["R1"], syntheticControl=control)
        group = dict(actual=dict(status="unknown", reason="missing_snapshot", changes=[]),
                     synthetic=self.data)
        self.doc = dict(schema="jjamtong.flow.v1", previous="a"*64, stage="change_view",
                        evidence=dict(resource_changes=group, screen=self.screen))

    def read(self, **options):
        raw = json.dumps(self.doc).encode()
        self.path.write_bytes(raw)
        args = dict(pin=sha256(raw).hexdigest(), origin="syntheticControl", reference="R1",
                    phase="after", scope=self.scope, permissions={self.scope: True})
        return change_brief(self.path, **dict(args, **options))

    def test_separate_origins_and_shared_resource(self):
        self.assertEqual(self.read(origin="actual")["status"], "unknown")
        self.assertEqual(self.read(origin="synthetic")["status"], "unknown")
        result = self.read()
        self.assertEqual((result["reference"], result["cause"]), ("R1", "unknown"))
        first, second = result["investigation"]
        self.assertEqual((first["service"], first["request"]), ("orders", "Q7"))
        self.assertEqual(second["service"], "archive")
        self.assertNotIn("request", second)
        self.assertNotEqual(first["counterexample"], second["counterexample"])
        self.assertEqual(first["serviceOwnerStatus"], "unknown")

    def test_boundaries(self):
        self.assertEqual(self.read(permissions={}), {"status": "restricted"})
        for key, value in dict(environment="west", build="v1", validAt=11, knownAt=16,
                               deployment="green", resource=["cloud", "zone", "other"]).items():
            old = self.request[key]
            self.request[key] = value
            self.assertEqual(self.read(), {"status": "mismatch"})
            self.request[key] = old
        self.impact.update(status="restricted", candidates=[])
        self.assertEqual(self.read(), {"status": "restricted"})

    def test_invalid_receipt(self):
        with self.assertRaises(ValueError):
            self.read(pin="b"*64)
        self.screen["references"] = ["R2"]
        with self.assertRaises(ValueError):
            self.read(origin="synthetic")
        self.screen["inputSha256"] = "f"*64
        with self.assertRaises(ValueError):
            self.read()

    def test_before_and_missing_relation(self):
        row = self.data["changes"][0]
        row.update(kind="deleted", before=dict(row["after"], collectedAt=9), after=None)
        scope = self.scope._replace(tick=8)
        result = self.read(origin="synthetic", phase="before", scope=scope, permissions={scope: True})
        self.assertEqual((result["kind"], result["status"]), ("deleted", "unknown"))
        self.assertNotIn("investigation", result)
