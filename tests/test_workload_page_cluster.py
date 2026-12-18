import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


def pod(platform, cluster, uid):
    execution = Execution("org", "east", "queue", "b", "d", (platform, cluster, uid))
    return Link(execution, "observed", "inventory", 1, 9, 4)


def page(rows, **options):
    return query_workload_page(iter(rows), organization="org", environment="east",
                               service="queue", valid_at=3, known_at=4,
                               grant_revision="v1", limit=1, **options)


class ClusterPageTest(unittest.TestCase):
    def setUp(self):
        self.a = pod("eks", "blue", "a")
        self.b = pod("eks", "blue", "b")
        self.other = pod("eks", "green", "a")
        self.kube = pod("kubernetes", "blue", "a")
        self.rows = [self.other, self.kube, self.a, self.b]
        self.filters = dict(platform="eks", cluster_id="blue")

    def test_filter_before_limit_and_bind_cursor_even_with_identical_rows(self):
        first = page(self.rows, **self.filters)
        self.assertEqual(first["evidence"], [self.a])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        second = page(self.rows, cursor=cursor, **self.filters)
        self.assertEqual(second, dict(status="match", evidence=[self.b], reason=None, cursor=None))
        with self.assertRaises(ValueError):
            page([self.a, self.b], platform="eks", cursor=cursor)
        result = page(self.rows, platform="kubernetes", cluster_id="blue")
        self.assertEqual(result["evidence"], [self.kube])
        self.assertIsNone(result["cursor"])

    def test_incomplete_and_empty(self):
        self.assertEqual(page([self.other], **self.filters)["reason"], "no_link")
        result = page([pod("eks", "", "a"), self.a], **self.filters)
        self.assertEqual(result, dict(status="partial", reason="incomplete_link",
                                      evidence=[self.a], cursor=None))

    def test_invalid_cluster_or_conflicting_identity(self):
        for options in (dict(cluster_id="blue"), dict(platform="ecs", cluster_id="blue"),
                        dict(platform="vm", cluster_id="blue"), dict(platform="eks", cluster_id=None),
                        dict(platform="eks", cluster_id=" "),
                        dict(self.filters, resource=self.other.execution.resource)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                page(self.rows, **options)
        result = page(self.rows, resource=self.b.execution.resource, **self.filters)
        self.assertEqual(result["evidence"], [self.b])

    def test_revocation_while_other_clusters_remain_granted(self):
        grants = [row.execution for row in self.rows]
        cursor = page(self.rows, execution_grants=grants, **self.filters)["cursor"]
        self.assertIsNotNone(cursor)
        self.assertEqual(page(self.rows, execution_grants=grants[:2], **self.filters),
                         dict(status="restricted", reason="execution_scope", evidence=[], cursor=None))
        with self.assertRaises(ValueError):
            page(self.rows, execution_grants=grants[:2], cursor=cursor, **self.filters)
