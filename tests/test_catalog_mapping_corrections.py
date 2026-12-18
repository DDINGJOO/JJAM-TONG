"""#31: one explicit correction layer over synthetic catalog snapshots."""

import json
import unittest
from itertools import permutations

if __package__:
    from .test_catalog_mapping_contract import EXAMPLE, lookup
else:
    from test_catalog_mapping_contract import EXAMPLE, lookup


def as_known(history, corrections, valid_at, known_at, grants):
    """Corrections are full snapshots for one catalog history, never name matches."""
    base = lookup(history, valid_at, known_at, grants)
    if "resources" not in base:
        return base
    target = (base["source"], base["catalogRevision"], base["mappingRevision"])
    visible = []
    for change in corrections:
        if not change["validFrom"] <= valid_at < change["validUntil"]:
            continue
        if type(change.get("collectedAt")) is not int:
            return {"status": "unknown"}
        if change["collectedAt"] > known_at:
            continue
        if (change.get("replaces") != target
                or change["collectedAt"] <= base["collectedAt"]
                or not all(isinstance(change.get(k), str) and change[k].strip()
                           for k in ("source", "catalogRevision", "mappingRevision"))):
            return {"status": "unknown"}
        if change not in visible:
            visible.append(change)
    return lookup(visible, valid_at, known_at, grants) if visible else base


class CorrectionTest(unittest.TestCase):
    def setUp(self):
        self.history = json.loads(EXAMPLE.read_text(encoding="utf-8"))["snapshots"]
        current = self.history[1]
        self.db = ("aws/a/west", "db", "42")
        self.grants = {tuple(c["resource"]) for s in self.history for c in s["claims"]}
        unchanged = [c for c in current["claims"] if tuple(c["resource"]) != self.db]
        shared = [c for c in current["claims"] if tuple(c["resource"]) == self.db]
        self.fix = dict(current, validUntil=8, collectedAt=9, mappingRevision="m4",
                        replaces=("inventory-b", "c2", "m3"), claims=[
                            dict(c, deployment="second" if c["deployment"] == "primary"
                                 else c["deployment"], collectedAt=9, source="audit")
                            for c in shared] + unchanged)

    def view(self, valid, known, *changes):
        return as_known(self.history, changes, valid, known, self.grants)

    def test_move_and_late_correction(self):
        self.assertEqual(self.view(5, 5, self.fix), {"status": "unknown"})
        self.assertEqual(self.view(4, 10, self.fix)["mappingRevision"], "m1")
        for valid, known, revision, links in [
            (5, 6, "m3", ["primary"]),
            (5, 8, "m3", ["primary", "batch"]),
            (5, 9, "m4", ["second", "batch"]),
            (7, 10, "m4", ["second", "batch"]),
            (8, 10, "m3", ["primary", "batch"]),
            (5, 8, "m3", ["primary", "batch"]),
        ]:
            with self.subTest(valid=valid, known=known):
                view = self.view(valid, known, self.fix)
                self.assertEqual(view["mappingRevision"], revision)
                claims = view["resources"][self.db]
                self.assertEqual([c["deployment"] for c in claims], links)
                self.assertEqual([view["deployments"][d]["service"] for d in links],
                                 ["fares", "alerts"][:len(links)])
                if revision == "m4":
                    self.assertEqual(view["catalogRevision"], "c2")
                    self.assertEqual(view["resources"]["aws/b/west", "db", "42"][0]["kind"],
                                     "candidate")
                    self.assertEqual(view["deployments"]["second"]["build"], "b9")
                    self.assertEqual([(c["source"], c["collectedAt"]) for c in claims],
                                     [("audit", 9), ("audit", 9)])

    def test_duplicate_and_competing_corrections(self):
        duplicate = dict(self.fix)
        self.assertEqual(self.view(6, 9, self.fix, duplicate)["mappingRevision"], "m4")
        other = dict(self.fix, collectedAt=10, claims=self.fix["claims"][1:])
        for order in permutations([self.fix, duplicate, other]):
            self.assertEqual(self.view(6, 9, *order)["mappingRevision"], "m4")
            self.assertEqual(self.view(6, 10, *order), {"status": "conflict"})
        simultaneous = dict(other, collectedAt=9)
        self.assertEqual(self.view(6, 9, self.fix, simultaneous), {"status": "conflict"})

    def test_no_implicit_replacement(self):
        for key, value in [("source", " "), ("collectedAt", None), ("replaces", None),
                           ("replaces", ("inventory-a", "c2", "m3")),
                           ("replaces", ("inventory-b", "c1", "m3")),
                           ("replaces", ("inventory-b", "c2", "m2"))]:
            self.assertEqual(self.view(6, 10, dict(self.fix, **{key: value})),
                             {"status": "unknown"})

    def test_partial_source_and_revoked_resource(self):
        first, second = self.fix["claims"][:2]
        for missing in [dict(first, source=None), dict(first, source=" ")]:
            view = self.view(6, 10, dict(self.fix, claims=[missing, second]))
            self.assertEqual(view["status"], "partial")
            self.assertEqual(view["resources"], {self.db: [second]})
        self.grants.remove(self.db)
        for known in (8, 9):
            view = self.view(6, known, self.fix)
            self.assertEqual(view["status"], "partial")
            self.assertNotIn(self.db, view["resources"])
            self.assertNotIn("claims", view)
