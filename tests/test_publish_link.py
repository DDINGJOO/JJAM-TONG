import json
import unittest
from collections import UserDict

from jjamtong.tools.trace_integrity.publish_link import compare_publish_link


class PublishLinkTest(unittest.TestCase):
    def setUp(self):
        self.pub = dict(traceId="1" * 32, spanId="2" * 16)
        self.job = dict(traceId="3" * 32, spanId="4" * 16)

    def test_status_and_direction_are_independent(self):
        pub = dict(self.pub, status="OK")
        job = dict(self.job, status="ERROR", links=[self.pub])
        self.assertEqual(compare_publish_link(pub, job), dict(
            publishStatus="OK", processStatus="ERROR",
            processToPublish="MATCH", publishToProcess="MISSING"))
        pub["links"] = [self.job]
        self.assertEqual(compare_publish_link(pub, job)["publishToProcess"], "MATCH")
        job["links"] = []
        self.assertEqual(compare_publish_link(pub, job), dict(
            publishStatus="OK", processStatus="ERROR",
            processToPublish="EMPTY", publishToProcess="MATCH"))

    def test_pair_and_direction_for_same_or_distinct_traces(self):
        for trace in (self.pub["traceId"], "f" * 32):
            job = dict(self.job, traceId=trace)
            other = dict(self.pub, traceId="a" * 32)
            for links, expected in [
                ([other], "OTHER_TRACE"), ([self.job], "NO_MATCH"), ([other, self.pub], "MATCH"),
                ([self.pub] * 2, "DUPLICATE"), ([other, self.pub, other], "DUPLICATE"),
                ([self.pub, {}], "INVALID_LINKS"), (None, "INVALID_LINKS"),
            ]:
                with self.subTest(trace=trace, expected=expected):
                    result = compare_publish_link(self.pub, dict(job, links=links))
                    self.assertEqual(result["processToPublish"], expected)
                    self.assertEqual(result["processStatus"], "UNSET")
        self.assertEqual(compare_publish_link(self.job, self.job)["processToPublish"], "SAME_SPAN")

    def test_bad_status_does_not_invent_outcomes_or_hide_link(self):
        result = compare_publish_link(dict(self.pub, status="UNSET"),
                                      dict(self.job, status="not-for-output", links=[self.pub]))
        self.assertEqual(result, dict(publishStatus="UNSET", processStatus="INVALID",
                                      processToPublish="MATCH", publishToProcess="MISSING"))
        self.assertNotIn("not-for-output", json.dumps(result))

    def test_invalid_ids_and_non_normalized_input(self):
        for bad in (None, {}, dict(self.pub, traceId="0" * 32), dict(self.pub, spanId="F" * 16),
                    dict(self.pub, spanId="0" * 16), dict(self.pub, extra="private"),
                    dict(self.pub, traceId="1" * 32 + "\n")):
            result = compare_publish_link(bad, dict(self.job, status="ERROR", links=[self.pub]))
            self.assertEqual(result["processToPublish"], "INVALID_SPAN")
            self.assertEqual(result["processStatus"], "ERROR")

    def test_non_plain_mappings_never_run_hooks(self):
        class Trap(UserDict):
            def get(self, *args):
                raise AssertionError("unexpected hook")

        for bad in (Trap(self.pub), Trap(self.job)):
            for left, right in ((bad, self.job), (self.pub, bad)):
                self.assertEqual(compare_publish_link(left, right)["publishToProcess"], "INVALID_SPAN")
            result = compare_publish_link(dict(self.pub, links=[bad]), dict(self.job, links=[bad]))
            self.assertEqual(result["processToPublish"], "INVALID_LINKS")
            self.assertEqual(result["publishToProcess"], "INVALID_LINKS")

    def test_same_trace_different_span_in_both_directions(self):
        pub = dict(self.pub, links=[dict(self.job, spanId="a" * 16)])
        job = dict(self.job, links=[dict(self.pub, spanId="b" * 16)])
        self.assertEqual(compare_publish_link(pub, job), dict(
            publishStatus="UNSET", processStatus="UNSET",
            processToPublish="NO_MATCH", publishToProcess="NO_MATCH"))

    def test_reject_builtin_subclasses_without_hooks(self):
        def trap(*args):
            raise AssertionError("unexpected hook")

        class Record(dict):
            get = __getitem__ = __iter__ = __len__ = trap

        class Links(list):
            __iter__ = __len__ = trap

        for bad in (Links([self.pub]), [Record(self.pub)]):
            result = compare_publish_link(dict(self.pub, links=bad), dict(self.job, links=bad))
            self.assertEqual(result["processToPublish"], "INVALID_LINKS")
            self.assertEqual(result["publishToProcess"], "INVALID_LINKS")
        self.assertEqual(compare_publish_link(Record(self.pub), self.job)["publishToProcess"], "INVALID_SPAN")

    def test_link_budget(self):
        links = [dict(self.pub, spanId=f"{n:016x}") for n in range(1, 1024)] + [self.pub]
        self.assertEqual(compare_publish_link(self.pub, dict(self.job, links=links))["processToPublish"], "MATCH")
        links.append(self.job)
        self.assertEqual(compare_publish_link(self.pub, dict(self.job, links=links))["processToPublish"], "LIMIT")
