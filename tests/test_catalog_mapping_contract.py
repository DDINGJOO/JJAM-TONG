"""#31 synthetic catalog lookup. Grants and evidence classifications are inputs."""

import json
import unittest
from pathlib import Path


EXAMPLE = Path(__file__).resolve().parents[1] / "specs/examples/catalog-mapping-v1.json"


def lookup(snapshots, valid_at, known_at, grants):
    """Select one as-of snapshot. Never infer identity from names or tags."""
    matches = [s for s in snapshots if s["validFrom"] <= valid_at < s["validUntil"]
               and s["collectedAt"] <= known_at]
    if len(matches) != 1:
        return {"status": "unknown" if not matches else "conflict"}

    snapshot = matches[0]
    if not all(snapshot.get(k) for k in ("source", "catalogRevision", "mappingRevision")):
        return {"status": "unknown"}
    result = {key: value for key, value in snapshot.items() if key != "claims"}
    resources = {}
    result.update(status="complete", resources=resources)
    for claim in snapshot["claims"]:
        if not isinstance(claim.get("collectedAt"), int):
            result["status"] = "partial"
            continue
        if claim["collectedAt"] > known_at:
            continue
        key = claim.get("resource")
        if not isinstance(key, list) or len(key) != 3 or not all(
                isinstance(part, str) and part.strip() for part in key):
            result["status"] = "partial"
            continue
        identity = tuple(key)
        kind = claim.get("kind")
        deployment = claim.get("deployment")
        if (identity not in grants or not str(claim.get("source") or "").strip()
                or kind not in {"observed", "confirmed", "declared", "candidate",
                                "conflict", "stale", "unregistered"}
                or (kind != "unregistered" and deployment not in snapshot["deployments"])
                or (kind == "unregistered" and deployment is not None)):
            result["status"] = "partial"
            continue
        resources.setdefault(identity, []).append(claim)
        if claim["kind"] in {"stale", "conflict", "candidate"}:
            result["status"] = "partial"
    return result


class CatalogMappingTest(unittest.TestCase):
    def setUp(self):
        self.example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.history = self.example["snapshots"]
        self.grants = {tuple(c["resource"]) for s in self.history for c in s["claims"]}
        self.now = lookup(self.history, 8, 8, self.grants)

    def test_multiple_deployments_and_shared_database(self):
        # BDD-CAT-001
        deployments = self.now["deployments"]
        self.assertEqual({d["environment"] for d in deployments.values()
                          if d["service"] == "fares"}, {"EKS", "ECS", "Kubernetes"})
        resources = self.now["resources"]
        shared = resources["aws/a/west", "db", "42"]
        self.assertEqual([(deployments[c["deployment"]]["service"], c["kind"])
                          for c in shared], [("fares", "confirmed"), ("alerts", "confirmed")])
        self.assertEqual([c["kind"] for c in resources["site/south/cluster/one", "pod", "17"]],
                         ["declared"])

    def test_move_preserves_history_and_separate_versions(self):
        # BDD-CAT-002, BDD-ONB-001/003
        for tick, owner, repo, module, deployment, versions, scope in [
            (4, "east", "demo/transit", "fare", "local", ("c1", "m1", "r1", "b1", "a1"), "site/north/cluster/one"),
            (5, "west", "demo/mobility", "apps/prices", "primary", ("c2", "m3", "r2", "b8", "a4"), "aws/a/west"),
        ]:
            view = lookup(self.history, tick, 8, self.grants)
            service = view["services"]["fares"]
            self.assertEqual(service, dict(system="rail", owner=owner, repository=repo, module=module))
            d = view["deployments"][deployment]
            self.assertEqual(d["service"], "fares")
            self.assertEqual((view["catalogRevision"], view["mappingRevision"],
                              d["code"], d["build"], d["analysis"]), versions)
            self.assertTrue(any(k[0] == scope and any(c["deployment"] == deployment for c in claims)
                                for k, claims in view["resources"].items()))
        self.assertNotIn("local", self.now["deployments"])
        self.assertEqual(lookup(self.history, 5, 5, self.grants), {"status": "unknown"})
        self.assertEqual(lookup(self.history, 12, 12, self.grants), {"status": "unknown"})
        self.assertEqual(lookup(self.history * 2, 8, 8, self.grants), {"status": "conflict"})

    def test_same_name_and_native_id_do_not_resolve_candidates(self):
        # BDD-CAT-003
        for scope, kind in [("aws/b/west", "candidate"), ("site/north", "conflict")]:
            claims = self.now["resources"][scope, "db", "42"]
            self.assertEqual([(c["name"], c["kind"]) for c in claims], [("prices", kind)])

    def test_collectors_preserve_distinct_evidence(self):
        # BDD-CAT-004
        key = ("aws/a/west/cluster/two", "pod", "17")
        for known, expected in [(6, [("probe", 6)]), (7, [("probe", 6), ("agent", 7)])]:
            claims = lookup(self.history, 5, known, self.grants)["resources"][key]
            self.assertEqual([(c["source"], c["collectedAt"]) for c in claims], expected)

    def test_incomplete_map_is_not_absence(self):
        # BDD-CAT-005, BDD-ONB-010
        self.assertEqual(self.now["status"], "partial")
        self.assertIn("routes", self.now["services"])
        self.assertNotIn("routes", {d["service"] for d in self.now["deployments"].values()})
        resources = self.now["resources"]
        self.assertEqual(resources["site/north", "disk", "9"][0]["kind"], "stale")
        orphan = resources["site/south", "disk", "5"][0]
        self.assertEqual((orphan["deployment"], orphan["kind"]), (None, "unregistered"))

    def test_revoked_grants_also_apply_to_history(self):
        # BDD-CAT-006, BDD-ONB-008
        for tick in (3, 8):
            view = lookup(self.history, tick, 8, set())
            self.assertEqual(view["resources"], {})
            self.assertEqual(view["status"], "partial")
            self.assertNotIn("claims", view)
            self.assertIn("fares", view["services"])

    def test_incomplete_identity_or_provenance(self):
        old = self.history[0]
        self.assertEqual(lookup([old], 3, 3, self.grants)["status"], "complete")
        for field in ("catalogRevision", "mappingRevision", "source"):
            self.assertEqual(lookup([dict(old, **{field: None})], 3, 3, self.grants),
                             {"status": "unknown"})
        for field, value in [("resource", ["", "pod", "17"]), ("source", None),
                             ("kind", "unknown"), ("collectedAt", None), ("deployment", "missing")]:
            claim = dict(old["claims"][0], **{field: value})
            view = lookup([dict(old, claims=[claim])], 3, 3, self.grants | {("", "pod", "17")})
            self.assertEqual(view["resources"], {})
            self.assertEqual(view["status"], "partial")
