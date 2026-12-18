"""#7 BDD-VER-001..003. Synthetic lookup within one method's analysis history."""
from itertools import permutations
import json
import unittest

if __package__:
    from .test_version_identity_contract import EXAMPLE, TARGET, PROVENANCE, compare
    from .test_version_identity_counterexamples import PINS, check_snapshot
else:
    from test_version_identity_contract import EXAMPLE, TARGET, PROVENANCE, compare
    from test_version_identity_counterexamples import PINS, check_snapshot


def present(value):
    return isinstance(value, str) and bool(value.strip())


def resolve(request, rows):
    """Compare distinct evidence before deciding whether a link is justified."""
    pinned = any(key in request for key in PINS)
    fields = TARGET + PROVENANCE + ("tree",)
    unique = {}
    for row in rows:
        evidence = {key: row.get(key) for key in fields}
        unique[json.dumps(evidence, sort_keys=True)] = evidence

    checks = []
    by_run = {}
    for key in sorted(unique):
        row = unique[key]
        if pinned:
            check = check_snapshot(request, row)
        else:
            check = compare(request, row)
            if not present(row["tree"]):
                check["missing"].append("analysis.tree")
                check["status"] = "unknown"
        checks.append(dict(candidate=row, status=check["status"],
                           missing=check["missing"], differences=check["differences"]))
        if present(row["run"]):
            by_run.setdefault(row["run"], []).append(row)

    conflicts = sorted(run for run, group in by_run.items() if len(group) > 1)
    matches = [c["candidate"]["run"] for c in checks if c["status"] == "matched"]
    missing = [k for k in TARGET + (PINS if pinned else ()) if not present(request.get(k))]
    linked = None
    if missing:
        status = "unknown"
    elif not checks:
        status = "no-snapshot"
    elif pinned and request["run"] in conflicts:
        status = "conflict"
    elif not pinned and any(run in conflicts for run in matches):
        status = "conflict"
    elif pinned and len(matches) == 1:
        status, linked = "matched", matches[0]
    elif matches:
        status = "ambiguous" if len(matches) > 1 else "unpinned"
    elif any(c["status"] == "unknown" for c in checks):
        status = "unknown"
    else:
        status = "mismatch"
    return dict(status=status, linkedRun=linked, checks=checks,
                conflicts=conflicts, missingRequest=missing)


class CandidateHistoryTest(unittest.TestCase):
    def setUp(self):
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.execution = example["executions"][0]
        self.a, self.b, self.other = [dict(row, tree="clean") for row in example["analyses"]]
        self.rows = [self.a, self.b, self.other]

    def pinned(self, row):
        return {**self.execution, **{k: row[k] for k in PINS}}

    def invariant(self, request, rows, status, linked=None):
        expected = resolve(request, rows)
        self.assertEqual((expected["status"], expected["linkedRun"]), (status, linked))
        for order in permutations(rows):
            self.assertEqual(resolve(request, order), expected)
            self.assertEqual(resolve(request, order + order[:1]), expected)
        return expected

    def test_reanalysis_requires_an_explicit_choice(self):
        self.invariant(self.execution, self.rows, "ambiguous")
        self.invariant(self.execution, [self.a, self.a], "unpinned")
        for row in (self.a, self.b):
            result = self.invariant(self.pinned(row), self.rows, "matched", row["run"])
            self.assertCountEqual([c["candidate"] for c in result["checks"]], self.rows)
            self.assertCountEqual([c["status"] for c in result["checks"]],
                                  ["matched", "mismatch", "mismatch"])

    def test_colliding_run_cannot_be_filtered_away(self):
        for key in TARGET + PROVENANCE + ("tree",):
            if key == "run":
                continue
            with self.subTest(key=key):
                for value in ("different", None):
                    rows = [self.a, dict(self.a, **{key: value}), self.b]
                    result = self.invariant(self.pinned(self.a), rows, "conflict")
                    self.assertEqual(result["conflicts"], [self.a["run"]])
        self.invariant(self.execution, rows, "conflict")
        self.invariant(self.pinned(self.b), rows, "matched", self.b["run"])

    def test_partial_evidence_and_wrong_build_remain_visible(self):
        partial = dict(self.b, source=None)
        result = self.invariant(self.pinned(self.a), [partial, self.other, self.a],
                                "matched", self.a["run"])
        checks = {c["candidate"]["run"]: c for c in result["checks"]}
        self.assertEqual(checks["repeat"]["missing"], ["analysis.source"])
        self.assertEqual(checks["repeat"]["status"], "unknown")
        self.assertEqual(checks["latest"]["differences"][:2], ["build", "artifact"])
        self.invariant(self.pinned(self.b), [partial, self.other], "unknown")
        self.invariant(self.execution, [dict(self.a, tree=None)], "unknown")
        self.invariant(self.execution, [self.other], "mismatch")
        self.invariant(self.execution, [], "no-snapshot")

    def test_no_fallback_for_incomplete_or_incorrect_pins(self):
        for key in PINS:
            request = self.pinned(self.a)
            request[key] = "wrong"
            self.invariant(request, self.rows, "mismatch")
            del request[key]
            result = self.invariant(request, self.rows, "unknown")
            self.assertEqual(result["missingRequest"], [key])
