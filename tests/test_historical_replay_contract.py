"""Offline reference checks for #247.

One agent invocation receives a validated packet containing the incident,
knowledge cutoff, and selected evidence. The replay harness retains the corpus
and loads the oracle only after the reference assessment.
"""

from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest


EXAMPLES = Path(__file__).resolve().parents[1] / "specs" / "examples"
SCOPE_FIELDS = ("incidentId", "tenantId", "buildId")
RECORD_FIELDS = {
    **dict.fromkeys(SCOPE_FIELDS, str),
    "originalRef": str,
    "occurredAt": str,
    "knownAt": str,
    "collectionState": str,
    "kind": str,
    "durationMs": int,
}
FIELDS_BY_KIND = {
    "REQUEST_SUMMARY": RECORD_FIELDS,
    "BLOCKING_SPAN": {**RECORD_FIELDS, "operation": str},
}


def utc(value):
    if not value.endswith("Z"):
        raise ValueError("expected a UTC timestamp")
    return datetime.fromisoformat(value[:-1] + "+00:00")


def select_evidence(incident, known_at, records):
    """Apply exact scope and the inclusive knowledge cutoff to source records."""
    cutoff = utc(known_at)
    return [
        record for record in records
        if all(record[field] == incident[field] for field in SCOPE_FIELDS)
        and utc(record["knownAt"]) <= cutoff
    ]


def assess(packet):
    """Describe what the synthetic request summary and blocking spans support."""
    records = packet["evidence"]
    completed_spans = [
        record for record in records
        if record["kind"] == "BLOCKING_SPAN" and record["collectionState"] == "COMPLETE"
    ]
    contributor = completed_spans[0]["operation"] if len(completed_spans) == 1 else None
    return {
        "outcome": "CONTRIBUTOR_OBSERVED" if contributor else "INSUFFICIENT_EVIDENCE",
        "contributor": contributor,
        "cause": None,
        "explanation": (
            "BLOCKING_SPAN_OBSERVED_CAUSE_UNCONFIRMED" if contributor else "BLOCKING_SPAN_UNCONFIRMED"
        ),
        "evidenceRefs": [record["originalRef"] for record in records],
    }


class HistoricalReplayContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.inputs = json.loads((EXAMPLES / "historical-replay-input-v1.json").read_text(encoding="utf-8"))
        cls.incident = cls.inputs["incident"]
        cls.early, cls.late = cls.inputs["snapshots"]

    def assert_shape(self, value, fields):
        self.assertIs(type(value), dict)
        self.assertEqual(value.keys(), fields.keys())
        for field, expected_type in fields.items():
            self.assertIs(type(value[field]), expected_type, field)
            if expected_type is str:
                self.assertTrue(value[field].strip(), field)

    def assert_agent_input(self, packet):
        self.assert_shape(packet, {"incident": dict, "knownAt": str, "evidence": list})
        incident = packet["incident"]
        self.assert_shape(incident, {
            **dict.fromkeys(SCOPE_FIELDS, str), "occurredAt": str, "question": str,
        })
        cutoff = utc(packet["knownAt"])
        self.assertLessEqual(utc(incident["occurredAt"]), cutoff)
        for record in packet["evidence"]:
            self.assertIs(type(record), dict)
            kind = record.get("kind")
            self.assertIs(type(kind), str)
            self.assertIn(kind, FIELDS_BY_KIND)
            self.assert_shape(record, FIELDS_BY_KIND[kind])
            for field in SCOPE_FIELDS:
                self.assertEqual(record[field], incident[field], field)
            self.assertIn(record["collectionState"], {"COMPLETE", "PARTIAL"})
            self.assertGreater(record["durationMs"], 0)
            known_at = utc(record["knownAt"])
            self.assertLessEqual(utc(record["occurredAt"]), known_at)
            self.assertLessEqual(known_at, cutoff, "evidence known after the packet cutoff")

    def agent_packet(self, known_at, records):
        packet = {
            "incident": self.incident,
            "knownAt": known_at,
            "evidence": select_evidence(self.incident, known_at, records),
        }
        self.assert_agent_input(packet)
        return packet

    def test_agent_input_rejects_replay_corpus(self):
        with self.assertRaises(AssertionError):
            self.assert_agent_input(self.inputs)

    def test_agent_input_rejects_a_future_span_in_an_early_packet(self):
        packet = {"incident": self.incident, **self.early}
        self.assert_agent_input(packet)
        future_record = self.late["evidence"][-1]
        leaked = {**packet, "evidence": [*packet["evidence"], future_record]}
        with self.assertRaisesRegex(AssertionError, "after the packet cutoff"):
            self.assert_agent_input(leaked)

    def test_agent_input_rejects_grading_fields_at_every_object_level(self):
        packet = self.agent_packet(self.early["knownAt"], self.late["evidence"])
        for field in ("cause", "outcome", "result", "explanation"):
            for level in range(3):
                with self.subTest(field=field, level=level):
                    leaked = deepcopy(packet)
                    container = (leaked, leaked["incident"], leaked["evidence"][0])[level]
                    container[field] = "grading-only"
                    with self.assertRaises(AssertionError):
                        self.assert_agent_input(leaked)

    def test_same_incident_replays_only_evidence_available_at_each_cutoff(self):
        self.assert_shape(self.inputs, {"schema": str, "syntheticInputOnly": bool, "incident": dict, "snapshots": list})
        self.assertEqual(self.inputs["schema"], "jjamtong.historical-replay-input.v1")
        self.assertTrue(self.inputs["syntheticInputOnly"])
        occurred_at = utc(self.incident["occurredAt"])
        early_at, late_at = utc(self.early["knownAt"]), utc(self.late["knownAt"])
        self.assertLess(occurred_at, early_at)
        self.assertLess(early_at, late_at)
        summary, late_span = self.late["evidence"]
        self.assertEqual(self.early["evidence"], [summary])
        self.assertEqual(summary["kind"], "REQUEST_SUMMARY")
        self.assertEqual(late_span["kind"], "BLOCKING_SPAN")
        self.assertEqual(utc(summary["occurredAt"]), occurred_at)
        # occurredAt is the end of each measured interval in this fixture.
        span_end = utc(late_span["occurredAt"])
        request_start = occurred_at - timedelta(milliseconds=summary["durationMs"])
        span_start = span_end - timedelta(milliseconds=late_span["durationMs"])
        self.assertLessEqual(request_start, span_start)
        self.assertLessEqual(span_end, occurred_at)
        self.assertLess(occurred_at, utc(summary["knownAt"]))
        self.assertLess(early_at, utc(late_span["knownAt"]))
        self.assertEqual(utc(late_span["knownAt"]), late_at)

        for snapshot in (self.early, self.late):
            with self.subTest(known_at=snapshot["knownAt"]):
                self.assert_shape(snapshot, {"knownAt": str, "evidence": list})
                packet = self.agent_packet(snapshot["knownAt"], [summary, late_span])
                self.assertEqual(packet, {"incident": self.incident, **snapshot})

    def test_each_scope_mismatch_excludes_an_otherwise_eligible_record(self):
        _, late_span = self.late["evidence"]
        for field in SCOPE_FIELDS:
            with self.subTest(field=field):
                foreign = {
                    **late_span,
                    field: f"{late_span[field]}-other",
                    "originalRef": f"{late_span['originalRef']}-{field}",
                }
                records = [late_span, foreign]
                packet = self.agent_packet(self.late["knownAt"], records)
                self.assertEqual(packet["evidence"], [late_span])
                with self.assertRaisesRegex(AssertionError, field):
                    self.assert_agent_input({**packet, "evidence": records})
                changed_scope = {**self.incident, field: foreign[field]}
                self.assertEqual(select_evidence(changed_scope, self.late["knownAt"], records), [foreign])

    def test_partial_span_preserves_insufficient_evidence_at_the_later_cutoff(self):
        summary, complete_span = self.late["evidence"]
        self.assertEqual(summary["collectionState"], "PARTIAL")
        self.assertEqual(complete_span["collectionState"], "COMPLETE")
        partial_span = {**complete_span, "collectionState": "PARTIAL"}
        packet = self.agent_packet(self.late["knownAt"], [summary, partial_span])
        self.assertEqual(assess(packet), {
            "outcome": "INSUFFICIENT_EVIDENCE",
            "contributor": None,
            "cause": None,
            "explanation": "BLOCKING_SPAN_UNCONFIRMED",
            "evidenceRefs": [summary["originalRef"], partial_span["originalRef"]],
        })

    def test_grading_accepts_supported_answers_and_rejects_unsupported_causes(self):
        cutoffs = [self.early["knownAt"], self.late["knownAt"]]
        answers = [assess(self.agent_packet(cutoff, self.late["evidence"])) for cutoff in cutoffs]
        oracle = json.loads((EXAMPLES / "historical-replay-oracle-v1.json").read_text(encoding="utf-8"))
        self.assert_shape(oracle, {"schema": str, "syntheticInputOnly": bool, "incidentId": str, "evaluations": list})
        self.assertEqual(oracle["schema"], "jjamtong.historical-replay-oracle.v1")
        self.assertTrue(oracle["syntheticInputOnly"])
        self.assertEqual(oracle["incidentId"], self.incident["incidentId"])
        with self.assertRaises(AssertionError):
            self.assert_agent_input(oracle)
        evaluations = oracle["evaluations"]
        self.assertEqual([case["knownAt"] for case in evaluations], cutoffs)
        for actual, case in zip(answers, evaluations):
            with self.subTest(known_at=case["knownAt"]):
                self.assert_shape(case, {"knownAt": str, "expected": dict, "wrongAnswer": dict})
                self.assertEqual(actual, case["expected"])
                wrong = case["wrongAnswer"]
                self.assertTrue(wrong["cause"])
                self.assertEqual({**wrong, "cause": None}, actual)
                self.assertNotEqual(actual, wrong)
        self.assertNotEqual(answers[0], evaluations[1]["expected"])


if __name__ == "__main__":
    unittest.main()
