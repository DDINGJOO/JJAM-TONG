import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.catalog_assets import AssetClaim
from jjamtong.tools.evidence_web.flow_join import AssetUse, query_rollback_route_assets

if __package__:
    from .test_workload_rollback_routing import fixture
else:
    from test_workload_rollback_routing import fixture


def inputs():
    data = fixture()
    rollback, = data["records"]
    uses = []
    for link, name in [(rollback.replacement, "cache"), (rollback.restored, "queue")]:
        claim = AssetClaim("org", "east", "index", link.execution.deployment,
                           ("lab", "storage", name), "team", "observed", name + "-map",
                           19, 24, 22)
        uses.append(AssetUse(link, claim, "v1"))
    data.update(occurrence="x", uses=uses, claims=[u.claim for u in uses],
                source_grants=data["source_grants"] + ("cache-map", "queue-map"),
                use_grants={(u.link.execution, u.claim.resource, u.generation) for u in uses})
    return data


def sample(previous):
    return dict(previous=query_rollback_route_assets(previous, occurrence=None, known_at=0),
                synthetic=query_rollback_route_assets(**inputs()))


class RollbackRouteAssets(unittest.TestCase):
    def setUp(self):
        self.data = inputs()
        self.actual, self.target = self.data["uses"]

    def read(self, **changes):
        return query_rollback_route_assets(**{**self.data, **changes})

    def test_occurrence_not_request_id(self):
        result = self.read()
        self.assertEqual(("complete", "mismatch", 20, 23),
                         tuple(result[k] for k in ("status", "routing", "occurredAt", "knownAt")))
        self.assertNotIn("impact", result)
        for side, expected in [("target", ("three", "stable", "g3", "queue-map", 20, 40)),
                               ("actual", ("two", "new", "g2", "cache-map", 10, 25))]:
            row = result[side]
            mapping, = row["mappings"]
            self.assertEqual(expected, (row["deployment"], row["build"], row["resource"][-1],
                                        mapping["catalogSource"], mapping["linkFrom"], mapping["linkUntil"]))
            self.assertEqual(("inventory", expected[-2], 19, 24, 22), tuple(mapping[k] for k in
                             ("linkSource", "linkCollectedAt", "validFrom", "validUntil", "collectedAt")))
        other = self.read(occurrence="y")
        self.assertEqual(other["target"], other["actual"])
        self.assertEqual("match", other["routing"])
        self.assertEqual("unknown", self.read(occurrence="same")["status"])
        self.assertEqual("unknown", self.read(decisions=[])["status"])
        self.assertEqual("partial", self.read(complete=False)["status"])

    def test_no_fallback_by_name(self):
        link = self.target.link
        for change in [dict(environment="west"), dict(organization="other"),
                       dict(build="new"), dict(resource=self.actual.link.execution.resource)]:
            other = replace(link, execution=replace(link.execution, **change))
            result = self.read(uses=[self.actual, replace(self.target, link=other)])
            self.assertEqual("unknown", result["target"]["status"])
            self.assertEqual("complete", result["actual"]["status"])
        self.assertEqual("unknown", self.read(uses=[])["target"]["status"])
        self.assertEqual("unknown", self.read(claims=[])["actual"]["status"])

    def test_cutoff_interval_declaration_and_conflict(self):
        for field in ("link", "claim"):
            for change in [dict(collected_at=24), dict(valid_until=20), dict(valid_from=21),
                           dict(kind="declared")]:
                use = replace(self.actual, **{field: replace(getattr(self.actual, field), **change)})
                result = self.read(uses=[use, self.target], claims=[use.claim, self.target.claim])
                self.assertEqual("unknown", result["actual"]["status"])
                self.assertNotIn("cache-map", str(result))
        conflict = replace(self.actual.claim, owner="other")
        self.assertEqual("conflicting_mapping",
                         self.read(claims=self.data["claims"] + [conflict])["actual"]["reason"])
        variant = replace(self.target, generation="v2")
        grants = self.data["use_grants"] | {(variant.link.execution, variant.claim.resource, "v2")}
        self.assertEqual("conflicting_mapping", self.read(
            uses=self.data["uses"] + [variant], use_grants=grants)["target"]["reason"])

    def test_recheck_grants(self):
        for args in [dict(use_grants={(self.actual.link.execution, self.actual.claim.resource, "v1")}),
                     dict(source_grants=set(self.data["source_grants"]) - {"queue-map"})]:
            result = self.read(**args)
            self.assertEqual({"status": "restricted"}, result["target"])
            self.assertNotIn("queue", str(result))
            self.assertEqual("complete", result["actual"]["status"])
        result = self.read(source_grants=set(self.data["source_grants"]) - {"gateway"})
        self.assertEqual("restricted", result["status"])
        self.assertNotIn("target", result)
        self.assertEqual("restricted", self.read(execution_grants=())["status"])


if __name__ == "__main__":
    unittest.main()
