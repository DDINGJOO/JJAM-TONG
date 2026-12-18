"""Draft #11, BDD-UPD-001..004 and BDD-ONB-004..007. No product adapter.

Each run describes a complete static map under the shared scope. The refresh
timeline starts with A published. Delivery succeeded even for analysis-error.
Only full source reconciliation confirms B as current after a lost event.
The late completion is a retry of A. Artifact names stand for distinct digests.
"""
from copy import deepcopy
import json
from pathlib import Path
import unittest


EXAMPLE = Path(__file__).resolve().parents[1] / "specs/examples/graph-refresh-v1.json"
SUBMIT = "api.submit()"
SAVE = "rules.save()"
OLD = "rules.validate(Text)"
NEW = "rules.validateInput(Text,Mode)"
LEGACY = "rules.legacyCheck()"
NOTIFY = "rules.notify()"
EDGES = {
    "A": {(SUBMIT, OLD), (OLD, LEGACY), (SUBMIT, SAVE)},
    "B": {(SUBMIT, NEW), (SUBMIT, SAVE), (SAVE, NOTIFY)},
}


def identity(record):
    return record["build"], record["revision"], record["artifact"]


def select_map(deployment, runs):
    matches = {run["build"] for run in runs if identity(run) == identity(deployment)}
    return next(iter(matches), None)


class GraphRefreshContractTest(unittest.TestCase):
    def setUp(self):
        self.example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.runs = self.example["runs"]

    def test_shared_analysis_scope(self):
        self.assertEqual(self.example["scope"], dict(
            repository="sample/dispatch", modules=["api", "rules"],
            analyzer="synthetic-2", schema="static-candidates-1", config="all-modules-1",
        ))
        self.assertCountEqual(self.example["openDecisions"], [
            "trigger", "timing", "full-or-incremental",
        ])

    def check_graph(self, run):
        self.assertEqual(set(run), {
            "build", "revision", "artifact", "ci", "run", "collected", "methods", "candidates",
        })
        edges = EDGES[run["build"]]
        self.assertCountEqual(run["methods"], {method for edge in edges for method in edge})
        self.assertCountEqual(run["candidates"], [list(edge) for edge in edges])

    def test_static_candidates_and_independent_ci_provenance(self):
        self.assertCountEqual([
            (run["ci"], run["run"], run["collected"], identity(run)) for run in self.runs
        ], [
            ("north", "n-17", "2026-01-01T10:00:00Z", ("A", "rev1", "jar-1")),
            ("north", "n-18", "2026-01-01T10:04:00Z", ("B", "rev2", "jar-2")),
            ("south", "s-17", "2026-01-01T10:05:00Z", ("B", "rev2", "jar-2")),
        ])
        for run in self.runs:
            self.check_graph(run)

    def test_both_providers_carrying_the_same_obsolete_edge_is_invalid(self):
        for run in self.runs:
            if run["build"] == "B":
                stale = deepcopy(run)
                stale["candidates"].append([SUBMIT, OLD])
                with self.assertRaises(AssertionError):
                    self.check_graph(stale)

    def test_deployment_uses_exact_input_even_after_reverse_completion_and_retry(self):
        deployments = self.example["deployments"]
        self.assertCountEqual([
            (item["deployment"], identity(item), item["map"]) for item in deployments
        ], [
            ("blue", ("A", "rev1", "jar-1"), "A"),
            ("green", ("B", "rev2", "jar-2"), "B"),
            ("rebuilt", ("C", "rev2", "jar-3"), None),
        ])
        for item in deployments:
            for runs in (self.runs, self.runs[::-1] + self.runs):
                self.assertEqual(select_map(item, runs), item["map"])
                for field in ("build", "revision", "artifact"):
                    self.assertIsNone(select_map(dict(item, **{field: "other"}), runs))

    def test_only_complete_reconciliation_advances_last_good_map(self):
        expected = [
            ("analysis-error", "B", "failed", ["api", "rules"]),
            ("module-error", "B", "partial", ["rules"]),
            ("page-error", "B", "partial", ["page-2"]),
            ("provider-outage", "B", "failed", ["all-pages"]),
            ("reconcile-after-missed-event", "B", "complete", []),
            ("duplicate-completion", "B", "duplicate", []),
            ("late-completion", "A", "historical", []),
        ]
        steps = self.example["refresh"]
        self.assertEqual(len(steps), len(expected))
        available = ["A"]
        for step, (event, target, status, missing) in zip(steps, expected):
            if status == "complete":
                available.append(target)
            with self.subTest(event=event):
                self.assertEqual(step, dict(
                    event=event, target=target, status=status, missing=missing,
                    current=available[-1], available=available,
                    retryable=status in ("failed", "partial"), historyGap="B" in available,
                ))
                self.assertIs(step["retryable"], bool(missing))
                self.assertIs(step["historyGap"], "B" in available)
                published = [run for run in self.runs if run["build"] in step["available"]]
                for item in self.example["deployments"]:
                    wanted = item["map"] if item["map"] in available else None
                    self.assertEqual(select_map(item, published), wanted)
