"""#7 · BDD-VER-001..003. Compare one explicit analysis at a time.

Synthetic artifact and index tokens stand for digests. This executable
example models evidence disclosure, not digest verification or run selection.
"""
from datetime import datetime
import json
from pathlib import Path
import unittest


EXAMPLE = Path(__file__).resolve().parents[1] / "specs/examples/version-identity-v1.json"
TARGET = ("repository", "commit", "module", "build", "artifact", "method")
PROVENANCE = ("run", "indexDigest", "analyzerVersion", "schema", "config",
              "source", "targetAt", "collectedAt")


def compare(execution, analysis):
    requested = {key: execution.get(key) for key in TARGET}
    candidate = {key: analysis.get(key) for key in TARGET + PROVENANCE}
    missing = [
        f"{side}.{key}"
        for side, record in (("execution", requested), ("analysis", candidate))
        for key, value in record.items()
        if not isinstance(value, str) or not value.strip()
    ]
    differences = [key for key in TARGET if requested[key] != candidate[key]
                   and f"execution.{key}" not in missing and f"analysis.{key}" not in missing]
    status = "unknown" if missing else "mismatch" if differences else "matched"
    return dict(status=status, requested=requested, candidate=candidate,
                missing=missing, differences=differences,
                linkedRun=candidate["run"] if status == "matched" else None)


class VersionIdentityTest(unittest.TestCase):
    def setUp(self):
        self.example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.a, self.b = self.example["executions"]
        self.first, self.repeat, self.latest = self.example["analyses"]

    def test_analysis_provenance_survives_reanalysis(self):
        self.assertCountEqual(self.example["openDecisions"],
                              ["run-selection", "retention", "source-trust", "clock-skew"])
        history = [compare(self.a, row)["candidate"] for row in (self.first, self.repeat)]
        self.assertEqual(history, [self.first, self.repeat])
        self.assertEqual(history[0]["targetAt"], history[1]["targetAt"])
        for key in ("config", "indexDigest", "run", "source", "collectedAt"):
            self.assertNotEqual(history[0][key], history[1][key])
        for row in self.example["analyses"]:
            target, collected = (datetime.strptime(row[k], "%Y-%m-%dT%H:%M:%SZ")
                                 for k in ("targetAt", "collectedAt"))
            self.assertLess(target, collected)

    def test_same_release_and_commit_distinct_builds(self):
        for key in ("version", "branch", "commit", "method"):
            self.assertEqual(self.a[key], self.b[key])
        for execution, expected in ((self.a, ["first", "repeat", None]),
                                    (self.b, [None, None, "latest"])):
            results = [compare(execution, row) for row in self.example["analyses"]]
            self.assertEqual([result["linkedRun"] for result in results], expected)
        mismatch = compare(self.a, self.latest)
        self.assertEqual(mismatch["status"], "mismatch")
        self.assertEqual(mismatch["differences"], ["build", "artifact"])
        self.assertEqual(mismatch["requested"]["build"], "A")
        self.assertEqual(mismatch["candidate"]["build"], "B")
        self.assertEqual(mismatch["candidate"], self.latest)

    def test_each_target_dimension_matters_even_with_matching_labels(self):
        for key in TARGET:
            with self.subTest(key=key):
                changed = {**self.a, key: "other"}
                result = compare(changed, self.first)
                self.assertEqual(result["differences"], [key])
                self.assertEqual(result["status"], "mismatch")
                self.assertIsNone(result["linkedRun"])
                moved = compare(changed, {**self.first, key: "other"})
                self.assertEqual(moved["status"], "matched")

    def test_missing_identity_or_provenance_cannot_link(self):
        for side, keys in (("execution", TARGET), ("analysis", TARGET + PROVENANCE)):
            for key in keys:
                for value in (None, "  "):
                    with self.subTest(side=side, key=key, value=value):
                        pair = dict(execution=self.a.copy(), analysis=self.first.copy())
                        if value is None:
                            del pair[side][key]
                        else:
                            pair[side][key] = value
                        result = compare(**pair)
                        self.assertEqual(result["status"], "unknown")
                        self.assertEqual(result["missing"], [f"{side}.{key}"])
                        self.assertEqual(result["differences"], [])
                        self.assertIsNone(result["linkedRun"])
