"""Offline oracle for #14 and BDD-AGT-001 through 004.

The query is the common applied scope of both example responses. Limits are
alternative outcomes for that scope. Transport, storage, connector APIs and
production budgets remain undecided. No live provider is called.
"""
from copy import deepcopy
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "specs/examples/agent-evidence-v1.json"
FEATURE = ROOT / "specs/features/04-agent-evidence.feature"


def instant(minute):
    return f"2026-01-01T10:{minute:02d}:00Z"


def source_fact(source, ref, version, minute, collected, relation, release, **details):
    return dict(
        source=source, originalRef=ref, version=version,
        validAt=instant(minute), collectedAt=instant(collected) if collected is not None else None,
        access="team-a:read", coverage="partial" if collected is None else "sample",
        freshness="unknown" if collected is None else "known",
        relation=relation, deployment=release, **details,
    )


# Independent source facts for the synthetic investigation, in event time order.
FACTS = [
    source_fact("observations", "traces/41", "1", 5, 6, "executed", "release-1",
                method="Catalog.list()", durationMs=80, build="build-A", sourceRef="catalog@rev1"),
    source_fact("observations", "traces/52", "1", 15, 16, "executed", "release-2",
                method="Catalog.list()", durationMs=220, build="build-B", sourceRef="catalog@rev2"),
    source_fact("cmdb", "assets/3", "8", 15, None, "hosts", "release-2"),
    source_fact("siem", "events/7", "2", 17, 18, "coincides-with", "release-2"),
]


class AgentEvidenceContractTest(unittest.TestCase):
    def setUp(self):
        self.example = json.loads(EXAMPLE.read_text(encoding="utf-8"))

    def test_question_and_applied_scope(self):
        self.assertEqual(self.example["issue"], 14)
        self.assertEqual(self.example["schema"], "agent-evidence-example.v1")
        self.assertTrue(self.example["question"].strip())
        feature = FEATURE.read_text(encoding="utf-8")
        for number in range(1, 5):
            self.assertIn(f"BDD-AGT-{number:03d}", feature)
        self.assertEqual(self.example["query"], {
            "operation": "read", "scope": "team-a/demo/catalog",
            "from": instant(0), "until": instant(20), "knownAt": instant(25),
            "maxRecords": 4, "maxQueries": 2,
        })

    def check_readers(self, example):
        self.assertNotEqual(example["before"]["connector"], example["after"]["connector"])
        for phase in ("before", "after"):
            response = example[phase]
            self.assertEqual(set(response), {"connector", "records"})
            self.assertCountEqual(response["records"], FACTS)

    def test_replacement_preserves_each_fact_in_any_order(self):
        self.check_readers(self.example)
        self.example["after"]["records"].reverse()
        self.check_readers(self.example)

    def test_even_shared_corruption_is_detected(self):
        for field, value in (("access", "public"), ("sourceRef", "catalog@rev2"),
                             ("version", "0"), ("validAt", instant(20)),
                             ("relation", "caused"), ("originalRef", "traces/52")):
            with self.subTest(field=field):
                changed = deepcopy(self.example)
                for phase in ("before", "after"):
                    trace = next(r for r in changed[phase]["records"] if r["originalRef"] == "traces/41")
                    trace[field] = value
                with self.assertRaises(AssertionError):
                    self.check_readers(changed)

    def test_missing_or_duplicated_records_cannot_pass(self):
        for copies in (0, 2):
            changed = deepcopy(self.example)
            records = changed["after"]["records"]
            records.extend([records.pop()] * copies)
            with self.assertRaises(AssertionError):
                self.check_readers(changed)

    def test_evidence_does_not_establish_cause(self):
        self.assertEqual(self.example["assessment"], {
            "observedDeltaMs": FACTS[1]["durationMs"] - FACTS[0]["durationMs"],
            "staticCandidate": "Catalog.list() -> Cache.load()",
            "hypothesis": "배포가 지연에 영향을 주었을 수 있다.",
            "cause": "unknown", "coverage": "partial",
            "gaps": {"logs": "expired", "profiles": "missing", "cmdb": "freshness-unknown"},
            "checkNext": ["logs/retention", "profiles/collection", "assets/3"],
        })

    def test_restricted_responses_and_budgets(self):
        limits = self.example["limits"]
        for case, status in (
            ("permission-unmapped", "authorization-restricted"),
            ("access-revoked", "authorization-restricted"),
            ("write-request", "read-only"),
            ("unsupported-conversion", "unsupported"),
            ("third-query", "query-limit"),
        ):
            with self.subTest(case=case):
                self.assertEqual(limits[case], {"status": status, "records": []})
        self.assertEqual(limits["one-record-page"], {
            "status": "truncated", "refs": [FACTS[0]["originalRef"]],
            "total": len(FACTS), "nextOffset": 1,
        })
