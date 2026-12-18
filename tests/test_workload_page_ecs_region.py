import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


def task(account, region, name="job", arn_region=None):
    arn = f"arn:aws:ecs:{arn_region or region}:{account}:task/group/{name}"
    resource = ("ecs", account, region, arn)
    return Link(Execution("team", "dev", "queue", "b", "d", resource),
                "observed", "inventory", 1, 9, 4)


def page(rows, **options):
    return query_workload_page(iter(rows), organization="team", environment="dev",
                               service="queue", valid_at=3, known_at=4,
                               grant_revision="r", limit=1, **options)


class RegionPageTest(unittest.TestCase):
    def setUp(self):
        self.other = task("a", "north")
        self.peer = task("b", "south")
        self.local = [task("a", "south"), task("a", "south", "next")]
        self.rows = [self.other, self.peer, *self.local]
        self.region = dict(platform="ecs", ecs_region="south")

    def test_region_then_account_before_paging(self):
        self.assertEqual(page(self.rows, **self.region)["evidence"], [self.peer])
        filters = dict(self.region, ecs_account="a")
        first = page(self.rows, **filters)
        self.assertEqual(first["evidence"], self.local[:1])
        self.assertEqual(first["reason"], "query_limit")
        last = page(self.rows, cursor=first["cursor"], **filters)
        self.assertEqual(last, dict(status="match", reason=None, cursor=None,
                                    evidence=self.local[1:]))
        with self.assertRaises(ValueError):
            page(self.local, platform="ecs", ecs_account="a", cursor=first["cursor"])
        self.assertEqual(page([self.other], **filters)["reason"], "no_link")

    def test_invalid_region_or_resource(self):
        for options in (dict(ecs_region="south"), dict(platform="eks", ecs_region="south"),
                        dict(self.region, ecs_region=None), dict(self.region, ecs_region=" "),
                        dict(self.region, resource=self.other.execution.resource)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                page(self.rows, **options)
        broken = task("a", "south", arn_region="north")
        self.assertEqual(page([broken, self.peer], **self.region),
                         dict(status="partial", reason="incomplete_link",
                              evidence=[self.peer], cursor=None))

    def test_only_other_region_remains_after_revocation(self):
        grants = [row.execution for row in self.rows]
        cursor = page(self.rows, execution_grants=grants, **self.region)["cursor"]
        self.assertIsNotNone(cursor)
        self.assertEqual(page(self.rows, execution_grants=grants[:1], **self.region),
                         dict(status="restricted", reason="execution_scope",
                              evidence=[], cursor=None))
        with self.assertRaises(ValueError):
            page(self.rows, execution_grants=grants[:1], cursor=cursor, **self.region)
