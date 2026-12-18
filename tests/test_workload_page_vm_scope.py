import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


def link(*resource):
    return Link(Execution("lab", "qa", "search", "b", "d", resource),
                "observed", "inventory", 1, 8, 5)


def page(rows, **filters):
    return query_workload_page(iter(rows), organization="lab", environment="qa",
                               service="search", valid_at=3, known_at=5,
                               grant_revision="v1", limit=1, **filters)


class VmScopeTest(unittest.TestCase):
    filters = dict(platform="vm", vm_scope="pool")
    local = [link("vm", "pool", "id", generation) for generation in ("old", "new")]
    other = [link("vm", "peer", "id", "old"), link("eks", "pool", "id")]

    def test_generations_remain_distinct(self):
        rows = self.other + self.local
        first = page(rows, **self.filters)
        self.assertEqual(first["evidence"], self.local[:1])
        self.assertEqual(first["reason"], "query_limit")
        last = page(rows, cursor=first["cursor"], **self.filters)
        self.assertEqual(last, dict(status="match", evidence=self.local[1:],
                                    cursor=None, reason=None))
        self.assertEqual(page(self.other, **self.filters)["reason"], "no_link")
        exact = page(rows, resource=self.local[1].execution.resource, **self.filters)
        self.assertEqual(exact["evidence"], self.local[1:])

    def test_cursor_binds_condition_even_for_identical_rows(self):
        first = page(self.local, **self.filters)
        with self.assertRaises(ValueError):
            page(self.local, platform="vm", cursor=first["cursor"])

    def test_revocation_leaves_only_unrelated_grants(self):
        rows = self.other + self.local
        grants = [row.execution for row in rows]
        cursor = page(rows, execution_grants=grants, **self.filters)["cursor"]
        self.assertIsNotNone(cursor)
        remaining = grants[:2]
        with self.assertRaises(ValueError):
            page(rows, execution_grants=remaining, cursor=cursor, **self.filters)
        self.assertEqual(page(rows, execution_grants=remaining, **self.filters),
                         dict(status="restricted", reason="execution_scope",
                              evidence=[], cursor=None))

    def test_invalid_filters_and_incomplete_generation(self):
        for options in (dict(vm_scope="pool"), dict(self.filters, platform="eks"),
                        dict(self.filters, vm_scope=None), dict(self.filters, vm_scope=" "),
                        dict(self.filters, resource=self.other[0].execution.resource)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                page(self.local, **options)
        result = page([link("vm", "pool", "id"), self.local[1]], **self.filters)
        self.assertEqual(result, dict(status="partial", reason="incomplete_link",
                                      evidence=self.local[1:], cursor=None))
