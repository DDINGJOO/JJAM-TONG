"""Exercise the release comparison CLI with offline Java and denied inputs."""
from __future__ import annotations

from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

from experiments.call_path_delta.prepare import LAYOUTS, offline_runtime, publish
from tests.test_static_call_paths import KEY_FIELDS, ROOT, canonical, sha
from tests.test_static_call_paths import invoke as invoke_call_paths


KINDS = {"javaparser": "declared-call", "wala": "possible-call"}
PRIVATE = "/private/do-not-disclose/SOURCE_SENTINEL.java"


def module_reference(module):
    return "module:sha256:" + sha(b"jjamtong.call-path-delta.module.v1\0" + module.encode("utf-8"))


def displayed_methods(*methods):
    return [dict(method, module=module_reference(method["module"])) for method in methods]


class CallPathDelta(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        configured_tmpdir = os.environ.get("TMPDIR")
        if not configured_tmpdir:
            raise AssertionError("TMPDIR must name a writable directory outside the checkout")
        cls.temp_root = Path(configured_tmpdir).resolve()
        if (cls.temp_root.is_relative_to(ROOT) or not cls.temp_root.is_dir()
                or not os.access(cls.temp_root, os.W_OK | os.X_OK)):
            raise AssertionError("TMPDIR must name a writable directory outside the checkout")
        temporary = tempfile.TemporaryDirectory(prefix="call-path-delta-", dir=cls.temp_root)
        cls.addClassCleanup(temporary.cleanup)
        cls.directory = Path(temporary.name)
        java, cls.versions = offline_runtime(cls.directory)
        cls.java = java
        cls.java_version = java.properties["java.version"]
        cls.pairs = {}
        for layout, relocate in zip(LAYOUTS, (False, True)):
            before, _ = publish(java, cls.versions, layout, "before")
            after, alternate = publish(java, cls.versions, layout, "after", change=True, relocate=relocate,
                                       alternate_entrypoint=not relocate)
            cls.pairs[layout] = before, after
            if alternate is not None:
                cls.alternate = alternate
        cls.relocated, _ = publish(java, cls.versions, LAYOUTS[0], "relocated", relocate=True)
        cls.gap, _ = publish(java, cls.versions, LAYOUTS[0], "resolution-gap", change=True, resolution_gap=True)
        cls.without_stop, cls.without_stop_alternate = publish(
            java, cls.versions, LAYOUTS[0], "without-stop", omit_stop=True, alternate_entrypoint=True)

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="call-path-negative-", dir=self.temp_root)
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)
        self.start, _, _, _, _, self.end, self.stop = LAYOUTS[0].methods()
        self.before, self.after = self.pairs[LAYOUTS[0]]

    def invoke(self, before, after, start, end, *options, separate_module=False):
        args = [sys.executable, "-B", "-m", "jjamtong.tools.analysis_reuse.call_path_delta"]
        for side, publication in (("before", before), ("after", after)):
            if publication.path is not None:
                args += [f"--{side}-analysis", str(publication.path)]
            if publication.approval is not None:
                args += [f"--{side}-approval", json.dumps(publication.approval)]
        for flag, method in (("--from", start), ("--to", end)):
            if method is not None:
                fields = KEY_FIELDS
                if separate_module:
                    args.append(f"{flag}-module={method['module']}")
                    fields = KEY_FIELDS[1:]
                args += [flag, *(method[key] for key in fields if key in method)]
        env = {name: value for name, value in os.environ.items() if name != "PYTHONPATH"}
        env["PYTHONPYCACHEPREFIX"] = str(self.scratch / "bytecode-cache")
        process = subprocess.run(args + list(options), cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
        self.assertEqual(process.stderr, "")
        self.assertFalse((self.scratch / "bytecode-cache").exists())
        for private in (str(self.directory), str(self.scratch), str(ROOT), PRIVATE, "SOURCE_SENTINEL", "public static"):
            self.assertTrue(private not in process.stdout, "CLI exposed private text")
        for publication in (before, after):
            if publication.approval is not None:
                module = publication.approval["buildIdentity"]["module"]
                self.assertTrue(json.dumps(module) not in process.stdout, "CLI exposed an approved module ID")
        return process.returncode, json.loads(process.stdout)

    def reissue(self, fixture, name, edit):
        """Isolate a contract counterexample while leaving the Java evidence intact on disk."""
        body = json.loads(fixture.path.read_bytes())
        edit(body)
        path = self.scratch / name
        path.write_bytes(canonical(body))
        return replace(fixture, path=path, approval=dict(fixture.approval, analysisSha256=sha(path.read_bytes())))

    def assert_rejection(self, observed, status, reason, side=None):
        expected = {"status": status, "reason": reason, "observation": "NOT_COLLECTED"}
        if side is not None:
            expected["side"] = side
        self.assertEqual(observed, (2, expected))

    def assert_provenance(self, result, before, after, max_depth=12, max_paths=20):
        self.assertEqual(result["observation"], "NOT_COLLECTED")
        self.assertEqual(result["limits"], {"maxBytes": 10 * 1024 * 1024, "maxDepth": max_depth,
                                           "maxPathsPerAnalyzer": max_paths, "maxEdgeVisitsPerAnalyzer": 10_000})
        self.assertEqual(set(result["analyzers"]), set(KINDS))
        for side, publication in (("before", before), ("after", after)):
            approved = publication.approval
            raw = json.loads(publication.path.read_bytes())
            self.assertEqual(result["provenance"][side], {
                "schema": "jjamtong.methods.v1", "analysisSha256": sha(publication.path.read_bytes()),
                "buildIdentitySha256": sha(canonical(approved["buildIdentity"])),
                "artifactSha256": sha(publication.artifact.read_bytes()),
                "classInputSha256": raw["input"]["classInputSha256"],
                "sourceTreeSha256": approved["sourceTreeSha256"], "configSha256": approved["configSha256"],
            })
            self.assertEqual(raw["input"]["sourceTreeSha256"], approved["sourceTreeSha256"])
            self.assertEqual(raw["metadata"]["artifactSha256"], approved["buildIdentity"]["artifactSha256"])
            for name in KINDS:
                source = result["analyzers"][name][side]["source"]
                self.assertEqual(source["analyzer"], name)
                self.assertEqual(source["version"], raw["tools"][name]["version"])
                self.assertEqual(source["version"], self.versions[name])

    def test_real_java_middle_edge_replacement_in_both_layouts(self):
        self.assertRegex(self.java_version, r"^21(?:[.+-]|$)")
        for (layout, (before, after)), relocated in zip(self.pairs.items(), (False, True)):
            with self.subTest(module=layout.module):
                start, bridge, old, new, stable, finish, _ = layout.methods()
                before_root = before.source_root.relative_to(before.artifact.parent)
                after_root = after.source_root.relative_to(after.artifact.parent)
                self.assertEqual(before_root != after_root, relocated)
                self.assertEqual(before.approval["buildIdentity"]["build"], after.approval["buildIdentity"]["build"])
                for field in ("analysisSha256", "sourceTreeSha256"):
                    self.assertNotEqual(before.approval[field], after.approval[field])
                self.assertNotEqual(sha(before.artifact.read_bytes()), sha(after.artifact.read_bytes()))
                self.assertEqual(before.approval["configSha256"], after.approval["configSha256"])
                raw = [json.loads(fixture.path.read_bytes()) for fixture in (before, after)]
                for fixture, publication in zip((before, after), raw):
                    with ZipFile(fixture.artifact) as jar:
                        self.assertTrue(jar.read(start["class"].replace(".", "/") + ".class").startswith(b"\xca\xfe\xba\xbe"))
                    self.assertEqual(publication["provenance"]["javaVersion"], self.java_version)
                    self.assertTrue(all(not tool["unresolved"] for tool in publication["tools"].values()))

                code, result = self.invoke(before, after, start, finish)
                self.assertEqual((code, result["status"]), (0, "CHANGED"))
                self.assert_provenance(result, before, after)
                for name, kind in KINDS.items():
                    def edges_for(publication):
                        return {(tuple(site["caller"][key] for key in KEY_FIELDS),
                                 tuple(site["target"][key] for key in KEY_FIELDS))
                                for site in publication["tools"][name]["calls"]}

                    prior, current = map(edges_for, raw)
                    caller = tuple(bridge[key] for key in KEY_FIELDS)
                    self.assertEqual(prior - current, {(caller, tuple(old[key] for key in KEY_FIELDS))})
                    self.assertEqual(current - prior, {(caller, tuple(new[key] for key in KEY_FIELDS))})
                    delta = result["analyzers"][name]
                    self.assertEqual((delta["status"], delta["counts"]),
                                     ("CHANGED", {"added": 1, "removed": 1, "retained": 1}))
                    edges = [{"kind": kind, "commonEvidence": list(KINDS)} for _ in range(3)]
                    self.assertEqual(delta["added"], [{"methods": displayed_methods(start, bridge, new, finish), "edges": edges}])
                    self.assertEqual(delta["removed"], [{"methods": displayed_methods(start, bridge, old, finish), "edges": edges}])
                    kept = {"methods": displayed_methods(start, bridge, stable, finish), "edges": edges}
                    self.assertEqual(delta["retained"], [{"before": kept, "after": kept}])

    def test_real_relocation_and_complete_empty_controls(self):
        self.assertNotEqual(self.before.source_root.relative_to(self.before.artifact.parent),
                            self.relocated.source_root.relative_to(self.relocated.artifact.parent))
        self.assertNotEqual(self.before.approval["sourceTreeSha256"], self.relocated.approval["sourceTreeSha256"])
        for endpoint, count in ((self.end, 2), (self.stop, 0)):
            with self.subTest(endpoint=endpoint):
                code, result = self.invoke(self.before, self.relocated, self.start, endpoint)
                self.assertEqual((code, result["status"]), (0, "UNCHANGED"))
                self.assert_provenance(result, self.before, self.relocated)
                for delta in result["analyzers"].values():
                    self.assertEqual(delta["counts"], {"added": 0, "removed": 0, "retained": count})
                    self.assertEqual((delta["added"], delta["removed"], len(delta["retained"])), ([], [], count))
                    self.assertTrue(all(pair["before"] == pair["after"] for pair in delta["retained"]))

    def test_real_approval_swap_and_separately_approved_configuration_drift(self):
        self.assert_rejection(self.invoke(replace(self.before, approval=self.after.approval), self.after, self.start, self.end),
                              "MISMATCH", "PUBLICATION_DIGEST_MISMATCH", "before")
        wrong_build = dict(self.before.approval, buildIdentity=self.after.approval["buildIdentity"])
        self.assert_rejection(self.invoke(replace(self.before, approval=wrong_build), self.after, self.start, self.end),
                              "MISMATCH", "BUILD_IDENTITY_MISMATCH", "before")
        self.assertEqual(self.after.approval["scope"], self.alternate.approval["scope"])
        self.assertEqual(self.after.approval["buildIdentity"], self.alternate.approval["buildIdentity"])
        self.assertNotEqual(self.after.approval["configSha256"], self.alternate.approval["configSha256"])
        code, result = self.invoke(self.alternate, self.alternate, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "UNCHANGED"))
        self.assert_provenance(result, self.alternate, self.alternate)
        self.assert_rejection(self.invoke(self.before, self.alternate, self.start, self.end),
                              "MISMATCH", "ANALYSIS_CONFIGURATION_MISMATCH")

    def test_real_partial_gaps_hold_changes_only_for_affected_analyzer(self):
        code, result = self.invoke(self.before, self.gap, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assert_provenance(result, self.before, self.gap)
        parser, wala = (result["analyzers"][name] for name in KINDS)
        self.assertEqual((parser["before"]["status"], parser["after"]["status"]), ("FOUND", "PARTIAL"))
        self.assertIn("method-reference-not-expanded", parser["after"]["reasons"])
        self.assert_withheld(parser, retained=1)
        self.assertEqual((wala["status"], wala["counts"]), ("CHANGED", {"added": 1, "removed": 1, "retained": 1}))

    def test_real_configuration_mismatch_precedes_endpoint_lookup(self):
        self.assertEqual(self.before.approval["configSha256"], self.without_stop.approval["configSha256"])
        self.assertNotEqual(self.before.approval["configSha256"], self.without_stop_alternate.approval["configSha256"])
        self.assert_rejection(self.invoke(self.before, self.without_stop, self.start, self.stop),
                              "UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED", "after")
        code, result = self.invoke(self.without_stop_alternate, self.without_stop_alternate, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "UNCHANGED"))
        self.assert_provenance(result, self.without_stop_alternate, self.without_stop_alternate)
        for before, after in ((self.before, self.without_stop_alternate), (self.without_stop_alternate, self.before)):
            with self.subTest(removed_endpoint_side="before" if before is self.without_stop_alternate else "after"):
                self.assert_rejection(self.invoke(before, after, self.start, self.stop),
                                      "MISMATCH", "ANALYSIS_CONFIGURATION_MISMATCH")
        swapped = replace(self.before, approval=self.after.approval)
        self.assert_rejection(self.invoke(self.without_stop_alternate, swapped, self.start, self.stop),
                              "MISMATCH", "PUBLICATION_DIGEST_MISMATCH", "after")

    def test_wala_missing_reachability_and_edges_withhold_changes(self):
        _, _, old, _, _, _, _ = LAYOUTS[0].methods()
        for method, reachable, expected_retained in ((self.end, None, 0), (self.end, 1, 0), (old, None, 1)):
            with self.subTest(method=method["name"], reachable=reachable):
                def remove_reachability_and_edges(body):
                    tool = body["tools"]["wala"]
                    row = next(row for row in tool["methods"] if all(row[key] == method[key] for key in KEY_FIELDS))
                    self.assertIs(row.pop("reachable"), True)
                    if reachable is not None:
                        row["reachable"] = reachable
                    tool["calls"] = [site for site in tool["calls"] if method not in (site["caller"], site["target"])]

                incomplete = self.reissue(self.before, "incomplete-wala.json", remove_reachability_and_edges)
                code, result = self.invoke(self.before, incomplete, self.start, self.end)
                self.assertEqual((code, result["status"]), (0, "PARTIAL"))
                self.assert_provenance(result, self.before, incomplete)
                self.assertEqual(result["analyzers"]["javaparser"]["counts"], {"added": 0, "removed": 0, "retained": 2})
                wala = result["analyzers"]["wala"]
                self.assertEqual((wala["before"]["status"], wala["after"]["status"]), ("FOUND", "PARTIAL"))
                self.assertEqual(wala["after"]["reasons"], ["WALA_METHOD_REACHABILITY_UNAVAILABLE"])
                self.assert_withheld(wala, retained=expected_retained)

    def assert_withheld(self, delta, retained):
        self.assertEqual((delta["status"], delta["added"], delta["removed"]), ("PARTIAL", None, None))
        self.assertEqual(delta["counts"], {"added": None, "removed": None, "retained": retained})
        self.assertEqual(len(delta["retained"]), retained)

    def test_real_paths_respect_depth_and_path_caps(self):
        for option, reason, depth, paths, retained in (("--max-depth", "DEPTH_LIMIT", 2, 20, 0),
                                                       ("--max-paths", "PATH_LIMIT", 12, 1, 1)):
            with self.subTest(option=option):
                code, result = self.invoke(self.before, self.relocated, self.start, self.end,
                                           option, str(depth if option == "--max-depth" else paths))
                self.assertEqual((code, result["status"]), (0, "PARTIAL"))
                self.assert_provenance(result, self.before, self.relocated, depth, paths)
                for delta in result["analyzers"].values():
                    self.assert_withheld(delta, retained)
                    self.assertEqual(delta["before"]["reasons"], [reason])
                    self.assertEqual(delta["after"]["reasons"], [reason])

    def test_edge_visit_cap(self):
        def expand_one_analyzer(body):
            tool = body["tools"]["javaparser"]
            frontier = [self.start]
            for depth in range(6):
                next_level = [dict(self.start, name=f"stage_{depth}_{index}") for index in range(6)]
                tool["methods"].extend(next_level)
                tool["calls"].extend({"caller": caller, "target": target, "kind": "declared-call", "source": PRIVATE}
                                     for caller in frontier for target in next_level)
                frontier = next_level

        expanded = self.reissue(self.before, "expanded.json", expand_one_analyzer)
        code, result = self.invoke(self.before, expanded, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "PARTIAL"))
        self.assert_provenance(result, self.before, expanded)
        partial = result["analyzers"]["javaparser"]
        self.assert_withheld(partial, retained=2)
        self.assertEqual(partial["after"]["reasons"], ["EDGE_VISIT_LIMIT"])
        self.assertEqual(result["analyzers"]["wala"]["status"], "UNCHANGED")

    def test_analyzer_paths_and_corroboration_are_independent(self):
        _, bridge, _, _, _, finish, _ = LAYOUTS[0].methods()

        def split_evidence(body):
            for name, tool in body["tools"].items():
                tool["calls"] = [site for site in tool["calls"]
                                 if (site["caller"] != bridge if name == "javaparser" else site["target"] != finish)]

        split = self.reissue(self.before, "split.json", split_evidence)
        code, result = self.invoke(self.before, split, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "CHANGED"))
        self.assert_provenance(result, self.before, split)
        for delta in result["analyzers"].values():
            self.assertEqual(delta["after"]["status"], "NO_PATH")
            self.assertEqual(delta["counts"], {"added": 0, "removed": 2, "retained": 0})

        def remove_wala_finish_edges(body):
            tool = body["tools"]["wala"]
            tool["calls"] = [site for site in tool["calls"] if site["target"] != finish]

        one_tool = self.reissue(self.before, "one-tool.json", remove_wala_finish_edges)
        code, result = self.invoke(self.before, one_tool, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "CHANGED"))
        self.assert_provenance(result, self.before, one_tool)
        parser, wala = (result["analyzers"][name] for name in KINDS)
        self.assertEqual((parser["status"], parser["counts"]), ("UNCHANGED", {"added": 0, "removed": 0, "retained": 2}))
        self.assertEqual(wala["counts"], {"added": 0, "removed": 2, "retained": 0})
        for pair in parser["retained"]:
            self.assertEqual(pair["before"]["methods"], pair["after"]["methods"])
            self.assertEqual(pair["before"]["edges"][-1]["commonEvidence"], list(KINDS))
            self.assertNotIn("commonEvidence", pair["after"]["edges"][-1])

    def test_absent_wrong_scope_and_unsupported_inputs_never_publish_evidence(self):
        foreign = self.reissue(self.after, "foreign.json", lambda body: body["metadata"].update(repository="other/repo"))
        foreign = replace(foreign, approval=dict(foreign.approval,
                                                 buildIdentity=dict(foreign.approval["buildIdentity"], repository="other/repo")))
        unsupported = self.reissue(self.before, "future.json", lambda body: body.update(schema="jjamtong.methods.v2"))
        missing_graph = self.reissue(self.after, "missing-graph.json", lambda body: body["tools"]["wala"].pop("calls"))
        empty_graph = self.reissue(self.before, "empty-graph.json", lambda body: body["tools"]["javaparser"].update(methods=[]))
        cases = (
            (self.before, replace(self.after, approval=None), self.end, "UNKNOWN", "READ_APPROVAL_MISSING", "after"),
            (self.before, replace(self.after, path=None), self.end, "UNKNOWN", "PUBLICATION_MISSING", "after"),
            (self.before, self.after, None, "UNKNOWN", "ENDPOINT_MISSING", "before"),
            (self.before, self.after, {"module": self.end["module"]}, "UNKNOWN", "ENDPOINT_MISSING", "before"),
            (self.before, self.after, dict(self.end, descriptor="(J)J"), "UNKNOWN", "ENDPOINT_NOT_UNIQUELY_INDEXED", "before"),
            (self.before, self.after, dict(self.end, module="other"), "MISMATCH", "APPROVED_SCOPE_MISMATCH", "before"),
            (self.before, foreign, self.end, "MISMATCH", "COMPARISON_BUILD_SCOPE_MISMATCH", None),
            (self.before, unsupported, self.end, "UNSUPPORTED", "EXPECTED_METHODS_V1_PUBLICATION", "after"),
            (self.before, missing_graph, self.end, "UNKNOWN", "GRAPH_EVIDENCE_UNAVAILABLE", "after"),
            (empty_graph, self.after, self.end, "UNKNOWN", "GRAPH_EVIDENCE_UNAVAILABLE", "before"),
        )
        for before, after, end, status, reason, side in cases:
            with self.subTest(reason=reason, end=end):
                self.assert_rejection(self.invoke(before, after, self.start, end), status, reason, side)

    def test_local_read_and_input_bounds(self):
        unreadable = self.scratch / "unreadable.json"
        unreadable.write_bytes(self.after.path.read_bytes())
        unreadable.chmod(0)
        self.assert_rejection(self.invoke(self.before, replace(self.after, path=unreadable), self.start, self.end),
                              "UNKNOWN", "PUBLICATION_UNREADABLE", "after")
        fifo = self.scratch / "publication-pipe"
        os.mkfifo(fifo)
        self.assert_rejection(self.invoke(replace(self.before, path=fifo), self.after, self.start, self.end),
                              "UNSUPPORTED", "EXPECTED_REGULAR_FILE", "before")
        large = self.scratch / "oversize.json"
        with large.open("wb") as stream:
            stream.truncate(10 * 1024 * 1024 + 1)
        self.assert_rejection(self.invoke(self.before, replace(self.after, path=large), self.start, self.end),
                              "UNSUPPORTED", "PUBLICATION_BYTE_LIMIT", "after")
        self.assert_rejection(self.invoke(self.before, self.after, self.start, self.end, "--max-paths", "21"),
                              "UNSUPPORTED", "INVALID_SEARCH_BUDGET", "before")
        self.assert_rejection(self.invoke(self.before, self.after, self.start, self.end, "--max-depth", "13"),
                              "UNSUPPORTED", "INVALID_SEARCH_BUDGET", "before")
        self.assert_rejection(self.invoke(self.before, self.after, self.start, self.end, "--before-analysis", PRIVATE),
                              "UNSUPPORTED", "INVALID_ARGUMENTS")

    def test_package_export_and_fingerprints_do_not_echo_build_paths(self):
        from jjamtong.tools.analysis_reuse import compare_call_paths

        private = self.reissue(self.before, "private.json", lambda body: body["metadata"].update(build=PRIVATE))
        private = replace(private, approval=dict(private.approval,
                                                 buildIdentity=dict(private.approval["buildIdentity"], build=PRIVATE)))
        code, result = self.invoke(private, self.after, self.start, self.end)
        self.assertEqual((code, result["status"]), (0, "CHANGED"))
        self.assert_provenance(result, private, self.after)
        self.assertEqual(compare_call_paths(private.path, private.approval, self.after.path, self.after.approval,
                                            tuple(self.start.values()), tuple(self.end.values())), result)

    def test_real_java_module_with_embedded_absolute_path(self):
        layout = replace(LAYOUTS[0], module=f"services/relay+{PRIVATE}")
        before, after = self.assert_real_replacement(layout)
        start, _, _, _, _, end, _ = layout.methods()
        self.assert_rejection(self.invoke(before, self.after, start, end),
                              "MISMATCH", "COMPARISON_BUILD_SCOPE_MISMATCH")

        reference = module_reference(layout.module)
        self.assert_rejection(self.invoke(before, after, dict(start, module=reference), end),
                              "MISMATCH", "APPROVED_SCOPE_MISMATCH", "before")
        identity = dict(before.approval["buildIdentity"], module=reference)
        wrong = replace(before, approval=dict(before.approval, buildIdentity=identity))
        self.assert_rejection(self.invoke(wrong, after, start, end), "MISMATCH", "BUILD_IDENTITY_MISMATCH", "before")

    def test_real_java_relative_module_with_parentheses_and_reference_descriptors(self):
        layout = replace(LAYOUTS[1], module="services/dispatch (legacy)",
                         descriptor="([Ljava/lang/String;)[Ljava/lang/String;", java_type="String[]", main_argument="args")
        self.assert_real_replacement(layout)

    def test_real_java_currency_and_combining_marks_in_identifiers(self):
        layout = replace(LAYOUTS[0], module="warehouse/workers",
                         names=("send", "dispatch", "normal€", "expre\u0301ss", "audit", "receive", "park"))
        self.assert_real_replacement(layout)

    def test_real_java_plus_in_relative_module(self):
        self.assert_real_replacement(replace(LAYOUTS[1], module="service+test/relay"))

    def test_real_java_combining_mark_and_at_sign_in_relative_modules(self):
        for layout, module in zip(LAYOUTS, ("services/cafe\u0301", "services/payments@blue")):
            with self.subTest(module=module):
                self.assert_real_replacement(replace(layout, module=module))

    def test_real_java_module_starting_with_hyphen(self):
        layout = replace(LAYOUTS[0], module="-relay")
        before, after = self.assert_real_replacement(layout, separate_module=True)
        start, _, _, _, _, end, _ = layout.methods()
        self.assert_rejection(self.invoke(before, after, start, {"module": layout.module}, separate_module=True),
                              "UNKNOWN", "ENDPOINT_MISSING", "before")
        self.assert_rejection(self.invoke(before, after, start, end, "--to-module=-other", separate_module=True),
                              "UNSUPPORTED", "INVALID_ARGUMENTS")

    def assert_real_replacement(self, layout, *, separate_module=False):
        before, _ = publish(self.java, self.versions, layout, "before")
        after, _ = publish(self.java, self.versions, layout, "after", change=True)
        start, bridge, old, new, stable, end, _ = layout.methods()
        if not separate_module:
            for publication in (before, after):
                code, lookup = invoke_call_paths(publication.path, publication.approval, start, end, module_process=True)
                self.assertEqual((code, lookup["status"]), (0, "FOUND"))
                self.assertEqual(lookup["provenance"]["analysisSha256"], publication.approval["analysisSha256"])
                self.assertEqual(lookup["analyzers"]["javaparser"]["paths"][0]["methods"][0], start)
        code, result = self.invoke(before, after, start, end, separate_module=separate_module)
        self.assertEqual((code, result["status"]), (0, "CHANGED"))
        self.assert_provenance(result, before, after)
        for delta in result["analyzers"].values():
            self.assertEqual(delta["counts"], {"added": 1, "removed": 1, "retained": 1})
            self.assertEqual(delta["added"][0]["methods"], displayed_methods(start, bridge, new, end))
            self.assertEqual(delta["removed"][0]["methods"], displayed_methods(start, bridge, old, end))
            for route in delta["retained"][0].values():
                self.assertEqual(route["methods"], displayed_methods(start, bridge, stable, end))
        return before, after

    def test_cli_rejects_unsafe_method_fields_on_published_routes(self):
        _, _, old, new, _, _, _ = LAYOUTS[0].methods()
        private_type = f"Lasset={PRIVATE.removesuffix('.java')};"

        def with_unsafe_identity(fixture, method, field, value):
            def edit(body):
                for tool in body["tools"].values():
                    methods = tool["methods"] + [edge[side] for edge in tool["calls"] for side in ("caller", "target")]
                    for row in methods:
                        if all(row[key] == method[key] for key in KEY_FIELDS):
                            row[field] = value

            return self.reissue(fixture, "unsafe-method.json", edit)

        for field, value in (("descriptor", f"({private_type})I"),
                             ("class", old["class"] + "=Source"), ("name", old["name"] + "=Source")):
            with self.subTest(field=field):
                unsafe = with_unsafe_identity(self.before, old, field, value)
                for after in (unsafe, self.after):
                    self.assert_rejection(self.invoke(unsafe, after, self.start, self.end),
                                          "UNSUPPORTED", "UNSAFE_METHOD_DISPLAY")
        unsafe = with_unsafe_identity(self.after, new, "descriptor", f"(I)[{private_type}")
        self.assert_rejection(self.invoke(self.before, unsafe, self.start, self.end),
                              "UNSUPPORTED", "UNSAFE_METHOD_DISPLAY")


if __name__ == "__main__":
    unittest.main()
