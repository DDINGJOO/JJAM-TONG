"""#12, BDD-UPD-001..004. Replay one deployment slot in the fixed #11 scope.

Times describe a synthetic trace, not operational deadlines. The source was
confirmed at rev1 before the trace. A retry uses the same static input.
"""
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest


EXAMPLES = Path(__file__).resolve().parents[1] / "specs/examples"


def read(name):
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


def identity(row):
    return row["build"], row["revision"], row["artifact"]


class GraphRollbackTest(unittest.TestCase):
    def setUp(self):
        self.trace = read("graph-rollback-v1.json")
        self.assertEqual(self.trace["source"], "graph-refresh-v1.json")
        graph = read(self.trace["source"])
        self.runs = {row["run"]: row for row in graph["runs"]}
        self.deployments = {row["deployment"]: row for row in graph["deployments"]}

    def test_independent_delta_for_both_providers(self):
        def edges(run):
            return set(map(tuple, self.runs[run]["candidates"]))

        initial = edges("n-17")
        for run in ("n-18", "s-17"):
            current = edges(run)
            self.assertEqual(initial - current, {
                ("api.submit()", "rules.validate(Text)"),
                ("rules.validate(Text)", "rules.legacyCheck()"),
            })
            self.assertEqual(current - initial, {
                ("api.submit()", "rules.validateInput(Text,Mode)"),
                ("rules.save()", "rules.notify()"),
            })
            self.assertEqual(initial & current, {("api.submit()", "rules.save()")})
            self.assertEqual(identity(self.runs[run]), ("B", "rev2", "jar-2"))

    def test_overlap_and_undecided_policy(self):
        self.assertCountEqual(self.trace["openDecisions"], [
            "refresh-latency-budget", "retention-period", "retry-policy",
        ])
        events = self.trace["events"]
        self.assertEqual([e for e in events if e[1] == "start"], [
            [60, "start", "retry-A"], [100, "start", "n-18"],
        ])
        self.assertEqual([e for e in events if e[1] == "publish"], [
            [0, "publish", "n-17"], [240, "publish", "n-18"],
            [260, "publish", "retry-A"], [270, "publish", "n-18"],
            [300, "publish", "s-17"],
        ])
        self.assertEqual(self.trace["retry"], {
            "input": "n-17", "run": "retry-A", "ci": "north",
            "collected": "2026-01-01T10:04:20Z",
        })
        self.assertEqual([e for e in events if e[1] == "confirm-source"],
                         [[90, "confirm-source", "rev2"]])

    def test_source_freshness_and_deployed_map_after_each_event(self):
        retry = self.trace["retry"]
        self.runs[retry["run"]] = dict(self.runs[retry["input"]], **retry)
        origin = datetime.strptime(self.trace["secondsAfter"], "%Y-%m-%dT%H:%M:%SZ")
        revision, deployed = "rev1", None
        published = {}
        history = []
        previous = -1
        for second, action, key in self.trace["events"]:
            self.assertGreater(second, previous)
            previous = second
            if action == "confirm-source":
                revision = key
            elif action == "deploy":
                deployed = identity(self.deployments[key])
            elif action == "publish":
                run = self.runs[key]
                instant = (origin + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%SZ")
                evidence = (run["ci"], run["run"], run["collected"])
                sources = published.setdefault(identity(run), set())
                if evidence not in sources:
                    self.assertEqual(instant, run["collected"])
                    sources.add(evidence)
            elif action != "start":
                self.fail(action)
            current = {build for build, rev, _ in published if rev == revision}
            selected = deployed[0] if deployed in published else None
            history.append((second, current, deployed, selected))

        a, b, c = ("A", "rev1", "jar-1"), ("B", "rev2", "jar-2"), ("C", "rev2", "jar-3")
        self.assertEqual(history, [
            (0, {"A"}, None, None), (1, {"A"}, a, "A"), (60, {"A"}, a, "A"),
            (90, set(), a, "A"), (100, set(), a, "A"), (150, set(), b, None),
            (240, {"B"}, b, "B"), (250, {"B"}, a, "A"), (260, {"B"}, a, "A"),
            (270, {"B"}, a, "A"), (300, {"B"}, a, "A"), (310, {"B"}, c, None),
        ])
        self.assertEqual(published, {
            a: {("north", "n-17", "2026-01-01T10:00:00Z"),
                ("north", "retry-A", "2026-01-01T10:04:20Z")},
            b: {("north", "n-18", "2026-01-01T10:04:00Z"),
                ("south", "s-17", "2026-01-01T10:05:00Z")},
        })
