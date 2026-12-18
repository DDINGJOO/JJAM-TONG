"""Synthetic direct-parent lookup within a caller's visible calls."""
import unittest


def visible_calls(calls, allowed):
    visible = calls.keys() & allowed
    result = {}
    for key in visible:
        method, kind, parent = calls[key]
        if kind == "root" and parent is None:
            result[key] = (method, "root", None)
        elif kind == "parent" and parent in visible and parent[0] == key[0]:
            result[key] = (method, "parent", parent)
        else:
            result[key] = (method, "unresolved", None)
    return result


ROOT = ("red", "api", 1)
MIDDLE = ("red", "worker", 2)
LEAF = ("red", "store", 3)
OTHER = ("blue", "worker", 2)
CALLS = {
    ROOT: ("submit", "root", None),
    MIDDLE: ("process", "parent", ROOT),
    LEAF: ("save", "parent", MIDDLE),
    OTHER: ("process", "root", None),
}


class TraceVisibility(unittest.TestCase):
    def test_hidden_middle_cannot_be_skipped_or_replaced(self):
        self.assertEqual(visible_calls(CALLS, {ROOT, LEAF, OTHER}), {
            ROOT: ("submit", "root", None),
            LEAF: ("save", "unresolved", None),
            OTHER: ("process", "root", None),
        })

    def test_absent_and_hidden_parent_give_the_same_limited_result(self):
        expected = {LEAF: ("save", "unresolved", None)}
        self.assertEqual(visible_calls(CALLS, {LEAF}), expected)
        self.assertEqual(visible_calls({LEAF: CALLS[LEAF]}, {LEAF, MIDDLE}), expected)

    def test_visible_edge_survives_hidden_root(self):
        self.assertEqual(visible_calls(CALLS, {MIDDLE, LEAF}), {
            MIDDLE: ("process", "unresolved", None),
            LEAF: ("save", "parent", MIDDLE),
        })

    def test_foreign_reference_and_missing_parent_are_not_roots(self):
        calls = {
            OTHER: ("process", "root", None),
            LEAF: ("save", "parent", OTHER),
            MIDDLE: ("process", "parent", None),
        }
        self.assertEqual(visible_calls(calls, set(calls)), {
            OTHER: ("process", "root", None),
            LEAF: ("save", "unresolved", None),
            MIDDLE: ("process", "unresolved", None),
        })
