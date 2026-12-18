import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


def task(account, region, path, arn_account=None):
    arn = f"arn:aws:ecs:{region}:{arn_account or account}:task/{path}"
    resource = ("ecs", account, region, arn)
    execution = Execution("org", "stage", "worker", "v2", "rollout", resource)
    return Link(execution, "observed", "inventory", 1, 8, 4)


def page(rows, **filters):
    return query_workload_page(iter(rows), organization="org", environment="stage",
                               service="worker", valid_at=2, known_at=4,
                               grant_revision="rev", limit=1, **filters)


class AccountPageTest(unittest.TestCase):
    def setUp(self):
        self.east = task("a", "east", "pool/job")
        self.west = task("a", "west", "job")
        self.other = task("b", "east", "pool/job")
        self.rows = [self.other, self.east, self.west]
        self.filters = dict(platform="ecs", ecs_account="a")

    def test_scope_precedes_limit_and_cursor_binds_even_for_same_snapshot(self):
        first = page(self.rows, **self.filters)
        self.assertEqual(first["evidence"], [self.east])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        second = page(self.rows, cursor=cursor, **self.filters)
        self.assertEqual(second, dict(status="match", reason=None,
                                      evidence=[self.west], cursor=None))
        for options in (dict(platform="ecs"), dict(platform="ecs", ecs_account="b")):
            with self.assertRaises(ValueError):
                page(self.rows[1:], cursor=cursor, **options)
        self.assertEqual(page(self.rows, platform="ecs")["evidence"], [self.other])

    def test_invalid_or_conflicting_selectors(self):
        for options in (dict(ecs_account="a"), dict(platform="eks", ecs_account="a"),
                        dict(platform="ecs", ecs_account=None), dict(platform="ecs", ecs_account=" "),
                        dict(self.filters, resource=self.other.execution.resource)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                page(self.rows, **options)
        exact = page(self.rows, resource=self.west.execution.resource, **self.filters)
        self.assertEqual(exact["evidence"], [self.west])

    def test_inconsistent_arn_is_incomplete(self):
        bad = task("a", "east", "job", arn_account="b")
        result = page([bad, self.west], **self.filters)
        self.assertEqual(result, dict(status="partial", reason="incomplete_link",
                                      evidence=[self.west], cursor=None))
        self.assertEqual(page([self.other], **self.filters)["reason"], "no_link")

    def test_revoked_account_with_other_grants(self):
        grants = [row.execution for row in self.rows]
        cursor = page(self.rows, execution_grants=grants, **self.filters)["cursor"]
        self.assertIsNotNone(cursor)
        self.assertEqual(page(self.rows, execution_grants=grants[:1], **self.filters),
                         dict(status="restricted", reason="execution_scope", evidence=[], cursor=None))
        with self.assertRaises(ValueError):
            page(self.rows, execution_grants=grants[:1], cursor=cursor, **self.filters)
