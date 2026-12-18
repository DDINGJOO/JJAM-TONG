"""Offline checks through the bound SourceLink and service runtime query."""
from collections import Counter
from types import SimpleNamespace
import unittest

from experiments.web_preview.data import build_sample
from jjamtong.tools.evidence_web.source_link import SourceLink
from jjamtong.tools.evidence_web.unified import UnifiedWorkspace


class ServiceTraceErrors(unittest.TestCase):
    def setUp(self):
        indices, collection, config = build_sample()
        self.workspace = UnifiedWorkspace(None, "sample", catalog={}, collection=collection,
                                          telemetry_config=config)
        link = self.workspace.link = SourceLink.__new__(SourceLink)
        link.index = indices[1]
        link.identity = link.index["buildIdentity"]
        link.generation = "bound-synthetic"
        link.ref = dict(run_id=link.index["analysisRunId"], index_sha256=link.index["indexSha256"])
        self.spans = collection["spans"]
        self.entry = self.spans[1]
        key = (link.identity["module"], self.entry["class"], self.entry["method"])
        link.names = Counter([key])
        link.files = {"lib/Service.java"}
        link.routes = {"route": dict(module=key[0], handlerId="target")}
        link.source = SimpleNamespace(index={"target": dict(module=key[0], className=key[1],
                                                            name=key[2], path="lib/Service.java")})

    def lookup(self, **selection):
        return self.workspace.local_runtime(dict(generation=self.workspace.link.generation,
                                                 version="current", **selection))

    def test_scope_replays_and_unrelated_errors(self):
        self.spans[0]["error"] = True
        failed = dict(self.entry, error=True, spanId="a"*16)
        other = dict(self.entry, traceId="b"*32)
        self.spans.extend([failed, failed.copy(), other])
        for number, fields in enumerate((dict(build="other"), dict(configSha256="f"*64)), 1):
            self.spans.append(dict(failed, spanId=str(number)*16, resource=dict(failed["resource"], **fields)))
        for selection in (dict(method_id="target"), dict(endpoint_id="route")):
            result = self.lookup(**selection)
            self.assertEqual("PARTIAL", result["availability"])
            self.assertEqual({failed["traceId"]: 1, other["traceId"]: 0}, result["errorCountsByTrace"])

    def test_incomplete_evidence_does_not_report_zero(self):
        trace = self.entry["traceId"]
        for invalid in (None, 0, "false"):
            self.entry["error"] = invalid
            self.assertEqual({trace: None}, self.lookup(method_id="target")["errorCountsByTrace"])
        self.entry["error"] = False
        self.spans.append(dict(self.entry, spanId="d"*16, resource={}))
        self.assertEqual({trace: None}, self.lookup(method_id="target")["errorCountsByTrace"])
        self.spans.pop()
        self.workspace.collection["collectionReasons"].append("INPUT_LIMIT")
        self.assertEqual({trace: None}, self.lookup(endpoint_id="route")["errorCountsByTrace"])
        self.assertEqual({}, self.lookup(method_id="absent")["errorCountsByTrace"])

    def test_later_refresh_cannot_complete_an_earlier_batch(self):
        from threading import Lock
        feed = self.workspace.feed = SimpleNamespace(
            status="CATCHING_UP", rejected=0, lock=Lock(), refresh=lambda workspace: None)
        query = self.workspace.link.query

        def finish_next_batch(snapshot, path, extra):
            result = query(snapshot, path, extra)
            with feed.lock:
                self.workspace.collection = dict(spans=[], collectionReasons=[])
                feed.status = "WATCHING"
            return result

        self.workspace.link.query = finish_next_batch
        self.entry["error"] = False
        self.assertEqual({self.entry["traceId"]: None},
                         self.lookup(method_id="target")["errorCountsByTrace"])
