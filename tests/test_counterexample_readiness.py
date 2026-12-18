import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from jjamtong.tools.evidence_web.flow_analysis import Scope, change_brief, counterexample_readiness


def comparison_fixture():
    before = Scope("studio", "west", "preview", "rev3", 4)
    after = before._replace(tick=8)
    options = dict(origin="syntheticControl", reference="R1", before=before, after=after,
                   permissions={before: True, after: True}, minimum=1)

    def side(scope, deployment, request):
        common = dict(organization=scope.organization, environment=scope.environment,
                      resource=["rack", "pool", "cache"], validAt=scope.tick, knownAt=scope.tick)
        link = dict(kind="observed", validFrom=1, validUntil=10, collectedAt=scope.tick,
                    source="registry", assetOwner="infra")
        candidate = dict(service=scope.service, deployment=deployment,
                         serviceOwnerStatus="unknown", evidence=[link])
        impact = dict(common, status="candidates", candidates=[candidate],
                      assetOwners=["infra"], ownerConflict=False)
        observation = dict(common, service=scope.service, build=scope.build, deployment=deployment,
                           source="observer", reference=request)
        return dict(resource=common["resource"], slot="slot", deployment=deployment,
                    build=scope.build, source="inventory", collectedAt=scope.tick,
                    related=dict(request=observation, impact=impact))

    change = dict(reference="R1", kind="moved", before=side(before, "alpha", "Q2"),
                  after=side(after, "beta", "Q8"))
    data = dict(status="complete", organization=before.organization, environment=before.environment,
                service=before.service, validAt=[4, 8], knownAt=[4, 8], changes=[change])
    screen = dict(inputSha256="b"*64, syntheticControl=data)
    raw = json.dumps(dict(schema="jjamtong.flow.v1", previous=screen["inputSha256"],
                          stage="change_view", evidence=dict(screen=screen))).encode()
    with TemporaryDirectory() as folder:
        path = Path(folder) / "control.json"
        path.write_bytes(raw)
        rows = [change_brief(path, sha256(raw).hexdigest(), origin=options["origin"],
                             reference="R1", phase=phase, scope=options[phase],
                             permissions=options["permissions"]) for phase in ("before", "after")]
    return rows, options


class ReadinessTest(unittest.TestCase):
    def setUp(self):
        self.rows, self.options = comparison_fixture()

    def read(self, **kwargs):
        return counterexample_readiness(self.rows, **dict(self.options, **kwargs))

    def test_distinct_requests(self):
        result = self.read()
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["samples"]["after"], {"Q8": "observer"})
        self.assertEqual(result["cause"], "unknown")
        self.rows *= 2
        self.assertEqual(self.read(minimum=2)["reason"], "too_few")
        self.rows[1]["investigation"][0]["request"] = "Q2"
        self.assertEqual(self.read()["reason"], "shared_request")

    def test_missing_and_empty(self):
        self.rows.pop()
        self.assertEqual(self.read()["reason"], "empty_phase")
        self.rows[0].pop("scope")
        self.assertEqual(self.read()["status"], "unknown")
        self.rows = [dict(origin="actual", status="unknown")]
        self.assertEqual(self.read(origin="actual")["status"], "unknown")

    def test_isolation(self):
        self.assertEqual(self.read(permissions={}), {"status": "restricted"})
        for index in (0, 1, 2, 3, 4):
            original = self.rows[1]["scope"][index]
            self.rows[1]["scope"][index] = "other" if index < 4 else 9
            self.assertEqual(self.read()["status"], "mismatch")
            self.rows[1]["scope"][index] = original
        self.assertEqual(self.read(origin="actual")["status"], "mismatch")
        self.rows[1]["inputSha256"] = "c"*64
        self.assertEqual(self.read()["reason"], "input")
        with self.assertRaises(ValueError):
            self.read(minimum=True)
