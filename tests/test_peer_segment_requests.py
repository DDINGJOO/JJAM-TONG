from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_peer_workload_build_history import history_sample
from jjamtong.tools.evidence_web.flow_join import query_peer_segment_requests, query_peer_workload_build_history
from jjamtong.tools.evidence_web.workload_evidence import Request


def segment_sample(matrix=None, neighbors=None, teams=None, builds=None, history=None,
                   index=1, overlap=False, declared=False):
    data, kw = history_sample(matrix, neighbors, teams, builds)
    ctx = kw["synthetic"]
    new, old = ctx.links[-2:]
    if overlap or declared:
        old = replace(old, valid_until=10 if overlap else 9, kind="declared" if declared else "observed")
        kw["synthetic"] = replace(ctx, links=ctx.links[:-1]+(old,))
    if history is None:
        history = query_peer_workload_build_history(data, **kw)
    def pair(link, tick, source, cutoff=12):
        return link.execution, Request("same-id", tick, link.execution.resource, source, cutoff)
    pairs = (pair(old, 8, "previous"), pair(old, 9, "previous"), pair(new, 9, "current"),
             pair(new, 10, "late", 13), pair(new, 11, "after"))
    return data, dict(kw, history=history, segment=history["segments"][index],
                      segment_requests=pairs, segment_grants={new.execution, old.execution},
                      segment_coverage="complete")


class SegmentRequestTest(unittest.TestCase):
    def setUp(self):
        self.data, self.kw = segment_sample()

    def query(self, **changes):
        return query_peer_segment_requests(self.data, **dict(self.kw, **changes))

    def test_half_open_and_overlap(self):
        before, after, gap = self.kw["history"]["segments"]
        for segment, source, tick in ((before, "previous", 8), (after, "current", 9)):
            result = self.query(segment=segment)
            self.assertEqual("complete", result["status"])
            self.assertEqual([dict(buildSha256=segment["observedBuilds"][0], occurredAt=tick,
                                   collectedAt=12, referenceSha256=sha256(b"same-id").hexdigest(),
                                   sourceSha256=sha256(source.encode()).hexdigest())], result["references"])
        self.assertEqual("unobserved", self.query(segment=gap)["reason"])
        data, kw = segment_sample(overlap=True)
        both = query_peer_segment_requests(data, **kw)
        self.assertEqual(["b"*64, "a"*64], [r["buildSha256"] for r in both["references"]])
        data, kw = segment_sample(index=0, declared=True)
        self.assertEqual("declaration_only", query_peer_segment_requests(data, **kw)["reason"])
        self.assertEqual("missing_scope", query_peer_segment_requests(self.data)["reason"])

    def test_scope_and_coverage(self):
        run, request = self.kw["segment_requests"][2]
        others = [replace(run, **change) for change in (
            dict(resource=("kubernetes", "east", "old-pod")), dict(environment="elsewhere"),
            dict(organization="other"), dict(service="other"), dict(deployment="other"),
            dict(build="f"*64))]
        pairs = [(other, replace(request, resource=other.resource)) for other in others]
        empty = self.query(segment_requests=())
        self.assertEqual(("complete", 0, []), (empty["status"], empty["count"], empty["references"]))
        self.assertEqual(empty, self.query(segment_requests=pairs,
                                           execution_grants=self.kw["execution_grants"] | set(others),
                                           segment_grants={run, *others}))
        for change in (dict(resource=others[0].resource), dict(source=" "), dict(collected_at=8)):
            self.assertEqual("partial", self.query(segment_requests=[(run, replace(request, **change))])["status"])
        self.assertEqual("gap", self.query(segment_coverage="unknown")["reason"])
        self.assertEqual("request_limit", self.query(segment_requests=[(run, request)]*51)["reason"])

    def test_replay_and_revocation(self):
        for change in (dict(segment_grants=set()), dict(team_grants=set())):
            self.assertEqual(dict(origin="synthetic", status="restricted"), self.query(**change))
        for change in (dict(history=dict(self.kw["history"], knownAt=13)),
                       dict(segment=dict(self.kw["segment"], start=9.0)),
                       dict(segment=dict(self.kw["segment"], end=12))):
            self.assertEqual(dict(origin="synthetic", status="unknown", reason="unverified_segment"),
                             self.query(**change))
