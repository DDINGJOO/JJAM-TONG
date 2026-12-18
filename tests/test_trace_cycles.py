"""Synthetic visible parent edges for the BDD-REL-003 draft."""
import unittest

if __package__:
    from .test_trace_visibility import visible_calls
else:
    from test_trace_visibility import visible_calls


def resolve(calls, allowed):
    result = visible_calls(calls, allowed)
    done = set()
    for start in result:
        path = {}
        current = start
        while current is not None and current not in done:
            if current in path:
                for key in list(path)[path[current]:]:
                    result[key] = (result[key][0], "unresolved", None)
                break
            path[current] = len(path)
            current = result[current][2]
        done.update(path)
    return result


A = ("red", "api", 1)
B = ("red", "worker", 2)
C = ("red", "store", 3)
D = ("red", "worker", 4)
OTHER = ("blue", "worker", 2)


class TraceCycles(unittest.TestCase):
    def test_self_reference_is_not_a_root(self):
        calls = {A: ("submit", "parent", A)}
        self.assertEqual(resolve(calls, {A}), {A: ("submit", "unresolved", None)})

    def test_only_cycle_edges_are_unresolved_in_either_order(self):
        calls = {
            D: ("notify", "parent", B),
            A: ("submit", "parent", C),
            B: ("process", "parent", A),
            C: ("save", "parent", B),
        }
        expected = {
            D: ("notify", "parent", B),
            A: ("submit", "unresolved", None),
            B: ("process", "unresolved", None),
            C: ("save", "unresolved", None),
        }
        self.assertEqual(resolve(calls, set(calls)), expected)
        self.assertEqual(resolve(dict(reversed(list(calls.items()))), set(calls)), expected)

    def test_branch_and_recursive_method_with_distinct_calls(self):
        calls = {
            A: ("submit", "root", None),
            B: ("process", "parent", A),
            C: ("save", "parent", A),
            D: ("process", "parent", B),
        }
        self.assertEqual(resolve(calls, set(calls)), calls)

    def test_hidden_middle_breaks_cycle_before_inspection(self):
        calls = {
            A: ("submit", "parent", C),
            B: ("process", "parent", A),
            C: ("save", "parent", B),
            D: ("notify", "parent", OTHER),
            OTHER: ("process", "root", None),
        }
        self.assertEqual(resolve(calls, {A, C, D, OTHER}), {
            A: ("submit", "parent", C),
            C: ("save", "unresolved", None),
            D: ("notify", "unresolved", None),
            OTHER: ("process", "root", None),
        })
