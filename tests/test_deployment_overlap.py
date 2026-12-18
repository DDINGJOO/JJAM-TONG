"""#12. Synthetic deployment windows for one service on one integer clock."""
import unittest


def resolve(windows, environment, at, requested=None):
    active = set()
    for env, deployment, start, end in windows:
        if env != environment:
            continue
        if not deployment or start >= end:
            return "invalid", None
        if start <= at < end:
            active.add(deployment)

    if requested is not None:
        if requested not in active:
            return "mismatch", None
        return "matched", requested
    if not active:
        return "unknown", None
    if len(active) > 1:
        return "ambiguous", None
    return "candidate", active.pop()


class DeploymentOverlapTest(unittest.TestCase):
    windows = (("west", "a", 10, 20), ("west", "b", 15, 25),
               ("east", "c", 10, 30))

    def test_overlap_requires_an_explicit_deployment(self):
        self.assertEqual(resolve(self.windows, "west", 15), ("ambiguous", None))
        self.assertEqual(resolve(self.windows, "west", 15, "a"), ("matched", "a"))
        self.assertEqual(resolve(self.windows, "west", 15, "b"), ("matched", "b"))
        self.assertEqual(resolve(self.windows, "west", 15, "c"), ("mismatch", None))

    def test_boundaries_and_expired_request(self):
        self.assertEqual(resolve(self.windows, "west", 10), ("candidate", "a"))
        self.assertEqual(resolve(self.windows, "west", 20), ("candidate", "b"))
        self.assertEqual(resolve(self.windows, "west", 20, "a"), ("mismatch", None))
        self.assertEqual(resolve(self.windows, "west", 25), ("unknown", None))

    def test_duplicate_does_not_create_or_resolve_ambiguity(self):
        repeated = self.windows + (self.windows[0],)
        self.assertEqual(resolve(repeated, "west", 12), ("candidate", "a"))
        self.assertEqual(resolve(repeated, "west", 16), ("ambiguous", None))

    def test_invalid_window_prevents_selection_even_with_a_matching_id(self):
        empty = self.windows + (("east", "d", 17, 17),)
        reversed_range = self.windows + (("east", "d", 18, 17),)
        self.assertEqual(resolve(empty, "east", 17, "c"), ("invalid", None))
        self.assertEqual(resolve(reversed_range, "east", 17), ("invalid", None))
        self.assertEqual(resolve(empty, "west", 17, "a"), ("matched", "a"))
