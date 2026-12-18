import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from experiments.community_msa_evidence import causally_related, collector_files, load_spans, normalize_id, normalize_span_kind, overlaps, verify


def ident(number, width):
    return f"{number:0{width}x}"


class CommunityMsaEvidenceTest(unittest.TestCase):
    def test_collector_rotation_name_keeps_historical_evidence_visible(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            names = ['traces.jsonl', 'traces-2026-11-21T12-26-27.062-size.jsonl']
            for name in names: (root/name).write_text('')
            (root/'unrelated.jsonl').write_text('')
            self.assertEqual(sorted(names), [path.name for path in collector_files(root)])
    def test_normalizes_only_full_hex_ids(self):
        trace = "a" * 32
        self.assertEqual(normalize_id(trace.upper(), 32), trace)
        self.assertIsNone(normalize_id("AQID", 32))
        self.assertIsNone(normalize_id("a" * 31, 32))

    def test_normalizes_numeric_and_named_otlp_kinds(self):
        self.assertEqual(normalize_span_kind(2), "SERVER")
        self.assertEqual(normalize_span_kind("5"), "CONSUMER")
        self.assertEqual(normalize_span_kind("SERVER"), "SERVER")
        self.assertEqual(normalize_span_kind("SPAN_KIND_PRODUCER"), "PRODUCER")
        self.assertIsNone(normalize_span_kind(0))

    def test_otlp_resource_spans_are_flattened(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "traces.jsonl"
            path.write_text(json.dumps({"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "community-query"}}]}, "scopeSpans": [{"spans": [{"traceId": ident(1, 32), "spanId": ident(2, 16), "kind": 2, "name": "GET /api/feed", "startTimeUnixNano": "10", "endTimeUnixNano": "20"}]}]}]}) + "\n")
            spans, errors = load_spans([path])
        self.assertEqual(errors, [])
        self.assertEqual(spans[0]["resource"]["service.name"], "community-query")
        self.assertEqual(spans[0]["kind"], "SERVER")

    def test_invalid_ids_and_non_overlapping_times_are_not_evidence(self):
        self.assertFalse(overlaps({"start": 1, "end": 2}, {"start": 2, "end": 3}))
        self.assertFalse(overlaps({"start": None, "end": 2}, {"start": 1, "end": 3}))

    def test_ancestor_link_is_causal_but_trace_id_alone_is_not(self):
        trace, producer_id, process_id, child_id = ident(1, 32), ident(2, 16), ident(3, 16), ident(4, 16)
        producer = {"trace_id": trace, "span_id": producer_id, "parent_id": None, "links": []}
        process = {"trace_id": ident(5, 32), "span_id": process_id, "parent_id": None, "links": [(trace, producer_id)]}
        child = {"trace_id": ident(5, 32), "span_id": child_id, "parent_id": process_id, "links": []}
        by_key = {(producer["trace_id"], producer["span_id"]): producer, (process["trace_id"], process["span_id"]): process, (child["trace_id"], child["span_id"]): child}
        self.assertTrue(causally_related(child, producer, by_key))
        unrelated = dict(child, span_id=ident(6, 16), parent_id=None, links=[])
        self.assertFalse(causally_related(unrelated, producer, by_key))

    def _state(self, mutate=None, historic=False):
        directory = TemporaryDirectory()
        state = Path(directory.name)
        (state / "collector").mkdir()
        modules = ("community-command", "community-projection", "community-query")
        build = {"artifacts": {module: {"repository": "repo", "revision": "rev-current", "build": "b-current", "artifactSha256": f"artifact-{module}"} for module in modules}}
        telemetry = {module: {"sha256": f"config-{module}"} for module in modules}
        (state / "build.json").write_text(json.dumps(build))
        (state / "telemetry.json").write_text(json.dumps(telemetry))
        trace, records = ident(10, 32), []

        def add(service, span_id, *, parent=None, kind=1, name="work", attrs=None, start=10, end=30):
            artifact = build["artifacts"][service]
            resource = {"service.name": service, "jjamtong.repository": artifact["repository"], "jjamtong.revision": artifact["revision"], "jjamtong.build": artifact["build"], "jjamtong.module": service, "jjamtong.artifact.sha256": artifact["artifactSha256"], "jjamtong.config.sha256": telemetry[service]["sha256"]}
            if historic:
                resource.update({"jjamtong.build": "b-prior", "jjamtong.revision": "rev-prior"})
            span = {"traceId": trace, "spanId": span_id, "kind": kind, "name": name, "startTimeUnixNano": str(start), "endTimeUnixNano": str(end), "attributes": [{"key": key, "value": {"stringValue": value}} for key, value in (attrs or {}).items()]}
            if parent:
                span["parentSpanId"] = parent
            records.append({"resource": {"attributes": [{"key": key, "value": {"stringValue": value}} for key, value in resource.items()]}, "scopeSpans": [{"spans": [span]}]})

        query, command, projection, create, publisher, producer, consumer_a, consumer_b = [ident(n, 16) for n in range(1, 9)]
        add("community-query", query, kind=2, name="GET /api/feed", attrs={"http.request.method": "GET"}, start=1, end=50)
        add("community-command", command, parent=query, kind=2, name="GET /api/posts", attrs={"http.request.method": "GET"}, start=10, end=25)
        add("community-projection", projection, parent=query, kind=2, name="GET /internal/posts", attrs={"http.request.method": "GET"}, start=15, end=35)
        add("community-command", create, kind=2, name="POST /api/posts", attrs={"http.request.method": "POST"})
        add("community-command", publisher, parent=create, name="OutboxPublisher.publish")
        add("community-command", producer, parent=publisher, kind=4, name="posts publish", attrs={"messaging.system": "kafka", "messaging.operation": "publish"})
        add("community-projection", consumer_a, parent=producer, kind=5, name="posts process", attrs={"messaging.system": "kafka", "messaging.operation": "process", "messaging.consumer.group.name": "activity"})
        add("community-projection", consumer_b, parent=producer, kind=5, name="posts process", attrs={"messaging.system": "kafka", "messaging.operation": "process", "messaging.kafka.consumer.group": "notification"})
        if mutate:
            mutate(records)
        (state / "collector" / "traces.jsonl").write_text("\n".join(json.dumps(record) for record in records) + "\n")
        (state / "verification.json").write_text(json.dumps({"posts": [{"traceId": trace}]}))
        return directory, state

    def test_current_identity_numeric_graph_and_distinct_groups_pass(self):
        directory, state = self._state()
        with directory:
            result = verify(state)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["fanout"]["query"]["name"], "GET /api/feed")
        self.assertEqual(result["postCausality"][0]["consumerGroups"], ["activity", "notification"])

    def test_prior_build_cannot_complete_current_graph(self):
        directory, state = self._state(historic=True)
        with directory:
            result = verify(state)
        self.assertEqual(result["status"], "FAIL")
        self.assertIsNone(result["fanout"])
        self.assertEqual(result["postCausality"], [])
        self.assertTrue(all(counts["exact"] == 0 for counts in result["resourceIdentitySpanCounts"].values()))
        self.assertTrue(all(count > 0 for count in result["historicalOtherBuildSpanCounts"].values()))

    def test_same_build_with_revision_artifact_or_config_mismatch_fails(self):
        for key in ("jjamtong.revision", "jjamtong.artifact.sha256", "jjamtong.config.sha256"):
            with self.subTest(key=key):
                def corrupt(records, identity_key=key):
                    for record in records:
                        resource = record["resource"]["attributes"]
                        if any(item["key"] == "service.name" and item["value"]["stringValue"] == "community-projection" for item in resource):
                            resource.append({"key": identity_key, "value": {"stringValue": "wrong"}})
                directory, state = self._state(corrupt)
                with directory:
                    result = verify(state)
                self.assertEqual(result["status"], "FAIL")
                self.assertTrue(any(key in reason for reason in result["reasons"]))

    def test_missing_identity_cannot_pass_even_with_a_complete_graph(self):
        def remove_artifact(records):
            for record in records:
                resource = record["resource"]["attributes"]
                if any(item["key"] == "service.name" and item["value"]["stringValue"] == "community-query" for item in resource):
                    record["resource"]["attributes"] = [item for item in resource if item["key"] != "jjamtong.artifact.sha256"]
        directory, state = self._state(remove_artifact)
        with directory:
            result = verify(state)
        self.assertEqual(result["status"], "FAIL")
        self.assertTrue(any("jjamtong.artifact.sha256" in reason for reason in result["reasons"]))

    def test_two_retries_in_one_group_do_not_prove_fanout(self):
        def same_group(records):
            for record in records:
                for span in record["scopeSpans"][0]["spans"]:
                    for attribute in span.get("attributes", []):
                        if attribute["key"] in ("messaging.consumer.group.name", "messaging.kafka.consumer.group"):
                            attribute["value"]["stringValue"] = "activity"
        directory, state = self._state(same_group)
        with directory:
            result = verify(state)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["postCausality"], [])


if __name__ == "__main__":
    unittest.main()
