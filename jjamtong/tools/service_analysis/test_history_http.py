"""Contract tests for the local history HTTP boundary, using reader fixtures only."""
import json
from copy import deepcopy
import unittest

from jjamtong.tools.service_analysis.history_http import HistoryHttpBoundary, HostLocalScope
from jjamtong.tools.service_analysis.history import ServiceHistoryReader
from jjamtong.tools.service_analysis.test_history import reader


class Clock:
    def __init__(self): self.value = 1000.0
    def __call__(self): return self.value


class PagedReader(ServiceHistoryReader):
    """Small reader double with varied, immutable-like page payloads."""

    def __init__(self, resources):
        self._selection = reader().selection()
        self._resources = deepcopy(resources)

    def selection(self):
        return deepcopy(self._selection)

    def builds_for_change(self, resource_id):
        return {
            "selection": self.selection(),
            "status": {"state": "AVAILABLE", "reasons": []},
            "items": deepcopy(self._resources[resource_id]),
        }


def paged_items(prefix, nested_sizes):
    return [
        {
            "buildId": f"{prefix}-{index}",
            "artifacts": [{
                "artifactId": f"artifact-{prefix}-{index}",
                "status": {"state": "AVAILABLE", "reasons": []},
                "nested": {"padding": "x" * size, "index": index},
            }],
        }
        for index, size in enumerate(nested_sizes, start=1)
    ]


class HistoryHttpBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.scope = HostLocalScope("tenant-alpha", "host-local-scope-a")
        self.boundary = HistoryHttpBoundary(reader(), self.scope, clock=self.clock, cursor_ttl_seconds=10)

    def request(self, **overrides):
        value = {"authorizationContextRef": "host-local-scope-a", "selection": reader().selection(), "filter": {}, "sort": "id:asc", "pageSize": 1}
        value.update(overrides)
        return value

    def test_one_retained_session_traverses_three_pages_and_replays_older_tokens(self):
        boundary = HistoryHttpBoundary(
            PagedReader({"change-ledger-omega": paged_items("ledger", (3, 31, 7))}),
            self.scope,
            clock=self.clock,
            max_retained_cursors=1,
            max_retained_bytes=100_000,
        )
        first = boundary.query("change-builds", "change-ledger-omega", self.request())
        first_token = first["page"]["nextCursor"]
        second = boundary.query("change-builds", "change-ledger-omega", self.request(cursor=first_token))
        second_token = second["page"]["nextCursor"]
        self.assertEqual(["ledger-2"], [item["buildId"] for item in second["items"]])
        replayed_second = boundary.query("change-builds", "change-ledger-omega", self.request(cursor=first_token))
        self.assertEqual(second, replayed_second)
        third = boundary.query("change-builds", "change-ledger-omega", self.request(cursor=second_token))
        self.assertEqual("AVAILABLE", third["status"]["state"])
        self.assertEqual(["ledger-3"], [item["buildId"] for item in third["items"]])
        self.assertNotIn("nextCursor", third["page"])

    def test_exact_retained_session_byte_budget_admits_only_the_complete_session(self):
        resource_id = "change-metrics-river"
        fixture = PagedReader({resource_id: paged_items("metrics", (1, 47, 211))})
        binding = {
            "endpoint": "change-builds",
            "resourceId": resource_id,
            "selection": fixture.selection(),
            "filter": (),
            "sort": "id:asc",
            "pageSize": 1,
            "scope": "host-local-scope-a",
        }
        result = fixture.builds_for_change(resource_id)
        retained = {"binding": binding, "result": result, "expiresAt": 1010.0}
        exact_bytes = len(json.dumps(retained, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8"))
        admitted = HistoryHttpBoundary(fixture, self.scope, clock=self.clock, max_retained_cursors=1, max_retained_bytes=exact_bytes)
        self.assertEqual("TRUNCATED", admitted.query("change-builds", resource_id, self.request())["status"]["state"])
        rejected = HistoryHttpBoundary(fixture, self.scope, clock=self.clock, max_retained_cursors=1, max_retained_bytes=exact_bytes - 1)
        failure = rejected.query("change-builds", resource_id, self.request())
        self.assertEqual("CURSOR_CAPACITY_EXCEEDED", failure["status"]["reasons"][0])
        self.assertEqual([], failure["items"])

    def test_full_capacity_sessions_resume_concurrently_without_eviction(self):
        import threading

        resources = {
            "change-audit-cedar": paged_items("audit", (2, 17, 71)),
            "change-billing-onyx": paged_items("billing", (5, 29, 83)),
            "change-search-quartz": paged_items("search", (11, 37, 97)),
            "change-extra-topaz": paged_items("extra", (13, 41, 101)),
        }
        boundary = HistoryHttpBoundary(PagedReader(resources), self.scope, clock=self.clock, max_retained_cursors=3, max_retained_bytes=100_000)
        admitted = {
            resource_id: boundary.query("change-builds", resource_id, self.request())
            for resource_id in tuple(resources)[:3]
        }
        self.assertTrue(all(response["status"]["state"] == "TRUNCATED" for response in admitted.values()))
        resumed = {}
        barrier = threading.Barrier(3)

        def resume(resource_id, token):
            barrier.wait()
            resumed[resource_id] = boundary.query("change-builds", resource_id, self.request(cursor=token))

        threads = [threading.Thread(target=resume, args=(resource_id, response["page"]["nextCursor"])) for resource_id, response in admitted.items()]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertEqual(set(tuple(resources)[:3]), set(resumed))
        self.assertTrue(all(response["status"]["state"] == "TRUNCATED" and "nextCursor" in response["page"] for response in resumed.values()))
        refused = boundary.query("change-builds", "change-extra-topaz", self.request())
        self.assertEqual("CURSOR_CAPACITY_EXCEEDED", refused["status"]["reasons"][0])
        for resource_id, response in admitted.items():
            replayed = boundary.query("change-builds", resource_id, self.request(cursor=response["page"]["nextCursor"]))
            self.assertEqual(resumed[resource_id], replayed)

    def test_cursor_is_opaque_and_bound_to_every_query_dimension(self):
        first = self.boundary.query("change-builds", "change-commit-only", self.request())
        self.assertEqual("TRUNCATED", first["status"]["state"])
        token = first["page"]["nextCursor"]
        self.assertNotIn("build-jar", token); self.assertNotIn("tenant", token); self.assertNotIn("host-local", token)
        again = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=token))
        self.assertEqual(["build-jar-b"], [item["buildId"] for item in again["items"]])
        for changed in ({"pageSize": 2}, {"filter": {"kind": "jar"}}, {"sort": "other"}, {"selection": {}}, {"authorizationContextRef": "caller-ref"}):
            attempted = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=token, **changed))
            self.assertEqual([], attempted["items"])
            self.assertIn(attempted["status"]["reasons"][0], {"CURSOR_SCOPE_MISMATCH", "INVALID_HISTORY_QUERY", "AUTHORIZATION_RESTRICTED"})
        endpoint = self.boundary.query("build-analyses", "build-jar-a", self.request(cursor=token))
        self.assertEqual("CURSOR_SCOPE_MISMATCH", endpoint["status"]["reasons"][0])

    def test_cursor_token_requires_bounded_canonical_ascii_components(self):
        first = self.boundary.query("change-builds", "change-commit-only", self.request())
        token = first["page"]["nextCursor"]
        session_id, offset, tag = token.split(".")
        self.assertEqual("1", offset)
        malformed = (
            f"é{session_id[1:]}.{offset}.{tag}",
            f"{session_id}.².{tag}",
            f"{session_id}.١.{tag}",
            f"{session_id}.0{offset}.{tag}",
            f"{session_id}A.{offset}.{tag}",
            f"{session_id}.{'1' * 21}.{tag}",
            f"{session_id}.{offset}.{tag.upper()}",
            f"{session_id}.-1.{tag}",
            f"{session_id}.1e3.{tag}",
            f"{session_id}.{offset}.{tag}.extra",
            token * 20,
        )
        for altered in malformed:
            with self.subTest(cursor=altered):
                rejected = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=altered))
                self.assertEqual("UNRESOLVED", rejected["status"]["state"])
                self.assertEqual([], rejected["items"])
                replayed = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=token))
                self.assertEqual(["build-jar-b"], [item["buildId"] for item in replayed["items"]])

    def test_expired_cursor_and_deep_link_fail_without_fallback_or_secret(self):
        token = self.boundary.query("change-builds", "change-commit-only", self.request())["page"]["nextCursor"]
        self.clock.value += 11
        expired = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=token))
        self.assertEqual("CURSOR_EXPIRED", expired["status"]["reasons"][0]); self.assertEqual([], expired["items"])
        bad_link = self.boundary.safe_deep_link("change-builds", "change-commit-only", {})
        self.assertEqual("INVALID_DEEP_LINK", bad_link["status"]["reasons"][0])
        unsafe_link = self.boundary.safe_deep_link("change-builds", "../private?token=secret", reader().selection())
        self.assertEqual("INVALID_DEEP_LINK", unsafe_link["status"]["reasons"][0])
        good_link = self.boundary.safe_deep_link("change-builds", "change-commit-only", reader().selection())
        self.assertEqual("/history/change-builds/change-commit-only", good_link["deepLink"])
        self.assertNotIn("host-local", good_link["deepLink"])

    def test_expiry_cleanup_releases_count_and_bytes_without_falling_back(self):
        limited = HistoryHttpBoundary(reader(), self.scope, clock=self.clock, cursor_ttl_seconds=10, max_retained_cursors=2, max_retained_bytes=100_000)
        tokens = [limited.query("change-builds", "change-commit-only", self.request())["page"]["nextCursor"] for _ in range(2)]
        refused = limited.query("change-builds", "change-commit-only", self.request())
        self.assertEqual("CURSOR_CAPACITY_EXCEEDED", refused["status"]["reasons"][0])
        self.assertEqual([], refused["items"])
        self.clock.value += 11
        replacement = limited.query("change-builds", "change-commit-only", self.request())
        self.assertEqual("TRUNCATED", replacement["status"]["state"])
        expired = limited.query("change-builds", "change-commit-only", self.request(cursor=tokens[0]))
        self.assertEqual("CURSOR_EXPIRED", expired["status"]["reasons"][0])
        self.assertEqual([], expired["items"])

    def test_byte_budget_and_invalid_retention_configuration_fail_explicitly(self):
        too_small = HistoryHttpBoundary(reader(), self.scope, clock=self.clock, max_retained_bytes=1)
        rejected = too_small.query("change-builds", "change-commit-only", self.request())
        self.assertEqual("CURSOR_CAPACITY_EXCEEDED", rejected["status"]["reasons"][0])
        self.assertEqual([], rejected["items"])
        for invalid in (0, -1, True, "128"):
            with self.assertRaisesRegex(ValueError, "INVALID_CURSOR_RETENTION"):
                HistoryHttpBoundary(reader(), self.scope, clock=self.clock, max_retained_cursors=invalid)

    def test_retention_limits_are_atomic_for_concurrent_first_page_requests(self):
        import threading
        limited = HistoryHttpBoundary(reader(), self.scope, clock=self.clock, max_retained_cursors=3, max_retained_bytes=100_000)
        responses = []
        barrier = threading.Barrier(8)
        def issue():
            barrier.wait()
            responses.append(limited.query("change-builds", "change-commit-only", self.request()))
        threads = [threading.Thread(target=issue) for _ in range(8)]
        for thread in threads: thread.start()
        for thread in threads: thread.join()
        self.assertEqual(3, sum(response["status"]["state"] == "TRUNCATED" for response in responses))
        self.assertEqual(5, sum(response["status"]["reasons"] == ["CURSOR_CAPACITY_EXCEEDED"] for response in responses))

    def test_deep_link_requires_host_scope_and_exact_available_reader_resource(self):
        scope_less = HistoryHttpBoundary(reader(), None, clock=self.clock)
        no_scope = scope_less.safe_deep_link("trace", "trace-good", reader().selection())
        self.assertEqual("HOST_SCOPE_REQUIRED", no_scope["status"]["reasons"][0])
        self.assertNotIn("deepLink", no_scope)
        wrong_tenant = HistoryHttpBoundary(reader(), HostLocalScope("tenant-other", "host-local-scope-b"), clock=self.clock)
        restricted = wrong_tenant.safe_deep_link("trace", "trace-good", reader().selection())
        self.assertEqual("AUTHORIZATION_RESTRICTED", restricted["status"]["reasons"][0])
        self.assertNotIn("trace-good", str(restricted)); self.assertNotIn("deepLink", restricted)
        wrong_kind = self.boundary.safe_deep_link("change-builds", "build-jar-a", reader().selection())
        self.assertEqual("MISSING", wrong_kind["status"]["state"])
        missing = self.boundary.safe_deep_link("trace", "not-present", reader().selection())
        self.assertEqual("MISSING", missing["status"]["state"])
        unresolved = self.boundary.safe_deep_link("trace", "trace-wrong-parent", reader().selection())
        self.assertEqual("UNRESOLVED", unresolved["status"]["state"])
        self.assertNotIn("deepLink", unresolved)

    def test_cursor_pages_are_isolated_from_nested_response_mutations(self):
        first = self.boundary.query("change-builds", "change-commit-only", self.request())
        token = first["page"]["nextCursor"]
        first["selection"]["catalogSnapshot"]["snapshotId"] = "poisoned-first-selection"
        first["items"][0]["artifacts"][0]["status"]["reasons"].append("poisoned-first-item")
        resumed = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=token))
        self.assertEqual("catalog-layout-a", resumed["selection"]["catalogSnapshot"]["snapshotId"])
        self.assertEqual([], resumed["items"][0]["artifacts"][0]["status"]["reasons"])
        resumed["selection"]["historySnapshot"]["snapshotId"] = "poisoned-resumed-selection"
        resumed["items"][0]["artifacts"][0]["status"]["reasons"].append("poisoned-resumed-item")
        replayed = self.boundary.query("change-builds", "change-commit-only", self.request(cursor=token))
        self.assertEqual("history-a", replayed["selection"]["historySnapshot"]["snapshotId"])
        self.assertEqual([], replayed["items"][0]["artifacts"][0]["status"]["reasons"])

    def test_nonempty_filter_is_rejected_instead_of_silently_ignored(self):
        rejected = self.boundary.query("trace", "trace-good", self.request(filter={"kind": "trace"}))
        self.assertEqual("INVALID_HISTORY_QUERY", rejected["status"]["reasons"][0])
        self.assertEqual([], rejected["items"])
        empty = self.boundary.query("trace", "trace-good", self.request(filter={}))
        self.assertEqual("AVAILABLE", empty["status"]["state"])

    def test_host_scope_is_required_and_caller_ref_never_grants_access(self):
        absent = HistoryHttpBoundary(reader(), None, clock=self.clock)
        self.assertEqual("HOST_SCOPE_REQUIRED", absent.query("change-builds", "change-commit-only", self.request(authorizationContextRef="invented"))["status"]["reasons"][0])
        refused = self.boundary.query("change-builds", "change-commit-only", self.request(authorizationContextRef="invented"))
        self.assertEqual("AUTHORIZATION_RESTRICTED", refused["status"]["reasons"][0])
        self.assertEqual([], refused["items"])
        unsafe_query = self.boundary.query("change-builds", "../private", self.request())
        self.assertEqual("INVALID_HISTORY_REQUEST", unsafe_query["status"]["reasons"][0])
        malformed_endpoint = self.boundary.query([], "change-commit-only", self.request())
        self.assertEqual("INVALID_HISTORY_REQUEST", malformed_endpoint["status"]["reasons"][0])
        malformed_link = self.boundary.safe_deep_link([], "trace-good", reader().selection())
        self.assertEqual("INVALID_DEEP_LINK", malformed_link["status"]["reasons"][0])

    def test_non_success_reader_states_remain_non_success_empty_results(self):
        result = self.boundary.query("build-analyses", "build-source-only", self.request())
        self.assertEqual([], result["items"])
        self.assertEqual("NOT_COLLECTED", result["status"]["state"])
        missing = self.boundary.query("build-analyses", "not-present", self.request())
        self.assertEqual("MISSING", missing["status"]["state"])


if __name__ == "__main__":
    unittest.main()
