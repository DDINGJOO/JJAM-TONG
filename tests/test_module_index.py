"""#7 · BDD-VER-001..003. Check requested modules within one analysis run."""
from dataclasses import dataclass, replace
import unittest


@dataclass(frozen=True)
class Entry:
    module: str
    digest: str
    run: str = "first"
    repository: str = "orchard"
    commit: str = "c1"
    build: str = "b1"
    analyzer: str = "a1"
    schema: str = "s1"
    config: str = "default"


def inspect_run(target, required, rows):
    """Target is (repository, commit, build, run). Never infer a missing pin."""
    if not required or not all(value.strip() for value in (*target, *required)):
        return "unknown", ()
    settings = set()
    digests = {}
    for row in rows:
        if (row.repository, row.commit, row.build, row.run) != target:
            continue
        if row.module not in required:
            continue
        common = (row.analyzer, row.schema, row.config)
        if not all(value.strip() for value in (*common, row.digest)):
            return "unknown", ()
        settings.add(common)
        digests.setdefault(row.module, set()).add(row.digest)

    missing = tuple(sorted(required - digests.keys()))
    if len(settings) > 1 or any(len(values) > 1 for values in digests.values()):
        return "conflict", missing
    return ("partial" if missing else "complete"), missing


class ModuleIndexTest(unittest.TestCase):
    target = ("orchard", "c1", "b1", "first")
    required = {"api", "jobs"}
    api = Entry("api", "index-a")
    jobs = Entry("jobs", "index-j")

    def test_distinct_module_digests_and_exact_duplicate(self):
        rows = (self.api, self.jobs, self.api)
        self.assertEqual(inspect_run(self.target, self.required, rows), ("complete", ()))

    def test_complementary_runs_stay_partial(self):
        rows = (self.api, replace(self.jobs, run="second"))
        second = (*self.target[:3], "second")
        self.assertEqual(inspect_run(self.target, self.required, rows), ("partial", ("jobs",)))
        self.assertEqual(inspect_run(second, self.required, rows), ("partial", ("api",)))

    def test_other_targets_cannot_supply_missing_module(self):
        rows = (self.api, replace(self.jobs, build="b2"), replace(self.jobs, commit="c2"),
                replace(self.jobs, repository="harbor"))
        self.assertEqual(inspect_run(self.target, self.required, rows), ("partial", ("jobs",)))

    def test_conflicting_digest_survives_reversal(self):
        rows = (self.api, self.jobs, replace(self.api, digest="index-x"))
        self.assertEqual(inspect_run(self.target, self.required, rows), ("conflict", ()))
        self.assertEqual(inspect_run(self.target, self.required, rows[::-1]), ("conflict", ()))

    def test_settings_are_shared_across_modules(self):
        rows = (self.api, replace(self.jobs, config="alternate"))
        self.assertEqual(inspect_run(self.target, self.required, rows), ("conflict", ()))

    def test_missing_evidence_is_unknown(self):
        rows = (self.api, replace(self.jobs, digest=""))
        self.assertEqual(inspect_run(self.target, self.required, rows), ("unknown", ()))
