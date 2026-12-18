import unittest
from dataclasses import replace

from jjamtong.tools.evidence_web.workload_evidence import (
    EcsImage, Execution, Link, Request, query_workload_requests,
)


class RequestGrantsTest(unittest.TestCase):
    def setUp(self):
        task = ("ecs", "42", "west", "arn:aws:ecs:west:42:task/pool/id")
        self.run = Execution("org", "test", "queue", "one", "blue", task)
        self.other = replace(self.run, build="hidden", deployment="private")
        self.request = Request("req", 4, task, "trace", 5, "worker")
        self.link = Link(self.run, "observed", "inventory", 1, 7, 5)
        self.image = EcsImage(self.run, "observed", "image", 1, 7, 5, "worker", "r", "digest")

    def read(self, *links, **kwargs):
        row, = query_workload_requests([self.request], iter(links), organization="org",
                                       environment="test", service="queue", known_at=6, **kwargs)
        return row

    def test_recheck_overlap_and_revocation(self):
        links = [self.link, replace(self.link, execution=self.other, source="secret")]
        self.assertEqual(self.read(*links)["status"], "conflict")
        self.assertEqual(self.read(*links, execution_grants=[self.run, self.other])["status"],
                         "conflict")
        row = self.read(*links, execution_grants=[self.run])
        self.assertEqual(row["status"], "partial")
        self.assertEqual(row["evidence"], [self.link])
        self.assertIsNone(row["execution"])
        self.assertNotIn("hidden", repr(row))
        for grants in ([], [replace(self.run, environment="prod")]):
            row = self.read(*links, execution_grants=grants, ecs_images=[self.image])
            self.assertEqual(row["status"], "restricted")
            self.assertIsNone(row["observation"])
            self.assertEqual(row["evidence"], [])
            self.assertNotIn("image", row)

    def test_image_overlap_is_not_a_confirmed_build(self):
        other = replace(self.image, execution=self.other, digest="secret")
        for images in ([other, self.image], [self.image, other]):
            row = self.read(self.link, execution_grants=[self.run], ecs_images=images)
            self.assertEqual(row["status"], "partial")
            self.assertIsNone(row["execution"])
            self.assertEqual(row["image"]["evidence"], [])
            self.assertNotIn("secret", repr(row))
            self.assertNotIn("hidden", repr(row))

    def test_incomplete_revoked_image_still_blocks_confirmation(self):
        other = replace(self.image, execution=self.other, digest="secret")
        for image in (replace(other, source=""), replace(other, collected_at=None),
                      replace(other, valid_until=None), replace(other, valid_from=7)):
            with self.subTest(image=image):
                row = self.read(self.link, execution_grants=[self.run],
                                ecs_images=[self.image, image])
                self.assertEqual(row["status"], "partial")
                self.assertIsNone(row["execution"])
                self.assertEqual(row["image"]["reason"], "execution_scope")
                self.assertNotIn("secret", repr(row))
        row = self.read(self.link, execution_grants=[self.run], ecs_images=[
            replace(other, source="", valid_until=4), replace(other, collected_at=7), self.image])
        self.assertEqual(row["status"], "match")

    def test_time_and_container_boundaries(self):
        row = self.read(self.link, replace(self.link, execution=self.other, valid_until=4),
                        replace(self.link, execution=self.other, collected_at=7),
                        execution_grants=[self.run], ecs_images=[
                            replace(self.image, execution=self.other, container="side"), self.image])
        self.assertEqual(row["status"], "match")
        self.assertEqual(row["image"]["evidence"], [self.image])
        self.assertEqual(self.read(execution_grants=[self.run])["reason"], "no_link")
        with self.assertRaises(ValueError):
            self.read(self.link, execution_grants=None)
