"""Distinguish point-in-time restoration from copying current or initial data."""
from contextlib import contextmanager
from copy import deepcopy
import json
import unittest
from unittest.mock import MagicMock

from jjamtong.platform.evidence.contracts import VersionMismatch
from jjamtong.platform.evidence.test_contracts import sample
from jjamtong.tools.evidence_web.preview_store import PreviewStore
from jjamtong.tools.evidence_web.service import EvidenceWorkspace
from . import restore


class Fixture:
    tenant = "recovery-test"

    def __init__(self, fault=None):
        self.fault = fault
        self.indices = [sample("left", "blue"), sample("right", "green")]
        self.store = self
        self.docs = {}
        for index in self.indices:
            self.publish(self.tenant, index)
        store = PreviewStore(self.tenant, self.indices)
        self.workspace = EvidenceWorkspace(store, self.tenant, catalog=store)
        self.calls = [("call",)]

    def publish(self, tenant, index):
        self.docs[restore._ref(tenant, index)] = index
        return True

    def load(self, ref):
        return self.docs.get(ref)

    def connect(self):
        connection = MagicMock()
        connection.__enter__.return_value.execute.return_value.fetchall.side_effect = [
            [("method",)], self.calls]
        return connection

    def get(self, route, params):
        try:
            data = getattr(self.workspace, route.split("/")[-1])(params)
        except VersionMismatch:
            if self.fault == "unknown":
                return 404, {"error": "HISTORY_NOT_COLLECTED"}
            return 409, {"error": "VERSION_MISMATCH"}
        if self.fault == "wrong-root" and route == "/api/graph":
            data["request"]["root"] = []
        return 200, json.loads(json.dumps(data))

    def dump(self):
        self.backup = deepcopy(self.docs)
        return b"private-archive"

    @contextmanager
    def restored(self, archive):
        target = Fixture()
        if self.fault != "reseed":
            target.docs = self.docs if self.fault == "current" else self.backup
        if self.fault == "missing-call":
            target.calls = []
        yield target


class RestoreTests(unittest.TestCase):
    def test_backup_boundary_and_version_checks(self):
        result = restore.run(Fixture())
        self.assertEqual(result["pinnedGraphs"], 4)
        self.assertEqual(result["crossedHashesRejected"], 2)
        self.assertTrue(result["postBackupMarkerSourceOnly"])
        self.assertGreaterEqual(result["restoreToVerifiedMs"], result["restoreToReadyMs"])
        self.assertNotIn("private-archive", json.dumps(result))

    def test_current_and_reseeded_targets_are_not_restores(self):
        for fault, message in (("current", "post-backup"), ("reseed", "pre-backup"),
                               ("missing-call", "projection"), ("unknown", "crossed"),
                               ("wrong-root", "pinned graph")):
            with self.subTest(fault=fault), self.assertRaisesRegex(AssertionError, message):
                restore.run(Fixture(fault))
