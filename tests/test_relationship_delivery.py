"""Batch comparison for synthetic calls with one causal reference per call."""
import unittest
from collections import defaultdict
from itertools import permutations


def classify(rows):
    variants = defaultdict(set)
    for key, method, kind, ref in rows:
        if not ((kind == "root" and ref is None) or
                (kind in ("parent", "link") and ref is not None)):
            raise ValueError("invalid reference")
        variants[key].add((method, kind, ref))

    for key, values in variants.items():
        if len(values) != 1:
            yield key, "conflict"
            continue
        method, kind, ref = next(iter(values))
        seen = {key}
        cursor = ref
        while cursor is not None:
            if cursor[0] != key[0]:
                yield key, "foreign-request"
                break
            if cursor in seen:
                yield key, "cycle"
                break
            if cursor not in variants:
                yield key, "missing"
                break
            if len(variants[cursor]) != 1:
                yield key, "ambiguous"
                break
            seen.add(cursor)
            _, _, cursor = next(iter(variants[cursor]))
        else:
            yield key, method, kind, ref


A = ("red", "orders", 1)
B = ("blue", "orders", 1)
C = ("red", "queue", 1)
D = ("red", "queue", 2)
E = ("blue", "queue", 2)


class RelationshipDelivery(unittest.TestCase):
    def test_reordering_and_retransmission(self):
        rows = [
            (D, "save", "parent", C),
            (C, "work", "link", A),
            (E, "save", "parent", B),
            (B, "retry", "root", None),
            (A, "submit", "root", None),
        ]
        expected = [
            (A, "submit", "root", None),
            (B, "retry", "root", None),
            (C, "work", "link", A),
            (D, "save", "parent", C),
            (E, "save", "parent", B),
        ]
        for order in permutations(rows):
            self.assertCountEqual(classify(order + (rows[1],)), expected)

    def test_missing_is_not_a_root_or_a_match_by_number(self):
        rows = [(A, "submit", "root", None), (B, "retry", "root", None),
                (D, "save", "parent", C), (E, "save", "link", A)]
        self.assertCountEqual(classify(rows), [
            (A, "submit", "root", None), (B, "retry", "root", None),
            (D, "missing"), (E, "foreign-request"),
        ])

    def test_conflicting_retransmission_invalidates_dependents_only(self):
        rows = [(A, "submit", "root", None), (C, "work", "link", A),
                (D, "save", "parent", C), (B, "retry", "root", None)]
        for change in [(A, "cancel", "root", None), (A, "submit", "parent", C)]:
            for batch in [rows + [change], [change] + rows]:
                self.assertCountEqual(classify(batch), [
                    (A, "conflict"), (C, "ambiguous"), (D, "ambiguous"),
                    (B, "retry", "root", None),
                ])

    def test_cycles_including_self_reference_and_dependent(self):
        rows = [(A, "submit", "parent", C), (C, "work", "link", A),
                (D, "save", "parent", C), (B, "retry", "parent", B)]
        self.assertCountEqual(classify(rows), [
            (A, "cycle"), (C, "cycle"), (D, "cycle"), (B, "cycle"),
        ])

    def test_missing_reference_field_is_not_an_explicit_root(self):
        for kind, ref in [("link", None), ("parent", None), ("root", B), ("guess", B)]:
            with self.assertRaisesRegex(ValueError, "invalid reference"):
                list(classify([(A, "submit", kind, ref)]))
