"""#32. Synthetic catalog views only. See specs/examples/catalog-mapping-counterexamples-v1.md."""

import json
import unittest
from pathlib import Path

if __package__:
    from .test_catalog_mapping_contract import lookup
else:
    from test_catalog_mapping_contract import lookup


EXAMPLE = Path(__file__).resolve().parents[1] / "specs/examples/catalog-mapping-counterexamples-v1.json"


def replay(claim, updates, until):
    """Replay one source's ordered checks of one previously observed relation."""
    last = claim["collectedAt"]
    gaps = []
    for check in updates:
        if check["at"] > until:
            break
        if check["result"] == "observed":
            last = check["at"]
        else:
            gaps.append(check)
    stale = gaps and gaps[-1]["at"] > last
    return dict(claim, kind="stale" if stale else "observed", collectedAt=last, gaps=gaps)


def project(snapshot, events, resources, relations, event_ids):
    """Catalog read is granted. Only explicitly permitted fields leave this example."""
    view = lookup([snapshot], 6, 6, resources)
    result = dict(services=view["services"], status=view["status"], links=[], events=[])
    for key, claims in view["resources"].items():
        for claim in claims:
            deployment = claim["deployment"]
            if (key, deployment) in relations:
                result["links"].append((key, deployment, claim["kind"]))
            else:
                result["status"] = "partial"
    for event in events:
        key = tuple(event["resource"])
        if key in view["resources"] and event["id"] in event_ids:
            result["events"].append((key, event["id"]))
        else:
            result["status"] = "partial"
    return result


class CatalogCounterexamples(unittest.TestCase):
    def setUp(self):
        data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.history = data["snapshots"]
        self.current = self.history[-1]
        self.events = data["events"]
        self.updates = data["updates"]
        self.keys = {tuple(c["resource"]) for s in self.history for c in s["claims"]}

    def test_move_and_parallel_deployments(self):
        # BDD-CAT-001/002
        now = lookup(self.history, 5, 6, self.keys)
        old = lookup(self.history, 4, 6, self.keys)
        for view, owner, deployment, key, build in [
            (old, "north", "legacy", ("site/a", "pod", "7"), "b6"),
            (now, "south", "primary", ("aws/a", "task", "9"), "b8"),
        ]:
            self.assertEqual(view["services"]["board-service"]["owner"], owner)
            self.assertEqual(view["resources"][key][0]["deployment"], deployment)
            self.assertEqual(view["deployments"][deployment]["build"], build)
            self.assertEqual(view["deployments"][deployment]["service"], "board-service")
        self.assertTrue(old["resources"].keys().isdisjoint(now["resources"]))
        self.assertEqual({d["environment"] for d in now["deployments"].values()
                          if d["service"] == "board-service"}, {"EKS", "ECS", "on-prem"})
        self.assertEqual(now["resources"]["site/b", "pod", "7"][0]["kind"], "declared")

    def test_shared_database_and_ambiguous_tags(self):
        # BDD-CAT-003
        view = lookup(self.history, 6, 6, self.keys)
        databases = {key: claims for key, claims in view["resources"].items() if key[1] == "db"}
        self.assertEqual({(c["name"], c["tag"]) for cs in databases.values() for c in cs},
                         {("posts", "board")})
        self.assertEqual({k: {(c["deployment"], c["kind"]) for c in cs}
                          for k, cs in databases.items()}, {
            ("aws/a", "db", "1"): {("primary", "confirmed"), ("batch", "confirmed")},
            ("aws/b", "db", "1"): {("primary", "candidate")},
            ("site/b", "db", "1"): {("mirror", "candidate")},
        })

    def test_conflicting_collectors(self):
        # BDD-CAT-004
        key = ("aws/a/eks", "pod", "7")
        expected = {("probe", 5, "preview", "observed"), ("inventory", 6, "batch", "conflict")}
        for claims in (self.current["claims"], self.current["claims"][::-1]):
            view = lookup([dict(self.current, claims=claims)], 6, 6, self.keys)
            self.assertEqual({(c["source"], c["collectedAt"], c["deployment"], c["kind"])
                              for c in view["resources"][key]}, expected)
            self.assertEqual(view["status"], "partial")

    def test_unregistered_and_unmapped(self):
        # BDD-CAT-005
        view = lookup(self.history, 6, 6, self.keys)
        self.assertIn("draft", view["services"])
        self.assertNotIn("draft", {d["service"] for d in view["deployments"].values()})
        orphan = view["resources"]["site/b", "disk", "4"][0]
        self.assertEqual((orphan["deployment"], orphan["kind"]), (None, "unregistered"))

    def test_failed_refresh_preserves_last_observation_and_gaps(self):
        # BDD-CAT-005. Isolate this claim so other conflicts cannot cause partial.
        key = ("aws/a", "task", "9")
        original = lookup(self.history, 5, 5, self.keys)["resources"][key][0]
        reasons = ["disconnected", "permission-denied", "missing-tag"]
        for tick in (6, 7, 8, 9, 10):
            claim = replay(original, self.updates, tick)
            view = lookup([dict(self.current, claims=[claim])], tick, tick, self.keys)
            saved, = view["resources"][key]
            self.assertEqual([g["result"] for g in saved["gaps"]], reasons[:tick - 6])
            self.assertEqual(saved["collectedAt"], 10 if tick == 10 else 5)
            self.assertEqual((saved["deployment"], saved["source"]), ("primary", "inventory"))
            self.assertEqual((saved["kind"], view["status"]),
                             ("stale", "partial") if 7 <= tick <= 9 else ("observed", "complete"))

    def test_independent_read_grants(self):
        # BDD-CAT-006. Compare the entire response, including nested fields.
        task = ("aws/a", "task", "9")
        database = ("aws/a", "db", "1")
        links = {(task, "primary"), (database, "batch")}
        events = {"notice", "restricted"}
        for allowed, relations, ids, expected_links, expected_events in [
            (set(), links, events, [], []),
            (self.keys, set(), set(), [], []),
            ({task}, links, events, [(task, "primary", "observed")], [(task, "notice")]),
            (self.keys, links, set(), [(task, "primary", "observed"), (database, "batch", "confirmed")], []),
        ]:
            self.assertEqual(project(self.current, self.events, allowed, relations, ids),
                             dict(services=self.current["services"], status="partial",
                                  links=expected_links, events=expected_events))

    def test_each_restriction_alone_marks_an_otherwise_complete_view(self):
        task = ("aws/a", "task", "9")
        claim, = [c for c in self.current["claims"] if tuple(c["resource"]) == task]
        snapshot = dict(self.current, claims=[claim])
        for resource in (False, True):
            for relation in (False, True):
                for event in (False, True):
                    view = project(snapshot, self.events[:1], {task} if resource else set(),
                                   {(task, "primary")} if relation else set(),
                                   {"notice"} if event else set())
                    self.assertEqual(view["status"],
                                     "complete" if resource and relation and event else "partial")
                    self.assertEqual(view["links"],
                                     [(task, "primary", "observed")] if resource and relation else [])
                    self.assertEqual(view["events"],
                                     [(task, "notice")] if resource and event else [])

    def test_each_failure_alone_invalidates_freshness(self):
        original = lookup(self.history, 5, 5, self.keys)["resources"]["aws/a", "task", "9"][0]
        for check in self.updates[:-1]:
            self.assertEqual(replay(original, [check], check["at"]),
                             dict(original, kind="stale", gaps=[check]))
