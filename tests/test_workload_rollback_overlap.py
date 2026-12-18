import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import (
    Execution, Link, Request, RequestExecution, Rollback, query_rollback_requests,
)


def fixture():
    resource = ("kubernetes", "cluster", "pod")
    first = Execution("lab", "north", "search", "base", "original", resource)
    middle = replace(first, deployment="canary", build="candidate")
    last = replace(first, deployment="return")
    runs = (first, middle, last)
    links = [Link(run, "observed", "inventory", start, end, start)
             for run, (start, end) in zip(runs, [(0, 10), (10, 25), (20, 40)])]
    request = Request("reused", 20, resource, "trace", 21)
    observations = [RequestExecution(key, request, run, "runtime", 22)
                    for key, run in [("a", middle), ("b", last)]]
    return dict(records=[Rollback(*links, "change", 20)], observations=observations,
                known_at=30, execution_grants=runs, complete=True,
                source_grants=("inventory", "trace", "runtime", "change"))


def sample(previous):
    return dict(previous=query_rollback_requests(previous, [], known_at=0),
                synthetic=query_rollback_requests(**fixture()))


class RollbackOverlap(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.a, self.b = self.data["observations"]
        self.record, = self.data["records"]

    def read(self, **changes):
        return query_rollback_requests(**{**self.data, **changes})

    def test_same_id_resource_and_time_require_direct_identity(self):
        result = self.read()
        self.assertEqual("complete", result["status"])
        self.assertEqual([("canary", "a"), ("return", "b")], [
            (phase["deployment"], row["occurrence"]) for phase in result["phases"]
            for row in phase["requests"]])
        for phase in result["phases"][1:]:
            row, = phase["requests"]
            self.assertEqual(("trace", "runtime", 22, "inventory"), (
                row["source"], row["executionSource"], row["executionCollectedAt"],
                phase["source"]))
        self.assertNotIn("recovered", result)
        self.assertEqual("partial", self.read(complete=False)["status"])

    def test_missing_and_contradictory_bindings(self):
        for missing in [(self.a.execution, self.a.request), replace(self.a, source=""),
                        replace(self.a, execution=None), replace(self.a, occurrence=""),
                        replace(self.a, request=replace(self.a.request,
                                                       resource=("eks", "other", "pod")))]:
            result = self.read(observations=[missing])
            self.assertEqual("partial", result["status"])
            self.assertNotIn("reused", str(result))
        result = self.read(observations=[self.a, replace(self.b, occurrence="a")])
        self.assertEqual(("conflict", []), (result["status"], result["phases"]))

    def test_half_open_intervals_and_delayed_observation(self):
        for item, tick in [(self.b, 19), (self.a, 25)]:
            changed = replace(item, request=replace(item.request, occurred_at=tick,
                                                  collected_at=26), collected_at=27)
            self.assertEqual("partial", self.read(observations=[changed])["status"])
        for late in [replace(self.a, collected_at=31),
                     replace(self.a, request=replace(self.a.request, collected_at=31))]:
            result = self.read(observations=[late])
            self.assertEqual("partial", result["status"])
            self.assertNotIn("reused", str(result))
            self.assertEqual("complete", self.read(observations=[late], known_at=31)["status"])

    def test_restricted_and_cross_scope(self):
        for change in [dict(source_grants=["inventory", "trace", "change"]),
                       dict(source_grants=["inventory", "runtime", "change"]),
                       dict(execution_grants=self.data["execution_grants"][:2])]:
            result = self.read(**change)
            self.assertEqual(("restricted", []), (result["status"], result["phases"]))
        for field in ["organization", "environment"]:
            other = replace(self.b.execution, **{field: "elsewhere"})
            result = self.read(observations=[replace(self.b, execution=other)],
                               execution_grants=self.data["execution_grants"] + (other,))
            self.assertEqual(("mismatch", []), (result["status"], result["phases"]))

    def test_sequential_pair_is_still_supported(self):
        record = replace(self.record, replacement=replace(self.record.replacement, valid_until=20))
        result = self.read(records=[record], observations=[(self.b.execution, self.b.request)])
        self.assertEqual("complete", result["status"])
        self.assertEqual([dict(requestId="reused", occurredAt=20, collectedAt=21, source="trace")],
                         result["phases"][2]["requests"])


if __name__ == "__main__":
    unittest.main()
