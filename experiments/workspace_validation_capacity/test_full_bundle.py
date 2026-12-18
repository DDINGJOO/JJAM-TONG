"""Reject cross-generation joins even when a server returns a successful HTTP status."""
from copy import deepcopy
import unittest

from .full_bundle import verify


class IdentityTest(unittest.TestCase):
    def test_cross_generation_join_and_stale_pin_fail(self):
        tag = "blue-baseline"
        value = dict(workspaceGeneration="blue", workspaceStatus=dict(status="CURRENT", generation="blue"),
                     snapshotIdentity=dict(name=tag), buildIdentity=dict(build=tag), ref=dict(runId=tag),
                     logs=dict(status="MATCHED", items=[dict(resource=dict(build=tag))]),
                     sbom=dict(status="PARTIAL", components=[dict(name=tag)]))
        params = ({"blue": "CURRENT"}, "baseline", "evidence-inputs")
        self.assertEqual(verify(200, value, *params, False), ("CURRENT", "blue"))
        for path in (("snapshotIdentity", "name"), ("buildIdentity", "build"), ("ref", "runId"),
                     ("logs", "items", 0, "resource", "build"), ("sbom", "components", 0, "name")):
            broken = deepcopy(value)
            node = broken
            for part in path[:-1]:
                node = node[part]
            node[path[-1]] = "gold-baseline"
            with self.assertRaisesRegex(AssertionError, "mixed evidence"):
                verify(200, broken, *params, False)
        with self.assertRaisesRegex(AssertionError, "obsolete pin"):
            verify(409, value, *params, True)
