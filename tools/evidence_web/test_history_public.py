"""Independent loopback consumers of the pinned public history profile."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import threading
import unittest

from . import test_history_transport as wire
from .history_transport import HistoryTransportError, HistoryRouteAdapter, load_history_transport
from .server import WorkspaceServer

ORIGIN = {"origin": "local-collector", "observedAt": None, "recordedAt": "2026-01-02T00:00:00Z",
          "knownAt": "2026-01-02T01:00:00Z", "effectiveFrom": None, "effectiveTo": None,
          "reasons": ["OBSERVED_AT_UNKNOWN", "EFFECTIVE_TIME_UNKNOWN"], "version": "v3.1"}
OK = {"state": "AVAILABLE", "reasons": []}


def manifest_at(root, mutate=None):
    path, manifest = wire.HistoryTransportTest()._manifest(root)
    manifest["profile"] = "jjamtong.history-public-record.v1"
    files = {k: root / r["path"] for k, r in manifest["snapshots"].items()}
    values = {k: json.loads(f.read_bytes()) for k, f in files.items()}
    catalog, history, analysis = (values[k] for k in ("catalog", "history", "analysis"))
    for row in (*catalog["services"], *catalog["repositories"], *catalog["links"]):
        row["provenance"]["origin"] = "local-declaration"
    link = catalog["links"][0]["serviceRepositoryLinkId"]
    for change in history["changes"]:
        change.update(serviceRepositoryLinkId=link, commitSha="e" * 40)
        if change["kind"] == "PR":
            change.update(integration={"strategy": "SQUASH", "headSha": "1" * 40, "baseSha": "2" * 40,
                                       "resultSha": "e" * 40})
    for build in history["builds"]:
        build["artifacts"][0].update(moduleId="orders", provenance=deepcopy(ORIGIN))
    for trace in history["traces"]:
        trace.update(traceLogRef="log-9")
    for item in analysis["analyses"]:
        item.update(buildGraphRef="graph-7", buildSbomRef=None, buildLogRef="log-8",
                    entries=[{"entryId": "entry-9", "moduleId": "orders", "apiId": "api-8",
                              "methodId": "method-4", "status": deepcopy(OK), "provenance": deepcopy(ORIGIN)}])
    analysis["analyses"].append(dict(deepcopy(analysis["analyses"][0]), analysisRunId="analysis-z",
                                     indexSha256="1" * 64))
    for rows in (history["changes"], history["builds"], history["traces"], analysis["analyses"]):
        for row in rows:
            row["provenance"] = deepcopy(ORIGIN)
    if mutate:
        mutate(catalog, history, analysis)
    for k, f in files.items():
        raw = json.dumps(values[k]).encode()
        f.write_bytes(raw)
        manifest["snapshots"][k]["sha256"] = hashlib.sha256(raw).hexdigest()
    path.write_text(json.dumps(manifest))
    return path, manifest


@contextmanager
def listener(path, *, clock=None, browse=False):
    boundary = load_history_transport(path, **({"clock": clock} if clock else {}))
    assets = {}
    if browse:
        from .history_main import HISTORY_ASSETS
        assets = HISTORY_ASSETS
    hook = HistoryRouteAdapter(boundary, browse=True) if browse else HistoryRouteAdapter(boundary)
    with WorkspaceServer(None, 0, assets=assets, routes={}, history_hook=hook) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class PublicRecordTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=Path(tempfile.gettempdir()).resolve())
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.wire = wire.HistoryTransportTest()

    def get(self, route, **extra):
        query = self.wire._query(self.manifest, **extra)
        code, body = self.wire._request(self.server, "/api/history/" + route + "?" + query)
        self.assertEqual(200, code, body)
        return body

    def test_public_projection_is_pinned_and_preserves_unknown_times_across_cursor_replay(self):
        path, self.manifest = manifest_at(self.root)
        original = (self.root / "nested/history.input").read_bytes()
        with listener(path) as self.server:
            page = self.get("changes/change-commit-only/builds", pageSize="1")
            first = page["items"][0]
            self.assertEqual("jjamtong.history-public-record.v1", first["schema"])
            self.assertEqual(ORIGIN, first["provenance"])
            self.assertEqual("orders", first["record"]["artifacts"][0]["record"]["moduleId"])
            self.assertEqual("build-jar-a", first["record"]["buildId"])
            token = page["page"]["nextCursor"]
            second = self.get("changes/change-commit-only/builds", pageSize="1", cursor=token)
            second["items"][0]["provenance"]["recordedAt"] = "changed"
            again = self.get("changes/change-commit-only/builds", pageSize="1", cursor=token)
            self.assertEqual("build-jar-b", again["items"][0]["record"]["buildId"])
            self.assertEqual(ORIGIN, again["items"][0]["provenance"])
            self.assertEqual("UNRESOLVED", self.get("builds/build-jar-a/analyses", pageSize="1", cursor=token)["status"]["state"])
            self.assertEqual("UNRESOLVED", self.get("traces/trace-wrong-parent")["status"]["state"])
            self.assertEqual("NOT_COLLECTED", self.get("builds/build-source-only/analyses")["status"]["state"])
            self.assertEqual("log-9", self.get("traces/trace-good")["items"][0]["record"]["traceLogRef"])
            items = self.get("builds/build-jar-a/analyses")["items"]
            self.assertEqual([("analysis-a", "d"*64), ("analysis-z", "1"*64)],
                             [(i["record"]["analysisRunId"], i["record"]["indexSha256"]) for i in items])
        self.assertEqual(original, (self.root / "nested/history.input").read_bytes())

    def test_reject_unsafe_or_inconsistent_metadata_before_start_without_reflection(self):
        canary = "/private/source?token=DO_NOT_REFLECT"
        cases = [
            lambda c,h,a: h["builds"][0].update(metadata={"debug": {"body": canary}}),
            lambda c,h,a: h["builds"][0]["provenance"].update(origin=canary),
            lambda c,h,a: h["changes"][0]["provenance"].update(version=canary),
            lambda c,h,a: h["traces"][0]["provenance"].update(reasons=[]),
            lambda c,h,a: h["traces"][0]["provenance"].update(knownAt="2026-02-29T12:01:00Z"),
            lambda c,h,a: a["analyses"][0]["provenance"].update(effectiveFrom="2026-01-03T00:00:00Z",
                                                                  effectiveTo="2026-01-02T00:00:00Z"),
            lambda c,h,a: a["analyses"][0]["entries"][0].update(debug=canary),
            lambda c,h,a: h["changes"][0]["integration"].update(resultSha="f" * 40),
            lambda c,h,a: a["analyses"][0].update(entries={}),
            lambda c,h,a: h["builds"][0]["artifacts"][0].update(moduleId=[]),
            lambda c,h,a: h["builds"][0].update(changeId="unrelated"),
            lambda c,h,a: a["analyses"][0].update(buildId="missing"),
        ]
        for k, mutate in enumerate(cases):
            with self.subTest(k=k):
                path, _ = manifest_at(self.root, mutate)
                with self.assertRaisesRegex(HistoryTransportError, "^UNSUPPORTED_HISTORY_PUBLIC_EXTENSION$"):
                    load_history_transport(path)
        result = self.wire._transport_subprocess(manifest_at(self.root, cases[0])[0])
        self.assertEqual((2, "", "UNSUPPORTED_HISTORY_PUBLIC_EXTENSION\n"),
                         (result.returncode, result.stdout, result.stderr))

    def test_restricted_records_win_before_projection(self):
        def hide(c,h,a):
            h["builds"][1]["artifacts"][0]["status"] = {"state":"AUTHORIZATION_RESTRICTED","reasons":["HIDDEN_CANARY"]}
        path, self.manifest = manifest_at(self.root, hide)
        with listener(path) as self.server:
            body = self.get("changes/change-commit-only/builds", pageSize="1")
            self.assertEqual([], body["items"])
            self.assertEqual("AUTHORIZATION_RESTRICTED", body["status"]["state"])
            for text in ("HIDDEN_CANARY", "local-collector", "artifact-b", "nextCursor"):
                self.assertNotIn(text, json.dumps(body))

    def test_proven_links_and_api_navigation_never_join_on_shared_name_or_commit(self):
        def moved(c,h,a):
            c["services"][0]["serviceId"] = "svc-moved"
            for link in c["links"]:
                if link["serviceId"] == "svc-checkout":
                    link["serviceId"] = "svc-moved"
            h["builds"][0]["artifacts"][0]["moduleId"] = "relocated"
            for item in a["analyses"]:
                if item["buildId"] == "build-jar-a":
                    item["entries"][0]["moduleId"] = "relocated"
        path, self.manifest = manifest_at(self.root, moved)
        with listener(path) as self.server:
            self.assertEqual(2, len(self.get("services")["items"]))
            self.assertEqual([], self.get("services/svc-warehouse/changes")["items"])
            changes = self.get("services/svc-moved/changes")["items"]
            self.assertEqual(["COMMIT", "PR"], [i["record"]["kind"] for i in changes])
            self.assertEqual("SQUASH", changes[1]["record"]["integration"]["strategy"])
            self.assertNotIn("integration", changes[0]["record"])
            entries = self.get("analyses/analysis-a/entries")["items"]
            self.assertEqual("relocated", entries[0]["record"]["moduleId"])
            self.assertEqual("method-4", entries[0]["record"]["methodId"])
            self.assertEqual("INVALID_HISTORY_QUERY", self.get("services", **{"historySnapshot.digestSha256":"0"*64})["status"]["reasons"][0])

    def test_unknown_versions_never_promote_to_available_and_catalog_body_is_private(self):
        def unknown(c, h, a):
            c["services"][0]["displayName"] = "/private/body"
            for r in (h["changes"][0], h["builds"][0], h["builds"][0]["artifacts"][0],
                      h["builds"][1]["artifacts"][0], a["analyses"][0]):
                r["provenance"]["version"] = None
                r["provenance"]["reasons"].append("VERSION_UNKNOWN")
        path, self.manifest = manifest_at(self.root, unknown)
        with listener(path) as self.server:
            self.assertNotIn("/private/body", json.dumps(self.get("services")))
            change = self.get("services/svc-checkout/changes")["items"][-1]
            self.assertEqual("UNRESOLVED", change["status"]["state"])
            builds = self.get("changes/change-commit-only/builds")["items"]
            for build in builds:
                self.assertEqual("UNRESOLVED", build["status"]["state"])
                self.assertEqual("UNRESOLVED", build["record"]["artifacts"][0]["status"]["state"])
            self.assertEqual("UNRESOLVED", self.get("builds/build-jar-a/analyses")["status"]["state"])

    def test_link_restriction_precedes_missing_change_status(self):
        def hide(c, h, a):
            c["links"][0]["status"] = {"state":"AUTHORIZATION_RESTRICTED", "reasons":["PRIVATE_LINK"]}
            h["changes"][1]["status"] = {"state":"MISSING", "reasons":["PRIVATE_CHANGE"]}
        path, self.manifest = manifest_at(self.root, hide)
        with listener(path) as self.server:
            page = self.get("changes/change-commit-only/builds")
            self.assertEqual("AUTHORIZATION_RESTRICTED", page["status"]["state"])
            self.assertNotIn("PRIVATE", json.dumps(page))

    def test_unknown_collection_resource_has_no_success_link_or_page(self):
        path, _ = manifest_at(self.root)
        boundary = load_history_transport(path)
        selection = boundary.browser_context()["selection"]
        request = {"selection": selection, "authorizationContextRef": "host-local-scope-a"}
        result = boundary.safe_deep_link("services", "nonexistent", selection)
        self.assertNotIn("deepLink", result)
        self.assertEqual("UNRESOLVED", result["status"]["state"])
        self.assertEqual("UNRESOLVED", boundary.query("services", "wrong", request)["status"]["state"])

    def test_browse_is_explicit_and_legacy_transport_remains_closed(self):
        path, _ = manifest_at(self.root)
        with listener(path) as server:
            self.assertEqual(404, self.wire._request(server, "/api/history/context")[0])
        with listener(path, browse=True) as server:
            code, body = self.wire._request(server, "/api/history/context")
            self.assertEqual(200, code)
            self.assertRegex(body["pin"], "^[0-9a-f]{64}$")
            self.assertEqual({"pin", "profile", "selection", "authorizationContextRef"}, set(body))
        legacy, _ = self.wire._manifest(self.root)
        with listener(legacy) as server:
            self.assertEqual(404, self.wire._request(server, "/api/history/services")[0])
