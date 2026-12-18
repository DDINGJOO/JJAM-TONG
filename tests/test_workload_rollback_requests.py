import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import (
    Execution, Link, Request, Rollback, query_rollback_requests,
)


def fixture():
    # A resource can survive both transitions. The build alone is ambiguous.
    first = Execution("lab", "west", "ledger", "blue", "one", ("vm", "local", "node", "g1"))
    middle = replace(first, deployment="two", build="green")
    last = replace(first, deployment="three")
    runs = (first, middle, last)
    links = [Link(run, "observed", "inventory", start, start + 10, start + 1)
             for run, start in zip(runs, (10, 20, 30))]
    record = Rollback(*links, "operations", 35)
    requests = [(link.execution, Request("same", link.valid_from, link.execution.resource,
                                         "trace", link.valid_from + 2)) for link in links]
    return dict(records=[record], observations=requests, known_at=35, complete=True,
                execution_grants=runs, source_grants=("operations", "inventory", "trace"))


def sample(previous):
    return dict(previous=query_rollback_requests(previous, [], known_at=0),
                synthetic=query_rollback_requests(**fixture()))


class RollbackRequests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.report, = self.data["records"]
        self.first, self.middle, self.last = self.data["execution_grants"]

    def read(self, **changes):
        return query_rollback_requests(**{**self.data, **changes})

    def test_observed_runs_and_sources(self):
        result = self.read()
        self.assertEqual("complete", result["status"])
        self.assertEqual([dict(source="operations", collectedAt=35)], result["reports"])
        self.assertEqual([(name, build, start, start + 1, "inventory", [
            dict(requestId="same", occurredAt=start, source="trace", collectedAt=start + 2)])
            for name, build, start in [("one", "blue", 10), ("two", "green", 20),
                                       ("three", "blue", 30)]],
            [(p["deployment"], p["build"], p["validFrom"], p["collectedAt"],
              p["source"], p["requests"]) for p in result["phases"]])
        self.assertEqual("partial", self.read(complete=False)["status"])
        self.assertEqual("unknown", self.read(records=[])["status"])

    def test_end_exclusive_and_same_build_in_another_run_or_scope(self):
        other = replace(self.first, deployment="four")
        east = replace(self.first, environment="east")
        observations = [(run, Request("excluded", tick, run.resource, "trace", tick))
                        for run, tick in [(self.first, 20), (other, 10), (east, 10)]]
        result = self.read(observations=observations)
        self.assertEqual("partial", result["status"])
        self.assertNotIn("excluded", str(result))
        mixed = replace(self.report, original=replace(self.report.original, execution=east))
        self.assertEqual("mismatch", self.read(records=[mixed], execution_grants=(
            self.last, self.middle, east))["status"])

    def test_collection_cutoff_applies_to_each_record(self):
        self.assertEqual("unknown", self.read(known_at=34)["status"])
        delayed = replace(self.report, restored=replace(self.report.restored, collected_at=36))
        self.assertEqual("partial", self.read(records=[delayed])["status"])
        declared = replace(self.report, original=replace(self.report.original, kind="declared"))
        self.assertEqual([], self.read(records=[declared])["phases"])
        late = Request("delayed", 31, self.last.resource, "trace", 36)
        self.assertNotIn("delayed", str(self.read(observations=[(self.last, late)])))
        self.assertIn("delayed", str(self.read(observations=[(self.last, late)], known_at=36)))

    def test_conflicts_and_permissions(self):
        other = replace(self.middle, deployment="other")
        report = replace(self.report, replacement=replace(self.report.replacement, execution=other))
        result = self.read(records=[report, self.report],
                           execution_grants=self.data["execution_grants"] + (other,))
        self.assertEqual(("conflict", []), (result["status"], result["phases"]))
        for change in [dict(execution_grants=[self.middle, self.first]),
                       dict(source_grants=["trace", "inventory"]),
                       dict(source_grants=["operations", "inventory"])]:
            restricted = self.read(**change)
            self.assertEqual(("restricted", []), (restricted["status"], restricted["phases"]))
            self.assertNotIn("ledger", str(restricted))


if __name__ == "__main__":
    unittest.main()
