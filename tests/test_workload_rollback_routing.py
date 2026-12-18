import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import (
    Execution, Link, Request, RequestExecution, Rollback, RoutingDecision,
    query_rollback_requests, query_rollback_routing,
)


def fixture():
    first = Execution("org", "east", "index", "stable", "one", ("vm", "lab", "host", "g1"))
    mid = replace(first, build="new", deployment="two", resource=("vm", "lab", "host", "g2"))
    last = replace(first, deployment="three", resource=("vm", "lab", "host", "g3"))
    runs = first, mid, last
    links = [Link(run, "observed", "inventory", start, end, start)
             for run, (start, end) in zip(runs, [(0, 10), (10, 25), (20, 40)])]
    samples = [RequestExecution(key, Request("same", 20, run.resource, "span", 21),
                                run, "runtime", 22) for key, run in [("x", mid), ("y", last)]]
    decisions = [RoutingDecision(key, "same", 20, last, "gateway", 23) for key in ("x", "y")]
    return dict(records=[Rollback(*links, "change", 20)], observations=samples,
                decisions=decisions, known_at=23, execution_grants=runs, complete=True,
                source_grants=("change", "inventory", "span", "runtime", "gateway"))


def sample(previous):
    return dict(previous=query_rollback_routing(previous, [], [], known_at=0),
                synthetic=query_rollback_routing(**fixture()))


class RollbackRouting(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.x, self.y = self.data["decisions"]
        self.first, self.mid, self.last = self.data["execution_grants"]

    def read(self, **changes):
        return query_rollback_routing(**{**self.data, **changes})

    def test_distinct_occurrences_and_sources(self):
        result = self.read()
        self.assertEqual("complete", result["status"])
        mid, last = result["phases"][1:]
        x, = mid["requests"]
        y, = last["requests"]
        self.assertEqual(("x", "runtime", "two", "new", "g2"),
                         (x["occurrence"], x["executionSource"], mid["deployment"],
                          mid["build"], mid["resource"][-1]))
        self.assertEqual(dict(status="mismatch", deployment="three", build="stable",
                              resource=list(self.last.resource),
                              sources=[dict(source="gateway", collectedAt=23)]), x["routing"])
        self.assertEqual(("y", "match"), (y["occurrence"], y["routing"]["status"]))
        self.assertEqual("partial", self.read(complete=False)["status"])

    def test_no_inference_from_policy_reused_id_or_future_decision(self):
        for item in [dict(weight=100), replace(self.x, occurrence="z"),
                     replace(self.x, collected_at=24), replace(self.x, source="")]:
            result = self.read(decisions=[item, self.y])
            self.assertEqual("partial", result["status"])
            self.assertEqual("unknown", result["phases"][1]["requests"][0]["routing"]["status"])
        self.assertEqual("complete", self.read(decisions=[replace(self.x, collected_at=24),
                                                         self.y], known_at=24)["status"])

    def test_conflicting_targets_or_occurrence_identity(self):
        for other in [replace(self.x, target=self.mid), replace(self.x, request_id="other"),
                      replace(self.x, occurred_at=21)]:
            result = self.read(decisions=[self.x, other])
            self.assertEqual(("conflict", []), (result["status"], result["phases"]))

    def test_time_bounds(self):
        self.assertEqual("mismatch", self.read(decisions=[replace(self.x, collected_at=19)])["status"])
        _, y = self.data["observations"]
        later = replace(y, request=replace(y.request, occurred_at=25, collected_at=25),
                        collected_at=25)
        expired = replace(self.y, target=self.mid, occurred_at=25, collected_at=25)
        result = self.read(observations=[later], decisions=[expired], known_at=25)
        self.assertEqual("routing_time", result["reason"])

    def test_other_scope_generation_and_revoked_access(self):
        for change in [dict(organization="other"), dict(environment="other"),
                       dict(service="other"), dict(resource=self.first.resource)]:
            target = replace(self.last, **change)
            result = self.read(decisions=[replace(self.x, target=target)],
                               execution_grants=self.data["execution_grants"] + (target,))
            self.assertEqual(("mismatch", []), (result["status"], result["phases"]))
        for denied in ["gateway", "runtime", "span"]:
            result = self.read(source_grants=set(self.data["source_grants"]) - {denied})
            self.assertEqual(dict(status="restricted", reason=result["reason"], phases=[]), result)
            self.assertNotIn(denied, str(result))
        self.assertEqual("restricted", self.read(execution_grants=[self.first, self.mid])["status"])

    def test_sequential_query_remains_separate(self):
        record, = self.data["records"]
        record = replace(record, replacement=replace(record.replacement, valid_until=20))
        args = dict(self.data, records=[record], observations=[(self.last,
                                                               self.data["observations"][1].request)])
        self.assertEqual("unsupported", query_rollback_routing(**args)["status"])
        del args["decisions"]
        self.assertEqual("complete", query_rollback_requests(**args)["status"])


if __name__ == "__main__":
    unittest.main()
