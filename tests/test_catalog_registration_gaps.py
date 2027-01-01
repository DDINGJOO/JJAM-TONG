"""Replay the local Python consumer and regressions from the repository root.

python3 -B -m unittest discover -s tests -p 'test_catalog_registration_gaps*.py' -v
"""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.catalog_assets import (
    AssetClaim, CatalogSnapshot, MappingProposal, RevisedAssetClaim,
    query_catalog_registration_gaps,
)


class CatalogRegistrationGapsTest(unittest.TestCase):
    scope = ("studio", "integration")
    shared = ("onprem/rack", "queue", "15")
    gap = ("hosted/account", "queue", "15")
    discovered = ("onprem/rack", "volume", "15")
    snapshot = CatalogSnapshot(*scope, 10, 12, (shared, discovered),
                               (gap, shared, shared), ("stream", "ui", "parked"))
    claim = AssetClaim(*scope, "stream", "r1", shared, "ops", "observed", "probe", 4, 14, 15)

    def query(self, claims=(), **options):
        defaults = dict(
            snapshot=self.snapshot, organization=self.scope[0], environment=self.scope[1],
            valid_at=10, known_at=15, inventory_coverage="complete", link_coverage="complete",
            deployments={"stream": ("r1",), "ui": ("r1", "r2"), "parked": ()},
            asset_grants={(*self.scope, r) for r in (self.shared, self.gap, self.discovered)},
            service_grants={(*self.scope, s) for s in self.snapshot.services},
            deployment_grants={(*self.scope, "stream", "r1"), (*self.scope, "ui", "r1"),
                               (*self.scope, "ui", "r2")},
        )
        return query_catalog_registration_gaps(claims, **{**defaults, **options})

    def test_reverse_lookup_preserves_shared_links_and_scoped_identity(self):
        a = self.claim
        peer = replace(a, service="ui", kind="declared")
        unrelated = (
            replace(a, resource=self.gap, organization="neighbour"),
            replace(a, resource=self.gap, environment="staging"),
            replace(a, resource=self.discovered),
            replace(a, resource=self.gap, valid_until=10),
            replace(a, resource=self.gap, valid_from=11),
            replace(a, resource=self.gap, collected_at=16),
            MappingProposal(*self.scope, "stream", "r1", "queue", self.gap, "guess", 4, 14, 15),
        )
        result = self.query([a, peer, *unrelated, peer])
        self.assertEqual(result, {
            "status": "complete", "reasons": [], "organization": "studio", "environment": "integration",
            "validAt": 10, "knownAt": 15, "inventory": {"validAt": 10, "collectedAt": 12},
            "assets": [
                {"resource": list(self.gap), "status": "unlinked", "reasons": ["no_matching_link"], "links": []},
                {"resource": list(self.shared), "status": "linked", "reasons": [],
                 "links": [{"service": "stream", "deployment": "r1"}, {"service": "ui", "deployment": "r1"}]},
            ],
        })
        self.assertEqual(self.query([peer, a, *reversed(unrelated)]), result)
        later = self.query(unrelated, known_at=16)
        self.assertEqual(later["assets"][0]["status"], "linked")

    def test_conflicts_stay_visible_without_erasing_other_asset_evidence(self):
        first = RevisedAssetClaim(**vars(self.claim), catalog_revision="c1", mapping_revision="m8")
        peer = replace(first, service="ui", deployment="r2", mapping_revision="m9")
        other = replace(self.claim, resource=self.gap)
        self.assertEqual(self.query([first, peer, other])["status"], "complete")
        for correction in (replace(first, owner="different"), replace(first, mapping_revision="m2")):
            with self.subTest(correction=correction):
                result = self.query([correction, peer, other, first])
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["reasons"], ["conflicting_links"])
                linked, contested = result["assets"]
                self.assertEqual(linked["status"], "linked")
                self.assertEqual(contested["status"], "conflict")
                self.assertEqual(contested["links"], [
                    {"service": "stream", "deployment": "r1"}, {"service": "ui", "deployment": "r2"},
                ])
                self.assertNotIn("different", repr(result))

    def test_explicitly_empty_inventories_and_deployment_scopes(self):
        empty = replace(self.snapshot, discovered=(), registered=(), services=())
        options = dict(snapshot=empty, deployments={}, service_grants=set(), deployment_grants=set())
        self.assertEqual(self.query(**options)["assets"], [])
        self.assertEqual(self.query(**options)["status"], "complete")
        one = replace(empty, registered=(self.gap,), services=("parked",))
        options.update(snapshot=one, deployments={"parked": ()},
                       service_grants={(*self.scope, "parked")})
        self.assertEqual(self.query(**options)["assets"][0]["status"], "unlinked")
        options["service_grants"] = set()
        self.assertEqual(self.query(**options)["assets"][0]["reasons"], ["links_restricted"])

    def test_public_python_consumer_from_temporary_directory(self):
        consumer = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from jjamtong.tools.evidence_web.catalog_assets import AssetClaim, CatalogSnapshot, query_catalog_registration_gaps

asset = ('datacenter/1', 'disk', 'lun-7')
discovered = ('account/8', 'bucket', 'reports')
scope = ('research', 'west')
source = json.loads(Path('fixture.json').read_text(encoding='utf-8'))
snapshot = CatalogSnapshot(*scope, 23, 24, (discovered,), (asset,), ('search',))
for case in source:
    resource = discovered if case.get('discovered') else asset
    row = AssetClaim(*scope, case.get('service', 'search'), case.get('deployment', 'canary'), resource,
                     'index', 'declared', 'cmdb', 21, 32, 25)
    grants = {(*scope, 'search', d) for d in ('canary', 'preview')} if case['allowed'] else set()
    grants.add((*scope, 'archive', 'cold'))
    result = query_catalog_registration_gaps(
        [row] if case['claim'] else [], snapshot, organization=scope[0], environment=scope[1],
        valid_at=23, known_at=25, inventory_coverage='complete', link_coverage=case['coverage'],
        deployments={'search': ('canary',)},
        service_grants={(*scope, 'search')} if case.get('service_allowed', True) else set(),
        asset_grants={(*scope, asset), (*scope, discovered)},
        deployment_grants=grants)
    print(json.dumps(result))
"""
        root = Path(__file__).resolve().parents[1]
        cases = [
            dict(claim=False, coverage="complete", allowed=True),
            dict(claim=True, coverage="complete", allowed=True),
            dict(claim=True, coverage="complete", allowed=False),
            dict(claim=False, coverage="partial", allowed=True),
            dict(claim=True, coverage="complete", allowed=True, discovered=True, deployment="preview"),
            dict(claim=False, coverage="complete", allowed=True, service_allowed=False),
            dict(claim=True, coverage="complete", allowed=True, service_allowed=False, deployment=None),
            dict(claim=True, coverage="complete", allowed=True, service_allowed=False, deployment="preview"),
            dict(claim=True, coverage="complete", allowed=True, deployment="sealed"),
            dict(claim=True, coverage="complete", allowed=True, service="archive", deployment="cold"),
            dict(claim=True, coverage="complete", allowed=True, service=None, deployment="sealed"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.json"
            path.write_text(json.dumps(cases), encoding="utf-8")
            run = subprocess.run([sys.executable, "-I", "-B", "-c", consumer, str(root)],
                                 cwd=directory, capture_output=True, text=True, check=True, timeout=15)
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), cases)
        results = [json.loads(line) for line in run.stdout.splitlines()]
        self.assertEqual([r["status"] for r in results], ["complete", "complete"] + ["partial"] * 9)
        self.assertEqual([r["assets"][0]["status"] for r in results],
                         ["unlinked", "linked"] + ["unknown"] * 9)
        self.assertEqual(results[2]["reasons"], ["links_restricted"])
        self.assertNotIn("canary", json.dumps(results[2]))
        self.assertEqual(results[3]["reasons"], ["link_coverage_incomplete"])
        self.assertEqual(results[4]["reasons"], ["link_scope_incomplete"])
        self.assertEqual(len(results[4]["assets"]), 1)
        self.assertNotIn("preview", json.dumps(results[4]))
        self.assertEqual(results[5]["reasons"], ["links_restricted"])
        self.assertEqual(results[5], results[6])
        self.assertEqual(results[5], results[7])
        self.assertEqual(results[5], results[8])
        self.assertEqual(results[5], results[9])
        self.assertEqual(results[10]["reasons"], ["link_scope_incomplete"])


if __name__ == "__main__":
    unittest.main()
