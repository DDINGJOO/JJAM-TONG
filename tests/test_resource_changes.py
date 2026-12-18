import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import (
    Execution, Link, WorkloadSnapshot, query_resource_changes,
)


def synthetic_snapshots():
    def snapshot(tick, slots):
        links = {}
        for slot, uid in slots.items():
            target = Execution("lab", "north", "renderer", f"build-{tick}",
                               f"rollout-{tick}", ("kubernetes", "cluster", uid))
            links[slot] = Link(target, "observed", "inventory", tick, tick + 1, tick)
        return WorkloadSnapshot("lab", "north", "renderer", tick, tick, links, True)

    before = snapshot(3, {"left": "same", "main": "old", "retired": "gone"})
    after = snapshot(5, {"right": "same", "main": "new", "extra": "fresh"})
    grants = {link.execution for s in (before, after) for link in s.slots.values()}
    return before, after, grants


class ResourceChangesTest(unittest.TestCase):
    def setUp(self):
        self.before, self.after, self.grants = synthetic_snapshots()

    def compare(self, **overrides):
        return query_resource_changes(self.before, replace(self.after, **overrides),
                                      execution_grants=self.grants)

    def test_inventory_membership_and_affected_deployments(self):
        result = self.compare()
        self.assertEqual("complete", result["status"])
        self.assertEqual(["moved", "created", "replaced", "deleted"],
                         [row["kind"] for row in result["changes"]])
        moved, created, replaced, deleted = result["changes"]
        self.assertEqual(moved["before"]["resource"], moved["after"]["resource"])
        self.assertEqual(["rollout-3", "rollout-5"],
                         [replaced[k]["deployment"] for k in ("before", "after")])
        self.assertIsNone(created["before"])
        self.assertIsNone(deleted["after"])
        self.assertEqual(result, self.compare(slots=dict(reversed(list(self.after.slots.items())))))

    def test_absence_requires_complete_inventory(self):
        self.assertEqual("unknown", query_resource_changes(
            None, None, execution_grants=())["status"])
        self.assertEqual("partial", self.compare(complete=False, slots={})["status"])
        self.assertEqual(["deleted"] * 3, [r["kind"] for r in self.compare(slots={})["changes"]])
        self.assertEqual("mismatch", self.compare(environment="south")["status"])
        self.assertEqual("unknown", self.compare(valid_at=3)["status"])
        restricted = query_resource_changes(self.before, self.after,
                                            execution_grants=self.grants - {
                                                self.after.slots["right"].execution})
        self.assertEqual("restricted", restricted["status"])
        self.assertEqual([], restricted["changes"])

    def test_unobserved_and_ambiguous_links(self):
        link = self.after.slots["main"]
        for bad in (replace(link, collected_at=6), replace(link, valid_until=5),
                    replace(link, kind="declared"), replace(link, source="")):
            self.assertEqual("partial", self.compare(slots={"main": bad})["status"])
        self.assertEqual("partial", self.compare(slots={"a": link, "b": link})["status"])


if __name__ == "__main__":
    unittest.main()
