"""Terminal verification of static service links from the real offline Java collector."""

from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from experiments.static_service_links.prepare import (
    CLI, ROOT, environment, git, invoke, publish, record_budget_failure, runtime, sha,
)
from jjamtong.tools.service_analysis.collect import CollectionBudgets, provenance_sha256
from jjamtong.tools.service_analysis.workspace import SourceWorkspace


class StaticServiceLinksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = TemporaryDirectory(prefix="test-static-service-links-", dir=os.environ["TMPDIR"])
        cls.addClassCleanup(temporary.cleanup)
        cls.directory = Path(temporary.name).resolve()
        cls.tools = runtime(cls.directory)
        cls.flat = publish(cls.directory / "flat", cls.tools, nested=False)
        cls.nested = publish(cls.directory / "nested", cls.tools, nested=True)
        cls.gaps = publish(cls.directory / "gaps", cls.tools, nested=True, with_gaps=True)
        cls.conditional = publish(cls.directory / "conditional", cls.tools, nested=True, route_case="conditional")
        cls.aliases = publish(cls.directory / "aliases", cls.tools, nested=True, route_case="aliases")

    def run_cli(self, path, approval, service=None, **kwargs):
        result = invoke(path, approval, service or next(iter(approval["moduleServices"].values())), **kwargs)
        self.assertEqual(result.stderr, "")
        for private in (str(self.directory), "example.invalid", "SYNTHETIC_PRIVATE"):
            self.assertNotIn(private, result.stdout)
        data = json.loads(result.stdout)
        self.assertEqual(data["observation"], "NOT_COLLECTED")
        return result.returncode, data

    def assert_denied(self, response, status, reason):
        self.assertEqual(response, (2, {"status": status, "reason": reason, "observation": "NOT_COLLECTED"}))

    def write_pinned_publication(self, name, publication, approval):
        path = self.directory / (name + ".json")
        raw = json.dumps(publication).encode()
        path.write_bytes(raw)
        return path, dict(approval, snapshotSha256=sha(raw),
                          readScope=dict(approval["readScope"], sourceFile=str(path)))

    def assert_provenance(self, data, approval, path):
        self.assertEqual(data["schema"], "jjamtong.service-source.v1")
        self.assertEqual(data["tenantId"], approval["tenantId"])
        self.assertEqual(data["revision"], approval["revision"])
        self.assertEqual(data["snapshotSha256"], sha(path.read_bytes()))
        self.assertEqual(data["revisionManifestSha256"], approval["revisionManifestSha256"])
        self.assertEqual(data["repositoryFingerprintSha256"], sha(approval["sourceRef"].encode()))
        self.assertEqual(data["moduleServicesSha256"], provenance_sha256(approval["moduleServices"]))
        publication = json.loads(path.read_bytes())
        original = publication["provenance"]
        self.assertEqual(data["revisionManifestSha256"], original["inputCapture"]["manifestSha256"])
        self.assertEqual(data["capturedAt"], publication["service"]["capturedAt"])
        self.assertEqual(data["parser"], "JavaParser 3.28.2")
        self.assertRegex(data["javaVersion"], r"^21(?:[.+-]|$)")
        self.assertEqual(data["analyzerImplementationSha256"],
                         sha((ROOT / "jjamtong/tools/service_analysis/SourceIndex.java").read_bytes()))
        self.assertEqual(data["launcherImplementationSha256"],
                         sha((ROOT / "jjamtong/tools/service_analysis/collect.py").read_bytes()))
        for field in ("sourceLayoutFingerprintSha256", "collectionPolicyFingerprintSha256",
                      "comparisonProvenanceFingerprintSha256", "collectionBudgets"):
            self.assertEqual(data[field], original[field])

    def test_two_layouts_use_exact_produced_method_pairs_and_drop_intraservice_calls(self):
        layouts = []
        for path, approval in (self.flat, self.nested):
            with self.subTest(revision=approval["revision"]):
                publication = json.loads(path.read_bytes())
                layouts.append(publication["provenance"]["sourceLayout"])
                methods = {row["name"]: row for row in publication["methods"]}
                pairs = [(methods["start"], methods["hit"]), (methods["hit"], methods["accept"])]
                expected = []
                for caller, callee in pairs:
                    source, target = caller["module"], callee["module"]
                    expected.append({"sourceServiceId": approval["moduleServices"][source],
                                     "targetServiceId": approval["moduleServices"][target],
                                     "sourceModuleId": source, "targetModuleId": target,
                                     "sourceMethodId": caller["id"], "targetMethodId": callee["id"],
                                     "kind": "STATIC_CANDIDATE"})
                raw_connectors = [(row["source"], row["target"]) for row in publication["edges"]]
                self.assertEqual(raw_connectors.count((methods["start"]["id"], methods["hit"]["id"])), 2)
                self.assertIn((methods["start"]["id"], methods["inside"]["id"]), raw_connectors)
                for service in set(approval["moduleServices"].values()):
                    code, result = self.run_cli(path, approval, service)
                    self.assertEqual((code, result["status"]), (0, "AVAILABLE"), result)
                    self.assertEqual(result["reasons"], [])
                    self.assertEqual(result["selectedServiceId"], service)
                    self.assertCountEqual(result["edges"], expected)
                    self.assert_provenance(result["provenance"], approval, path)
        self.assertNotEqual(layouts[0], layouts[1])
        self.assertTrue(any(len(row["sourceRoots"]) > 1 for row in layouts[1]["modules"]))
        self.assertIn(":release-入口", {root for row in layouts[1]["modules"] for root in row["sourceRoots"]})

    def test_condition_specific_handlers_on_same_route_keep_their_call_edges(self):
        path, approval = self.conditional
        publication = json.loads(path.read_bytes())
        methods = {row["id"]: row["name"] for row in publication["methods"]}
        first, second = publication["endpoints"]
        for field in ("module", "httpMethod", "path", "controller"):
            self.assertEqual(first[field], second[field])
        self.assertCountEqual([methods[row["handlerId"]] for row in (first, second)], ["brief", "detailed"])
        self.assertEqual(len(publication["edges"]), 7)

        code, result = self.run_cli(path, approval, "ledger")
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual(result["reasons"], [
            {"source": "SOURCE_COLLECTION", "code": "ROUTE_CONDITIONS_UNSUPPORTED"},
            {"source": "SOURCE_COLLECTION", "code": "ROUTE_CONFLICT_UNRESOLVED"},
        ])
        handlers = {first["handlerId"], second["handlerId"]}
        self.assertCountEqual(
            [(methods[row["sourceMethodId"]], methods[row["targetMethodId"]],
              row["sourceServiceId"], row["targetServiceId"], row["kind"])
             for row in result["edges"] if row["sourceMethodId"] in handlers],
            [(name, "hit", "relay", "ledger", "STATIC_CANDIDATE") for name in ("brief", "detailed")],
        )
        self.assert_provenance(result["provenance"], approval, path)

    def test_route_conflict_keeps_the_same_graph_when_unrelated_conditions_change(self):
        path, approval = publish(self.directory / "unconditional", self.tools, nested=False,
                                 route_case="unconditional")
        mixed_path, mixed_approval = publish(self.directory / "mixed", self.tools, nested=False, route_case="mixed")
        publication = json.loads(path.read_bytes())
        mixed = json.loads(mixed_path.read_bytes())
        first, second = publication["endpoints"]
        self.assertEqual(first["id"], second["id"])
        self.assertNotEqual(first["handlerId"], second["handlerId"])
        self.assertEqual(publication["limitations"], [])
        self.assertEqual(mixed["endpoints"][:2], publication["endpoints"])
        self.assertEqual([(row["code"], row["count"]) for row in mixed["limitations"]],
                         [("ROUTE_CONDITIONS_UNSUPPORTED", 1)])
        self.assertEqual(len(publication["edges"]), 7)
        self.assertEqual(publication["edges"], mixed["edges"])
        with self.assertRaisesRegex(ValueError, "Duplicate semantic route"):
            SourceWorkspace.from_bytes(path.read_bytes())

        query_results = []
        for source, grant, codes in (
            (path, approval, ["ROUTE_CONFLICT_UNRESOLVED"]),
            (mixed_path, mixed_approval, ["ROUTE_CONDITIONS_UNSUPPORTED", "ROUTE_CONFLICT_UNRESOLVED"]),
        ):
            code, result = self.run_cli(source, grant, "availability")
            self.assertEqual((code, result["status"], len(result["edges"])), (0, "PARTIAL", 5))
            self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": item} for item in codes])
            self.assert_provenance(result["provenance"], grant, source)
            query_results.append(result["edges"])
        self.assertEqual(query_results[0], query_results[1])

        revoked = deepcopy(approval)
        module = next(reversed(revoked["moduleServices"]))
        del revoked["moduleServices"][module]
        revoked["readScope"]["modules"].remove(module)
        self.assert_denied(self.run_cli(path, revoked), "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")

    def test_normalized_route_aliases_require_identical_evidence(self):
        path, approval = self.aliases
        raw = path.read_bytes()
        publication = json.loads(raw)
        first, second = publication["endpoints"]
        self.assertEqual(first, second)
        self.assertEqual(publication["metrics"]["routeCount"], 2)
        for workspace in (SourceWorkspace.from_bytes(raw), SourceWorkspace(path)):
            endpoints = workspace.endpoints({})
            summary = workspace.summary({})
            self.assertEqual(endpoints["total"], 1)
            self.assertNotIn("routeCountEvidence", summary)
            self.assertEqual(summary["metrics"]["routeCount"], endpoints["total"])
            self.assertEqual({row["id"]: row["routes"] for row in summary["modules"]},
                             {module: int(module == first["module"]) for module in approval["moduleServices"]})
            self.assertEqual(sum(row["endpointCount"] for row in workspace.classes({})["items"]), endpoints["total"])
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"], result["reasons"]), (0, "AVAILABLE", []))
        self.assertEqual(sum(edge["sourceMethodId"] == first["handlerId"] for edge in result["edges"]), 1)
        self.assert_provenance(result["provenance"], approval, path)

        second["source"]["line"] += 1
        conflicting = path.with_name("conflicting-alias.json")
        changed = json.dumps(publication).encode()
        conflicting.write_bytes(changed)
        with self.assertRaisesRegex(ValueError, "Duplicate semantic route"):
            SourceWorkspace.from_bytes(changed)
        del second["id"]
        for raw, reason in ((changed, "ROUTE_CONFLICT_UNRESOLVED"),
                            (json.dumps(publication).encode(), "ROUTE_EVIDENCE_INVALID")):
            conflicting.write_bytes(raw)
            pinned = dict(approval, snapshotSha256=sha(raw),
                          readScope=dict(approval["readScope"], sourceFile=str(conflicting)))
            status, partial = self.run_cli(conflicting, pinned)
            self.assertEqual((status, partial["status"], partial["edges"]), (0, "PARTIAL", result["edges"]))
            self.assertEqual(partial["reasons"], [{"source": "SOURCE_COLLECTION", "code": reason}])
            self.assert_provenance(partial["provenance"], pinned, conflicting)

    def test_mixed_route_aliases_report_both_gaps_in_either_order(self):
        graphs = []
        for order in (("literal", "unresolved"), ("unresolved", "literal")):
            with self.subTest(order=order):
                case = order[0] + "-first"
                path, approval = publish(self.directory / case, self.tools, nested=True, route_case=case)
                first, second = json.loads(path.read_bytes())["endpoints"]
                self.assertEqual((first["resolution"], second["resolution"]), order)
                self.assertEqual((first["id"], first["handlerId"]), (second["id"], second["handlerId"]))
                code, result = self.run_cli(path, approval)
                self.assertEqual((code, result["status"]), (0, "PARTIAL"))
                self.assertEqual(result["reasons"], [
                    {"source": "SOURCE_COLLECTION", "code": "ROUTE_CONFLICT_UNRESOLVED"},
                    {"source": "SOURCE_COLLECTION", "code": "UNRESOLVED_ROUTE"},
                ])
                self.assertTrue(any(edge["sourceMethodId"] == first["handlerId"] for edge in result["edges"]))
                self.assert_provenance(result["provenance"], approval, path)
                graphs.append(result["edges"])
        self.assertEqual(len(graphs), 2)
        self.assertEqual(graphs[0], graphs[1])

    def test_invalid_route_resolution_or_handler_keeps_valid_links_partial(self):
        path, approval = self.aliases
        publication = json.loads(path.read_bytes())
        route = publication["endpoints"][0]
        methods = {row["id"]: row for row in publication["methods"]}
        self.assertEqual(route["resolution"], "literal")
        self.assertEqual(methods[route["handlerId"]]["module"], route["module"])
        other_module_handler = next(row["id"] for row in methods.values() if row["module"] != route["module"])
        absent_handler = "0" * 64
        self.assertNotIn(absent_handler, methods)
        code, complete = self.run_cli(path, approval)
        self.assertEqual((code, complete["status"], complete["reasons"]), (0, "AVAILABLE", []))
        self.assertIn(route["handlerId"], {edge["sourceMethodId"] for edge in complete["edges"]})

        for name, field, value in (
            ("missing-resolution", "resolution", None),
            ("unknown-resolution", "resolution", "unknown"),
            ("non-string-resolution", "resolution", ["literal"]),
            ("missing-handler", "handlerId", None),
            ("absent-handler", "handlerId", absent_handler),
            ("wrong-module-handler", "handlerId", other_module_handler),
        ):
            with self.subTest(name=name):
                malformed = deepcopy(publication)
                for endpoint in malformed["endpoints"]:
                    if value is None:
                        del endpoint[field]
                    else:
                        endpoint[field] = value
                destination, pinned = self.write_pinned_publication(name, malformed, approval)
                code, result = self.run_cli(destination, pinned)
                self.assertEqual((code, result["status"]), (0, "PARTIAL"))
                self.assertEqual(result["edges"], complete["edges"])
                self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": "ROUTE_EVIDENCE_INVALID"}])
                self.assert_provenance(result["provenance"], pinned, destination)

    def test_missing_raw_route_records_keep_valid_links_partial(self):
        path, approval = self.aliases
        publication = json.loads(path.read_bytes())
        self.assertEqual(publication["metrics"]["routeCount"], len(publication["endpoints"]))
        self.assertEqual(len(publication["endpoints"]), 2)
        code, complete = self.run_cli(path, approval)
        self.assertEqual((code, complete["status"], complete["reasons"]), (0, "AVAILABLE", []))
        self.assertTrue(complete["edges"])

        for remaining in (0, 1):
            with self.subTest(remaining=remaining):
                missing = dict(publication, endpoints=publication["endpoints"][:remaining])
                destination, pinned = self.write_pinned_publication(f"missing-routes-{remaining}", missing, approval)
                code, result = self.run_cli(destination, pinned)
                self.assertEqual((code, result["status"], result["edges"]), (0, "PARTIAL", complete["edges"]))
                self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": "ROUTE_EVIDENCE_INVALID"}])
                self.assert_provenance(result["provenance"], pinned, destination)
                self.assert_invalid_route_summary(destination, missing)

    def assert_invalid_route_summary(self, path, publication):
        for workspace in (SourceWorkspace(path), SourceWorkspace.from_bytes(path.read_bytes())):
            summary = workspace.summary({})
            self.assertEqual(summary["routeCountEvidence"],
                             {"availability": "INVALID", "reason": "ROUTE_EVIDENCE_INVALID"})
            metrics = dict(summary["metrics"])
            metrics.pop("methodBearingClassCount")
            for actual, expected in ((metrics, publication["metrics"]), (summary["modules"], publication["modules"])):
                self.assertEqual(json.dumps(actual, sort_keys=True), json.dumps(expected, sort_keys=True))
            self.assertEqual(summary["provenance"], publication["provenance"])

    def test_route_counts_must_match_raw_records_in_each_module(self):
        path, approval = self.aliases
        raw = path.read_bytes()
        original = json.loads(raw)
        module = original["endpoints"][0]["module"]
        with_routes = next(i for i, row in enumerate(original["modules"]) if row["id"] == module)
        without_routes = next(i for i, row in enumerate(original["modules"]) if row["id"] != module)
        self.assertEqual(original["modules"][with_routes]["routes"], 2)
        self.assertEqual(original["modules"][without_routes]["routes"], 0)
        expected_edges = self.run_cli(path, approval)[1]["edges"]

        for name in ("matching-global", "shifted-module", "float-global", "boolean-module",
                     "missing-global", "missing-module"):
            with self.subTest(name=name):
                publication = json.loads(raw)
                rows, metrics = publication["modules"], publication["metrics"]
                if name == "matching-global":
                    publication["endpoints"] = []
                    metrics["routeCount"] = 0
                elif name == "shifted-module":
                    rows[with_routes]["routes"] -= 1
                    rows[without_routes]["routes"] += 1
                    self.assertEqual(sum(row["routes"] for row in rows), metrics["routeCount"])
                elif name == "float-global":
                    metrics["routeCount"] = 2.0
                elif name == "boolean-module":
                    rows[without_routes]["routes"] = False
                elif name == "missing-global":
                    del metrics["routeCount"]
                elif name == "missing-module":
                    del rows[without_routes]["routes"]

                destination, pinned = self.write_pinned_publication(name, publication, approval)
                code, result = self.run_cli(destination, pinned)
                self.assertEqual((code, result["status"], result["edges"]), (0, "PARTIAL", expected_edges))
                self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": "ROUTE_EVIDENCE_INVALID"}])
                self.assert_provenance(result["provenance"], pinned, destination)
                self.assert_invalid_route_summary(destination, publication)

    def test_resolved_external_call_does_not_make_links_partial(self):
        path, approval = publish(self.directory / "external", self.tools, nested=False,
                                 extra_call="System.nanoTime();")
        publication = json.loads(path.read_bytes())
        external, = [call for call in publication["calls"] if call["resolutionReason"] == "EXTERNAL_DECLARATION"]
        self.assertIn("java.lang.System", external["declaredTarget"])
        self.assertNotIn("target", external)
        self.assertEqual(publication["limitations"], [])
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"], result["reasons"]), (0, "AVAILABLE", []))
        self.assertEqual(result["edges"], self.run_cli(*self.flat)[1]["edges"])
        self.assert_provenance(result["provenance"], approval, path)

    def test_unresolved_call_keeps_valid_links_partial(self):
        path, approval = publish(self.directory / "unresolved", self.tools, nested=True,
                                 extra_call="MissingType.unknown();")
        publication = json.loads(path.read_bytes())
        unresolved, = [call for call in publication["calls"] if call["resolutionReason"] == "UNRESOLVED_SYMBOL"]
        self.assertNotIn("target", unresolved)
        self.assertEqual(publication["limitations"], [])
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": "UNRESOLVED_SYMBOL"}])
        self.assertEqual(result["edges"], self.run_cli(*self.nested)[1]["edges"])
        self.assert_provenance(result["provenance"], approval, path)

    def test_call_counts_must_agree_with_published_unresolved_and_external_totals(self):
        path, approval = publish(self.directory / "call-totals", self.tools, nested=True,
                                 extra_call="MissingType.unknown(); System.nanoTime();")
        raw = path.read_bytes()
        original = json.loads(raw)
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"], result["reasons"]),
                         (0, "PARTIAL", [{"source": "SOURCE_COLLECTION", "code": "UNRESOLVED_SYMBOL"}]))
        self.assertTrue(result["edges"])
        self.assert_provenance(result["provenance"], approval, path)

        for reason, counter in (("UNRESOLVED_SYMBOL", "unresolvedCallCount"),
                                ("EXTERNAL_DECLARATION", "externalCallCount")):
            self.assertEqual(original["metrics"][counter], 1)
            for mutation in ("removed-call", "boolean-count", "missing-count"):
                with self.subTest(reason=reason, mutation=mutation):
                    publication = json.loads(raw)
                    metrics = publication["metrics"]
                    if mutation == "removed-call":
                        removed, = [call for call in publication["calls"] if call["resolutionReason"] == reason]
                        publication["calls"].remove(removed)
                        del metrics["resolutionReasonCounts"][reason]
                        metrics["callSiteCount"] = len(publication["calls"])
                    elif mutation == "boolean-count":
                        metrics[counter] = True
                    elif mutation == "missing-count":
                        del metrics[counter]
                    destination, pinned = self.write_pinned_publication(f"{mutation}-{counter}", publication, approval)
                    self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_call_and_edge_arrays_cannot_be_replaced_by_empty_non_arrays(self):
        path, approval = self.flat
        publication = json.loads(path.read_bytes())
        publication.update(calls=[], edges=[])
        publication["metrics"].update(callSiteCount=0, edgeCount=0, resolutionReasonCounts={})
        for field in ("calls", "edges"):
            for invalid in ({}, ""):
                with self.subTest(field=field, invalid=invalid):
                    mutated = dict(publication, **{field: invalid})
                    destination, pinned = self.write_pinned_publication(field, mutated, approval)
                    self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_calls_require_identity_owned_by_the_published_source_method(self):
        path, approval = self.flat
        original = json.loads(path.read_bytes())
        first, second = original["calls"][:2]
        self.assertEqual((first["source"], first["target"], first["line"]),
                         (second["source"], second["target"], second["line"]))
        self.assertNotEqual(first["id"], second["id"])
        for field in ("id", "path", "line", "conditions"):
            with self.subTest(missing=field):
                publication = deepcopy(original)
                del publication["calls"][0][field]
                destination, pinned = self.write_pinned_publication(f"missing-call-{field}", publication, approval)
                self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

        other = next(call for call in original["calls"] if call["source"] != first["source"])
        for name, field, replacement in (
            ("duplicate-identity", "id", second["id"]),
            ("wrong-owner", "id", other["source"] + ":" + first["id"].split(":", 1)[1]),
            ("no-column", "id", first["id"].rsplit(":", 1)[0] + ":0"),
            ("wrong-path", "path", other["path"]),
            ("wrong-line", "line", first["line"] + 1),
            ("invalid-conditions", "conditions", {}),
        ):
            with self.subTest(mutation=name):
                publication = deepcopy(original)
                publication["calls"][0][field] = replacement
                destination, pinned = self.write_pinned_publication(name, publication, approval)
                self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_call_and_edge_sites_must_match_with_multiplicity(self):
        path, approval = publish(self.directory / "guarded-calls", self.tools, nested=False,
                                 extra_call="if (true) { Warehouse.hit(); } else { Warehouse.hit(); }")
        original = json.loads(path.read_bytes())
        then_index, else_index = sorted(
            (index for index, edge in enumerate(original["edges"]) if edge["sites"][0]["conditions"]),
            key=lambda index: original["edges"][index]["sites"][0]["conditions"][0]["branch"], reverse=True,
        )
        then_edge, else_edge = (original["edges"][index] for index in (then_index, else_index))
        self.assertEqual((then_edge["source"], then_edge["target"]), (else_edge["source"], else_edge["target"]))
        site, = then_edge["sites"]
        alternate, = else_edge["sites"]
        self.assertEqual(site["line"], alternate["line"])
        self.assertNotEqual(site["conditions"], alternate["conditions"])
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "AVAILABLE"))
        self.assert_provenance(result["provenance"], approval, path)

        reordered = deepcopy(original)
        reordered["edges"].reverse()
        destination, pinned = self.write_pinned_publication("reordered-edges", reordered, approval)
        code, reordered_result = self.run_cli(destination, pinned)
        self.assertEqual((code, reordered_result["status"], reordered_result["edges"]),
                         (0, "AVAILABLE", result["edges"]))
        self.assert_provenance(reordered_result["provenance"], pinned, destination)

        for name, sites in (
            ("empty", []), ("multiple", [site, alternate]), ("not-an-array", site),
            ("wrong-line", [dict(site, line=site["line"] + 1)]),
            ("wrong-branch", [alternate]), ("missing-conditions", [{"line": site["line"]}]),
            ("incomplete-guard", [dict(site, conditions=[{"branch": "then"}])]),
        ):
            with self.subTest(sites=name):
                publication = deepcopy(original)
                publication["edges"][then_index]["sites"] = sites
                destination, pinned = self.write_pinned_publication(f"edge-site-{name}", publication, approval)
                self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

        publication = deepcopy(original)
        missing_line = dict(site["conditions"][0])
        del missing_line["line"]
        call, = [call for call in publication["calls"] if call["conditions"] == site["conditions"]]
        call["conditions"] = [missing_line]
        publication["edges"][then_index]["sites"][0]["conditions"] = [missing_line]
        destination, pinned = self.write_pinned_publication("matching-incomplete-guards", publication, approval)
        self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_method_edge_counts_detect_an_omitted_resolved_call(self):
        path, approval = self.flat
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"], len(result["edges"])), (0, "AVAILABLE", 2))
        self.assert_provenance(result["provenance"], approval, path)

        publication = json.loads(path.read_bytes())
        methods = {method["name"]: method for method in publication["methods"]}
        endpoints = ((methods["hit"], "outgoing"), (methods["accept"], "incoming"))
        source, target = (method["id"] for method, _ in endpoints)
        for inventory in ("calls", "edges"):
            removed, = [row for row in publication[inventory]
                        if (row["source"], row.get("target")) == (source, target)]
            publication[inventory].remove(removed)
        for metric in ("callSiteCount", "edgeCount"):
            publication["metrics"][metric] -= 1
        publication["metrics"]["resolutionReasonCounts"]["SOURCE_DECLARATION"] -= 1

        destination, pinned = self.write_pinned_publication("omitted-call", publication, approval)
        self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")
        for method, field in endpoints:
            with self.subTest(corrected_count=field):
                # Correct one count so the other endpoint must independently detect the omission.
                method[field] -= 1
                destination, pinned = self.write_pinned_publication(f"omitted-call-{field}", publication, approval)
                method[field] += 1
                self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_scoped_constructor_calls_can_share_a_position(self):
        path, approval = publish(
            self.directory / "scoped-construction", self.tools, nested=True,
            extra_call="class Outer { Outer() {} class Inner { Inner() {} } } new Outer().new Inner();",
        )
        original = json.loads(path.read_bytes())
        outer, inner = sorted(
            (call for call in original["calls"] if call["expression"].startswith("new ")),
            key=lambda call: call["expression"], reverse=True,
        )
        self.assertEqual(outer["id"], inner["id"])
        self.assertNotEqual(outer["target"], inner["target"])
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "AVAILABLE"))
        self.assertEqual(result["edges"], self.run_cli(*self.nested)[1]["edges"])
        self.assert_provenance(result["provenance"], approval, path)

    def test_same_named_scoped_constructors_preserve_each_published_occurrence(self):
        for nested, baseline, declaration, statement, reason in (
            (False, self.flat,
             "class Base { class Twin { Twin() {} } } "
             "class Holder { static class Twin extends Base { Twin() {} } }",
             "new Holder.Twin().new Twin();", "SOURCE_DECLARATION"),
            (True, self.nested,
             "class Base { class Twin { Twin() {} } } class Twin extends Base { Twin() {} }",
             "Runnable task = () -> { new Twin().new Twin(); };", "DEFERRED_LAMBDA"),
        ):
            with self.subTest(reason=reason):
                directory = self.directory / reason.lower()
                path, approval = publish(directory, self.tools, nested=nested,
                                         extra_call=f"{declaration} {statement}")
                sources = sorted((directory / "checkout").rglob("*.java"))
                compiled = subprocess.run(
                    [str(self.tools[0] / "bin/javac"), "-d", str(directory / "classes"),
                     *map(str, sources)], env=environment(directory), capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(compiled.returncode, 0, compiled.stderr)
                publication = json.loads(path.read_bytes())
                first, second = [call for call in publication["calls"] if call["expression"] == "new Twin(…)"]
                self.assertEqual(first["id"], second["id"])
                self.assertEqual((first["resolutionReason"], second["resolutionReason"]), (reason, reason))

                if reason == "SOURCE_DECLARATION":
                    self.assertNotEqual(first["target"], second["target"])
                    site = {key: first[key] for key in ("line", "conditions")}
                    edge, = [row for row in publication["edges"] if row["source"] == first["source"]
                             and row["target"] == first["target"] and row["sites"] == [site]]
                    publication["edges"].remove(edge)
                    publication["metrics"]["edgeCount"] -= 1
                    expected_status, expected_reasons = "AVAILABLE", []
                else:
                    self.assertNotIn("target", first)
                    self.assertNotIn("target", second)
                    diagnostic, = publication["diagnostics"][first["source"]]
                    self.assertEqual((diagnostic["code"], diagnostic["count"]), ("LAMBDA_CALL_OMITTED", 2))
                    diagnostic["count"] -= 1
                    expected_status = "PARTIAL"
                    expected_reasons = [{"source": "SOURCE_COLLECTION", "code": reason}]

                code, result = self.run_cli(path, approval)
                self.assertEqual((code, result["status"]), (0, expected_status), result)
                self.assertEqual(result["reasons"], expected_reasons)
                self.assertEqual(result["edges"], self.run_cli(*baseline)[1]["edges"])
                self.assertEqual(len(result["edges"]), 2)
                self.assert_provenance(result["provenance"], approval, path)
                destination, pinned = self.write_pinned_publication(reason.lower() + "-missing-occurrence",
                                                                    publication, approval)
                self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_omitted_lambda_call_keeps_valid_links_partial(self):
        path, approval = publish(self.directory / "deferred", self.tools, nested=False,
                                 extra_call="Runnable task = () -> System.nanoTime();")
        publication = json.loads(path.read_bytes())
        omitted, = [call for call in publication["calls"] if call["resolutionReason"] == "DEFERRED_LAMBDA"]
        self.assertNotIn("target", omitted)
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": "DEFERRED_LAMBDA"}])
        self.assertEqual(result["edges"], self.run_cli(*self.flat)[1]["edges"])
        self.assert_provenance(result["provenance"], approval, path)

    def test_call_records_and_totals_must_match_each_methods_diagnostics(self):
        for nested, source, reason, diagnostic in (
            (True, "MissingType.unknown();", "UNRESOLVED_SYMBOL", "UNRESOLVED_CALL"),
            (False, "Runnable task = () -> System.nanoTime();", "DEFERRED_LAMBDA", "LAMBDA_CALL_OMITTED"),
        ):
            with self.subTest(reason=reason):
                path, approval = publish(self.directory / diagnostic, self.tools, nested=nested, extra_call=source)
                original = json.loads(path.read_bytes())
                call, = [row for row in original["calls"] if row["resolutionReason"] == reason]
                recorded, = original["diagnostics"][call["source"]]
                self.assertEqual((recorded["code"], recorded["count"]), (diagnostic, 1))
                code, result = self.run_cli(path, approval)
                self.assertEqual((code, result["status"], result["reasons"]),
                                 (0, "PARTIAL", [{"source": "SOURCE_COLLECTION", "code": reason}]))
                self.assert_provenance(result["provenance"], approval, path)

                omitted = deepcopy(original)
                omitted["calls"].remove(call)
                metrics = omitted["metrics"]
                del metrics["resolutionReasonCounts"][reason]
                metrics["callSiteCount"] -= 1
                if reason == "UNRESOLVED_SYMBOL":
                    metrics["unresolvedCallCount"] -= 1

                moved = deepcopy(original)
                methods = {row["id"]: row for row in moved["methods"]}
                other_method = next(mid for mid, method in methods.items()
                                    if method["module"] != methods[call["source"]]["module"])
                moved["diagnostics"][other_method] = moved["diagnostics"].pop(call["source"])

                for mutation, publication in (("omitted", omitted), ("moved", moved)):
                    with self.subTest(mutation=mutation):
                        destination, pinned = self.write_pinned_publication(f"{diagnostic}-{mutation}", publication,
                                                                            approval)
                        self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_missing_method_diagnostics_are_not_an_empty_diagnostics_inventory(self):
        path, approval = self.flat
        publication = json.loads(path.read_bytes())
        self.assertEqual(publication.pop("diagnostics"), {})
        destination, pinned = self.write_pinned_publication("missing-diagnostics", publication, approval)
        self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_unresolved_route_placeholders_remain_partial_with_other_invalid_evidence(self):
        path, approval = publish(self.directory / "unresolved-routes", self.tools, nested=False,
                                 route_case="unresolved")
        publication = json.loads(path.read_bytes())
        first, second = publication["endpoints"]
        self.assertEqual(first["id"], second["id"])
        self.assertEqual((first["resolution"], second["resolution"]), ("unresolved", "unresolved"))
        self.assertNotEqual(first["handlerId"], second["handlerId"])
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": "UNRESOLVED_ROUTE"}])
        self.assertTrue({first["handlerId"], second["handlerId"]} <= {row["sourceMethodId"] for row in result["edges"]})
        self.assert_provenance(result["provenance"], approval, path)

        expected_reasons = result["reasons"] + [{"source": "SOURCE_COLLECTION", "code": "ROUTE_EVIDENCE_INVALID"}]
        for invalid in ("resolution", "record", "count", "resolution-and-count"):
            for reverse in (False, True):
                with self.subTest(invalid=invalid, reverse=reverse):
                    malformed = deepcopy(publication)
                    if invalid in ("resolution", "resolution-and-count"):
                        del malformed["endpoints"][0]["resolution"]
                    if invalid == "record":
                        malformed["endpoints"][0] = None
                    if invalid in ("count", "resolution-and-count"):
                        malformed["metrics"]["routeCount"] += 1
                    if reverse:
                        malformed["endpoints"].reverse()
                    destination, pinned = self.write_pinned_publication(f"unresolved-{invalid}-{reverse}", malformed,
                                                                         approval)
                    code, partial = self.run_cli(destination, pinned)
                    self.assertEqual((code, partial["status"], partial["edges"]), (0, "PARTIAL", result["edges"]))
                    self.assertCountEqual(partial["reasons"], expected_reasons)
                    self.assert_provenance(partial["provenance"], pinned, destination)

    def test_selected_service_excludes_edges_between_other_services(self):
        path, approval = self.conditional
        publication = json.loads(path.read_bytes())
        methods = {row["id"]: row["name"] for row in publication["methods"]}
        for service, expected in (
            ("relay", [("start", "hit"), ("hit", "accept"), ("start", "inside"),
                       ("brief", "hit"), ("detailed", "hit")]),
            ("reconciliation", [("start", "inside"), ("inspect", "hit")]),
        ):
            with self.subTest(service=service):
                code, result = self.run_cli(path, approval, service)
                self.assertEqual((code, result["status"]), (0, "PARTIAL"))
                self.assertEqual(result["selectedServiceId"], service)
                self.assertCountEqual(
                    [(methods[row["sourceMethodId"]], methods[row["targetMethodId"]]) for row in result["edges"]],
                    expected,
                )
                self.assert_provenance(result["provenance"], approval, path)

    def test_real_ambiguity_parse_and_collection_limit_leave_only_resolved_edges(self):
        path, approval = self.gaps
        original = json.loads(path.read_bytes())
        caller = next(item for item in original["methods"] if item["name"] == "start")
        calls = [item for item in original["calls"] if item["source"] == caller["id"]]
        self.assertIn("AMBIGUOUS_SOURCE_DECLARATION", {item["resolutionReason"] for item in calls})
        self.assertFalse(any(item.get("target") for item in calls
                             if item["resolutionReason"] == "AMBIGUOUS_SOURCE_DECLARATION"))
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual({item["code"] for item in result["reasons"]},
                         {"PARSE_FAILURE", "AMBIGUOUS_SOURCE_TYPE", "AMBIGUOUS_SOURCE_DECLARATION", "GUARD_DEPTH_LIMIT"})
        self.assertEqual({item["source"] for item in result["reasons"]}, {"SOURCE_COLLECTION"})
        (edge,) = result["edges"]
        target = next(item for item in original["methods"] if item["name"] == "accept")
        self.assertEqual((edge["sourceServiceId"], edge["targetServiceId"], edge["targetMethodId"]),
                         ("ledger", "relay", target["id"]))
        self.assert_provenance(result["provenance"], approval, path)

    def test_revoking_either_endpoint_filters_everything_on_same_publication(self):
        path, approval = self.flat
        original = path.read_bytes()
        for module, service in approval["moduleServices"].items():
            with self.subTest(module=module):
                revoked = deepcopy(approval)
                revoked["readScope"]["modules"].remove(module)
                response = self.run_cli(path, revoked, service)
                self.assert_denied(response, "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
                self.assertNotIn(module, json.dumps(response))
                self.assertNotIn(service, json.dumps(response))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(self.run_cli(path, approval)[1]["status"], "AVAILABLE")

    def test_unreadable_approval_stdin_returns_fixed_denial(self):
        path, approval = self.flat
        service = next(iter(approval["moduleServices"].values()))
        command = [sys.executable, "-B", "-m", CLI, "--source", str(path),
                   "--tenant-id", approval["tenantId"], "--service-id", service]
        options = dict(cwd=ROOT, env=environment(), capture_output=True, text=True, timeout=15)
        with (self.directory / "approval.json").open("w", encoding="utf-8") as write_only:
            json.dump(approval, write_only)
            write_only.flush()
            unreadable = subprocess.run(command, stdin=write_only, **options)
        closed = subprocess.run(["/bin/sh", "-c", 'exec "$@" 0<&-', "sh", *command], **options)

        for case, result in (("write-only", unreadable), ("closed", closed)):
            with self.subTest(stdin=case):
                self.assertEqual(result.stderr, "")
                self.assert_denied((result.returncode, json.loads(result.stdout)),
                                   "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")

    def test_read_scope_checks_path_and_tenant_and_rejects_symlinks(self):
        path, approval = self.nested
        self.assert_denied(self.run_cli(path, approval, tenant="other-tenant"),
                           "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
        copy = self.directory / "unapproved.json"
        copy.write_bytes(path.read_bytes())
        self.assert_denied(self.run_cli(copy, approval), "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
        file_link = self.directory / "file-link.json"
        file_link.symlink_to(path)
        dir_link = self.directory / "dir-link"
        dir_link.symlink_to(path.parent, target_is_directory=True)
        for link in (file_link, dir_link / path.name):
            pinned = dict(approval, readScope=dict(approval["readScope"], sourceFile=str(link)))
            self.assert_denied(self.run_cli(link, pinned), "UNKNOWN", "SNAPSHOT_UNAVAILABLE")

    def test_missing_links_remain_unknown_and_actual_layout_must_be_readable(self):
        path, approval = self.nested
        self.assert_denied(self.run_cli(path, approval, "unbound-service"), "UNKNOWN", "SERVICE_LINK_UNDECLARED")
        unbound = deepcopy(approval)
        removed = next(reversed(unbound["moduleServices"]))
        del unbound["moduleServices"][removed]
        self.assert_denied(self.run_cli(path, unbound), "UNKNOWN", "SERVICE_LINK_UNDECLARED")
        unbound["readScope"]["modules"].remove(removed)
        self.assert_denied(self.run_cli(path, unbound), "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")

    def test_revision_digest_repository_and_manifest_are_independent_pins(self):
        path, approval = self.flat
        for key, value, reason in (
            ("snapshotSha256", "0" * 64, "SNAPSHOT_DIGEST_MISMATCH"),
            ("sourceRef", "https://example.invalid/unapproved", "SOURCE_IDENTITY_MISMATCH"),
            ("revision", self.nested[1]["revision"], "SOURCE_IDENTITY_MISMATCH"),
            ("revisionManifestSha256", self.nested[1]["revisionManifestSha256"], "SOURCE_IDENTITY_MISMATCH"),
        ):
            with self.subTest(key=key):
                self.assert_denied(self.run_cli(path, dict(approval, **{key: value})), "MISMATCH", reason)

    def test_git_origin_with_nonbreaking_space_requires_exact_utf8_pin(self):
        origin = self.directory / "local\u00a0origin.git"
        git(self.directory, "init", "-q", "--bare", "--template=", str(origin))
        path, approval = publish(self.directory / "unicode-origin", self.tools, nested=True, source_ref=str(origin))
        publication = json.loads(path.read_bytes())
        self.assertEqual(publication["provenance"]["repositoryFingerprintSha256"], sha(str(origin).encode("utf-8")))
        code, result = self.run_cli(path, approval)
        self.assertEqual((code, result["status"]), (0, "AVAILABLE"), result)
        self.assertEqual(len(result["edges"]), 2)
        self.assert_provenance(result["provenance"], approval, path)

        normalized = str(origin).replace("\u00a0", " ")
        self.assert_denied(self.run_cli(path, dict(approval, sourceRef=normalized)),
                           "MISMATCH", "SOURCE_IDENTITY_MISMATCH")
        for invalid_ref in ("", "local\x00origin", "local\ud800origin", "한" * 683):
            with self.subTest(source_ref=invalid_ref):
                self.assert_denied(self.run_cli(path, dict(approval, sourceRef=invalid_ref)),
                                   "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")

    def test_origin_whitespace_is_significant_for_publications_and_collect_failures(self):
        origin = "local upstream.git "
        path, grant = publish(self.directory / "trailing-origin", self.tools,
                              nested=False, source_ref=origin)
        code, result = self.run_cli(path, grant)
        self.assertEqual((code, result["status"]), (0, "AVAILABLE"))
        self.assert_provenance(result["provenance"], grant, path)
        self.assert_denied(self.run_cli(path, dict(grant, sourceRef=origin.rstrip())),
                           "MISMATCH", "SOURCE_IDENTITY_MISMATCH")

        absent = self.directory / "limited.json"
        record = record_budget_failure(path.parent / "checkout", absent, path.parent / "layout.json",
                                       self.tools, CollectionBudgets(1, 4096, 4096, 65536))
        failure = dict(grant, collectionFailure=record,
                       readScope=dict(grant["readScope"], sourceFile=str(absent)))
        del failure["snapshotSha256"]
        code, result = self.run_cli(absent, failure)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertEqual(result["provenance"]["repositoryFingerprintSha256"], sha(origin.encode()))
        self.assert_denied(self.run_cli(absent, dict(failure, sourceRef=origin.rstrip())),
                           "MISMATCH", "SOURCE_IDENTITY_MISMATCH")

    def test_approved_publication_is_readable_without_the_source_checkout(self):
        path, approval = self.nested
        checkout = path.parent / "checkout"
        hidden = path.parent / "offline"
        checkout.rename(hidden)
        try:
            before = set(path.parent.iterdir())
            code, result = self.run_cli(path, approval)
            self.assertEqual((code, result["status"], len(result["edges"])), (0, "AVAILABLE", 2))
            self.assert_provenance(result["provenance"], approval, path)
            self.assertEqual(set(path.parent.iterdir()), before)
            self.assertEqual(sha(path.read_bytes()), approval["snapshotSha256"])
        finally:
            hidden.rename(checkout)

    def test_approved_publication_is_readable_through_search_only_directories(self):
        path, approval = self.flat
        parent = self.directory / "search-only"
        nested = parent / "publication"
        nested.mkdir(parents=True)
        publication = nested / path.name
        publication.write_bytes(path.read_bytes())
        pinned = dict(approval, readScope=dict(approval["readScope"], sourceFile=str(publication)))
        try:
            nested.chmod(0o100)
            parent.chmod(0o100)
            code, result = self.run_cli(publication, pinned)
            self.assertEqual((code, result["status"]), (0, "AVAILABLE"))
            self.assert_provenance(result["provenance"], pinned, publication)
        finally:
            parent.chmod(0o700)
            nested.chmod(0o700)

    def test_approved_posix_publication_allows_a_literal_backslash(self):
        path, approval = self.flat
        publication = path.with_name(r"analysis\publication.json")
        publication.write_bytes(path.read_bytes())
        self.assert_denied(self.run_cli(publication, approval), "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
        pinned = dict(approval, readScope=dict(approval["readScope"], sourceFile=str(publication)))
        code, result = self.run_cli(publication, pinned)
        self.assertEqual((code, result["status"]), (0, "AVAILABLE"))
        self.assertEqual(result["edges"], self.run_cli(path, approval)[1]["edges"])
        self.assert_provenance(result["provenance"], pinned, publication)

    def test_display_limit_is_partial_and_exact_bound_is_complete(self):
        path, approval = self.flat
        _, complete = self.run_cli(path, approval, limit=2)
        code, limited = self.run_cli(path, approval, limit=1)
        self.assertEqual(complete["status"], "AVAILABLE")
        self.assertEqual((code, limited["status"], limited["limit"]), (0, "PARTIAL", 1))
        self.assertEqual(limited["edges"], complete["edges"][:1])
        self.assertEqual(limited["reasons"], [{"source": "QUERY_DISPLAY", "code": "DISPLAY_LIMIT"}])
        self.assertEqual(limited["provenance"], complete["provenance"])

    def test_scope_with_only_intraservice_calls_has_empty_complete_result(self):
        path, approval = self.flat
        selected = "single-logical-service"
        rebound = dict(approval, moduleServices=dict.fromkeys(approval["moduleServices"], selected))
        code, result = self.run_cli(path, rebound, selected)
        self.assertEqual((code, result["status"], result["edges"], result["reasons"]), (0, "AVAILABLE", [], []))
        self.assert_provenance(result["provenance"], rebound, path)

    def test_flow_other_schema_and_contradictory_edges_never_succeed(self):
        path, approval = self.flat
        contradictory = json.loads(path.read_bytes())
        contradictory["edges"].pop()
        for name, fixture, expected in (
            ("flow", {"schema": "jjamtong.flow.v1", "stage": "join", "items": []}, "UNSUPPORTED"),
            ("different", {"schema": "jjamtong.service-source.v2"}, "UNSUPPORTED"),
            ("invalid-edges", contradictory, "UNKNOWN"),
        ):
            with self.subTest(name=name):
                destination = self.directory / (name + ".json")
                raw = json.dumps(fixture).encode()
                destination.write_bytes(raw)
                pinned = dict(approval, snapshotSha256=sha(raw),
                              readScope=dict(approval["readScope"], sourceFile=str(destination)))
                reason = "UNSUPPORTED_SOURCE_SCHEMA" if expected == "UNSUPPORTED" else "INVALID_SOURCE_EVIDENCE"
                self.assert_denied(self.run_cli(destination, pinned), expected, reason)

    def test_module_method_coverage_must_match_the_index(self):
        path, approval = self.flat
        emptied = json.loads(path.read_bytes())
        self.assertEqual(sum(row["methods"] for row in emptied["modules"]), len(emptied["methods"]))
        self.assertGreater(len(emptied["methods"]), 0)
        emptied.update(methods=[], calls=[], edges=[])
        emptied["metrics"].update(methodCount=0, callSiteCount=0, edgeCount=0,
                                  resolutionReasonCounts={}, abstractDeclarations=0)

        path, nested_approval = self.nested
        redistributed = json.loads(path.read_bytes())
        first, second, *_ = redistributed["modules"]
        self.assertGreater(first["methods"], 0)
        first["methods"] -= 1
        second["methods"] += 1
        self.assertEqual(sum(row["methods"] for row in redistributed["modules"]), len(redistributed["methods"]))

        for name, publication, grant in (("emptied-methods", emptied, approval),
                                         ("redistributed-methods", redistributed, nested_approval)):
            with self.subTest(name=name):
                destination, pinned = self.write_pinned_publication(name, publication, grant)
                self.assert_denied(self.run_cli(destination, pinned), "UNKNOWN", "INVALID_SOURCE_EVIDENCE")

    def test_aborted_collection_reports_only_approved_budget_failures(self):
        for fixture, budgets, reason in (
            (self.flat, CollectionBudgets(1, 4096, 4096, 65536), "SOURCE_FILE_COUNT_LIMIT"),
            (self.nested, CollectionBudgets(10, 1, 4096, 65536), "SOURCE_FILE_BYTES_LIMIT"),
            (self.nested, CollectionBudgets(10, 4096, 1, 65536), "SOURCE_TOTAL_BYTES_LIMIT"),
            (self.flat, CollectionBudgets(10, 4096, 4096, 1), "SERIALIZED_OUTPUT_BYTES_LIMIT"),
        ):
            with self.subTest(reason=reason):
                path, approval = fixture
                absent = self.directory / (reason + ".json")
                record = record_budget_failure(path.parent / "checkout", absent, path.parent / "layout.json",
                                               self.tools, budgets)
                self.assertFalse(absent.exists())
                self.assertEqual(record["code"], reason)
                pinned = dict(approval, readScope=dict(approval["readScope"], sourceFile=str(absent)))
                self.assert_denied(self.run_cli(absent, pinned), "UNKNOWN", "SNAPSHOT_UNAVAILABLE")

                failure = dict(pinned, collectionFailure=record)
                del failure["snapshotSha256"]
                status, result = self.run_cli(absent, failure)
                self.assertEqual((status, result["status"]), (0, "PARTIAL"))
                self.assertNotIn("edges", result)
                self.assertEqual(result["reasons"], [{"source": "SOURCE_COLLECTION", "code": reason}])
                publication = json.loads(path.read_bytes())["provenance"]
                self.assertEqual(result["provenance"], {
                    "schema": "jjamtong.service-source-collection-failure.v1",
                    "tenantId": approval["tenantId"], "revision": approval["revision"],
                    "revisionManifestSha256": approval["revisionManifestSha256"],
                    "repositoryFingerprintSha256": publication["repositoryFingerprintSha256"],
                    "sourceLayoutFingerprintSha256": publication["sourceLayoutFingerprintSha256"],
                    "launcherImplementationSha256": publication["launcherImplementationSha256"],
                    "collectionBudgets": budgets.provenance(),
                    "moduleServicesSha256": provenance_sha256(approval["moduleServices"]),
                    "collectionFailureSha256": provenance_sha256(record),
                })

    def test_failed_attempt_binding_and_scope_are_checked_before_any_disclosure(self):
        path, approval = self.nested
        absent = self.directory / "no-publication.json"
        record = record_budget_failure(path.parent / "checkout", absent, path.parent / "layout.json",
                                       self.tools, CollectionBudgets(1, 4096, 4096, 65536))
        failure = dict(approval, collectionFailure=record,
                       readScope=dict(approval["readScope"], sourceFile=str(absent)))
        self.assert_denied(self.run_cli(absent, failure), "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
        del failure["snapshotSha256"]

        revoked = deepcopy(failure)
        restricted_module = next(reversed(revoked["moduleServices"]))
        del revoked["moduleServices"][restricted_module]
        revoked["readScope"]["modules"].remove(restricted_module)
        self.assert_denied(self.run_cli(absent, revoked), "AUTHORIZATION_RESTRICTED", "CURRENT_SCOPE_REQUIRED")
        unbound = dict(failure, moduleServices=revoked["moduleServices"])
        self.assert_denied(self.run_cli(absent, unbound), "UNKNOWN", "SERVICE_LINK_UNDECLARED")

        for key, value, status, reason in (
            ("revision", self.flat[1]["revision"], "MISMATCH", "SOURCE_IDENTITY_MISMATCH"),
            ("revisionManifestSha256", "0" * 64, "MISMATCH", "SOURCE_IDENTITY_MISMATCH"),
            ("repositoryFingerprintSha256", "0" * 64, "MISMATCH", "SOURCE_IDENTITY_MISMATCH"),
            ("sourceLayoutFingerprintSha256", "0" * 64, "UNKNOWN", "INVALID_COLLECTION_FAILURE"),
            ("code", "SYNTHETIC_PRIVATE_DIAGNOSTIC", "UNKNOWN", "INVALID_COLLECTION_FAILURE"),
        ):
            with self.subTest(field=key):
                changed = dict(failure, collectionFailure=dict(record, **{key: value}))
                self.assert_denied(self.run_cli(absent, changed), status, reason)

        absent.symlink_to(path)
        code, result = self.run_cli(absent, failure)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assertNotIn("edges", result)


if __name__ == "__main__":
    unittest.main()
