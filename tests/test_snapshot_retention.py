"""Synthetic BDD-VER-003 examples within one build."""

import unittest


def lookup(target, at, present, deletions):
    deleted = any(key == target and when <= at for key, when in deletions)
    if target in present:
        return ("conflict", None) if deleted else ("linked", target)
    return ("deleted" if deleted else "unknown", None)


class SnapshotRetentionTest(unittest.TestCase):
    original = ("run-a", "digest-1")
    reanalysis = ("run-b", "digest-2")

    def test_deletion_takes_effect_at_recorded_time(self):
        records = ((self.original, 20),)
        both = {self.original, self.reanalysis}
        self.assertEqual(lookup(self.original, 19, both, records), ("linked", self.original))
        self.assertEqual(lookup(self.original, 20, {self.reanalysis}, records), ("deleted", None))
        self.assertEqual(lookup(self.reanalysis, 21, {self.reanalysis}, records),
                         ("linked", self.reanalysis))

    def test_absence_alone_does_not_explain_loss(self):
        remaining = {self.reanalysis}
        self.assertEqual(lookup(self.original, 19, remaining, ()), ("unknown", None))
        self.assertEqual(lookup(self.original, 19, remaining, ((self.original, 20),)),
                         ("unknown", None))

    def test_both_identifiers_must_match_the_same_record(self):
        unrelated = ((("run-b", "digest-1"), 17), (("run-a", "digest-2"), 18))
        self.assertEqual(lookup(self.original, 21, {self.reanalysis}, unrelated),
                         ("unknown", None))

    def test_present_after_deletion_is_a_conflict(self):
        both = {self.original, self.reanalysis}
        self.assertEqual(lookup(self.original, 21, both, ((self.original, 20),)),
                         ("conflict", None))
