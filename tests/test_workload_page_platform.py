import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


def link(*resource):
    execution = Execution("lab", "west", "jobs", "b", "d", resource)
    return Link(execution, "observed", "inventory", 1, 8, 3)


def page(rows, **options):
    return query_workload_page(iter(rows), organization="lab", environment="west",
                               service="jobs", valid_at=2, known_at=3,
                               grant_revision="r", limit=1, **options)


class PlatformPageTest(unittest.TestCase):
    def setUp(self):
        self.eks = link("eks", "shared", "uid")
        self.pod = link("kubernetes", "shared", "uid")
        self.other = link("eks", "second", "new")

    def test_platform_before_limit_and_bound_cursor(self):
        rows = [self.pod, self.eks, self.other]
        first = page(rows, platform="eks")
        self.assertEqual(first["evidence"], [self.eks])
        self.assertEqual(first["reason"], "query_limit")
        cursor = first["cursor"]
        self.assertEqual(page(rows, platform="eks", cursor=cursor)["evidence"], [self.other])
        self.assertEqual(page(rows, platform="kubernetes")["evidence"], [self.pod])
        with self.assertRaises(ValueError):
            page(rows[1:], cursor=cursor)
        with self.assertRaises(ValueError):
            page(rows, platform="kubernetes", cursor=cursor)

    def test_resource_identity_and_unknown(self):
        vm = link("vm", "zone", "instance", "generation")
        task = link("ecs", "123", "west", "arn:aws:ecs:west:123:task/a/id")
        for row in (task, vm):
            result = page([self.pod, vm, task], platform=row.execution.resource[0])
            self.assertEqual(result, dict(status="match", reason=None, evidence=[row], cursor=None))
        self.assertEqual(page([vm], platform="ecs")["reason"], "no_link")
        self.assertEqual(page([link(), vm], platform="vm"),
                         dict(status="partial", reason="incomplete_link", evidence=[vm], cursor=None))
        for options in (dict(platform=None), dict(platform="cloud"),
                        dict(platform="eks", resource=self.pod.execution.resource)):
            with self.assertRaises(ValueError):
                page([self.pod], **options)

    def test_revocation_with_other_platform_still_allowed(self):
        rows = [self.pod, self.eks, self.other]
        grants = [row.execution for row in rows]
        cursor = page(rows, platform="eks", execution_grants=grants)["cursor"]
        self.assertIsNotNone(cursor)
        self.assertEqual(page(rows, platform="eks", execution_grants=grants[:1]),
                         dict(status="restricted", reason="execution_scope", evidence=[], cursor=None))
        with self.assertRaises(ValueError):
            page(rows, platform="eks", execution_grants=grants[:1], cursor=cursor)
