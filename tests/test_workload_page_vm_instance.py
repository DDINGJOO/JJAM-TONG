import unittest

from jjamtong.tools.evidence_web.workload_evidence import Execution, Link, query_workload_page


def machine(scope, instance, *generation):
    execution = Execution("org", "dev", "media", "b", "d",
                          ("vm", scope, instance, *generation))
    return Link(execution, "observed", "inventory", 1, 8, 4)


def page(rows, **options):
    return query_workload_page(rows, organization="org", environment="dev", service="media",
                               valid_at=2, known_at=4, grant_revision="a", limit=1, **options)


class InstancePageTest(unittest.TestCase):
    filters = dict(platform="vm", vm_scope="west", vm_instance_id="node")
    target = [machine("west", "node", g) for g in ("first", "second")]
    others = [machine("east", "node", "first"), machine("west", "peer", "first")]

    def test_reuse_and_cursor_scope(self):
        rows = self.others + self.target
        first = page(rows, **self.filters)
        self.assertEqual(first["evidence"], self.target[:1])
        self.assertEqual(first["reason"], "query_limit")
        last = page(rows, cursor=first["cursor"], **self.filters)
        self.assertEqual(last, dict(status="match", evidence=self.target[1:],
                                    reason=None, cursor=None))
        with self.assertRaises(ValueError):
            page(self.target, platform="vm", vm_scope="west", cursor=first["cursor"])
        self.assertEqual(page(self.others, **self.filters)["reason"], "no_link")

    def test_grants_are_generation_specific(self):
        rows = self.others + self.target
        grants = [row.execution for row in self.others]
        self.assertEqual(page(rows, execution_grants=grants, **self.filters),
                         dict(status="restricted", reason="execution_scope",
                              evidence=[], cursor=None))
        grants.append(self.target[1].execution)
        self.assertEqual(page(rows, execution_grants=grants, **self.filters)["evidence"],
                         self.target[1:])

    def test_incomplete_generation_and_exact_resource(self):
        result = page([machine("west", "node"), self.target[0]], **self.filters)
        self.assertEqual(result, dict(status="partial", reason="incomplete_link",
                                      evidence=self.target[:1], cursor=None))
        exact = page(self.target, resource=self.target[1].execution.resource, **self.filters)
        self.assertEqual(exact["evidence"], self.target[1:])

    def test_requires_consistent_identity(self):
        for options in (dict(platform="vm", vm_instance_id="node"),
                        dict(self.filters, platform="eks"), dict(self.filters, vm_instance_id=" "),
                        dict(self.filters, vm_instance_id=None),
                        dict(self.filters, resource=self.others[1].execution.resource)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                page(self.target, **options)
