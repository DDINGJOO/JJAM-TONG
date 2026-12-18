"""Small contract checks for the local exact-member federation wrapper."""
import json
import hashlib
from pathlib import Path
import subprocess
import unittest

from .federation import FederationWorkspace
from .live import LiveSourceWorkspace, publish_workspace
from jjamtong.platform.evidence.contracts import EvidenceTimeout, VersionMismatch
from jjamtong.tools.method_evidence.evidence import digest
from jjamtong.tools.module_sources import module_digest, project_frame, records

try:
    import psycopg
except ModuleNotFoundError:
    psycopg = None


class _Store:
    def __init__(self): self.queries = []
    def trace_matches_symbol(self, *_): return True
    def trace_matches_route(self, *_): return True
    def query_trace(self, tenant, source, ref, trace_id, max_spans=None):
        self.queries.append((tenant, source, ref, trace_id, max_spans))
        return {"status": "OBSERVED", "traceId": trace_id, "spans": [], "source": {"sourceId": source, "freshness": "CURRENT", "reasons": []}, "reasons": [], "observedParents": [], "observedSpanLinks": []}


class FederationWorkspaceTest(unittest.TestCase):
    def setUp(self):
        from .test_runtime import RuntimeWorkspaceTest
        self.fixture = RuntimeWorkspaceTest(); self.fixture.setUp()
        self.tmp, self.workspace, self.config = self.fixture.tmp, self.fixture.workspace, self.fixture.config
        self.store = _Store()
        # The live workspace is authoritative for the origin query.  Give that
        # fixture the recording store rather than relying on a member copy.
        self.workspace.store = self.store
        source = Path(self.tmp.name) / "origin-source.json"
        source.write_text(json.dumps(self.workspace.source_workspace.current.data))
        binding = json.loads(self.config.read_text())["bindings"][0]
        binding.pop("version")
        self.member = {"id": "origin", "sourceSnapshot": str(source), "runtimeBinding": binding}
        self.peer_fixture = None

    def tearDown(self):
        if self.peer_fixture:
            self.peer_fixture.tearDown()
        self.fixture.tearDown()

    def _valid_peer(self):
        """An independent repository with a different module/root layout."""
        from .test_runtime import RuntimeWorkspaceTest
        self.peer_fixture = RuntimeWorkspaceTest(); self.peer_fixture.setUp()
        self.peer_fixture.workspace.store = self.store
        fixture, root, roots = self.peer_fixture, self.peer_fixture.root, ["services/peer-api/java"]
        relocated = root / roots[0] / "sample/Board.java"
        relocated.parent.mkdir(parents=True); relocated.write_bytes(fixture.java.read_bytes()); fixture.java.unlink()
        subprocess.run(("git", "-C", str(root), "remote", "set-url", "origin", "https://example.invalid/peer.git"), check=True)
        subprocess.run(("git", "-C", str(root), "add", "-A"), check=True)
        subprocess.run(("git", "-C", str(root), "commit", "-qm", "peer-layout"), check=True)
        revision = subprocess.check_output(("git", "-C", str(root), "rev-parse", "HEAD"), text=True).strip()
        manifest = json.loads(fixture.manifest.read_text())
        manifest.update(repository="https://example.invalid/peer", revision=revision, module="peer-api", sourceRoots=roots, sourceFiles=records(root, roots))
        fixture.manifest.write_text(json.dumps(manifest))
        index = json.loads(fixture.index.read_text())
        index["buildIdentity"].update(repository=manifest["repository"], revision=revision, module="peer-api")
        index["methods"][0]["module"] = "peer-api"; index["input"]["sourceTreeSha256"] = module_digest(root, roots)
        index.pop("indexSha256"); index["indexSha256"] = digest(index)
        fixture.index.write_text(json.dumps(index))
        snapshot = fixture.workspace.source_workspace.current.data
        snapshot["service"].update(revision=revision, sourceSha256=project_frame(root, roots))
        snapshot["modules"][0]["id"] = "peer-api"
        snapshot["methods"][0].update(module="peer-api", path=roots[0] + "/sample/Board.java")
        snapshot["endpoints"][0]["module"] = "peer-api"
        snapshot["provenance"].update(repositoryFingerprintSha256=hashlib.sha256(b"https://example.invalid/peer.git").hexdigest(), sourceLayout={"schema": "jjamtong.source-layout.v1", "modules": [{"id": "peer-api", "sourceRoots": roots}]})
        source = Path(self.peer_fixture.tmp.name) / "peer-source.json"
        source.write_text(json.dumps(snapshot))
        binding = json.loads(self.peer_fixture.config.read_text())["bindings"][0]
        binding.update(repository=manifest["repository"], revision=revision, module="peer-api", sourceRoots=roots, sourceId="peer-source", ref={"runId": "run", "indexSha256": index["indexSha256"]})
        binding.pop("version")
        return {"id": "peer", "sourceSnapshot": str(source), "runtimeBinding": binding}

    def _workspace(self, members):
        path = Path(self.tmp.name) / "federation.json"
        path.write_text(json.dumps({"schema": "jjamtong.runtime-federation.v1", "environment": "local", "members": members}))
        return FederationWorkspace(self.workspace, path, self.store)

    def test_coverage_is_bound_to_expected_stream_without_fallback(self):
        workspace = self._workspace([self.member])
        path = Path(self.tmp.name) / "federation.json"
        data = json.loads(path.read_text())
        expected = {"id": "origin", "sourceId": "source", **self.member["runtimeBinding"]["ref"]}
        for changes, reason in (({"id": "unregistered"}, "SERVICE_NOT_REGISTERED"),
                                ({"runId": "later"}, "BUILD_NOT_REGISTERED"),
                                ({"indexSha256": "2" * 64}, "BUILD_NOT_REGISTERED"),
                                ({"sourceId": "other-source"}, "BUILD_NOT_REGISTERED")):
            data["expectedStreams"] = [{**expected, **changes}]
            path.write_text(json.dumps(data))
            workspace = FederationWorkspace(self.workspace, path, self.store)
            result = workspace.runtime_trace({"method_id": "handler", "trace_id": "b" * 32})["federation"]
            self.assertEqual(("PARTIAL", "UNKNOWN", [reason]),
                             (result["status"], result["outsideRegistry"], result["reasons"]))
            self.assertEqual(["origin"], [item["id"] for item in result["members"]])
        self.assertEqual(["source"] * 4, [query[1] for query in self.store.queries])
        for bad in (None, [{}], [expected, expected], [{**expected, "indexSha256": "not-a-digest"}]):
            path.write_text(json.dumps({**data, "expectedStreams": bad}))
            with self.assertRaises(ValueError):
                FederationWorkspace(self.workspace, path, self.store)

    def test_unregistered_peer_build_does_not_fall_back_to_the_registered_revision(self):
        peer = self._valid_peer()
        self._workspace([self.member, peer])
        path = Path(self.tmp.name) / "federation.json"
        data = json.loads(path.read_text())
        data["expectedStreams"] = [{"id": "peer", "sourceId": "peer-source",
                                    "runId": "other-run", "indexSha256": "7" * 64}]
        path.write_text(json.dumps(data))
        workspace = FederationWorkspace(self.workspace, path, self.store)
        params = {"method_id": "handler", "trace_id": "b" * 32}
        result = workspace.runtime_trace(params)["federation"]
        self.assertEqual(["BUILD_NOT_REGISTERED"], result["reasons"])
        self.assertEqual(["origin"], [item["id"] for item in result["members"]])
        self.assertEqual(["source"], [query[1] for query in self.store.queries])
        limited = workspace.runtime_trace(params, readable_peers=frozenset())["federation"]
        self.assertEqual(["PEER_ACCESS_DENIED"], limited["reasons"])

    def test_cross_service_parent_and_foreign_link_are_independent(self):
        peer = self._valid_peer()
        original = self.store.query_trace
        def observed(tenant, source, ref, trace_id, max_spans=None):
            trace = original(tenant, source, ref, trace_id, max_spans)
            if source == "peer-source":
                trace["spans"] = [{"spanId": "1" * 16}]
            else:
                trace["spans"] = [{"spanId": "2" * 16}]
                trace["observedParents"] = [{"relation": "observed-span-parent",
                                             "parentSpanId": "1" * 16, "childSpanId": "2" * 16}]
                trace["observedSpanLinks"] = [{"relation": "observed-span-link", "sourceSpanId": "2" * 16,
                                               "link": {"traceId": "c" * 32, "spanId": "1" * 16}}]
            return trace
        self.store.query_trace = observed
        params = {"method_id": "handler", "trace_id": "b" * 32}
        workspace = self._workspace([self.member, peer])
        result = workspace.runtime_trace(params)["federation"]
        self.assertEqual(["SPAN_LINK_TARGET_UNKNOWN"], result["reasons"])
        self.assertEqual("observed-span-parent", result["observedParents"][0]["observedParents"][0]["relation"])
        self.assertEqual("observed-span-link", result["observedSpanLinks"][0]["observedSpanLinks"][0]["relation"])
        missing = self._workspace([self.member]).runtime_trace(params)["federation"]
        self.assertEqual(["PARENT_TARGET_UNKNOWN", "SPAN_LINK_TARGET_UNKNOWN"], missing["reasons"])
        self.assertEqual({"b" * 32}, {item[3] for item in self.store.queries})

    def test_peer_permission_error_does_not_disclose_identity_or_grant_navigation(self):
        workspace = self._workspace([self.member, self._valid_peer()])
        original = self.store.query_trace
        def denied(tenant, source, ref, trace_id, max_spans=None):
            if source == "peer-source":
                raise PermissionError("private peer-source")
            return original(tenant, source, ref, trace_id, max_spans)
        self.store.query_trace = denied
        params = {"method_id": "handler", "trace_id": "b" * 32}
        result = workspace.runtime_trace(params)["federation"]
        self.assertEqual(("PARTIAL", ["PEER_ACCESS_DENIED"]), (result["status"], result["reasons"]))
        self.assertNotIn("peer", json.dumps(result))
        denied_params = dict(params, target_method_id="handler", target_member_id="peer")
        hidden = workspace.federated_graph(denied_params)
        self.assertEqual(hidden, workspace.federated_graph(dict(denied_params, target_member_id="absent")))
        self.assertNotIn("graph", hidden)

    def test_selected_origin_is_revalidated_before_navigation(self):
        workspace = self._workspace([self.member])
        result = workspace.federated_runtime_trace({"member_id": "origin", "method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("OBSERVED", result["federation"]["status"])
        self.assertEqual(1, len(self.store.queries)); self.assertEqual(100, self.store.queries[0][-1])
        # Legacy member_id is only an assertion; it cannot retarget the live origin.
        self.assertEqual("UNRESOLVED", workspace.federated_runtime_trace(
            {"member_id": "missing", "method_id": "handler", "trace_id": "b" * 32})["federation"]["status"])

    def test_invalid_peer_is_partial_and_never_queried(self):
        peer = json.loads(json.dumps(self.member)); peer["id"] = "peer"
        peer["runtimeBinding"]["sourceId"] = "peer-source"
        peer["runtimeBinding"]["ref"]["runId"] = "peer-run"
        result = self._workspace([self.member, peer]).federated_runtime_trace(
            {"member_id": "origin", "method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("PARTIAL", result["federation"]["status"])
        self.assertEqual("MISMATCH", result["federation"]["members"][1]["status"])
        self.assertEqual(["source"], [item[1] for item in self.store.queries])

    def test_unmatched_live_origin_does_not_query_peers(self):
        peer = self._valid_peer()
        result = self._workspace([peer]).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("UNRESOLVED", result["federation"]["status"])
        self.assertEqual(["source"], [item[1] for item in self.store.queries])

    def test_foreign_runtime_scope_cannot_match_or_query_a_peer(self):
        peer = self._valid_peer()
        verified, _ = self.workspace._verify("current")
        origin = {"buildIdentity": verified["identity"], "ref": {"runId": verified["ref"].run_id, "indexSha256": verified["ref"].index_sha256}, "runtimeScope": {"tenant": "foreign", "sourceId": "source"}, "trace": {"status": "OBSERVED", "spans": []}}
        class ForeignOrigin:
            def runtime_trace_bounded(self, params): return origin
        workspace = self._workspace([self.member, peer]); workspace.workspace = ForeignOrigin()
        result = workspace.runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("UNRESOLVED", result["federation"]["status"])
        self.assertEqual([], self.store.queries)

    def test_recoverable_peer_store_failure_is_partial_and_origin_remains_available(self):
        peer = self._valid_peer()
        original = self.store.query_trace
        def failing(tenant, source, ref, trace_id, max_spans=None):
            if source == "peer-source": raise EvidenceTimeout("time budget exceeded")
            return original(tenant, source, ref, trace_id, max_spans)
        self.store.query_trace = failing
        result = self._workspace([self.member, peer]).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("PARTIAL", result["federation"]["status"])
        self.assertEqual("OBSERVED", result["federation"]["members"][0]["status"])
        self.assertEqual("UNAVAILABLE", result["federation"]["members"][1]["status"])
        self.assertIn("PEER_TRACE_UNAVAILABLE", result["federation"]["members"][1]["reasons"])

    @unittest.skipUnless(psycopg, "optional PostgreSQL driver unavailable")
    def test_recoverable_peer_database_failure_is_partial(self):
        peer = self._valid_peer()
        original = self.store.query_trace
        def unavailable(tenant, source, ref, trace_id, max_spans=None):
            if source == "peer-source": raise psycopg.OperationalError("database unavailable")
            return original(tenant, source, ref, trace_id, max_spans)
        self.store.query_trace = unavailable
        result = self._workspace([self.member, peer]).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("PARTIAL", result["federation"]["status"])
        self.assertEqual("UNAVAILABLE", result["federation"]["members"][1]["status"])
        self.assertIn("PEER_TRACE_UNAVAILABLE", result["federation"]["members"][1]["reasons"])

    def test_unexpected_peer_failure_propagates(self):
        peer = self._valid_peer()
        original = self.store.query_trace
        def broken(tenant, source, ref, trace_id, max_spans=None):
            if source == "peer-source": raise RuntimeError("programming defect")
            return original(tenant, source, ref, trace_id, max_spans)
        self.store.query_trace = broken
        with self.assertRaisesRegex(RuntimeError, "programming defect"):
            self._workspace([self.member, peer]).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})

    @unittest.skipIf(psycopg is None, "PostgreSQL driver not installed")
    def test_peer_database_programming_error_is_not_availability(self):
        peer = self._valid_peer()
        original = self.store.query_trace
        def broken(tenant, source, ref, trace_id, max_spans=None):
            if source == "peer-source": raise psycopg.ProgrammingError("invalid store contract")
            return original(tenant, source, ref, trace_id, max_spans)
        self.store.query_trace = broken
        with self.assertRaisesRegex(psycopg.ProgrammingError, "invalid store contract"):
            self._workspace([self.member, peer]).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})

    def test_live_origin_internal_attribute_error_propagates(self):
        class BrokenOrigin:
            def runtime_trace_bounded(self, _params):
                raise AttributeError("primary contract defect")
        workspace = self._workspace([self.member]); workspace.workspace = BrokenOrigin()
        with self.assertRaisesRegex(AttributeError, "primary contract defect"):
            workspace.runtime_trace({"method_id": "handler", "trace_id": "b" * 32})

    def test_navigation_requires_observed_target_method_and_uses_source_id(self):
        peer = self._valid_peer()
        original = self.store.query_trace
        def traced(tenant, source, ref, trace_id, max_spans=None):
            result = original(tenant, source, ref, trace_id, max_spans)
            if source == "peer-source": result["spans"] = [{"class": "sample.Board", "method": "create"}]
            return result
        self.store.query_trace = traced
        workspace = self._workspace([self.member, peer])
        params = {"method_id": "handler", "trace_id": "b" * 32, "target_member_id": "peer", "target_method_id": "handler"}
        detail = workspace.federated_method(params)
        self.assertEqual("handler", detail["method"]["method"]["id"])
        self.assertEqual("handler", workspace.federated_graph(params)["graph"]["rootId"])
        params["target_method_id"] = "not-observed"
        self.assertEqual("UNRESOLVED", workspace.federated_graph(params)["availability"])

    def test_overloaded_trace_symbol_is_not_navigable_and_keeps_candidates(self):
        source_data = json.loads(Path(self.member["sourceSnapshot"]).read_text())
        source_data["methods"].append({**source_data["methods"][0], "id": "handler-overload", "signature": "(String)"})
        source = Path(self.tmp.name) / "origin-overload.json"; source.write_text(json.dumps(source_data))
        member = {**self.member, "sourceSnapshot": str(source)}
        original = self.store.query_trace
        def traced(tenant, source_id, ref, trace_id, max_spans=None):
            result = original(tenant, source_id, ref, trace_id, max_spans)
            result["spans"] = [{"class": "sample.Board", "method": "create"}]
            return result
        self.store.query_trace = traced
        workspace = self._workspace([member])
        result = workspace.runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        entry = result["federation"]["members"][0]
        self.assertEqual([], entry["sourceMethods"])
        unresolved = entry["unresolvedSourceMethods"][0]
        self.assertEqual("OVERLOAD_SIGNATURE_UNAVAILABLE", unresolved["reason"])
        self.assertEqual({"handler", "handler-overload"}, {item["methodId"] for item in unresolved["candidateLocators"]})
        navigation = workspace.federated_method({"method_id": "handler", "trace_id": "b" * 32, "target_member_id": "origin", "target_method_id": "handler"})
        self.assertEqual("UNRESOLVED", navigation["availability"])

    def test_live_dynamic_bounded_invocation_and_stale_publication(self):
        pointer = Path(self.tmp.name) / "workspace.json"
        publish_workspace(pointer, generation="one", current=Path(self.tmp.name) / "snapshot.json", runtime=self.config)
        # LiveSourceWorkspace dispatches dynamic methods with one params object.
        live = LiveSourceWorkspace(pointer, self.store)
        config = Path(self.tmp.name) / "live-federation.json"
        config.write_text(json.dumps({"schema": "jjamtong.runtime-federation.v1", "environment": "local", "members": [self.member]}))
        result = FederationWorkspace(live, config, self.store).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("OBSERVED", result["federation"]["status"])
        self.assertEqual(100, self.store.queries[-1][-1])
        publish_workspace(pointer, generation="two", current=Path(self.tmp.name) / "snapshot.json", runtime=self.config)
        with self.assertRaises(VersionMismatch):
            FederationWorkspace(live, config, self.store).runtime_trace({"method_id": "handler", "trace_id": "b" * 32, "workspace_generation": "one"})
        pointer.write_text('{"incomplete":')
        stale = FederationWorkspace(live, config, self.store).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("STALE", stale["workspaceStatus"]["status"])

    def test_invalid_identifier_types_are_value_errors(self):
        self.assertFalse(self._workspace([self.member])._identifier(None))
        path = Path(self.tmp.name) / "invalid-federation.json"
        path.write_text(json.dumps({"schema": "jjamtong.runtime-federation.v1", "environment": None, "members": []}))
        with self.assertRaises(ValueError): FederationWorkspace(self.workspace, path, self.store)

    def test_total_cap_reserves_origin_when_config_lists_it_last(self):
        members = []
        for number in range(4):
            peer = json.loads(json.dumps(self.member)); peer["id"] = "peer%s" % number
            peer["runtimeBinding"]["sourceId"] = "peer%s" % number
            members.append(peer)
        members.append(self.member)
        original = self.store.query_trace
        def spans(tenant, source, ref, trace_id, max_spans=None):
            result = original(tenant, source, ref, trace_id, max_spans)
            result["spans"] = [{}] * (max_spans or 100)
            return result
        self.store.query_trace = spans
        result = self._workspace(members).runtime_trace({"method_id": "handler", "trace_id": "b" * 32})
        self.assertEqual("origin", result["federation"]["members"][-1]["id"])
        self.assertEqual(4, len(self.store.queries))  # origin + only three peers
        self.assertEqual(400, sum(len(item.get("trace", {}).get("spans", [])) for item in result["federation"]["members"]))

    def test_duplicate_stream_and_foreign_tenant_reject_at_startup(self):
        duplicate = json.loads(json.dumps(self.member)); duplicate["id"] = "other"
        with self.assertRaisesRegex(ValueError, "Duplicate federation stream"):
            self._workspace([self.member, duplicate])
        foreign = json.loads(json.dumps(self.member)); foreign["id"] = "other"; foreign["runtimeBinding"]["tenant"] = "foreign"
        with self.assertRaisesRegex(ValueError, "share a tenant"):
            self._workspace([self.member, foreign])
        self.assertEqual([], self.store.queries)


if __name__ == "__main__": unittest.main()
