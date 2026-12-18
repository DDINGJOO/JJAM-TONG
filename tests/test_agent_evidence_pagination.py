"""#15, BDD-AGT-002/003. Synthetic read of a fixed sample, never a live connector."""
import json
from pathlib import Path
import unittest


def read_sample(pages, allowed, max_queries, max_records):
    """Each fetched page supplies refs, a next key and the remaining grants at return."""
    key = "start"
    refs, gaps, calls = [], [], []
    while key is not None:
        if not allowed and "read-access" not in gaps:
            gaps.append("read-access")
        if len(calls) >= max_queries:
            gaps.append("query-budget")
        if len(refs) >= max_records and "record-limit" not in gaps:
            gaps.append("record-limit")
        if gaps:
            break
        calls.append(key)
        if key not in pages:
            gaps.append("missing-page")
            break
        batch, key, grants = pages[key]
        if not allowed <= grants or not set(batch) <= allowed:
            gaps.append("read-access")
        allowed = allowed.intersection(grants)
        refs = [ref for ref in refs + batch if ref in allowed]
        if len(refs) > max_records:
            refs = refs[:max_records]
            gaps.append("record-limit")
    return dict(refs=refs, scan="partial" if gaps else "complete",
                unverified=gaps, cause="unknown"), calls


class EvidencePagination(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "specs/examples/agent-evidence-v1.json"
        example = json.loads(path.read_text(encoding="utf-8"))
        self.query = example["query"]
        self.before, self.after = [row["originalRef"] for row in example["before"]["records"]
                                   if row["relation"] == "executed"]
        self.scope = {self.before, self.after}

    def check(self, pages, expected, gaps, calls, **limits):
        query = dict(self.query, **limits)
        response, visited = read_sample(pages, self.scope, query["maxQueries"], query["maxRecords"])
        self.assertEqual(visited, calls)
        self.assertEqual(response, dict(refs=expected, scan="partial" if gaps else "complete",
                                        unverified=gaps, cause="unknown"))

    def test_revocation_on_last_permitted_read_also_removes_prior_ref(self):
        pages = {"start": ([self.before], "second", self.scope),
                 "second": ([self.after, self.before], "more", {self.after}),
                 "more": ([self.before], None, self.scope)}
        self.check(pages, ["traces/52"], ["read-access", "query-budget"], ["start", "second"])
        self.check(pages, ["traces/52"], ["read-access"], ["start", "second"], maxQueries=3)
        pages["second"] = ([self.after], None, set())
        self.check(pages, [], ["read-access"], ["start", "second"])

    def test_empty_middle_page_consumes_one_read(self):
        pages = {"start": ([self.before], "empty", self.scope),
                 "empty": ([], "last", self.scope),
                 "last": ([self.after], None, self.scope)}
        self.check(pages, ["traces/41"], ["query-budget"], ["start", "empty"])
        self.check(pages, ["traces/41", "traces/52"], [], ["start", "empty", "last"],
                   maxQueries=3, maxRecords=2)

    def test_missing_page_is_distinct_from_empty_end(self):
        self.check({"start": ([], None, self.scope)}, [], [], ["start"])
        for batch in ([], [self.before]):
            self.check({"start": (batch, "missing", self.scope)}, batch, ["missing-page"],
                       ["start", "missing"])

    def test_record_limit_inside_page_and_at_boundary(self):
        self.check({"start": ([self.before, self.after], None, self.scope)},
                   ["traces/41"], ["record-limit"], ["start"], maxRecords=1)
        self.check({"start": ([self.before], "more", self.scope)},
                   ["traces/41"], ["query-budget", "record-limit"], ["start"],
                   maxRecords=1, maxQueries=1)

    def test_new_grant_cannot_expand_initial_read(self):
        pages = {"start": ([self.before, "outside"], None, self.scope | {"outside"})}
        self.check(pages, ["traces/41"], ["read-access"], ["start"])

    def test_zero_budget_does_not_fetch(self):
        self.check({}, [], ["query-budget"], [], maxQueries=0)
        self.check({}, [], ["record-limit"], [], maxRecords=0)
