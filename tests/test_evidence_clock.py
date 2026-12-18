"""Synthetic examples for BDD-AGT-002, limited to readable event records."""

import unittest


def assess(records, known_at):
    accepted = []
    excluded = {}
    for reference, occurred, collected in records:
        if collected is None:
            excluded[reference] = "신선도 미확인"
        elif collected < occurred:
            excluded[reference] = "시각 충돌"
        elif collected > known_at:
            excluded[reference] = "당시 미확인"
        else:
            accepted.append(reference)

    status = "부분 결과" if excluded else "모두 채택"
    if not accepted:
        status = "채택 근거 없음"
    return accepted, excluded, status, "원인 미확인"


class EvidenceClockTest(unittest.TestCase):
    def test_inclusive_limits_and_interior(self):
        rows = [("a", 10, 10), ("b", 10, 15), ("c", 10, 20)]
        self.assertEqual(assess(rows, 20), (["a", "b", "c"], {}, "모두 채택", "원인 미확인"))

    def test_keep_available_record_and_explain_each_gap(self):
        rows = [("d", 10, 9), ("b", 10, 15), ("e", 10, 21), ("f", 10, None)]
        reasons = {"d": "시각 충돌", "e": "당시 미확인", "f": "신선도 미확인"}
        self.assertEqual(assess(rows, 20), (["b"], reasons, "부분 결과", "원인 미확인"))

    def test_late_record_becomes_available_at_collection(self):
        rows = [("e", 10, 21)]
        self.assertEqual(
            assess(rows, 20), ([], {"e": "당시 미확인"}, "채택 근거 없음", "원인 미확인")
        )
        self.assertEqual(assess(rows, 21), (["e"], {}, "모두 채택", "원인 미확인"))
