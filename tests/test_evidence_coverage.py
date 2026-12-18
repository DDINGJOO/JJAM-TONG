"""Synthetic half-open collection windows for BDD-AGT-002."""

import unittest


def coverage(window, sources, records):
    start, end = window
    result = {}
    for source in sources:
        valid, excluded = [], []
        for origin, left, right, state in records:
            if origin != source:
                continue
            interval = max(start, left), min(end, right)
            if interval[0] >= interval[1]:
                continue
            if state == "valid":
                valid.append(interval)
            else:
                excluded.append((interval, state))

        gaps = []
        cursor = start
        for left, right in sorted(valid):
            if left > cursor:
                gaps.append((cursor, left))
            cursor = max(cursor, right)
        if cursor < end:
            gaps.append((cursor, end))
        result[source] = (gaps, sorted(excluded))
    return result


class EvidenceCoverageTest(unittest.TestCase):
    def test_complementary_sources_do_not_cover_each_other(self):
        records = [("trace", 0, 15, "valid"), ("audit", 15, 25, "valid")]
        self.assertEqual(coverage((10, 20), ["trace", "audit"], records), {
            "trace": ([(15, 20)], []),
            "audit": ([(10, 15)], []),
        })

    def test_overlaps_touching_duplicates_and_nested_intervals(self):
        records = [
            ("log", 2, 6, "valid"), ("log", 4, 8, "valid"),
            ("log", 4, 8, "valid"), ("log", 5, 7, "valid"),
            ("log", 8, 9, "valid"), ("log", 11, 12, "valid"),
        ]
        expected = {"log": ([(0, 2), (9, 11), (12, 14)], [])}
        self.assertEqual(coverage((0, 14), ["log"], records), expected)
        self.assertEqual(coverage((0, 14), ["log"], records[::-1]), expected)

    def test_full_empty_and_boundary_only_sources(self):
        records = [
            ("full", 1, 9, "valid"), ("edge", 0, 2, "valid"),
            ("edge", 8, 10, "valid"),
        ]
        self.assertEqual(coverage((2, 8), ["full", "edge", "empty"], records), {
            "full": ([], []),
            "edge": ([(2, 8)], []),
            "empty": ([(2, 8)], []),
        })

    def test_excluded_evidence_keeps_its_reason_without_filling_gaps(self):
        records = [
            ("events", 0, 4, "expired"), ("events", 4, 6, "valid"),
            ("events", 6, 10, "collection-time-unknown"),
        ]
        self.assertEqual(coverage((2, 8), ["events"], records), {
            "events": ([(2, 4), (6, 8)], [
                ((2, 4), "expired"), ((6, 8), "collection-time-unknown"),
            ]),
        })
