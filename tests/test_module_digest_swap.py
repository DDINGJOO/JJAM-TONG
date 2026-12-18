"""#8, BDD-VER-003 draft. One row per module in one pinned analysis."""
import unittest


# Repository, commit, build, run, analyzer, schema and configuration are fixed.
RUN = ("orchard", "c1", "b1", "first", "a1", "s1", "default")
EXPECTED = {(RUN, "api"): "index-a", (RUN, "jobs"): "index-j"}


def compare(rows):
    observed = dict(rows)
    states = {}
    for key, expected in EXPECTED.items():
        digest = observed.get(key)
        if not digest:
            states[key] = "unknown"
        else:
            states[key] = "match" if digest == expected else "mismatch"
    linked = set(states) if all(state == "match" for state in states.values()) else set()
    return states, linked


class ModuleDigestSwapTest(unittest.TestCase):
    api = (RUN, "api")
    jobs = (RUN, "jobs")

    def test_reversed_rows_keep_their_modules(self):
        rows = ((self.jobs, "index-j"), (self.api, "index-a"))
        self.assertEqual(compare(rows), ({self.api: "match", self.jobs: "match"},
                                         {self.api, self.jobs}))

    def test_swapped_digests_reject_both_links(self):
        rows = ((self.api, "index-j"), (self.jobs, "index-a"))
        self.assertEqual(compare(rows), ({self.api: "mismatch", self.jobs: "mismatch"}, set()))

    def test_missing_digest_blocks_joint_link(self):
        rows = ((self.api, "index-a"), (self.jobs, None))
        self.assertEqual(compare(rows), ({self.api: "match", self.jobs: "unknown"}, set()))
