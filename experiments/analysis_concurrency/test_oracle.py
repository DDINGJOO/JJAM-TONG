"""Synthetic responses with crossed identities, paths and diagnostic owners."""
from copy import deepcopy
from dataclasses import asdict
import json
import unittest

from experiments.index_replay.check import Replay
from jjamtong.platform.evidence.contracts import GraphRequest, symbol
from jjamtong.platform.evidence.test_contracts import method, reference, rehash, sample

from .oracle import verify


class OracleTests(unittest.TestCase):
    def setUp(self):
        self.index = sample()
        tool = self.index["staticEvidence"]["wala"]
        tool["unresolved"] = [{"caller": method("query"), "reason": "call-resolution-failed"}]
        rehash(self.index)
        root = symbol(method("entry"))
        request = GraphRequest(reference(self.index, "synthetic"), "wala", root, 12, 80, 200)
        result = Replay([self.index]).graph(request)
        self.data = json.loads(json.dumps(asdict(result)))
        self.args = self.index, "wala", root, "synthetic"
        verify(*self.args, 200, self.data)

    def test_identity_and_status(self):
        other = sample("other")
        self.assertEqual(other["buildIdentity"], self.index["buildIdentity"])
        for key, value in (("run_id", other["analysisRunId"]), ("index_sha256", other["indexSha256"]),
                           ("tenant", "another")):
            data = deepcopy(self.data)
            data["request"]["ref"][key] = value
            with self.assertRaises(ValueError):
                verify(*self.args, 200, data)
        with self.assertRaises(ValueError):
            verify(*self.args, 503, self.data)

    def test_wrong_owner_with_same_count_and_scope(self):
        self.data["diagnostics"]["items"][0]["method"] = list(symbol(method("validate")))
        with self.assertRaisesRegex(ValueError, "Diagnostic details"):
            verify(*self.args, 200, self.data)

    def test_incomplete_graph_or_diagnostics(self):
        for key, value in (("calls", self.data["calls"][:-1]), ("reasons", ["TIME_BUDGET"]),
                           ("coverage", {}), ("diagnostics", None), ("status", "STATIC_CANDIDATES")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify(*self.args, 200, dict(self.data, **{key: value}))

    def test_truncated_details_still_require_correct_owners_and_total(self):
        tool = self.index["staticEvidence"]["wala"]
        tool["unresolved"] *= 21
        rehash(self.index)
        request = GraphRequest(reference(self.index, "synthetic"), "wala", self.args[2], 12, 80, 200)
        data = json.loads(json.dumps(asdict(Replay([self.index]).graph(request))))
        verify(*self.args, 200, data)
        for field, value in (("selected", 20), ("truncated", False),
                             ("items", data["diagnostics"]["items"][:-1])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify(*self.args, 200, dict(data, diagnostics=dict(data["diagnostics"], **{field: value})))

    def test_other_run_only_root_cannot_return_a_graph_or_timeout(self):
        root = symbol(method("missing"))
        self.data["request"]["root"] = list(root)
        args = self.index, "wala", root, "synthetic", 200
        with self.assertRaises(ValueError):
            verify(*args, self.data)
        self.data.update(status="UNRESOLVED", calls=[], methods=[], diagnostics=None,
                         reasons=["ROOT_NOT_IN_ANALYZER"])
        verify(*args, self.data)
        with self.assertRaises(ValueError):
            verify(*args, dict(self.data, reasons=["TIME_BUDGET"]))
