"""#8 · BDD-VER-001..003. Synthetic, explicitly pinned snapshot lookup.

Each case varies an otherwise exact pair. Tree tokens include local edits.
None means confirmed absence, an incomplete record means unknown. Neither
implies a deletion reason. No retention or digest verification policy is set.
"""
import json
from pathlib import Path
import unittest

if __package__:
    from .test_version_identity_contract import compare
else:
    from test_version_identity_contract import compare


EXAMPLE = Path(__file__).resolve().parents[1] / "specs/examples/version-identity-counterexamples-v1.json"
PINS = ("run", "indexDigest", "schema", "config", "analyzerVersion", "tree")


def check_snapshot(request, snapshot):
    if snapshot is None:
        return dict(status="no-snapshot", linkedRun=None, differences=[], missing=[])
    result = compare(request, snapshot)
    missing, differences = result["missing"], result["differences"]
    for key in PINS:
        wanted, actual = request.get(key), snapshot.get(key)
        if not isinstance(wanted, str) or not wanted.strip():
            missing.append(f"request.{key}")
        elif isinstance(actual, str) and actual.strip() and wanted != actual:
            differences.append(key)
    # The base comparison already checks all analysis pins except the tree.
    if not isinstance(snapshot.get("tree"), str) or not snapshot["tree"].strip():
        missing.append("analysis.tree")
    if missing or differences:
        result.update(status="unknown" if missing else "mismatch", linkedRun=None)
    return result


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def pair(self, case):
        builds = self.data["builds"]
        base = {**self.data["deployment"], **self.data["pins"], **case.get("pins", {})}
        request = {**base, **builds[case["build"]], **case.get("requested", {})}
        actual = case.get("actual", {})
        if actual is None:
            return request, None
        return request, {**base, **builds[case.get("otherBuild", case["build"])],
                         **self.data["origin"], **actual}

    def test_scenarios(self):
        self.assertCountEqual(self.data["undecided"],
                              ["retention", "deletion", "validity", "identity", "performance"])
        self.assertCountEqual([case["name"] for case in self.data["cases"]], [
            "old-deployment", "parallel-canary", "old-against-canary",
            "pr-merge-vs-head", "dirty-vs-clean", "dirty-unrecorded",
            "wrong-index", "wrong-schema", "wrong-config", "snapshot-absent"])
        for case in self.data["cases"]:
            with self.subTest(case=case["name"]):
                request, snapshot = self.pair(case)
                result = check_snapshot(request, snapshot)
                self.assertEqual(result["status"], case["status"])
                for key in ("differences", "missing"):
                    self.assertEqual(result[key], case.get(key, []))
                expected = request["run"] if case["status"] == "matched" else None
                self.assertEqual(result["linkedRun"], expected)

    def test_each_pin_independently_blocks_linking(self):
        request, snapshot = self.pair({"build": "canary"})
        for key in PINS:
            with self.subTest(key=key):
                changed = {**snapshot, key: "other"}
                result = check_snapshot(request, changed)
                self.assertEqual(result["differences"], [key])
                self.assertIsNone(result["linkedRun"])
                restored = check_snapshot({**request, key: "other"}, changed)
                self.assertEqual(restored["linkedRun"], changed["run"])
                for side in (request, snapshot):
                    incomplete = side.copy()
                    del incomplete[key]
                    pair = (incomplete, snapshot) if side is request else (request, incomplete)
                    result = check_snapshot(*pair)
                    self.assertEqual(result["status"], "unknown")
                    self.assertIsNone(result["linkedRun"])

    def test_partial_snapshot_keeps_known_conflicts(self):
        request, snapshot = self.pair({"build": "stable"})
        for record in ({}, {**snapshot, "config": " ", "tree": "edited"}):
            result = check_snapshot(request, record)
            self.assertEqual(result["status"], "unknown")
            self.assertIsNone(result["linkedRun"])
            self.assertIn("analysis.config", result["missing"])
            self.assertEqual(result["differences"], ["tree"] if record else [])
