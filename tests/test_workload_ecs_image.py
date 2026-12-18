import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import EcsImage, Execution, Link, Request, query_workload_requests


def task(name, account="a"):
    return ("ecs", account, "west", f"arn:aws:ecs:west:{account}:task/pool/{name}")


class TaskImageTest(unittest.TestCase):
    def setUp(self):
        first = Execution("org", "test", "mail", "b1", "d1", task("old"))
        second = replace(first, resource=task("new"), build="b2", deployment="d2")
        self.links = [Link(first, "observed", "inventory", 0, 5, 3),
                      Link(second, "observed", "inventory", 5, 10, 5)]
        self.requests = [Request("x", 4, first.resource, "trace", 5, "app"),
                         Request("y", 5, second.resource, "trace", 5, "app")]
        self.old = EcsImage(first, "observed", "manifest", 0, 5, 5, "app", "rev1", "hash1")
        self.new = replace(self.old, execution=second, valid_from=5, valid_until=10, digest="hash2")

    def read(self, *images):
        return query_workload_requests(self.requests, self.links, organization="org",
                                       environment="test", service="mail", known_at=5,
                                       ecs_images=iter(images))

    def test_replacement_same_definition(self):
        other = replace(self.old.execution, resource=task("old", "b"))
        results = self.read(self.new, self.old, replace(self.old, execution=other, digest="other"),
                            replace(self.old, container="proxy", digest="proxy"),
                            replace(self.old, digest="late", collected_at=6))
        for result, image in zip(results, [self.old, self.new]):
            self.assertEqual({"status": "match", "reason": None, "evidence": [image]}, result["image"])
            self.assertEqual(image.execution, result["execution"])
            self.assertEqual("unknown", result["pod_relation"])
            self.assertNotIn("host", result)

    def test_no_inference(self):
        self.assertEqual("no_observed_image", self.read()[0]["image"]["reason"])
        self.assertEqual("unknown", self.read(replace(self.old, kind="declared"))[0]["image"]["status"])
        self.assertEqual("partial", self.read(replace(self.old, digest=""))[0]["image"]["status"])
        self.assertEqual("partial", self.read(self.old, replace(self.old, container=""))[0]["image"]["status"])
        self.requests[0] = replace(self.requests[0], container="")
        self.assertEqual("missing_container", self.read(self.old)[0]["image"]["reason"])

    def test_conflicting_build_or_image(self):
        wrong = replace(self.old.execution, build="b9")
        for row in [replace(self.old, execution=wrong), replace(self.old, digest="different")]:
            self.assertEqual("conflict", self.read(self.old, row)[0]["image"]["status"])
