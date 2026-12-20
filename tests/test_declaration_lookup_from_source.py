"""Regression coverage for looking up a declaration in an approved source index."""

from copy import deepcopy
from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.method_evidence.declaration_lookup import lookup_declaration_from_source
from jjamtong.tools.method_evidence.evidence import (
    MAX_BYTES, create_index, digest, file_digest, source_digest,
)


@dataclass(frozen=True)
class Layout:
    module_dir: str
    source_dir: str
    source: str
    key: tuple[str, str, str, str]
    overload: str
    line: int
    body: str


LAYOUTS = (
    Layout("services/catalog", "src/main/java", "catalog/stock/Stock.java",
           ("catalog", "catalog.stock.Stock", "load", "(I)V"), "(Ljava/lang/String;)V", 4,
           "package catalog.stock;\nclass Stock {\n\n"
           "    void load(int count) {}\n    void load(String name) {}\n}\n"),
    Layout("ledger", "build/generated sources/rates", "Rate.java",
           ("ledger:rates", "pricing.Rate$Entry", "quote", "(J)I"), "(D)I", 5,
           "package pricing;\nclass Rate {\n    static class Entry {\n\n"
           "        int quote(long units) { return 0; }\n"
           "        int quote(double units) { return 0; }\n    }\n}\n"),
)


def symbol(key: tuple[str, str, str, str]) -> dict[str, str]:
    fields = ("module", "class", "name", "descriptor")
    return dict(zip(fields, key))


def declaration(layout):
    return {**symbol(layout.key), "source": layout.source, "line": layout.line}


def produce(layout=LAYOUTS[0], *, declarations=None, run_id="analysis-17",
            artifact_bytes=b"synthetic artifact", analyzer_version="synthetic-parser-1",
            adapter_version="synthetic-adapter", analyzer_settings=None):
    """Feed synthetic files and analyzer metadata through the real index producer."""
    analyzer_settings = analyzer_settings or {}
    with TemporaryDirectory() as directory:
        module = Path(directory) / layout.module_dir
        sources = module / layout.source_dir
        source = sources / layout.source
        source.parent.mkdir(parents=True)
        source.write_text(layout.body, encoding="utf-8")
        artifact = module / "application.jar"
        artifact.write_bytes(artifact_bytes)
        identity = {
            "repository": "example/" + layout.key[0],
            "revision": "synthetic-revision",
            "build": "synthetic-build",
            "module": layout.key[0],
            "artifactSha256": file_digest(artifact),
        }
        manifest = dict(identity, sourceState="clean", sourceFiles=[
            {"path": layout.source, "sha256": file_digest(source)},
        ])
        method = symbol(layout.key)
        bytecode_only = {**method, "name": "bytecodeOnly"}
        if declarations is None:
            declarations = [
                declaration(layout),
                {**declaration(layout), "descriptor": layout.overload, "line": layout.line + 1},
            ]
        analysis = {
            "schema": "jjamtong.methods.v1",
            "module": layout.key[0],
            "metadata": identity,
            "input": {"artifactSha256": identity["artifactSha256"],
                      "sourceTreeSha256": source_digest(sources)},
            "scope": {"includePackage": layout.key[1].split(".")[0]},
            "provenance": {"adapterVersion": adapter_version},
            "tools": {
                "javaparser": {
                    **analyzer_settings.get("javaparser", {}),
                    "version": analyzer_version,
                    "methods": declarations,
                    "calls": [{"caller": method, "target": method, "kind": "declared-call",
                               "source": layout.source, "line": 77}],
                },
                "wala": {
                    **analyzer_settings.get("wala", {}),
                    "version": "synthetic-wala", "calls": [], "methods": [
                        {**method, "source": "bytecode/Other.java", "line": 81},
                        {**bytecode_only, "source": "bytecode/Generated.java", "line": 82},
                    ],
                },
            },
            "limitations": [],
        }
        index = create_index(analysis, manifest, artifact, sources, run_id)
    # Model approval before a separate lookup, with build identity from the selected build.
    approval = {"approved_build_identity": identity, "approved_analysis_run_id": run_id,
                "approved_index_sha256": index["indexSha256"]}
    return index, approval


def rehash(index):
    """Model a malformed input with a self-consistent outer digest."""
    index.pop("indexSha256", None)
    index["indexSha256"] = digest(index)
    return index["indexSha256"]


class DeclarationFromSourceTest(unittest.TestCase):
    def assert_outcome(self, index, key, approval, status, reason):
        self.assertEqual(lookup_declaration_from_source(index, key, **approval),
                         {"status": status, "reason": reason})

    def test_producer_output_preserves_the_source_root_and_declaration_provenance(self):
        for number, layout in enumerate(LAYOUTS, start=1):
            analyzer_version = f"synthetic-parser-{number}"
            index, approval = produce(layout, analyzer_version=analyzer_version)
            with self.subTest(source_dir=layout.source_dir), \
                 patch("builtins.open", side_effect=AssertionError("file read")), \
                 patch.object(Path, "open", side_effect=AssertionError("file read")), \
                 patch("os.open", side_effect=AssertionError("file read")), \
                 patch("socket.socket", side_effect=AssertionError("network access")), \
                 patch("socket.create_connection", side_effect=AssertionError("network access")):
                result = lookup_declaration_from_source(index, list(layout.key), **approval)
                self.assertEqual(result, {
                    "status": "MATCHED", "source": layout.source, "line": layout.line,
                    "pathBasis": "source-root", "lineKind": "declaration", "analyzer": "javaparser",
                    "analyzerVersion": analyzer_version, "adapterVersion": "synthetic-adapter",
                    "analysisRunId": approval["approved_analysis_run_id"],
                    "indexSha256": approval["approved_index_sha256"],
                    "configSha256": index["configSha256"], "sourceTreeSha256": index["input"]["sourceTreeSha256"],
                })

    def test_exact_overload_with_no_fallback_to_calls_or_bytecode(self):
        for layout in LAYOUTS:
            index, approval = produce(layout)
            with self.subTest(module=layout.key[0]):
                overload = lookup_declaration_from_source(index, (*layout.key[:3], layout.overload), **approval)
                self.assertEqual(overload["status"], "MATCHED")
                self.assertEqual(overload["line"], layout.line + 1)
                for absent in ((*layout.key[:3], "(Z)V"), (*layout.key[:2], "bytecodeOnly", layout.key[3]),
                               (layout.key[0], "Other", *layout.key[2:])):
                    self.assert_outcome(index, absent, approval, "NOT_INDEXED", "DECLARATION_NOT_INDEXED")
                self.assert_outcome(index, layout.key[:3], approval, "UNSUPPORTED", "INVALID_METHOD_KEY")
                missing, missing_approval = produce(layout, declarations=[])
                self.assert_outcome(missing, layout.key, missing_approval,
                                    "NOT_INDEXED", "DECLARATION_NOT_INDEXED")

    def test_requires_independent_approval_of_all_three_inputs(self):
        layout = LAYOUTS[0]
        index, approval = produce(layout)
        for field in approval:
            with self.subTest(field=field):
                incomplete = {key: value for key, value in approval.items() if key != field}
                self.assert_outcome(index, layout.key, incomplete, "MISSING", "INDEX_APPROVAL_NOT_PROVIDED")
        for malformed in (
            {"approved_build_identity": {"module": layout.key[0]}},
            {"approved_analysis_run_id": "../analysis-17"},
            {"approved_index_sha256": "g" * 64},
            {"approved_index_sha256": True},
        ):
            with self.subTest(malformed=malformed):
                self.assert_outcome(index, layout.key, dict(approval, **malformed),
                                    "UNSUPPORTED", "INVALID_INDEX_APPROVAL")

    def test_exact_build_including_artifact_and_method_module(self):
        layout = LAYOUTS[0]
        index, approval = produce(layout)
        identity = approval["approved_build_identity"]
        for field in identity:
            different = dict(identity, **{field: "b" * 64 if field == "artifactSha256" else "other"})
            with self.subTest(field=field):
                self.assert_outcome(index, layout.key, dict(approval, approved_build_identity=different),
                                    "MISMATCH", "BUILD_IDENTITY_MISMATCH")
        other_artifact, _ = produce(layout, artifact_bytes=b"another artifact for the same named build")
        self.assert_outcome(other_artifact, layout.key, approval, "MISMATCH", "BUILD_IDENTITY_MISMATCH")
        self.assert_outcome(index, ("archive", *layout.key[1:]), approval,
                            "MISMATCH", "METHOD_MODULE_MISMATCH")
        uppercase = dict(identity, artifactSha256=identity["artifactSha256"].upper())
        self.assertEqual(lookup_declaration_from_source(index, layout.key,
                         **dict(approval, approved_build_identity=uppercase))["status"], "MATCHED")

    def test_run_id_and_fingerprint_independently_reject_other_indexes(self):
        layout = LAYOUTS[0]
        index, approval = produce(layout)
        other_run, other_approval = produce(layout, run_id="analysis-18")
        self.assert_outcome(other_run, layout.key,
                            dict(other_approval, approved_analysis_run_id=approval["approved_analysis_run_id"]),
                            "MISMATCH", "ANALYSIS_RUN_MISMATCH")
        replacement, replacement_approval = produce(layout, analyzer_version="synthetic-parser-replacement",
                                                    adapter_version="synthetic-adapter-replacement")
        self.assertEqual(index["buildIdentity"], replacement["buildIdentity"])
        self.assertEqual(index["analysisRunId"], replacement["analysisRunId"])
        self.assert_outcome(replacement, layout.key, approval, "MISMATCH", "INDEX_DIGEST_MISMATCH")
        result = lookup_declaration_from_source(replacement, layout.key, **replacement_approval)
        self.assertEqual((result["status"], result["analyzerVersion"], result["adapterVersion"]),
                         ("MATCHED", "synthetic-parser-replacement", "synthetic-adapter-replacement"))

    def test_validates_the_body_and_configuration_before_lookup(self):
        layout = LAYOUTS[0]
        index, approval = produce(layout)
        edited = deepcopy(index)
        edited["staticEvidence"]["javaparser"]["methods"][0]["line"] = 99
        self.assert_outcome(edited, layout.key, approval, "UNKNOWN", "INVALID_METHOD_INDEX")

        edited = deepcopy(index)
        edited["config"]["scope"]["includePackage"] = "elsewhere"
        config_approval = dict(approval, approved_index_sha256=rehash(edited))
        self.assert_outcome(edited, layout.key, config_approval, "UNKNOWN", "INVALID_METHOD_INDEX")

        edited = deepcopy(index)
        edited["buildIdentity"] = []
        malformed_approval = dict(approval, approved_index_sha256=rehash(edited))
        self.assert_outcome(edited, layout.key, malformed_approval, "UNKNOWN", "INVALID_METHOD_INDEX")

    def test_matched_declaration_requires_one_exact_key_in_the_combined_inventory(self):
        for layout in LAYOUTS:
            row = declaration(layout)
            index, approval = produce(layout, declarations=[
                row, row.copy(),
                {**row, "descriptor": layout.overload, "line": layout.line + 1},
            ])
            overload = (*layout.key[:3], layout.overload)
            repeated = lookup_declaration_from_source(index, layout.key, **approval)
            self.assertEqual((repeated["status"], repeated["source"], repeated["line"]),
                             ("MATCHED", layout.source, layout.line))
            for affected, retained in ((layout.key, overload), (overload, layout.key)):
                for count in (0, 2):
                    with self.subTest(module=layout.key[0], affected=affected, count=count):
                        edited = deepcopy(index)
                        selected = symbol(affected)
                        others = [item for item in edited["methods"] if item != selected]
                        edited["methods"] = others + [selected] * count
                        changed = {**approval, "approved_index_sha256": rehash(edited)}
                        self.assert_outcome(edited, affected, approval, "MISMATCH", "INDEX_DIGEST_MISMATCH")
                        self.assert_outcome(edited, affected, changed, "UNKNOWN", "INCONSISTENT_METHOD_INVENTORY")
                        self.assertEqual(lookup_declaration_from_source(edited, retained, **changed)["status"],
                                         "MATCHED")

    def test_package_scope_applies_to_exact_analyzer_membership(self):
        for layout in LAYOUTS:
            index, approval = produce(layout)
            class_name = layout.key[1]
            package = class_name.rsplit(".", 1)[0]
            scopes = (
                ({"includePackage": package, "excludedPackages": []}, True),
                ({"includePackage": class_name, "excludedPackages": []}, True),
                ({"includePackage": package, "excludedPackages": [package[:-1]]}, True),
                ({"includePackage": package[:-1], "excludedPackages": []}, False),
                ({"includePackage": "unrelated.package", "excludedPackages": []}, False),
                ({"includePackage": package, "excludedPackages": [class_name]}, False),
                ({"includePackage": class_name, "excludedPackages": [package]}, False),
            )
            overload = (*layout.key[:3], layout.overload)
            bytecode_only = (*layout.key[:2], "bytecodeOnly", layout.key[3])
            unlisted = (*layout.key[:3], "(Z)V")
            for scope, includes_class in scopes:
                edited = deepcopy(index)
                edited["config"]["scope"] = scope
                edited["configSha256"] = digest(edited["config"])
                changed = {**approval, "approved_index_sha256": rehash(edited)}
                for key in (overload, bytecode_only, unlisted):
                    with self.subTest(module=layout.key[0], scope=scope, key=key):
                        self.assert_outcome(edited, key, approval, "MISMATCH", "INDEX_DIGEST_MISMATCH")
                        if key == unlisted or (includes_class and key == bytecode_only):
                            self.assert_outcome(edited, key, changed, "NOT_INDEXED", "DECLARATION_NOT_INDEXED")
                        elif not includes_class:
                            self.assert_outcome(edited, key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")
                        else:
                            result = lookup_declaration_from_source(edited, key, **changed)
                            self.assertEqual((result["status"], result["source"], result["line"]),
                                             ("MATCHED", layout.source, layout.line + 1))

    def test_combined_inventory_follows_exact_union_of_available_analyzers(self):
        matched = ("MATCHED", None)
        not_indexed = ("NOT_INDEXED", "DECLARATION_NOT_INDEXED")
        inconsistent = ("UNKNOWN", "INCONSISTENT_METHOD_INVENTORY")
        partial = ("PARTIAL", "MISSING_DECLARATION_LOCATION")
        missing = ("MISSING", "DECLARATIONS_NOT_PROVIDED")
        unsupported = ("UNSUPPORTED", "EXPECTED_DECLARATION_LIST")
        # For each pair of analyzer states, compare zero, one and two combined rows.
        cases = (
            ("present", "absent", (inconsistent, matched, inconsistent)),
            ("present", "present", (inconsistent, matched, inconsistent)),
            ("absent", "present", (inconsistent, not_indexed, inconsistent)),
            ("absent", "absent", (not_indexed, inconsistent, inconsistent)),
            ("partial", "absent", (inconsistent, partial, inconsistent)),
            ("present", "missing", (inconsistent, matched, inconsistent)),
            ("present", "missing adapter", (inconsistent, matched, inconsistent)),
            ("absent", "missing", (not_indexed, not_indexed, inconsistent)),
            ("absent", "malformed", (not_indexed, not_indexed, inconsistent)),
            ("absent", "malformed adapter", (not_indexed, not_indexed, inconsistent)),
            ("missing", "present", (inconsistent, missing, inconsistent)),
            ("malformed", "present", (inconsistent, unsupported, inconsistent)),
            ("missing", "absent", (missing, missing, inconsistent)),
            ("malformed", "absent", (unsupported, unsupported, inconsistent)),
            ("missing", "missing", (missing, missing, inconsistent)),
            ("malformed", "malformed", (unsupported, unsupported, inconsistent)),
        )
        for layout in LAYOUTS:
            index, approval = produce(layout)
            overload = (*layout.key[:3], layout.overload)
            selected = symbol(overload)
            for parser_state, wala_state, outcomes in cases:
                for count, (status, reason) in enumerate(outcomes):
                    with self.subTest(module=layout.key[0], parser=parser_state, wala=wala_state, count=count):
                        edited = deepcopy(index)
                        tools = edited["staticEvidence"]
                        parser, wala = tools["javaparser"], tools["wala"]
                        if parser_state == "missing":
                            del parser["methods"]
                        elif parser_state == "malformed":
                            parser["methods"] = {}
                        elif parser_state in {"absent", "partial"}:
                            parser["methods"] = [row for row in parser["methods"]
                                                 if row["descriptor"] != layout.overload]
                            if parser_state == "partial":
                                parser["methods"].append(selected)
                        if wala_state == "missing":
                            del wala["methods"]
                        elif wala_state == "malformed":
                            wala["methods"] = {}
                        elif wala_state == "missing adapter":
                            del tools["wala"]
                        elif wala_state == "malformed adapter":
                            tools["wala"] = []
                        elif wala_state == "present":
                            wala["methods"].append(selected)
                        edited["methods"] = [row for row in edited["methods"] if row != selected] + [selected] * count
                        changed = {**approval, "approved_index_sha256": rehash(edited)}
                        if changed["approved_index_sha256"] != approval["approved_index_sha256"]:
                            self.assert_outcome(edited, overload, approval, "MISMATCH", "INDEX_DIGEST_MISMATCH")
                        if status == "MATCHED":
                            result = lookup_declaration_from_source(edited, overload, **changed)
                            self.assertEqual((result["status"], result["source"], result["line"]),
                                             (status, layout.source, layout.line + 1))
                        else:
                            self.assert_outcome(edited, overload, changed, status, reason)
                        if parser_state not in {"missing", "malformed"}:
                            result = lookup_declaration_from_source(edited, layout.key, **changed)
                            self.assertEqual((result["status"], result["line"]), ("MATCHED", layout.line))

    def test_scope_checks_exact_keys_with_incomplete_analyzer_inventories(self):
        for layout in LAYOUTS:
            index, approval = produce(layout)
            tools = index["staticEvidence"]
            parser, wala = tools["javaparser"], tools["wala"]
            package = layout.key[1].rsplit(".", 1)[0]
            overload = (*layout.key[:3], layout.overload)
            wala_only = (*layout.key[:2], "bytecodeOnly", layout.key[3])
            unlisted = (*layout.key[:3], "(Z)V")
            parser_without_rows = {field: value for field, value in parser.items() if field != "methods"}
            parser_without_overload = {**parser, "methods": [
                row for row in parser["methods"] if row["descriptor"] != layout.overload
            ]}
            evidence_cases = (
                ("parser absent", {"wala": wala}, "MISSING", "JAVAPARSER_NOT_PROVIDED"),
                ("parser malformed", {**tools, "javaparser": []}, "UNKNOWN", "INVALID_JAVAPARSER_EVIDENCE"),
                ("parser rows absent", {**tools, "javaparser": parser_without_rows},
                 "MISSING", "DECLARATIONS_NOT_PROVIDED"),
                ("parser rows malformed", {**tools, "javaparser": {**parser, "methods": {}}},
                 "UNSUPPORTED", "EXPECTED_DECLARATION_LIST"),
                ("wala absent", {"javaparser": parser_without_overload},
                 "NOT_INDEXED", "DECLARATION_NOT_INDEXED"),
                ("wala rows malformed", {"javaparser": parser_without_overload, "wala": {**wala, "methods": {}}},
                 "NOT_INDEXED", "DECLARATION_NOT_INDEXED"),
                ("both absent", None, "MISSING", "JAVAPARSER_NOT_PROVIDED"),
                ("both malformed", [], "UNKNOWN", "INVALID_JAVAPARSER_EVIDENCE"),
            )
            for state, static_evidence, status, reason in evidence_cases:
                for scope, excludes_class in (
                    ({"includePackage": package}, False),
                    ({"includePackage": "unrelated.package"}, True),
                    ({"includePackage": package, "excludedPackages": [layout.key[1]]}, True),
                ):
                    edited = deepcopy(index)
                    edited["staticEvidence"] = static_evidence
                    edited["config"]["scope"] = scope
                    edited["configSha256"] = digest(edited["config"])
                    changed = {**approval, "approved_index_sha256": rehash(edited)}
                    for key, listed in ((overload, True), (wala_only, True), (unlisted, False)):
                        with self.subTest(layout=layout.module_dir, state=state, scope=scope, key=key):
                            self.assertEqual(symbol(key) in edited["methods"], listed)
                            if excludes_class and listed:
                                self.assert_outcome(edited, key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")
                            else:
                                self.assert_outcome(edited, key, changed, status, reason)

    def test_provenance_must_agree_before_any_declaration_outcome(self):
        copies = tuple(
            (path, field, value)
            for analyzer in ("javaparser", "wala")
            for path in (("staticEvidence", analyzer), ("config", "tools", analyzer))
            for field, value in (
                ("version", "changed-parser"),
                ("algorithm", "changed-algorithm"),
                ("entrypoints", []),
                ("reflectionPolicy", "changed-policy"),
            )
        ) + (
            (("provenance",), "adapterVersion", "changed-adapter"),
            (("config",), "adapter", "changed-adapter"),
            (("input",), "artifactSha256", "f" * 64),
            (("config", "scope"), "includePackage", "unrelated.package"),
        )
        for layout in LAYOUTS:
            settings = {"algorithm": "synthetic-resolution", "entrypoints": [symbol(layout.key)],
                        "reflectionPolicy": "synthetic-no-reflection"}
            row = declaration(layout)
            cases = (
                (None, "MATCHED", None),
                ([], "NOT_INDEXED", "DECLARATION_NOT_INDEXED"),
                ([symbol(layout.key)], "PARTIAL", "MISSING_DECLARATION_LOCATION"),
                ([row, {**row, "line": layout.line + 1}], "AMBIGUOUS", "CONFLICTING_DECLARATION_LOCATIONS"),
                ([{**row, "source": "../Outside.java"}], "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
            )
            for rows, status, reason in cases:
                index, approval = produce(layout, declarations=rows, analyzer_settings={"javaparser": settings})
                if status == "MATCHED":
                    self.assertEqual(lookup_declaration_from_source(index, layout.key, **approval)["status"], status)
                else:
                    self.assert_outcome(index, layout.key, approval, status, reason)
                for path, field, value in copies:
                    with self.subTest(module=layout.key[0], original_status=status, path=path, field=field):
                        edited = deepcopy(index)
                        section = edited
                        for part in path:
                            section = section[part]
                        section[field] = value
                        edited["configSha256"] = digest(edited["config"])
                        changed = {**approval, "approved_index_sha256": rehash(edited)}
                        self.assert_outcome(edited, layout.key, approval, "MISMATCH", "INDEX_DIGEST_MISMATCH")
                        self.assert_outcome(edited, layout.key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_analyzer_setting_shapes_require_valid_producer_metadata(self):
        for layout in LAYOUTS:
            entrypoint = symbol(layout.key)
            wala_only = (*layout.key[:2], "bytecodeOnly", layout.key[3])
            settings = {
                "javaparser": {"algorithm": "symbol-resolution", "entrypoints": [entrypoint]},
                "wala": {"algorithm": "CHA", "entrypoints": [symbol(wala_only)], "reflectionPolicy": "disabled"},
            }
            index, approval = produce(layout, analyzer_settings=settings)
            for analyzer, key, original_status in (
                ("javaparser", layout.key, "MATCHED"),
                ("wala", wala_only, "NOT_INDEXED"),
            ):
                for parser_rows_available in (True, False):
                    control = deepcopy(index)
                    if not parser_rows_available:
                        del control["staticEvidence"]["javaparser"]["methods"]
                    current_approval = {**approval, "approved_index_sha256": rehash(control)}
                    self.assertEqual(lookup_declaration_from_source(control, key, **current_approval)["status"],
                                     original_status if parser_rows_available else "MISSING")
                    for field, value, corrupt_config in (
                        ("version", None, True),
                        ("version", "", True),
                        ("algorithm", False, True),
                        ("algorithm", [], True),
                        ("entrypoints", {}, True),
                        ("entrypoints", [None], True),
                        ("entrypoints", [{**entrypoint, "descriptor": False}], True),
                        ("entrypoints", tuple(settings[analyzer]["entrypoints"]), False),
                        ("reflectionPolicy", 0, True),
                    ):
                        with self.subTest(layout=layout.module_dir, analyzer=analyzer,
                                          parser_rows_available=parser_rows_available, field=field, value=value):
                            edited = deepcopy(control)
                            edited["staticEvidence"][analyzer][field] = value
                            if corrupt_config:
                                edited["config"]["tools"][analyzer][field] = value
                                edited["configSha256"] = digest(edited["config"])
                            changed = {**approval, "approved_index_sha256": rehash(edited)}
                            self.assert_outcome(edited, key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_index_provenance_precedes_javaparser_evidence_classification(self):
        corruptions = (
            (("input",), "artifactSha256", "f" * 64),
            (("input",), "artifactSha256", None),
            (("input",), "sourceTreeSha256", "invalid-digest"),
            (("config",), "schema", "jjamtong.methods.v2"),
            (("config",), "schema", None),
            (("config",), "scope", None),
            (("config",), "scope", []),
            (("config",), "scope", {"excludedPackages": []}),
            (("config", "scope"), "includePackage", ""),
            (("config", "scope"), "includePackage", []),
            (("config", "scope"), "excludedPackages", "unrelated.package"),
            (("config", "scope"), "excludedPackages", [None]),
            (("config",), "adapter", "other-adapter"),
            (("config",), "tools", []),
            (("config", "tools", "javaparser"), "algorithm", None),
            (("config", "tools", "wala"), "reflectionPolicy", None),
            (("config", "tools"), "wala", None),
        )
        for layout in LAYOUTS:
            index, approval = produce(layout)
            tools = index["staticEvidence"]
            parser = tools["javaparser"]
            parser_without_rows = {field: value for field, value in parser.items() if field != "methods"}
            evidence_cases = (
                ("present", tools, "MATCHED", None),
                ("parser absent", {"wala": tools["wala"]}, "MISSING", "JAVAPARSER_NOT_PROVIDED"),
                ("tools absent", None, "MISSING", "JAVAPARSER_NOT_PROVIDED"),
                ("tools malformed", [], "UNKNOWN", "INVALID_JAVAPARSER_EVIDENCE"),
                ("parser malformed", {**tools, "javaparser": []}, "UNKNOWN", "INVALID_JAVAPARSER_EVIDENCE"),
                ("rows absent", {**tools, "javaparser": parser_without_rows},
                 "MISSING", "DECLARATIONS_NOT_PROVIDED"),
                ("rows empty", {**tools, "javaparser": {**parser, "methods": []}},
                 "NOT_INDEXED", "DECLARATION_NOT_INDEXED"),
                ("rows malformed", {**tools, "javaparser": {**parser, "methods": {}}},
                 "UNSUPPORTED", "EXPECTED_DECLARATION_LIST"),
                ("location partial", {**tools, "javaparser": {**parser, "methods": [symbol(layout.key)]}},
                 "PARTIAL", "MISSING_DECLARATION_LOCATION"),
            )
            for state, static_evidence, status, reason in evidence_cases:
                control = deepcopy(index)
                control["staticEvidence"] = static_evidence
                current_approval = dict(approval, approved_index_sha256=rehash(control))
                with self.subTest(module=layout.key[0], evidence=state):
                    if status == "MATCHED":
                        result = lookup_declaration_from_source(control, layout.key, **current_approval)
                        self.assertEqual((result["status"], result["source"], result["line"]),
                                         (status, layout.source, layout.line))
                    else:
                        self.assert_outcome(control, layout.key, current_approval, status, reason)
                for path, field, value in corruptions:
                    with self.subTest(module=layout.key[0], evidence=state, path=path, field=field, value=value):
                        edited = deepcopy(control)
                        section = edited
                        for part in path:
                            section = section[part]
                        if value is None:
                            del section[field]
                        else:
                            section[field] = value
                        edited["configSha256"] = digest(edited["config"])
                        changed = dict(approval, approved_index_sha256=rehash(edited))
                        self.assert_outcome(edited, layout.key, current_approval, "MISMATCH", "INDEX_DIGEST_MISMATCH")
                        self.assert_outcome(edited, layout.key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_conflicts_missing_positions_and_unsafe_paths_stay_non_successful(self):
        for layout in LAYOUTS:
            row = declaration(layout)
            cases = (
                (dict(row, source="moved/Declaration.java"), "AMBIGUOUS", "CONFLICTING_DECLARATION_LOCATIONS"),
                (dict(row, line=layout.line + 1), "AMBIGUOUS", "CONFLICTING_DECLARATION_LOCATIONS"),
                (dict(row, source="moved/Declaration.java", line=-1), "AMBIGUOUS",
                 "CONFLICTING_DECLARATION_LOCATIONS"),
                (symbol(layout.key), "PARTIAL", "MISSING_DECLARATION_LOCATION"),
                (dict(row, line=0), "PARTIAL", "MISSING_DECLARATION_LOCATION"),
                (dict(row, line=True), "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
                (dict(row, source=None), "PARTIAL", "MISSING_DECLARATION_LOCATION"),
                (dict(row, source="../Outside.java"), "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
                (dict(row, source="/Outside.java"), "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
                (dict(row, source="./Outside.java"), "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
                (dict(row, source="src//Outside.java"), "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
                (dict(row, source="C:\\Outside.java"), "UNKNOWN", "INVALID_DECLARATION_LOCATION"),
            )
            for other, status, reason in cases:
                for rows in ([row, other], [other, row]):
                    with self.subTest(module=layout.key[0], rows=rows):
                        index, approval = produce(layout, declarations=rows)
                        self.assert_outcome(index, layout.key, approval, status, reason)

    def test_absence_unsupported_formats_and_incomplete_analyzer_metadata(self):
        layout = LAYOUTS[0]
        index, approval = produce(layout)
        self.assert_outcome(None, layout.key, approval, "MISSING", "INDEX_NOT_PROVIDED")
        for unsupported in ([], "index.json", {}, dict(index, schema="jjamtong.method-index.v2")):
            self.assert_outcome(unsupported, layout.key, approval, "UNSUPPORTED", "EXPECTED_METHOD_INDEX_V1")

        edited = deepcopy(index)
        del edited["staticEvidence"]["javaparser"]
        changed = dict(approval, approved_index_sha256=rehash(edited))
        self.assert_outcome(edited, layout.key, changed, "MISSING", "JAVAPARSER_NOT_PROVIDED")

        edited = deepcopy(index)
        del edited["staticEvidence"]["javaparser"]["methods"]
        changed = dict(approval, approved_index_sha256=rehash(edited))
        self.assert_outcome(edited, layout.key, changed, "MISSING", "DECLARATIONS_NOT_PROVIDED")

        for tools in ([], {"javaparser": []}):
            edited = deepcopy(index)
            edited["staticEvidence"] = tools
            changed = {**approval, "approved_index_sha256": rehash(edited)}
            self.assert_outcome(edited, layout.key, changed, "UNKNOWN", "INVALID_JAVAPARSER_EVIDENCE")

        edited = deepcopy(index)
        edited["staticEvidence"]["javaparser"]["methods"] = {}
        changed = {**approval, "approved_index_sha256": rehash(edited)}
        self.assert_outcome(edited, layout.key, changed, "UNSUPPORTED", "EXPECTED_DECLARATION_LIST")

        for path, field in ((("input",), "sourceTreeSha256"), (("provenance",), "adapterVersion"),
                            (("input",), "artifactSha256"), (("config",), "adapter"),
                            (("config", "tools", "javaparser"), "algorithm")):
            with self.subTest(path=path, field=field):
                edited = deepcopy(index)
                section = edited
                for part in path:
                    section = section[part]
                del section[field]
                edited["configSha256"] = digest(edited["config"])
                changed = dict(approval, approved_index_sha256=rehash(edited))
                self.assert_outcome(edited, layout.key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    def test_malformed_provenance_containers_precede_location_lookup(self):
        layout = LAYOUTS[0]
        index, approval = produce(layout)
        for path, field in (((), "input"), ((), "provenance"), (("config",), "tools"),
                            (("config", "tools"), "javaparser"), (("config", "tools"), "wala")):
            for value in (None, []):
                with self.subTest(path=path, field=field, value=value):
                    edited = deepcopy(index)
                    section = edited
                    for part in path:
                        section = section[part]
                    section[field] = value
                    edited["configSha256"] = digest(edited["config"])
                    changed = {**approval, "approved_index_sha256": rehash(edited)}
                    self.assert_outcome(edited, layout.key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")

                    edited["staticEvidence"]["javaparser"]["methods"][0]["line"] = None
                    changed["approved_index_sha256"] = rehash(edited)
                    self.assert_outcome(edited, layout.key, changed, "UNKNOWN", "INVALID_INDEX_PROVENANCE")

    @unittest.skipUnless("FLOW_PROOF_INPUT" in os.environ, "recorded evidence is opt-in")
    def test_z_recorded_evidence(self):
        try:
            with Path(os.environ["FLOW_PROOF_INPUT"]).open("rb") as stream:
                payload = stream.read(MAX_BYTES + 1)
            self.assertLessEqual(len(payload), MAX_BYTES, "recorded evidence exceeded the read limit")
            container = json.loads(payload)
        except (OSError, ValueError, RecursionError):
            self.fail("Could not read the recorded evidence as JSON.")

        key = LAYOUTS[0].key
        expected = {"status": "UNSUPPORTED", "reason": "EXPECTED_METHOD_INDEX_V1"}
        prior = lookup_declaration_from_source(container, key)
        self.assertTrue(prior == expected, "expected the supplied flow envelope to be unsupported")
        evidence = container.get("evidence") if isinstance(container, dict) else None
        join = evidence.get("join") if isinstance(evidence, dict) else None
        joined = lookup_declaration_from_source(join, key)
        self.assertTrue(joined == expected, "expected recorded join evidence to be unsupported")
        records = join.get("evidence") if isinstance(join, dict) else None
        if not isinstance(records, dict):
            self.fail("expected a recorded join object")
        self.assertEqual(records.get("origin"), "recorded", "expected a recorded join")
        stored = records.get("stored")
        self.assertTrue(isinstance(stored, dict) and "buildSha256" in stored,
                        "expected a stored observation with a build fingerprint")
        observation = lookup_declaration_from_source(stored, key)
        self.assertTrue(observation == expected, "expected the observation projection to be unsupported")

        synthetic = []
        for layout in LAYOUTS:
            index, approval = produce(layout)
            result = lookup_declaration_from_source(index, layout.key, **approval)
            self.assertEqual(result["status"], "MATCHED")
            synthetic.append({field: result[field] for field in ("status", "pathBasis", "lineKind", "analyzer")})
        proof = {"recorded": {"envelope": prior, "join": joined, "observation": observation},
                 "syntheticProducerOutputs": synthetic}
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
