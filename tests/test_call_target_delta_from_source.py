"""Exercise the index producer and public call candidate comparison together."""

from collections.abc import Mapping
from copy import deepcopy
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from typing import Optional
import unittest
from zipfile import ZipFile

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jjamtong.tools.method_evidence.call_target_delta import compare_call_targets_from_indexes
from jjamtong.tools.method_evidence.evidence import create_index, digest, file_digest, method_key, source_digest

MIXED_TARGET_COVERAGE = "WALA_MIXED_TARGET_COVERAGE_UNKNOWN"
BYTECODE_RELEASE_UNKNOWN = "WALA_MAXIMUM_BYTECODE_RELEASE_UNKNOWN"
DEPENDENCY_ARTIFACTS_UNKNOWN = "WALA_DEPENDENCY_ARTIFACTS_UNKNOWN"
PARSER_LANGUAGE_UNKNOWN = "JAVAPARSER_LANGUAGE_LEVEL_UNKNOWN"


def symbol(module: str, owner: str, name: str, descriptor: str = "()V") -> dict[str, str]:
    return {"module": module, "class": owner, "name": name, "descriptor": descriptor}


def declaration_symbol(record: Mapping[str, object]) -> dict[str, str]:
    module, owner, name, descriptor = (record[field] for field in ("module", "class", "name", "descriptor"))
    assert isinstance(module, str) and isinstance(owner, str)
    assert isinstance(name, str) and isinstance(descriptor, str)
    return symbol(module, owner, name, descriptor)


def candidate(caller, target, pc):
    return {"caller": caller, "target": target, "kind": "possible-call", "bytecodeIndex": pc}


def reference(index):
    return {field: index[field] for field in ("analysisRunId", "indexSha256")}


def pin_projection(index):
    # Model independent approval of an incomplete v1 publication.
    index["configSha256"] = digest(index["config"])
    index.pop("indexSha256")
    index["indexSha256"] = digest(index)


def explicit_comparison_sha(index):
    provenance = index["provenance"]
    wala = index["staticEvidence"]["wala"]
    parser = index["staticEvidence"]["javaparser"]
    return digest({"indexConfigSha256": index["configSha256"], "dependencyMode": provenance["dependencyMode"],
                   "javaVersion": provenance["javaVersion"], "javaVendor": provenance["javaVendor"],
                   "maximumBytecodeRelease": provenance["maximumBytecodeRelease"],
                   "javaparser": {"kind": parser["kind"], "languageLevel": parser["languageLevel"]},
                   "reachability": wala["reachability"], "applicationOnly": wala["applicationOnly"],
                   "kind": wala["kind"]})


def candidate_counts(result: Mapping[str, object]) -> dict[str, Optional[int]]:
    counts: dict[str, Optional[int]] = {}
    for field in ("common", "beforeOnly", "afterOnly"):
        candidates = result[field]
        counts[field] = len(candidates) if isinstance(candidates, list) else None
    return counts


class CallTargetDeltaFromIndexesTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def publish(self, revision, caller, targets, *, neighbor, sources, repository="example/release-lab",
                synthetic_roots=False, edit_wala=None, edit_provenance=None, scope=None):
        # Opaque bytes and synthetic records model the Java producer's plain
        # and Boot input relationships without requiring a JDK or a repository.
        build_root = TemporaryDirectory(dir=self.root)
        self.addCleanup(build_root.cleanup)
        directory = Path(build_root.name)
        source_root = directory / "src"
        manifest_files = []
        for relative in sources:
            path = source_root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"// synthetic source at revision {revision}\n", encoding="utf-8")
            manifest_files.append({"path": relative, "sha256": file_digest(path)})
        artifact = directory / "classes.jar"
        artifact.write_bytes(f"synthetic artifact {revision}".encode())
        identity = dict(repository=repository, revision=revision, build=f"build-{revision}",
                        module=caller["module"], artifactSha256=file_digest(artifact))
        manifest = dict(identity, sourceState="clean", sourceFiles=manifest_files)

        parser_only = dict(neighbor, name="sourceOnly")
        neighbor_only = dict(neighbor, name="neighborOnly")
        main = dict(caller, name="main", descriptor="([Ljava/lang/String;)V")
        locations = (2, 7) if revision == "prior" else (51, 88)
        method_ids = (caller, neighbor, *targets, neighbor_only, main)
        methods = [dict(item, reachable=True, hasBody=True, abstract=False, native=False)
                   for item in method_ids]
        calls = [candidate(caller, target, pc) for target, pc in zip(targets, locations)]
        calls.extend((candidate(neighbor, caller, 16), candidate(neighbor, neighbor_only, 17)))
        calls.append(candidate(main, neighbor, 0))
        calls.extend(candidate(neighbor, target, 19 + i) for i, target in enumerate(targets))
        calls.append(candidate(caller, targets[0], 91 if revision == "prior" else 92))
        unresolved = []
        roots, reachability = [main], "entrypoint-reachable-call-edges-only"
        if synthetic_roots:
            roots = sorted(method_ids, key=method_key)
            reachability = "all-included-concrete-methods-as-synthetic-roots"
            abstract = dict(neighbor, name="contractOnly")
            native = dict(neighbor, name="nativeOnly")
            methods.extend((dict(abstract, reachable=False, hasBody=False, abstract=True, native=False),
                            dict(native, reachable=False, hasBody=False, abstract=False, native=True)))
            unresolved.append(dict(method=native, reason="native-body-unavailable"))
        wala = dict(version="1.9.0", algorithm="CHA", kind="static-possible-call", entrypoints=roots,
                    reflectionPolicy="not-inferred", reachability=reachability, applicationOnly=True,
                    methods=methods, calls=calls, unresolved=unresolved, excluded=[])
        if edit_wala is not None:
            edit_wala(wala)
        release = 21 if synthetic_roots else 17
        parser = dict(version="3.28.2", kind="declaration-resolution", languageLevel=f"JAVA_{release}",
                      methods=[caller, parser_only],
                      calls=[dict(candidate(caller, parser_only, 20), kind="declared-call")])
        if scope is None:
            scope = dict(includePackage="demo", excludedPackages=[])
        dependency_mode = ("boot-nested-libraries-from-exact-artifact" if synthetic_roots
                           else "published-Maven-Central-binaries")
        provenance = dict(adapterVersion="0.2.4", dependencyMode=dependency_mode, javaVendor="Example JDK",
                          javaVersion="21.0.11" if synthetic_roots else "17.0.19", maximumBytecodeRelease=release)
        if edit_provenance is not None:
            edit_provenance(provenance)
        inputs: dict[str, object] = dict(artifactSha256=identity["artifactSha256"],
                                         sourceTreeSha256=source_digest(source_root),
                                         classInputSha256=identity["artifactSha256"])
        if synthetic_roots:
            inputs["classInputSha256"] = sha256(f"normalized synthetic classes {revision}".encode()).hexdigest()
            inputs["dependencyArtifacts"] = [
                dict(entry="BOOT-INF/lib/secondary-api.jar", sha256=sha256(b"synthetic dependency").hexdigest())
            ]
        analysis = dict(schema="jjamtong.methods.v1", module=caller["module"], metadata=identity,
                        input=inputs,
                        scope=scope, provenance=provenance,
                        tools=dict(javaparser=parser, wala=wala), limitations=[])
        index = create_index(analysis, manifest, artifact, source_root, f"run-{revision}")
        return index, reference(index)

    def pair(self, *, layout="flat", synthetic_roots=False, edit_before=None, edit_after=None,
             repository_after="example/release-lab", scope_before=None, scope_after=None,
             edit_before_provenance=None, edit_after_provenance=None):
        if layout == "flat":
            module, owner, destination = "catalog", "demo.Reader", "demo.Cache"
            overloads = "(I)V", "(J)V"
            sources = ("Reader.java",)
        else:
            module, owner, destination = "jobs/workers/queue", "demo.Job$Worker", "demo.spi.Sink"
            overloads = "([[Ldemo/Row;)J", "([[Ldemo/Row;)[J"
            sources = ("src/main/java/demo/Job.java", "generated/support/demo/spi/Sink.java")
        caller = symbol(module, owner, "run")
        neighbor = dict(caller, descriptor="(Z)V")
        common = symbol(module, destination, "flush")
        old, new = [symbol(module, destination, "write", descriptor) for descriptor in overloads]
        before, before_ref = self.publish("prior", caller, (common, old), neighbor=neighbor, sources=sources,
                                          synthetic_roots=synthetic_roots, edit_wala=edit_before, scope=scope_before,
                                          edit_provenance=edit_before_provenance)
        after, after_ref = self.publish("current", caller, (common, new),
                                        neighbor=neighbor, sources=sources, repository=repository_after,
                                        synthetic_roots=synthetic_roots, edit_wala=edit_after, scope=scope_after,
                                        edit_provenance=edit_after_provenance)
        return before, after, caller, dict(before_ref=before_ref, after_ref=after_ref), (common, old, new)

    def assert_delta(self, before, after, caller, refs, targets):
        untouched = deepcopy((before, after, caller, refs))
        result = compare_call_targets_from_indexes(before, after, caller, **refs)
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual("static-candidates", result["basis"])
        self.assertEqual("wala", result["analyzer"])
        self.assertEqual({"before": before["configSha256"], "after": after["configSha256"]},
                         result["indexConfigSha256"])
        self.assertEqual(caller, result["caller"])
        for side in ("before", "after"):
            self.assert_nonempty_coverage(result, side)
        self.assertEqual([before["buildIdentity"], after["buildIdentity"]], [result["beforeBuild"], result["afterBuild"]])
        self.assertEqual([refs["before_ref"], refs["after_ref"]], [result["beforeRef"], result["afterRef"]])
        for field, target in zip(("common", "beforeOnly", "afterOnly"), targets):
            self.assertEqual([method_key(target)[1:]], result[field])
        self.assertEqual(untouched, (before, after, caller, refs))
        return result

    def test_producer_indexes_preserve_overloads_and_ignore_call_locations(self):
        for layout, synthetic_roots in product(("flat", "nested"), (False, True)):
            with self.subTest(layout=layout, synthetic_roots=synthetic_roots):
                before, after, caller, refs, (common, old, new) = self.pair(
                    layout=layout, synthetic_roots=synthetic_roots)
                for index, positions in ((before, {2, 91}), (after, {51, 92})):
                    selected_positions = {record["bytecodeIndex"] for record in index["staticEvidence"]["wala"]["calls"]
                                          if record["caller"] == caller and record["target"] == common}
                    self.assertEqual(positions, selected_positions)
                forward = self.assert_delta(before, after, caller, refs, (common, old, new))
                reverse = self.assert_delta(after, before, caller,
                                            dict(before_ref=refs["after_ref"], after_ref=refs["before_ref"]),
                                            (common, new, old))
                self.assertEqual(forward["configSha256"], reverse["configSha256"])
                if synthetic_roots:
                    self.assertNotEqual(before["configSha256"], after["configSha256"])
                    self.assertNotIn(forward["configSha256"], {before["configSha256"], after["configSha256"]})
                else:
                    self.assertEqual(before["configSha256"], after["configSha256"])
                    self.assertEqual(explicit_comparison_sha(before), forward["configSha256"])

    def assert_side_coverage(self, result: Mapping[str, object], side: str, coverage: str, reasons: list[str]):
        coverage_by_side = result["coverage"]
        reasons_by_side = result["coverageReasons"]
        assert isinstance(coverage_by_side, dict) and isinstance(reasons_by_side, dict)
        self.assertEqual(coverage, coverage_by_side[side])
        self.assertEqual(reasons, reasons_by_side[side])

    def assert_nonempty_coverage(self, result: Mapping[str, object], side: str, *reasons: str,
                                 partial: bool = False):
        self.assert_side_coverage(result, side, "partial" if partial else "unknown",
                                  sorted((*reasons, MIXED_TARGET_COVERAGE)))

    def test_one_sided_setting_gaps_preserve_candidates_and_original_references(self):
        cases = (
            ("reachability", "WALA_SCOPE_UNKNOWN"),
            ("applicationOnly", "WALA_SCOPE_UNKNOWN"),
            ("version", "WALA_SCOPE_UNKNOWN"),
            ("algorithm", "WALA_SCOPE_UNKNOWN"),
            ("entrypoints", "WALA_ENTRYPOINTS_UNKNOWN"),
            ("reflectionPolicy", "WALA_REFLECTION_POLICY_UNKNOWN"),
        )
        for (field, reason), (layout, synthetic_roots) in product(cases, (("flat", False), ("nested", True))):
            before, after, caller, refs, (common, old, new) = self.pair(
                layout=layout, synthetic_roots=synthetic_roots, edit_after=lambda wala: wala.pop(field))
            for left, right, left_ref, right_ref, gap_side, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "before", new, old),
            ):
                with self.subTest(field=field, synthetic_roots=synthetic_roots, gap_side=gap_side):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assert_nonempty_coverage(result, gap_side, reason)
                    self.assert_nonempty_coverage(result, "before" if gap_side == "after" else "after")
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                     result["indexConfigSha256"])
                    if field == "entrypoints" and synthetic_roots:
                        self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                    else:
                        self.assertIsNone(result["configSha256"])
                    for name, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[name])

    def test_unknown_wala_settings_leave_comparison_digest_unverified(self):
        fields = (("version", "2.0.0", "WALA_SCOPE_UNKNOWN"),
                  ("algorithm", "RTA", "WALA_SCOPE_UNKNOWN"),
                  ("reflectionPolicy", "different-policy", "WALA_REFLECTION_POLICY_UNKNOWN"))
        settings = ("known", "one unknown", "both unknown", "known conflict", "independent conflict")
        for (field, different, reason), setting in product(fields, settings):
            def edit(wala):
                if setting in ("one unknown", "both unknown", "independent conflict"):
                    wala[field] = "unknown"
                elif setting == "known conflict":
                    wala[field] = different
                if setting == "independent conflict":
                    sibling = "algorithm" if field == "version" else "version"
                    wala[sibling] = "RTA" if sibling == "algorithm" else "2.0.0"

            def unknown_before(wala):
                wala[field] = "UNKNOWN"

            before, after, caller, refs, (common, old, new) = self.pair(
                layout="nested", synthetic_roots=True, edit_after=edit,
                edit_before=unknown_before if setting == "both unknown" else None)
            for left, right, left_ref, right_ref, edited, other, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", new, old),
            ):
                with self.subTest(field=field, setting=setting, edited=edited):
                    if setting in ("known conflict", "independent conflict"):
                        with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: configSha256"):
                            compare_call_targets_from_indexes(left, right, caller,
                                                              before_ref=left_ref, after_ref=right_ref)
                        continue
                    if setting == "known":
                        self.assert_delta(left, right, caller, dict(before_ref=left_ref, after_ref=right_ref),
                                          (common, left_only, right_only))
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertIsNone(result["configSha256"])
                    self.assert_nonempty_coverage(result, edited, reason)
                    self.assert_nonempty_coverage(result, other, *((reason,) if setting == "both unknown" else ()))
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                     result["indexConfigSha256"])
                    for name, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[name])

    def test_adapter_version_is_required_for_a_shared_configuration(self):
        known = "0.2.4"
        cases = ((known, known), (known, "0.2.3"), (known, None), (known, "unknown"),
                 (None, None), (None, "UNKNOWN"), ("unknown", "UNKNOWN"))
        for (first, second), (layout, synthetic_roots), algorithm_conflict in product(
                cases, (("flat", False), ("nested", True)), (False, True)):
            before, after, caller, refs, (common, old, new) = self.pair(
                layout=layout, synthetic_roots=synthetic_roots,
                edit_before_provenance=lambda provenance: provenance.update(adapterVersion=first),
                edit_after_provenance=lambda provenance: provenance.update(adapterVersion=second),
                edit_after=(lambda wala: wala.update(algorithm="RTA")) if algorithm_conflict else None)
            for left, right, left_ref, right_ref, left_version, right_version, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], first, second, old, new),
                (after, before, refs["after_ref"], refs["before_ref"], second, first, new, old),
            ):
                with self.subTest(layout=layout, versions=(left_version, right_version), conflict=algorithm_conflict):
                    left_known = left_version not in (None, "unknown", "UNKNOWN")
                    right_known = right_version not in (None, "unknown", "UNKNOWN")
                    if algorithm_conflict or (left_known and right_known and left_version != right_version):
                        with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: configSha256"):
                            compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)
                        continue
                    if left_known and right_known:
                        self.assert_delta(left, right, caller, dict(before_ref=left_ref, after_ref=right_ref),
                                          (common, left_only, right_only))
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertIsNone(result["configSha256"])
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                     result["indexConfigSha256"])
                    for side, version_known in (("before", left_known), ("after", right_known)):
                        self.assert_nonempty_coverage(result, side, *(() if version_known else ("ADAPTER_VERSION_UNKNOWN",)))
                    for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[field])

    def test_java_runtime_is_an_independent_comparison_setting(self):
        versions = (("17.0.19", "17.0.19"), ("21.0.11", "21.0.11"),
                    ("17.0.19", "21.0.11"), ("21.0.11", "21.0.12"),
                    ("21.0.11", None), ("21.0.11", "UNKNOWN"), ("21.0.11", 21))
        for layout, synthetic_roots in (("flat", False), ("nested", True)):
            shared_digests = {}
            for (first, second), missing_calls in product(versions, (False, True)):
                def record(provenance, version):
                    if version is None:
                        provenance.pop("javaVersion")
                    else:
                        provenance["javaVersion"] = version

                before, after, caller, refs, targets = self.pair(
                    layout=layout, synthetic_roots=synthetic_roots,
                    edit_before_provenance=lambda provenance: record(provenance, first),
                    edit_after_provenance=lambda provenance: record(provenance, second),
                    edit_after=(lambda wala: wala.pop("calls")) if missing_calls else None)
                for left, right, left_ref, right_ref, side, expected_targets in (
                        (before, after, refs["before_ref"], refs["after_ref"], "after", targets),
                        (after, before, refs["after_ref"], refs["before_ref"], "before",
                         (targets[0], targets[2], targets[1]))):
                    with self.subTest(layout=layout, versions=(first, second), missing_calls=missing_calls, side=side):
                        approvals = dict(before_ref=left_ref, after_ref=right_ref)
                        if synthetic_roots and first == "17.0.19":
                            with self.assertRaisesRegex(ValueError, "Unsupported WALA javaVersion"):
                                compare_call_targets_from_indexes(left, right, caller, **approvals)
                            continue
                        unknown = second in (None, "UNKNOWN", 21)
                        if not unknown and first != second:
                            with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: WALA javaVersion"):
                                compare_call_targets_from_indexes(left, right, caller, **approvals)
                            continue
                        result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                        self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                         result["indexConfigSha256"])
                        self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                        if unknown:
                            self.assertIsNone(result["configSha256"])
                        else:
                            comparison_sha = result["configSha256"]
                            self.assertIsInstance(comparison_sha, str)
                            self.assertEqual(shared_digests.setdefault(first, comparison_sha), comparison_sha)
                        reasons = ["JAVA_VERSION_UNKNOWN"] if unknown else []
                        if missing_calls:
                            self.assertEqual("UNRESOLVED", result["status"])
                            self.assert_side_coverage(result, side, "missing", ["CALLS_NOT_COLLECTED", *reasons])
                            expected_sets = [None, None, None]
                        else:
                            self.assertEqual("PARTIAL", result["status"])
                            self.assert_nonempty_coverage(result, side, *reasons)
                            expected_sets = [[method_key(target)[1:]] for target in expected_targets]
                        self.assertEqual(expected_sets, [result[field] for field in ("common", "beforeOnly", "afterOnly")])
                        self.assert_nonempty_coverage(result, "before" if side == "after" else "after")
            if not synthetic_roots:
                self.assertNotEqual(shared_digests["17.0.19"], shared_digests["21.0.11"])

    def test_empty_caller_runtime_provenance_is_checked_in_both_directions(self):
        vendor, other = "Example JDK", "Another Runtime Ltd."
        runtime, alternate = ("21.0.11", vendor), ("21.0.11", other)
        release_overflow, build_overflow = ("21.2147483648", vendor), ("21.0.11+2147483648", vendor)
        feature_overflow = ("2147483648", vendor)
        plain_seventeen, java_twenty_five = ("17.0.19", vendor), ("25.0.1", vendor)
        version_gap, vendor_gap = "JAVA_VERSION_UNKNOWN", "JAVA_VENDOR_UNKNOWN"
        cases = (
            ("matching", runtime, runtime, None, [], []),
            ("matching alternate vendor", alternate, alternate, None, [], []),
            ("feature release", ("21", vendor), ("21", vendor), None, [], []),
            ("vendor patch", ("21.0.11.1", vendor), ("21.0.11.1", vendor), None, [], []),
            ("pre-release build", ("21-ea+7", vendor), ("21-ea+7", vendor), None, [], []),
            ("max components", ("21.2147483647+2147483647", vendor),
             ("21.2147483647+2147483647", vendor), None, [], []),
            ("different vendor", runtime, alternate, "javaVendor", [], []),
            ("vendor absent", runtime, ("21.0.11", None), None, [], [vendor_gap]),
            ("vendor placeholder", runtime, ("21.0.11", "N/A"), None, [], [vendor_gap]),
            ("vendor wrong type", runtime, ("21.0.11", 21), None, [], [vendor_gap]),
            ("version placeholder", ("n/a", vendor), ("n/a", vendor), None, [version_gap], [version_gap]),
            ("malformed version", runtime, ("21.0garbage", vendor), None, [], [version_gap]),
            ("release overflow on both sides", release_overflow, release_overflow, None, [version_gap], [version_gap]),
            ("build overflow on one side", runtime, build_overflow, None, [], [version_gap]),
            ("feature overflow on one side", runtime, feature_overflow, None, [], [version_gap]),
            ("JDK 17", plain_seventeen, plain_seventeen, None, [], []),
            ("JDK 25", java_twenty_five, java_twenty_five, None, [], []),
            ("missing and malformed", runtime, ("21..11", None), None, [], [vendor_gap, version_gap]),
            ("vendor conflict with version gap", runtime, ("n/a", other), "javaVendor", [], []),
            ("version conflict with vendor gap", runtime, ("21.0.12", None), "javaVersion", [], []),
        )

        def clear_selected_calls(wala):
            caller = wala["methods"][0]
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != method_key(caller)]

        def record_runtime(provenance, settings):
            for field, value in zip(("javaVersion", "javaVendor"), settings):
                if value is None:
                    provenance.pop(field)
                else:
                    provenance[field] = value

        for layout, synthetic_roots in (("flat", False), ("nested", True)):
            shared_digests = {}
            for label, first, second, conflict, first_reasons, second_reasons in cases:
                before, after, caller, refs, _ = self.pair(
                    layout=layout, synthetic_roots=synthetic_roots,
                    edit_before=clear_selected_calls, edit_after=clear_selected_calls,
                    edit_before_provenance=lambda p: record_runtime(p, first),
                    edit_after_provenance=lambda p: record_runtime(p, second))
                forward = before, after, refs["before_ref"], refs["after_ref"], first_reasons, second_reasons
                reverse = after, before, refs["after_ref"], refs["before_ref"], second_reasons, first_reasons
                for direction, row in (("forward", forward), ("reverse", reverse)):
                    left, right, left_ref, right_ref, left_reasons, right_reasons = row
                    with self.subTest(layout=layout, case=label, direction=direction):
                        approvals = dict(before_ref=left_ref, after_ref=right_ref)
                        if label == "JDK 25" or (synthetic_roots and label == "JDK 17"):
                            with self.assertRaisesRegex(ValueError, "Unsupported WALA javaVersion"):
                                compare_call_targets_from_indexes(left, right, caller, **approvals)
                            continue
                        if conflict:
                            with self.assertRaisesRegex(ValueError, f"Incompatible comparison scope: WALA {conflict}"):
                                compare_call_targets_from_indexes(left, right, caller, **approvals)
                            continue
                        result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                        incomplete = bool(left_reasons or right_reasons)
                        self.assertEqual("PARTIAL" if incomplete else "COMPLETE", result["status"])
                        self.assertEqual([[], [], []], [result[field] for field in ("common", "beforeOnly", "afterOnly")])
                        for side, reasons in (("before", left_reasons), ("after", right_reasons)):
                            self.assert_side_coverage(result, side, "unknown" if reasons else "complete", reasons)
                        self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                         result["indexConfigSha256"])
                        self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                        if incomplete:
                            self.assertIsNone(result["configSha256"])
                        else:
                            shared_sha = result["configSha256"]
                            self.assertIsInstance(shared_sha, str)
                            self.assertEqual(shared_digests.setdefault(label, shared_sha), shared_sha)
                            if not synthetic_roots:
                                self.assertEqual(explicit_comparison_sha(left), shared_sha)
            self.assertNotEqual(shared_digests["matching"], shared_digests["matching alternate vendor"])

    def test_reported_bytecode_limit_matches_the_producer_contract(self):
        def clear_selected_calls(wala):
            caller = method_key(wala["methods"][0])
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != caller]

        for layout, synthetic_roots, supported, unsupported in (("flat", False, 17, 21), ("nested", True, 21, 17)):
            for first, second in ((supported, supported), (supported, unsupported), (unsupported, unsupported)):
                before, after, caller, refs, _ = self.pair(
                    layout=layout, synthetic_roots=synthetic_roots,
                    edit_before=clear_selected_calls, edit_after=clear_selected_calls,
                    edit_before_provenance=lambda p: p.update(javaVersion="21.0.11", maximumBytecodeRelease=first),
                    edit_after_provenance=lambda p: p.update(javaVersion="21.0.11", maximumBytecodeRelease=second))
                for direction, (left, right, left_ref, right_ref) in enumerate((
                    (before, after, refs["before_ref"], refs["after_ref"]),
                    (after, before, refs["after_ref"], refs["before_ref"]),
                )):
                    with self.subTest(layout=layout, releases=(first, second), direction=direction):
                        approvals = dict(before_ref=left_ref, after_ref=right_ref)
                        if unsupported in (first, second):
                            with self.assertRaisesRegex(ValueError, "Unsupported WALA maximumBytecodeRelease"):
                                compare_call_targets_from_indexes(left, right, caller, **approvals)
                            continue
                        result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                        self.assertEqual("COMPLETE", result["status"])
                        self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                        self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])

    def test_reported_bytecode_limits_must_agree_without_entrypoint_policy(self):
        for layout, release in product(("flat", "nested"), (17, 21)):
            def record_after(provenance):
                del provenance["dependencyMode"]
                provenance.update(javaVersion="21.0.11", maximumBytecodeRelease=release)

            before, after, caller, refs, (common, old, new) = self.pair(
                layout=layout, edit_after=lambda wala: wala.pop("reachability"),
                edit_before_provenance=lambda p: p.update(javaVersion="21.0.11", maximumBytecodeRelease=17),
                edit_after_provenance=record_after)
            # Leave the cap as the only packaging evidence on this side.
            del after["input"]["classInputSha256"], after["staticEvidence"]["javaparser"]["languageLevel"]
            pin_projection(after)
            refs["after_ref"] = reference(after)
            for left, right, left_ref, right_ref, affected, unaffected, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", new, old),
            ):
                with self.subTest(layout=layout, release=release, affected=affected):
                    approvals = dict(before_ref=left_ref, after_ref=right_ref)
                    if release == 21:
                        with self.assertRaisesRegex(ValueError,
                                                    "Incompatible comparison scope: WALA maximumBytecodeRelease"):
                            compare_call_targets_from_indexes(left, right, caller, **approvals)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertIsNone(result["configSha256"])
                    self.assert_nonempty_coverage(result, affected, "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN",
                                                  PARSER_LANGUAGE_UNKNOWN)
                    self.assert_nonempty_coverage(result, unaffected)
                    for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[field])

    def test_boot_runtime_uses_entrypoint_policy_without_dependency_mode(self):
        cases = (
            ("0.2.4", "17.0.19", True, True),
            ("0.2.4", "21.0.11", True, False),
            ("0.2.4", "25.0.1", False, True),
            ("0.2.3", "17.0.19", True, False),
            ("unknown", "17.0.19", True, False),
        )
        adapter_reasons = {"0.2.3": ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",), "unknown": ("ADAPTER_VERSION_UNKNOWN",)}
        for adapter, version, keep_reachability, reject in cases:
            def record_before(provenance):
                del provenance["javaVersion"]
                provenance["adapterVersion"] = adapter

            def record_after(provenance):
                del provenance["dependencyMode"]
                provenance.update(adapterVersion=adapter, javaVersion=version)

            before, after, caller, refs, (common, old, new) = self.pair(
                layout="nested", synthetic_roots=True,
                edit_after=None if keep_reachability else lambda wala: wala.pop("reachability"),
                edit_before_provenance=record_before, edit_after_provenance=record_after)
            for left, right, left_ref, right_ref, version_gap, mode_gap, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "before", "after", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "after", "before", new, old),
            ):
                with self.subTest(adapter=adapter, version=version, version_gap=version_gap):
                    approvals = dict(before_ref=left_ref, after_ref=right_ref)
                    if reject:
                        with self.assertRaisesRegex(ValueError, "Unsupported WALA javaVersion"):
                            compare_call_targets_from_indexes(left, right, caller, **approvals)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertIsNone(result["configSha256"])
                    reasons = adapter_reasons.get(adapter, ())
                    self.assert_nonempty_coverage(result, version_gap, "JAVA_VERSION_UNKNOWN", *reasons)
                    self.assert_nonempty_coverage(result, mode_gap, "WALA_DEPENDENCY_MODE_UNKNOWN", *reasons)
                    for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[field])

    def test_diagnostic_scope_depends_on_the_wala_producer_contract(self):
        contracts = (
            ("0.2.4", "1.9.0", "CHA", True),
            ("0.2.3", "1.9.0", "CHA", False),
            ("0.2.5", "1.9.0", "CHA", False),
            ("0.2.4", "2.0.0", "CHA", False),
            ("0.2.4", "1.9.0", "RTA", False),
            ("0.2.5", "2.0.0", "CHA", False),
            ("0.2.5", "1.9.0", "RTA", False),
        )
        for contract, (layout, synthetic_roots), diagnostic_owner in product(
                contracts, (("flat", False), ("nested", True)), (None, "selected", "other")):
            adapter, version, algorithm, verified = contract

            def set_analysis(wala):
                wala.update(version=version, algorithm=algorithm)

            def report_excluded_call(wala):
                set_analysis(wala)
                # In 0.2.3 a resolved library call can leave both lists unchanged.
                # An explicit call-site exclusion is still evidence when present.
                if diagnostic_owner is not None:
                    owner = declaration_symbol(wala["methods"][0 if diagnostic_owner == "selected" else 1])
                    target = symbol(owner["module"], "java.util.Objects", "requireNonNull",
                                    "(Ljava/lang/Object;)Ljava/lang/Object;")
                    wala["excluded"].append(dict(caller=owner, target=target, bytecodeIndex=44,
                                                 reason="outside-include-package-call"))

            def set_adapter(provenance):
                provenance["adapterVersion"] = adapter

            before, after, caller, refs, (common, old, new) = self.pair(
                layout=layout, synthetic_roots=synthetic_roots, edit_before=set_analysis,
                edit_after=report_excluded_call, edit_before_provenance=set_adapter,
                edit_after_provenance=set_adapter)
            scope_reasons = [MIXED_TARGET_COVERAGE]
            if not verified:
                scope_reasons.insert(0, "WALA_DIAGNOSTIC_SCOPE_UNKNOWN")
            earlier = ("unknown", scope_reasons)
            later = ("partial", ["EXCLUDED_CALLS", *scope_reasons]) if diagnostic_owner == "selected" else earlier
            for left, right, left_ref, right_ref, left_side, right_side, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], earlier, later, old, new),
                (after, before, refs["after_ref"], refs["before_ref"], later, earlier, new, old),
            ):
                with self.subTest(adapter=adapter, version=version, algorithm=algorithm,
                                  layout=layout, diagnostic_owner=diagnostic_owner,
                                  inverse=left is after):
                    if adapter == "0.2.4" and not verified:
                        field = "version" if version != "1.9.0" else "algorithm"
                        with self.assertRaisesRegex(ValueError, f"unsupported WALA {field}"):
                            compare_call_targets_from_indexes(left, right, caller,
                                                              before_ref=left_ref, after_ref=right_ref)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assert_side_coverage(result, "before", *left_side)
                    self.assert_side_coverage(result, "after", *right_side)
                    self.assertIsInstance(result["configSha256"], str)
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[field])

    def test_explicit_root_count_and_package_scope_each_limit_coverage(self):
        def second_explicit_root(wala):
            wala["entrypoints"].append(dict(wala["entrypoints"][0], **{"class": "demo.OtherMain"}))

        scopes = (
            ("valid", dict(includePackage="demo", excludedPackages=[])),
            ("empty", {}),
            ("no include", dict(excludedPackages=[])),
            ("bad include", dict(includePackage=17, excludedPackages=[])),
            ("no exclusions", dict(includePackage="demo")),
            ("bad exclusions", dict(includePackage="demo", excludedPackages="demo.internal")),
            ("bad exclusion element", dict(includePackage="demo", excludedPackages=[17])),
            ("contradictory", dict(includePackage="demo", excludedPackages=["demo"])),
            ("outside known include", dict(includePackage="other")),
            ("inside known exclusion", dict(excludedPackages=["demo"])),
        )
        for (scope_name, scope), extra_root in product(scopes, (False, True)):
            with self.subTest(scope=scope_name, extra_root=extra_root):
                edit = second_explicit_root if extra_root else None
                before, after, caller, refs, targets = self.pair(
                    layout="nested", edit_before=edit, edit_after=edit, scope_before=scope, scope_after=scope)
                if extra_root:
                    # 0.2.4 refuses to publish a configured-main graph with two roots.
                    self.assert_projected_pair(before, after, caller, targets, conflict="Invalid WALA entrypoints")
                    continue
                if scope_name == "valid":
                    self.assert_delta(before, after, caller, refs, targets)
                    continue
                result = compare_call_targets_from_indexes(before, after, caller, **refs)
                reasons = ["WALA_PACKAGE_SCOPE_UNKNOWN"]
                if scope_name in ("contradictory", "outside known include", "inside known exclusion"):
                    self.assertEqual("UNRESOLVED", result["status"])
                    self.assertEqual([None, None, None], [result[field] for field in ("common", "beforeOnly", "afterOnly")])
                    for side in ("before", "after"):
                        self.assert_side_coverage(result, side, "missing",
                                                  sorted(reasons + ["CALL_OWNER_UNKNOWN", "WALA_CALLS_UNVERIFIED"]))
                    continue
                self.assertEqual("PARTIAL", result["status"])
                for side in ("before", "after"):
                    self.assert_nonempty_coverage(result, side, *reasons)
                for field, target in zip(("common", "beforeOnly", "afterOnly"), targets):
                    self.assertEqual([method_key(target)[1:]], result[field])

    def test_known_setting_conflicts_survive_an_independent_setting_gap(self):
        for field, value, missing in (("reflectionPolicy", "different-policy", "version"),
                                      ("algorithm", "different-algorithm", "entrypoints")):
            def edit(wala):
                wala[field] = value
                del wala[missing]

            before, after, caller, refs, _ = self.pair(layout="nested", synthetic_roots=True, edit_after=edit)
            with self.subTest(field=field, missing=missing), self.assertRaisesRegex(ValueError, "configSha256"):
                compare_call_targets_from_indexes(before, after, caller, **refs)

        for scope, incompatible in ((dict(excludedPackages=[]), False),
                                    (dict(excludedPackages=["demo.internal"]), True)):
            before, after, caller, refs, _ = self.pair(scope_after=scope)
            with self.subTest(incompatible=incompatible):
                if incompatible:
                    with self.assertRaisesRegex(ValueError, "configSha256"):
                        compare_call_targets_from_indexes(before, after, caller, **refs)
                else:
                    result = compare_call_targets_from_indexes(before, after, caller, **refs)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertIsNone(result["configSha256"])
                    self.assert_nonempty_coverage(result, "after", "WALA_PACKAGE_SCOPE_UNKNOWN")

    def test_dependency_mode_is_checked_independently_of_reachability(self):
        caller = symbol("fulfillment/pick", "demo.Picker", "pick")
        common = symbol(caller["module"], "demo.Inventory", "reserve", "(I)V")
        neighbor = dict(caller, descriptor="(Z)V")
        sources = ("src/demo/Picker.java",)
        known_prior = self.publish("prior", caller, (common,), neighbor=neighbor, sources=sources)
        unknown_prior = self.publish("prior", caller, (common,), neighbor=neighbor, sources=sources,
                                     edit_provenance=lambda provenance: provenance.update(dependencyMode="unknown"))
        modes = ("same", "conflict", "missing", "invalid", "unknown", "both unknown")
        for mode, reachability in product(modes, ("reported", "missing", "unknown")):
            def edit_provenance(provenance):
                if mode == "missing":
                    del provenance["dependencyMode"]
                elif mode == "invalid":
                    provenance["dependencyMode"] = {"mode": "unrecognized container"}
                elif mode in ("unknown", "both unknown"):
                    provenance["dependencyMode"] = "unknown"

            def edit_wala(wala):
                if reachability == "missing":
                    del wala["reachability"]
                elif reachability == "unknown":
                    wala["reachability"] = "unknown"

            before, before_ref = unknown_prior if mode == "both unknown" else known_prior
            after, after_ref = self.publish(
                "current", caller, (common,), neighbor=neighbor, sources=sources, synthetic_roots=mode == "conflict",
                edit_provenance=edit_provenance, edit_wala=edit_wala)
            for left, right, left_ref, right_ref, changed, unchanged in (
                (before, after, before_ref, after_ref, "after", "before"),
                (after, before, after_ref, before_ref, "before", "after"),
            ):
                with self.subTest(mode=mode, reachability=reachability, changed=changed):
                    if mode == "conflict":
                        with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: WALA dependencyMode"):
                            compare_call_targets_from_indexes(left, right, caller,
                                                              before_ref=left_ref, after_ref=right_ref)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    reasons = []
                    if mode in ("missing", "invalid", "unknown", "both unknown"):
                        reasons.append("WALA_DEPENDENCY_MODE_UNKNOWN")
                    if reachability != "reported":
                        reasons.append("WALA_SCOPE_UNKNOWN")
                    self.assertEqual("PARTIAL", result["status"])
                    self.assert_nonempty_coverage(result, changed, *reasons)
                    if mode == "both unknown":
                        self.assert_nonempty_coverage(result, unchanged, "WALA_DEPENDENCY_MODE_UNKNOWN")
                    else:
                        self.assert_nonempty_coverage(result, unchanged)
                    self.assertEqual(None if reasons else explicit_comparison_sha(before), result["configSha256"])
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual(([method_key(common)[1:]], [], []),
                                     tuple(result[field] for field in ("common", "beforeOnly", "afterOnly")))

    def test_unavailable_candidates_preserve_independent_coverage_reasons(self):
        def malformed_inventory(wala):
            wala["methods"][1]["descriptor"] = "invalid"

        def omit_caller_and_calls(wala):
            wala["methods"].pop(0)
            del wala["calls"]

        unavailable = (
            (lambda wala: wala["methods"].pop(0), ["CALLER_NOT_INDEXED"], False),
            (lambda wala: wala["methods"].append(wala["methods"][0]), ["CALLER_AMBIGUOUS"], False),
            (malformed_inventory, ["INVENTORY_UNKNOWN"], False),
            (lambda wala: wala.pop("calls"), ["CALLS_NOT_COLLECTED"], True),
            (lambda wala: wala.update(calls={"items": []}), ["CALLS_NOT_COLLECTED"], True),
            (lambda wala: wala.update(calls=[]), ["WALA_CALLS_EMPTY"], True),
            (omit_caller_and_calls, ["CALLER_NOT_INDEXED", "CALLS_NOT_COLLECTED"], False),
        )
        gaps = (
            ((), None, []),
            (("reflectionPolicy",), None, ["WALA_REFLECTION_POLICY_UNKNOWN"]),
            (("reflectionPolicy", "excluded"), "selected",
             ["WALA_REFLECTION_POLICY_UNKNOWN", "DIAGNOSTICS_NOT_COLLECTED", "UNRESOLVED_CALLS"]),
            ((), "selected", ["UNRESOLVED_CALLS", "EXCLUDED_CALLS"]),
            ((), "other overload", []),
            ((), "ambiguous", ["DIAGNOSTIC_OWNER_UNKNOWN"]),
        )
        for (edit_input, input_reasons, synthetic_roots), (fields, diagnostics, field_reasons) in product(unavailable, gaps):
            def edit(wala):
                selected, neighbor = wala["methods"][:2]
                if diagnostics in ("selected", "other overload"):
                    owner = declaration_symbol(selected if diagnostics == "selected" else neighbor)
                    wala["unresolved"].append(dict(caller=owner, reason="no-included-CHA-target"))
                    wala["excluded"].append(dict(caller=owner, reason="outside-include-package-call"))
                elif diagnostics == "ambiguous":
                    wala["unresolved"].append(dict(caller=selected, method=neighbor))
                edit_input(wala)
                for field in fields:
                    del wala[field]

            before, after, caller, refs, _ = self.pair(layout="nested", synthetic_roots=synthetic_roots, edit_after=edit)
            for left, right, left_ref, right_ref, missing_side, other_side in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before"),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after"),
            ):
                with self.subTest(input_reasons=input_reasons, fields=fields,
                                  diagnostics=diagnostics, missing_side=missing_side):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual("UNRESOLVED", result["status"])
                    if fields:
                        self.assertIsNone(result["configSha256"])
                    else:
                        self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                    reasons = input_reasons + field_reasons
                    selected_owner_unknown = diagnostics == "selected" and any(
                        reason in input_reasons for reason in ("CALLER_NOT_INDEXED", "CALLER_AMBIGUOUS"))
                    other_owner_unknown = diagnostics == "other overload" and "INVENTORY_UNKNOWN" in input_reasons
                    if selected_owner_unknown or other_owner_unknown:
                        reasons.append("DIAGNOSTIC_OWNER_UNKNOWN")
                    self.assert_side_coverage(result, missing_side, "missing", sorted(reasons))
                    self.assert_nonempty_coverage(result, other_side)
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                     result["indexConfigSha256"])
                    self.assertEqual([None, None, None], [result[name] for name in ("common", "beforeOnly", "afterOnly")])

    def test_explicit_main_signature_and_call_inventory_are_independent(self):
        signatures = (("main", "([Ljava/lang/String;)V"), ("run", "(Z)V"),
                      ("run", "([Ljava/lang/String;)V"), ("main", "(Z)V"))
        for (name, descriptor), calls in product(signatures, ("present", "other callers only", "globally empty")):
            def edit(wala):
                wala["entrypoints"] = [dict(wala["entrypoints"][0], name=name, descriptor=descriptor)]
                if calls == "other callers only":
                    key = method_key(wala["methods"][0])
                    wala["calls"] = [record for record in wala["calls"] if method_key(record["caller"]) != key]
                elif calls == "globally empty":
                    wala["calls"] = []

            before, after, caller, refs, targets = self.pair(edit_after=edit)
            valid_main = (name, descriptor) == signatures[0]
            if not valid_main:
                self.assert_projected_pair(before, after, caller, targets, conflict="Invalid WALA entrypoints")
                continue
            common, old, new = [method_key(target)[1:] for target in targets]
            reasons = []
            if calls == "globally empty":
                coverage, status = "missing", "UNRESOLVED"
                expected = (None, None, None)
                reasons.append("WALA_CALLS_EMPTY")
            else:
                status = "PARTIAL"
                if calls == "present":
                    reasons.append(MIXED_TARGET_COVERAGE)
                coverage = "unknown" if reasons else "complete"
                expected = ([common], [old], [new]) if calls == "present" else ([], sorted((common, old)), [])

            stable, before_only, after_only = expected
            for left, right, left_ref, right_ref, changed_side, other_side, expected_sets in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", expected),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", (stable, after_only, before_only)),
            ):
                with self.subTest(name=name, descriptor=descriptor, calls=calls, changed_side=changed_side):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual(status, result["status"])
                    self.assert_side_coverage(result, changed_side, coverage, sorted(reasons))
                    self.assert_nonempty_coverage(result, other_side)
                    self.assertEqual(expected_sets, tuple(result[field] for field in ("common", "beforeOnly", "afterOnly")))
                    self.assertEqual(explicit_comparison_sha(before), result["configSha256"])

    def test_complete_empty_caller_is_distinct_from_an_unreachable_caller(self):
        def caller_has_no_calls(wala):
            root = wala["methods"][0]
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != method_key(root)]

        _, index, caller, refs, _ = self.pair(edit_after=caller_has_no_calls)
        own_ref = refs["after_ref"]
        result = compare_call_targets_from_indexes(index, index, caller, before_ref=own_ref, after_ref=own_ref)
        self.assertEqual("COMPLETE", result["status"])
        self.assertEqual([[], [], []], [result[field] for field in ("common", "beforeOnly", "afterOnly")])

        def unreachable(wala):
            caller_has_no_calls(wala)
            root = wala["methods"][0]
            root["reachable"] = False
            wala["calls"] = [call for call in wala["calls"] if method_key(call["target"]) != method_key(root)]

        before, after, caller, refs, _ = self.pair(edit_after=unreachable)
        result = compare_call_targets_from_indexes(before, after, caller, **refs)
        self.assertEqual("PARTIAL", result["status"])
        self.assert_side_coverage(result, "after", "unknown", ["CALLER_COVERAGE_UNKNOWN"])

    def test_explicit_root_and_graph_inventory_are_independent(self):
        roots = ("included", "absent", "unreachable", "ambiguous", "bodyless", "outside include", "excluded")
        edges = ("present", "other caller only", "unregistered caller only", "unregistered target only", "mixed callers")
        scope = dict(includePackage="demo", excludedPackages=["demo.internal"])
        for root, edge in product(roots, edges):
            def prepare_entrypoint(wala):
                outside_owner = {"outside include": "launcher.Entry", "excluded": "demo.internal.Entry"}.get(root)
                if outside_owner is None:
                    return
                main = wala["entrypoints"][0]
                wala["methods"] = [item for item in wala["methods"] if method_key(item) != method_key(main)]
                wala["calls"] = [record for record in wala["calls"] if record["caller"] != main]
                wala["entrypoints"] = [dict(main, **{"class": outside_owner})]

            def edit(wala):
                prepare_entrypoint(wala)
                main = wala["entrypoints"][0]
                selected, neighbor, common = [declaration_symbol(item) for item in wala["methods"][:3]]
                if root == "absent":
                    wala["methods"] = [item for item in wala["methods"] if method_key(item) != method_key(main)]
                elif root in ("unreachable", "ambiguous", "bodyless"):
                    declaration = next(item for item in wala["methods"] if method_key(item) == method_key(main))
                    if root == "unreachable":
                        declaration["reachable"] = False
                    elif root == "bodyless":
                        declaration["hasBody"] = False
                    else:
                        wala["methods"].append(declaration.copy())
                if root in ("absent", "unreachable", "ambiguous", "bodyless"):
                    wala["calls"] = [record for record in wala["calls"] if record["caller"] != main]

                if edge == "other caller only":
                    wala["calls"] = [record for record in wala["calls"] if record["caller"] != selected]
                elif edge in ("unregistered caller only", "mixed callers"):
                    malformed = candidate(dict(neighbor, name="unregistered"), common, 21)
                    wala["calls"] = [malformed] if edge == "unregistered caller only" else [*wala["calls"], malformed]
                elif edge == "unregistered target only":
                    wala["calls"] = [candidate(neighbor, dict(selected, name="unregistered"), 22)]

            before, after, caller, refs, targets = self.pair(
                layout="nested", edit_before=prepare_entrypoint, edit_after=edit, scope_before=scope, scope_after=scope)
            common, old, new = [method_key(target)[1:] for target in targets]
            reasons = []
            if root in ("absent", "unreachable", "ambiguous", "bodyless"):
                reasons.append("WALA_ENTRYPOINTS_UNKNOWN")
            if edge in ("unregistered caller only", "mixed callers"):
                reasons.append("CALL_OWNER_UNKNOWN")
            if edge in ("present", "mixed callers"):
                reasons.append(MIXED_TARGET_COVERAGE)
            if edge in ("unregistered caller only", "unregistered target only"):
                reasons.append("WALA_CALLS_UNVERIFIED")
                coverage, status = "missing", "UNRESOLVED"
                expected = (None, None, None)
            elif edge == "mixed callers":
                coverage, status = "partial", "PARTIAL"
                expected = ([common], [old], [new])
            else:
                coverage, status = ("unknown" if reasons else "complete"), "PARTIAL"
                expected = ([common], [old], [new]) if edge == "present" else ([], sorted((common, old)), [])

            for changed, left, right, left_ref, right_ref, positions in (
                ("after", before, after, refs["before_ref"], refs["after_ref"], (0, 1, 2)),
                ("before", after, before, refs["after_ref"], refs["before_ref"], (0, 2, 1)),
            ):
                with self.subTest(root=root, edge=edge, changed=changed):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual(status, result["status"])
                    self.assert_side_coverage(result, changed, coverage, sorted(reasons))
                    self.assert_nonempty_coverage(result, "before" if changed == "after" else "after")
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual(explicit_comparison_sha(before), result["configSha256"])
                    self.assertEqual(tuple(expected[position] for position in positions),
                                     tuple(result[field] for field in ("common", "beforeOnly", "afterOnly")))

    def test_partial_endpoints_and_diagnostics_preserve_known_candidates(self):
        def edit(wala):
            caller, neighbor, common, new, *_ = wala["methods"]
            wala["methods"].append(new)
            caller, neighbor, common = [symbol(module, owner, name, descriptor)
                                        for module, owner, name, descriptor in map(method_key, (caller, neighbor, common))]
            parser_only = dict(neighbor, name="sourceOnly")
            wala["calls"].append(candidate(caller, parser_only, 92))
            wala["calls"].append(candidate({"name": caller["name"]}, common, 93))
            wala["calls"].append(candidate(caller, {"name": common["name"]}, 94))
            wala["calls"].append(candidate(caller, dict(common, module="foreign"), 95))
            wala["calls"].append(dict(candidate(caller, common, 96), kind="observed-call"))
            wala["unresolved"].extend([dict(caller=caller, target=parser_only, reason="no-included-CHA-target"),
                                       dict(target=neighbor, reason="declaration-resolution-failed")])
            wala["excluded"].append(dict(caller=caller, target=parser_only, reason="outside-include-package-call"))

        before, after, caller, refs, (common, old, _) = self.pair(edit_after=edit)
        result = compare_call_targets_from_indexes(before, after, caller, **refs)
        self.assertEqual("PARTIAL", result["status"])
        self.assert_nonempty_coverage(result, "before")
        self.assertEqual([method_key(common)[1:]], result["common"])
        self.assertEqual([method_key(old)[1:]], result["beforeOnly"])
        self.assertEqual([], result["afterOnly"])
        self.assert_nonempty_coverage(result, "after",
            "CALL_KIND_UNSUPPORTED", "CALL_OWNER_UNKNOWN", "DIAGNOSTIC_OWNER_UNKNOWN", "EXCLUDED_CALLS",
            "TARGET_AMBIGUOUS", "TARGET_IDENTITY_UNKNOWN", "TARGET_MODULE_UNSUPPORTED",
            "TARGET_NOT_INDEXED", "UNRESOLVED_CALLS", partial=True)

    def test_target_reachability_controls_candidate_and_graph_membership(self):
        for reachability, graph in product(("reachable", "unreachable", "missing", "not boolean"),
                                           ("mixed targets", "selected and other callers", "other caller only")):
            def edit(wala):
                selected, neighbor, common = [declaration_symbol(item) for item in wala["methods"][:3]]
                declaration = next(item for item in wala["methods"] if method_key(item) == method_key(common))
                if reachability == "missing":
                    del declaration["reachable"]
                elif reachability == "unreachable":
                    declaration["reachable"] = False
                elif reachability == "not boolean":
                    declaration["reachable"] = 1
                if graph != "mixed targets":
                    wala["calls"] = [candidate(neighbor, common, 15)]
                    if graph == "selected and other callers":
                        wala["calls"].append(candidate(selected, common, 23))

            before, after, caller, refs, targets = self.pair(layout="nested", edit_after=edit)
            common, old, new = [method_key(target)[1:] for target in targets]
            reasons = []
            if reachability == "reachable":
                status = "PARTIAL"
                if graph == "other caller only":
                    coverage = "complete"
                    expected = ([], sorted((common, old)), [])
                else:
                    coverage = "unknown"
                    reasons.append(MIXED_TARGET_COVERAGE)
                    expected = ([common], [old], [new] if graph == "mixed targets" else [])
            else:
                if graph != "other caller only":
                    reasons.append("TARGET_REACHABILITY_UNVERIFIED")
                if graph == "mixed targets":
                    coverage, status = "partial", "PARTIAL"
                    reasons.append(MIXED_TARGET_COVERAGE)
                    expected = ([], sorted((common, old)), [new])
                else:
                    coverage, status = "missing", "UNRESOLVED"
                    reasons.append("WALA_CALLS_UNVERIFIED")
                    expected = (None, None, None)

            stable, before_only, after_only = expected
            for left, right, left_ref, right_ref, changed, healthy, sets in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", expected),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", (stable, after_only, before_only)),
            ):
                with self.subTest(reachability=reachability, graph=graph, changed=changed):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual(status, result["status"])
                    self.assertEqual(explicit_comparison_sha(before), result["configSha256"])
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assert_side_coverage(result, changed, coverage, reasons)
                    self.assert_nonempty_coverage(result, healthy)
                    self.assertEqual(sets, tuple(result[field] for field in ("common", "beforeOnly", "afterOnly")))

    def test_wala_edges_require_callable_owners_and_in_scope_endpoints(self):
        native = dict(hasBody=False, native=True)
        cases = (
            ("caller", {}, []),
            ("caller", native, ["CALL_OWNER_UNKNOWN"]),
            ("caller", dict(native=True), ["CALL_OWNER_UNKNOWN"]),
            ("caller", dict(hasBody=False, abstract=True), ["CALL_OWNER_UNKNOWN"]),
            ("caller", {"class": "demo.internal.Adapter"}, ["CALL_OWNER_UNKNOWN", "WALA_PACKAGE_SCOPE_UNKNOWN"]),
            ("target", native, []),
            ("target", dict(native=True), ["TARGET_DECLARATION_UNVERIFIED"]),
            ("target", {"class": "demo.internal.Adapter"}, ["TARGET_OUTSIDE_PACKAGE_SCOPE", "WALA_PACKAGE_SCOPE_UNKNOWN"]),
            ("target", {"class": "demoimpl.Adapter"}, ["TARGET_OUTSIDE_PACKAGE_SCOPE", "WALA_PACKAGE_SCOPE_UNKNOWN"]),
        )
        scope = dict(includePackage="demo", excludedPackages=["demo.internal"])
        for (endpoint, changes, reasons), other_edges in product(cases, (False, True)):
            def edit(wala):
                selected, neighbor, common = wala["methods"][:3]
                changed = neighbor if endpoint == "caller" else common
                if "class" in changes:
                    changed = dict(changed, **changes)
                    wala["methods"].append(changed)
                else:
                    changed.update(changes)
                owner, target = (changed, common) if endpoint == "caller" else (selected, changed)
                edge = candidate(declaration_symbol(owner), declaration_symbol(target), 21)
                wala["calls"] = [*wala["calls"], edge] if other_edges else [edge]

            before, after, caller, refs, targets = self.pair(layout="nested", edit_after=edit,
                                                           scope_before=scope, scope_after=scope)
            common, old, new = [method_key(target)[1:] for target in targets]
            if other_edges:
                status, coverage = "PARTIAL", "partial" if reasons else "unknown"
                expected = (([], sorted((common, old)), [new]) if "TARGET_DECLARATION_UNVERIFIED" in reasons
                            else ([common], [old], [new]))
                expected_reasons = sorted([*reasons, MIXED_TARGET_COVERAGE])
            elif reasons:
                status, coverage = "UNRESOLVED", "missing"
                expected = (None, None, None)
                expected_reasons = sorted([*reasons, "WALA_CALLS_UNVERIFIED"])
            else:
                status, coverage = "PARTIAL", "complete" if endpoint == "caller" else "unknown"
                expected = ([], sorted((common, old)), []) if endpoint == "caller" else ([common], [old], [])
                expected_reasons = [] if endpoint == "caller" else [MIXED_TARGET_COVERAGE]

            stable, before_only, after_only = expected
            for left, right, left_ref, right_ref, side, healthy, sets in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", expected),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", (stable, after_only, before_only)),
            ):
                with self.subTest(endpoint=endpoint, changes=changes, other_edges=other_edges, side=side):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assertEqual(status, result["status"])
                    self.assert_side_coverage(result, side, coverage, expected_reasons)
                    self.assert_nonempty_coverage(result, healthy)
                    self.assertEqual(sets, tuple(result[field] for field in ("common", "beforeOnly", "afterOnly")))

    def test_target_flags_and_generated_roots_require_consistent_declarations(self):
        unverified = "TARGET_DECLARATION_UNVERIFIED"
        cases = (
            ({}, False, None),
            (dict(abstract=True, hasBody=False), True, "TARGET_ABSTRACT"),
            (dict(native=True, hasBody=False), True, None),
            (dict(abstract=True), True, unverified),
            (dict(native=True), False, unverified),
            (dict(hasBody=False), False, unverified),
            (dict(hasBody=1), False, unverified),
            (dict(abstract=True, native=True, hasBody=False), True, unverified),
        )
        for (flags, omit_root, gap), (layout, synthetic_roots) in product(
                cases, (("flat", False), ("nested", True))):
            def edit(wala):
                target = next(item for item in wala["methods"] if item["name"] == "flush")
                target.update(flags)
                key = declaration_symbol(target)
                if synthetic_roots and omit_root:
                    wala["entrypoints"].remove(key)
                if gap is None and target["native"]:
                    wala["unresolved"].append(dict(method=key, reason="native-body-unavailable"))

            before, after, caller, refs, targets = self.pair(
                layout=layout, synthetic_roots=synthetic_roots, edit_after=edit)
            for left, right, left_ref, right_ref, changed, healthy, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", targets[1], targets[2]),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", targets[2], targets[1]),
            ):
                with self.subTest(flags=flags, layout=layout, changed=changed):
                    approvals = dict(before_ref=left_ref, after_ref=right_ref)
                    if gap is None:
                        self.assert_delta(left, right, caller, approvals, (targets[0], left_only, right_only))
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                    self.assertEqual("PARTIAL", result["status"])
                    reasons = [gap]
                    if synthetic_roots and gap == unverified:
                        reasons.append("WALA_ENTRYPOINTS_UNKNOWN")
                    self.assert_nonempty_coverage(result, changed, *reasons, partial=True)
                    self.assert_nonempty_coverage(result, healthy)
                    self.assertEqual([], result["common"])
                    for side, target in (("before", left_only), ("after", right_only)):
                        expected = (target, targets[0]) if side == healthy else (target,)
                        self.assertEqual(sorted(method_key(item)[1:] for item in expected), result[side + "Only"])

    def test_call_site_diagnostics_require_an_exact_verified_owner(self):
        owners = ("registered overload", "unregistered overload", "ambiguous overload", "native overload",
                  "excluded declaration")
        diagnostics = (("unresolved", "no-included-CHA-target"), ("excluded", "outside-include-package-call"))
        for owner, (field, reason), calls_collected in product(owners, diagnostics, (False, True)):
            if owner == "excluded declaration" and field != "excluded":
                continue

            def edit(wala):
                neighbor = wala["methods"][1]
                key = declaration_symbol(neighbor)
                if owner == "excluded declaration":
                    outside = dict(key, **{"class": "other.External"})
                    wala[field].append(dict(method=outside, reason="outside-include-package"))
                else:
                    if owner == "unregistered overload":
                        key["descriptor"] = "([I)V"
                    elif owner == "ambiguous overload":
                        wala["methods"].append(neighbor.copy())
                    elif owner == "native overload":
                        neighbor.update(hasBody=False, native=True)
                    # Isolate diagnostic attribution from edges through this declaration.
                    endpoint = declaration_symbol(neighbor)
                    if owner in ("ambiguous overload", "native overload"):
                        wala["calls"] = [record for record in wala["calls"] if record["caller"] != endpoint
                                         and (owner == "native overload" or record["target"] != endpoint)]
                    wala[field].append(dict(caller=key, reason=reason))
                if not calls_collected:
                    del wala["calls"]

            before, after, caller, refs, (common, old, new) = self.pair(layout="nested", edit_after=edit)
            for left, right, left_ref, right_ref, side, healthy, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", new, old),
            ):
                with self.subTest(owner=owner, field=field, side=side, calls_collected=calls_collected):
                    owner_known = owner in ("registered overload", "excluded declaration")
                    if owner_known and calls_collected:
                        self.assert_delta(left, right, caller, dict(before_ref=left_ref, after_ref=right_ref),
                                          (common, left_only, right_only))
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=left_ref, after_ref=right_ref)
                    self.assert_nonempty_coverage(result, healthy)
                    reasons = [] if owner_known else ["DIAGNOSTIC_OWNER_UNKNOWN"]
                    if not calls_collected:
                        self.assertEqual("UNRESOLVED", result["status"])
                        self.assertEqual([None, None, None], [result[name] for name in ("common", "beforeOnly", "afterOnly")])
                        self.assert_side_coverage(result, side, "missing", ["CALLS_NOT_COLLECTED", *reasons])
                        continue
                    self.assertEqual("PARTIAL", result["status"])
                    self.assert_nonempty_coverage(result, side, *reasons, partial=True)
                    for name, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[name])

    def test_declaration_diagnostics_match_inventory_and_package_scope(self):
        native = dict(hasBody=False, native=True, abstract=False, reachable=False)
        abstract = dict(hasBody=False, native=False, abstract=True, reachable=False)
        native_with_body = dict(native, hasBody=True)
        abstract_and_native = dict(native, abstract=True)
        cases = (
            ("unresolved", "native-body-unavailable", "overload", (native,), True),
            ("unresolved", "native-body-unavailable", "overload", (dict(native, reachable=True),), True),
            ("unresolved", "native-body-unavailable", "overload", (), False),
            ("unresolved", "native-body-unavailable", "source only", (), False),
            ("unresolved", "native-body-unavailable", "overload", (native, native), False),
            ("unresolved", "native-body-unavailable", "overload", (native_with_body,), False),
            ("unresolved", "native-body-unavailable", "overload", (abstract_and_native,), False),
            ("unresolved", "native-body-unavailable", "overload", (abstract,), False),
            ("unresolved", "no-body-declaration", "overload", (abstract,), True),
            ("unresolved", "no-body-declaration", "overload", (native,), False),
            ("unresolved", "no-body-declaration", "overload", (), False),
            ("excluded", "native-body-unavailable", "overload", (native,), False),
            ("excluded", "excluded-package", "excluded", (), True),
            ("excluded", "outside-include-package", "outside", (), True),
            ("excluded", "outside-include-package", "excluded", (), False),
            ("excluded", "outside-include-package", "overload", (), False),
        )
        scope = dict(includePackage="demo", excludedPackages=["demo.internal"])
        for (field, reason, owner, declarations, owner_known), calls_collected in product(cases, (False, True)):
            def edit(wala):
                neighbor = declaration_symbol(wala["methods"][1])
                key = dict(neighbor, descriptor="([I)V")
                if owner == "source only":
                    key = dict(neighbor, name="sourceOnly")
                elif owner == "excluded":
                    key["class"] = "demo.internal.Adapter"
                elif owner == "outside":
                    key["class"] = "demoimpl.Adapter"
                wala["methods"].extend({**key, **flags} for flags in declarations)
                wala[field].append(dict(method=key, reason=reason))
                if not calls_collected:
                    del wala["calls"]

            before, after, caller, refs, (common, old, new) = self.pair(
                layout="nested", synthetic_roots=True, scope_before=scope, scope_after=scope, edit_after=edit)
            for left, right, left_ref, right_ref, side, healthy, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", new, old),
            ):
                with self.subTest(field=field, reason=reason, owner=owner, declarations=declarations,
                                  side=side, calls_collected=calls_collected):
                    if owner_known and calls_collected:
                        self.assert_delta(left, right, caller, dict(before_ref=left_ref, after_ref=right_ref),
                                          (common, left_only, right_only))
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)
                    self.assert_nonempty_coverage(result, healthy)
                    reasons = [] if owner_known else ["DIAGNOSTIC_OWNER_UNKNOWN"]
                    if declarations in ((native_with_body,), (abstract_and_native,)):
                        reasons.append("WALA_ENTRYPOINTS_UNKNOWN")
                    if not calls_collected:
                        self.assertEqual("UNRESOLVED", result["status"])
                        self.assert_side_coverage(result, side, "missing", ["CALLS_NOT_COLLECTED", *reasons])
                        self.assertEqual([None, None, None], [result[name] for name in ("common", "beforeOnly", "afterOnly")])
                        continue
                    self.assertEqual("PARTIAL", result["status"])
                    self.assert_nonempty_coverage(result, side, *reasons, partial=True)
                    for name, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[name])

    def test_missing_diagnostics_or_scope_leaves_coverage_unknown(self):
        for field, reason in (("unresolved", "DIAGNOSTICS_NOT_COLLECTED"), ("excluded", "DIAGNOSTICS_NOT_COLLECTED"),
                              ("reachability", "WALA_SCOPE_UNKNOWN"), ("applicationOnly", "WALA_SCOPE_UNKNOWN")):
            with self.subTest(field=field):
                before, after, caller, refs, (common, _, _) = self.pair(edit_after=lambda tool: tool.pop(field))
                result = compare_call_targets_from_indexes(before, after, caller, **refs)
                self.assertEqual("PARTIAL", result["status"])
                self.assert_nonempty_coverage(result, "after", reason)
                self.assertEqual([method_key(common)[1:]], result["common"])

    def test_matching_incomplete_policy_preserves_candidates_and_reasons(self):
        def duplicate_root(wala):
            wala["entrypoints"].append(wala["entrypoints"][0])

        cases = (
            (lambda wala: wala.pop("entrypoints"), "WALA_ENTRYPOINTS_UNKNOWN"),
            (lambda wala: wala.update(entrypoints=[]), "WALA_ENTRYPOINTS_UNKNOWN"),
            (lambda wala: wala.update(entrypoints=[{"name": "run"}]), "WALA_ENTRYPOINTS_UNKNOWN"),
            (duplicate_root, "WALA_ENTRYPOINTS_UNKNOWN"),
            (lambda wala: wala.pop("reflectionPolicy"), "WALA_REFLECTION_POLICY_UNKNOWN"),
            (lambda wala: wala.update(reflectionPolicy="unknown"), "WALA_REFLECTION_POLICY_UNKNOWN"),
        )
        for (edit, reason), synthetic_roots in product(cases, (False, True)):
            with self.subTest(reason=reason, edit=edit, synthetic_roots=synthetic_roots):
                before, after, caller, refs, targets = self.pair(
                    layout="nested", synthetic_roots=synthetic_roots, edit_before=edit, edit_after=edit)
                result = compare_call_targets_from_indexes(before, after, caller, **refs)
                self.assertEqual("PARTIAL", result["status"])
                for side in ("before", "after"):
                    self.assert_nonempty_coverage(result, side, reason)
                for field, target in zip(("common", "beforeOnly", "afterOnly"), targets):
                    self.assertEqual([method_key(target)[1:]], result[field])

    def test_incomplete_synthetic_roots_limit_the_affected_build(self):
        def omit_root(wala):
            wala["entrypoints"].pop()

        def make_root_unreachable(wala):
            declaration = next(item for item in wala["methods"] if item["name"] == "neighborOnly")
            key = method_key(declaration)
            declaration["reachable"] = False
            wala["calls"] = [row for row in wala["calls"]
                             if key not in (method_key(row["caller"]), method_key(row["target"]))]

        def make_root_bodyless(wala):
            declaration = next(item for item in wala["methods"] if item["name"] == "neighborOnly")
            declaration["hasBody"] = False

        cases = (None, omit_root, make_root_unreachable, make_root_bodyless)
        for edit, (side, other) in product(cases, (("before", "after"), ("after", "before"))):
            with self.subTest(edit=edit, side=side):
                before, after, caller, refs, targets = self.pair(
                    layout="nested", synthetic_roots=True, edit_before=edit if side == "before" else None,
                    edit_after=edit if side == "after" else None)
                if edit is None:
                    self.assert_delta(before, after, caller, refs, targets)
                    continue
                result = compare_call_targets_from_indexes(before, after, caller, **refs)
                self.assertEqual("PARTIAL", result["status"])
                self.assert_nonempty_coverage(result, side, "WALA_ENTRYPOINTS_UNKNOWN")
                self.assert_nonempty_coverage(result, other)
                for field, target in zip(("common", "beforeOnly", "afterOnly"), targets):
                    self.assertEqual([method_key(target)[1:]], result[field])

    def test_synthetic_root_normalization_keeps_policy_conflicts(self):
        cases = (
            (False, "entrypoints", lambda wala: [dict(wala["entrypoints"][0], **{"class": "other.Launcher"})]),
            (False, "reflectionPolicy", lambda _: "different-policy"),
            (True, "reflectionPolicy", lambda _: "different-policy"),
            (True, "algorithm", lambda _: "different-algorithm"),
        )
        for (synthetic_roots, field, changed), omit_reachability in product(cases, (False, True)):
            def edit(wala):
                wala[field] = changed(wala)
                if omit_reachability:
                    del wala["reachability"]

            with self.subTest(field=field, synthetic_roots=synthetic_roots, omit_reachability=omit_reachability):
                before, after, caller, refs, _ = self.pair(synthetic_roots=synthetic_roots, edit_after=edit)
                for left, right, left_ref, right_ref in (
                    (before, after, refs["before_ref"], refs["after_ref"]),
                    (after, before, refs["after_ref"], refs["before_ref"]),
                ):
                    with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: configSha256"):
                        compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)

    def test_configured_main_conflict_survives_missing_policy_fields(self):
        for layout, root, (omit_mode, omit_reachability) in product(
            ("flat", "nested"), ("same", "different", "missing"), product((False, True), repeat=2)
        ):
            def edit_wala(wala):
                if root == "different":
                    wala["entrypoints"][0]["class"] = "launcher.ReleaseEntry"
                elif root == "missing":
                    del wala["entrypoints"]
                if omit_reachability:
                    del wala["reachability"]

            def edit_provenance(provenance):
                if omit_mode:
                    del provenance["dependencyMode"]

            before, after, caller, refs, (common, old, new) = self.pair(
                layout=layout, edit_after=edit_wala, edit_after_provenance=edit_provenance)
            reasons = []
            if omit_mode:
                reasons.append("WALA_DEPENDENCY_MODE_UNKNOWN")
            if omit_reachability:
                reasons.append("WALA_SCOPE_UNKNOWN")
            if root == "missing":
                reasons.append("WALA_ENTRYPOINTS_UNKNOWN")
            for left, right, left_ref, right_ref, affected, unaffected, left_only, right_only in (
                (before, after, refs["before_ref"], refs["after_ref"], "after", "before", old, new),
                (after, before, refs["after_ref"], refs["before_ref"], "before", "after", new, old),
            ):
                with self.subTest(layout=layout, root=root, omit_mode=omit_mode,
                                  omit_reachability=omit_reachability, affected=affected):
                    if root == "different":
                        with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: configSha256"):
                            compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref,
                                                              after_ref=right_ref)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref,
                                                               after_ref=right_ref)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertEqual(None if reasons else explicit_comparison_sha(before), result["configSha256"])
                    self.assert_nonempty_coverage(result, affected, *reasons)
                    self.assert_nonempty_coverage(result, unaffected)
                    self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                    self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                     result["indexConfigSha256"])
                    for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                        self.assertEqual([method_key(target)[1:]], result[field])

    def test_generated_entrypoints_conflict_with_configured_main_without_policy_fields(self):
        caller = symbol("billing/invoice/worker", "demo.InvoiceWorker", "post")
        target = symbol(caller["module"], "demo.Ledger", "append", "(J)V")
        neighbor = dict(caller, descriptor="(Z)V")
        sources = ("app/demo/InvoiceWorker.java", "generated/demo/Ledger.java")
        before, before_ref = self.publish(
            "prior", caller, (target,), neighbor=neighbor, sources=sources,
            edit_provenance=lambda p: p.update(javaVersion="21.0.11"))

        def omit_dependency_mode(provenance):
            provenance["javaVersion"] = "21.0.11"
            del provenance["dependencyMode"]

        for roots, missing_calls in product(
            ("generated", "generated with duplicate", "same main", "duplicate"), (False, True)
        ):
            def edit_wala(wala):
                del wala["reachability"]
                if missing_calls:
                    del wala["calls"]
                if roots in ("duplicate", "generated with duplicate"):
                    wala["entrypoints"].append(wala["entrypoints"][0])

            after, after_ref = self.publish(
                "current", caller, (target,), neighbor=neighbor, sources=sources, synthetic_roots=roots.startswith("generated"),
                edit_wala=edit_wala, edit_provenance=omit_dependency_mode)
            # Isolate entrypoint evidence from the producer's other mode markers.
            del after["provenance"]["maximumBytecodeRelease"], after["input"]["classInputSha256"]
            del after["staticEvidence"]["javaparser"]["languageLevel"]
            after["input"].pop("dependencyArtifacts", None)
            pin_projection(after)
            after_ref = reference(after)
            for left, right, left_ref, right_ref, affected in (
                (before, after, before_ref, after_ref, "after"),
                (after, before, after_ref, before_ref, "before"),
            ):
                with self.subTest(roots=roots, missing_calls=missing_calls, affected=affected):
                    approvals = dict(before_ref=left_ref, after_ref=right_ref)
                    if roots.startswith("generated"):
                        with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: WALA analysis mode"):
                            compare_call_targets_from_indexes(left, right, caller, **approvals)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **approvals)
                    self.assertIsNone(result["configSha256"])
                    reasons = [BYTECODE_RELEASE_UNKNOWN, "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN",
                               PARSER_LANGUAGE_UNKNOWN]
                    if roots == "duplicate":
                        reasons.append("WALA_ENTRYPOINTS_UNKNOWN")
                    self.assert_nonempty_coverage(result, "after" if affected == "before" else "before")
                    if missing_calls:
                        self.assertEqual("UNRESOLVED", result["status"])
                        self.assert_side_coverage(result, affected, "missing", sorted([*reasons, "CALLS_NOT_COLLECTED"]))
                        expected = [None, None, None]
                    else:
                        self.assertEqual("PARTIAL", result["status"])
                        self.assert_nonempty_coverage(result, affected, *reasons)
                        expected = [[method_key(target)[1:]], [], []]
                    self.assertEqual(expected, [result[k] for k in ("common", "beforeOnly", "afterOnly")])

    def test_configured_main_conflict_survives_unavailable_wala(self):
        def change_main(wala):
            wala["entrypoints"][0]["class"] = "launcher.ReleaseEntry"

        for conflicting in (False, True):
            before, after, caller, refs, _ = self.pair(edit_after=change_main if conflicting else None)
            del after["staticEvidence"]["wala"]
            del after["indexSha256"]
            after["indexSha256"] = digest(after)
            with self.assertRaisesRegex(ValueError, "after method index does not match approved reference"):
                compare_call_targets_from_indexes(before, after, caller, **refs)
            # This branch models a separate approval of the incomplete index.
            after_ref = reference(after)
            for left, right, left_ref, right_ref, missing in (
                (before, after, refs["before_ref"], after_ref, "after"),
                (after, before, after_ref, refs["before_ref"], "before"),
            ):
                with self.subTest(conflicting=conflicting, missing=missing):
                    if conflicting:
                        with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: configSha256"):
                            compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref,
                                                              after_ref=right_ref)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref,
                                                               after_ref=right_ref)
                    self.assertEqual("UNRESOLVED", result["status"])
                    self.assertIsNone(result["configSha256"])
                    self.assert_side_coverage(result, missing, "missing", ["WALA_NOT_COLLECTED"])
                    self.assertEqual([None, None, None], [result[field] for field in ("common", "beforeOnly", "afterOnly")])

    def test_dependency_and_reachability_must_describe_same_entrypoint_policy(self):
        for synthetic_roots, omit_reachability in product((False, True), (False, True)):
            other_policy = ("entrypoint-reachable-call-edges-only" if synthetic_roots
                            else "all-included-concrete-methods-as-synthetic-roots")

            def contradict(wala):
                wala["reachability"] = other_policy

            edit_after = (lambda wala: wala.pop("reachability")) if omit_reachability else contradict
            before, after, caller, refs, _ = self.pair(synthetic_roots=synthetic_roots, edit_before=contradict,
                                                       edit_after=edit_after)
            for left, right, left_ref, right_ref in (
                (before, after, refs["before_ref"], refs["after_ref"]),
                (after, before, refs["after_ref"], refs["before_ref"]),
            ):
                with self.subTest(synthetic_roots=synthetic_roots, omit_reachability=omit_reachability):
                    with self.assertRaisesRegex(ValueError, "Invalid WALA reachability for reported dependencyMode"):
                        compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)

    def test_scope_checks_apply_even_to_incomplete_lists(self):
        for field, value, diagnostic in (
            ("version", "2.0.0", "configSha256"),
            ("reachability", "all-included-concrete-methods-as-synthetic-roots", "WALA reachability"),
            ("applicationOnly", False, "WALA applicationOnly"),
        ):
            def edit(wala):
                wala[field] = value
                del wala["calls"]

            with self.subTest(field=field):
                before, after, caller, refs, _ = self.pair(edit_after=edit)
                with self.assertRaisesRegex(ValueError, diagnostic):
                    compare_call_targets_from_indexes(before, after, caller, **refs)

        before, after, caller, refs, _ = self.pair(repository_after="other/release-lab")
        with self.assertRaisesRegex(ValueError, "repository"):
            compare_call_targets_from_indexes(before, after, caller, **refs)
        _, unrelated_module, _, other_refs, _ = self.pair(layout="nested")
        with self.assertRaisesRegex(ValueError, "caller module"):
            compare_call_targets_from_indexes(before, unrelated_module, caller,
                                              **dict(refs, after_ref=other_refs["after_ref"]))
        with self.assertRaisesRegex(ValueError, "selected caller.*descriptor"):
            compare_call_targets_from_indexes(before, after, dict(caller, descriptor="bad"), **refs)

    def test_each_side_requires_an_independent_run_and_digest_and_validates_content(self):
        before, after, caller, refs, _ = self.pair()
        for side, index in (("before", before), ("after", after)):
            ref_key = f"{side}_ref"
            ref = refs[ref_key]
            for wrong in (dict(ref, analysisRunId="otro"), dict(ref, indexSha256="0" * 64)):
                with self.subTest(side=side, wrong=wrong), self.assertRaisesRegex(ValueError, "approved reference"):
                    compare_call_targets_from_indexes(before, after, caller, **dict(refs, **{ref_key: wrong}))
            with self.assertRaisesRegex(ValueError, f"approved {side} index reference"):
                compare_call_targets_from_indexes(before, after, caller, **dict(refs, **{ref_key: None}))

            inputs = dict(before=before, after=after, caller=caller, **refs)
            for field, changed in (("calls", None), ("javaVersion", "21.0.12"), ("javaVendor", "Another Runtime Ltd.")):
                altered = deepcopy(index)
                if field == "calls":
                    altered["staticEvidence"]["wala"]["calls"].pop()
                else:
                    altered["provenance"][field] = changed
                inputs[side] = altered
                with self.subTest(side=side, field=field):
                    with self.assertRaisesRegex(ValueError, f"Invalid {side} method index"):
                        compare_call_targets_from_indexes(**inputs)
                    altered["indexSha256"] = digest({key: value for key, value in altered.items() if key != "indexSha256"})
                    with self.assertRaisesRegex(ValueError, f"{side} method index does not match approved reference"):
                        compare_call_targets_from_indexes(**inputs)
            inputs[side] = dict(index, schema="jjamtong.method-index.v2")
            with self.assertRaisesRegex(ValueError, f"Unsupported {side} method index schema"):
                compare_call_targets_from_indexes(**inputs)

    def test_pinned_index_cannot_disagree_with_its_own_wala_configuration(self):
        for field, value in (("version", "2.0.0"), ("algorithm", "alternate"),
                             ("reflectionPolicy", "inferred")):
            with self.subTest(field=field):
                before, after, caller, refs, _ = self.pair(synthetic_roots=True)
                after["staticEvidence"]["wala"][field] = value
                after["indexSha256"] = digest({key: value for key, value in after.items() if key != "indexSha256"})
                with self.assertRaisesRegex(ValueError, "Invalid after WALA configuration"):
                    compare_call_targets_from_indexes(before, after, caller, **dict(refs, after_ref=reference(after)))

    def test_entrypoint_copies_retain_usable_facts_without_claiming_completeness(self):
        cases = (("graph", None, None), ("config", "unknown", None), ("graph", [], None),
                 ("config", "partial", None), ("graph", "different", "Invalid .* WALA configuration.*entrypoints"),
                 ("config", "partial conflict", "Invalid .* WALA configuration.*entrypoints"))
        for layout, (copy, projection, conflict) in product(("flat", "nested"), cases):
            with self.subTest(layout=layout, copy=copy, projection=projection):
                before, after, caller, _, targets = self.pair(layout=layout)
                graph, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                main = graph["entrypoints"][0]
                other_main = dict(main, **{"class": "launcher.Other"})
                copies = {"graph": graph, "config": config}
                if projection == "partial":
                    projection = [None, main]
                elif projection == "different":
                    projection = [other_main]
                elif projection == "partial conflict":
                    projection = [None, other_main]
                copies[copy]["entrypoints"] = projection
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=((), ("WALA_ENTRYPOINTS_UNKNOWN",)))

    def test_synthetic_roots_use_known_scope_from_either_index(self):
        for layout, (field, rule), outside in product(
            ("flat", "nested"), (("includePackage", "demo"), ("excludedPackages", ["demo.hidden"]),
                                 ("excludedPackages", ["demo.hidden", None])), (False, True)
        ):
            with self.subTest(layout=layout, field=field, rule=rule, outside=outside):
                before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=True)
                before["config"]["scope"][field] = rule
                del after["config"]["scope"][field]
                if outside:
                    owner = "outside.Adapter" if field == "includePackage" else "demo.hidden.Adapter"
                    root = symbol(caller["module"], owner, "start")
                    wala = after["staticEvidence"]["wala"]
                    roots = [*wala["entrypoints"], root]
                    wala["entrypoints"] = after["config"]["tools"]["wala"]["entrypoints"] = roots
                self.assert_projected_pair(
                    before, after, caller, targets, conflict="WALA entrypoints.*synthetic root scope" if outside else None,
                    reasons=(("WALA_PACKAGE_SCOPE_UNKNOWN",) if rule == ["demo.hidden", None] else (),
                             ("WALA_PACKAGE_SCOPE_UNKNOWN",)))

    def test_boot_root_constraints_are_independent_of_wala_identity_markers(self):
        for (layout, field), producer, outside in product(
            (("flat", "algorithm"), ("nested", "version")), ("local", "peer", "opaque"), (False, True)
        ):
            with self.subTest(layout=layout, field=field, producer=producer, outside=outside):
                before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=True)
                scope_field = "includePackage" if layout == "flat" else "excludedPackages"
                before["config"]["scope"]["excludedPackages"] = ["demo.hidden"]
                after["config"]["scope"]["excludedPackages"] = ["demo.hidden"]
                del after["config"]["scope"][scope_field]
                for index in (before, after):
                    del index["staticEvidence"]["wala"][field], index["config"]["tools"]["wala"][field]
                    if producer == "opaque":
                        index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                if producer == "peer":
                    del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                if outside:
                    owner = "external.Launcher" if layout == "flat" else "demo.hidden.Launcher"
                    graph = after["staticEvidence"]["wala"]
                    roots = [*graph["entrypoints"], symbol(caller["module"], owner, "start")]
                    graph["entrypoints"] = after["config"]["tools"]["wala"]["entrypoints"] = roots
                self.assert_projected_pair(
                    before, after, caller, targets,
                    conflict="WALA entrypoints.*synthetic root scope" if outside and producer != "opaque" else None,
                    reasons=(("WALA_SCOPE_UNKNOWN",), ("WALA_SCOPE_UNKNOWN", "WALA_PACKAGE_SCOPE_UNKNOWN",
                             *(("ADAPTER_VERSION_UNKNOWN",) if producer == "peer" else ()),
                             *(("WALA_ENTRYPOINTS_UNKNOWN",) if outside else ()))))

    def test_versioned_javaparser_rejects_settings_it_does_not_publish(self):
        def clear_selected_calls(wala):
            selected = method_key(wala["methods"][0])
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != selected]

        for (field, value), projection, producer in product(
            (("algorithm", "symbol-resolution"), ("reflectionPolicy", "not-inferred"), ("entrypoints", [])),
            ("both copies", "config only", "graph only"), ("known", "peer identifies", "opaque")
        ):
            with self.subTest(field=field, projection=projection, producer=producer):
                before, after, caller, _, _ = self.pair(
                    layout="nested", synthetic_roots=True,
                    edit_before=clear_selected_calls, edit_after=clear_selected_calls)
                if producer == "peer identifies":
                    del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                for index in (before, after):
                    if producer == "opaque":
                        index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                    if index is after or producer != "peer identifies":
                        if projection != "graph only":
                            index["config"]["tools"]["javaparser"][field] = value
                        if projection != "config only":
                            index["staticEvidence"]["javaparser"][field] = value
                    pin_projection(index)
                for left, right in ((before, after), (after, before)):
                    refs = dict(before_ref=reference(left), after_ref=reference(right))
                    if producer != "opaque":
                        with self.assertRaisesRegex(ValueError, f"unsupported JavaParser {field}"):
                            compare_call_targets_from_indexes(left, right, caller, **refs)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **refs)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])
                    complete = projection == "both copies"
                    if complete:
                        self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                    else:
                        self.assertIsNone(result["configSha256"])
                    for side in ("before", "after"):
                        self.assert_side_coverage(result, side, "unknown",
                                                  ["WALA_DIAGNOSTIC_SCOPE_UNKNOWN"] if complete else
                                                  ["JAVAPARSER_CONFIGURATION_UNKNOWN", "WALA_DIAGNOSTIC_SCOPE_UNKNOWN"])

    def test_versioned_javaparser_unpublished_fields_distinguish_absence_from_concrete_values(self):
        def clear_selected_calls(wala):
            selected = method_key(wala["methods"][0])
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != selected]

        absent = object()
        cases = (
            ("absent", absent, None), ("null", None, "COMPLETE"), ("unavailable", "UnKnOwN", "PARTIAL"),
            ("empty list", [], "conflict"), ("invalid list", [None], "conflict"),
            ("mapping", {}, "conflict"), ("boolean", False, "conflict"), ("number", 0, "conflict"),
            ("empty text", "", "conflict"), ("concrete text", "not-inferred", "conflict"),
        )
        for layout, synthetic_roots in (("flat", False), ("nested", True)):
            before, original_after, caller, refs, _ = self.pair(
                layout=layout, synthetic_roots=synthetic_roots,
                edit_before=clear_selected_calls, edit_after=clear_selected_calls)
            baseline = compare_call_targets_from_indexes(before, original_after, caller, **refs)
            self.assertEqual("COMPLETE", baseline["status"])
            self.assertRegex(str(baseline["configSha256"]), r"^[0-9a-f]{64}$")
            for field, copies, (shape, value, expected) in product(
                ("algorithm", "reflectionPolicy", "entrypoints"),
                (("config",), ("graph",), ("config", "graph")), cases
            ):
                after = deepcopy(original_after)
                locations = dict(config=after["config"]["tools"]["javaparser"],
                                 graph=after["staticEvidence"]["javaparser"])
                for copy in copies:
                    if value is absent:
                        locations[copy].pop(field, None)
                    else:
                        locations[copy][field] = value
                if value is absent:
                    expected = "PARTIAL" if "config" in copies else "COMPLETE"
                pin_projection(after)
                for left, right, affected, healthy in ((before, after, "after", "before"),
                                                        (after, before, "before", "after")):
                    with self.subTest(layout=layout, field=field, copies=copies, shape=shape, affected=affected):
                        refs = dict(before_ref=reference(left), after_ref=reference(right))
                        if expected == "conflict":
                            with self.assertRaisesRegex(ValueError, f"unsupported JavaParser {field}"):
                                compare_call_targets_from_indexes(left, right, caller, **refs)
                            continue
                        result = compare_call_targets_from_indexes(left, right, caller, **refs)
                        self.assertEqual(expected, result["status"])
                        self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])
                        self.assert_side_coverage(result, healthy, "complete", [])
                        if expected == "PARTIAL":
                            self.assertIsNone(result["configSha256"])
                            self.assert_side_coverage(result, affected, "unknown", ["JAVAPARSER_CONFIGURATION_UNKNOWN"])
                        else:
                            self.assertEqual(baseline["configSha256"], result["configSha256"])
                            self.assert_side_coverage(result, affected, "complete", [])

    def test_versioned_tool_fields_must_be_published_by_the_owning_tool_and_copy(self):
        cases = (("config", "wala", "kind", "static-possible-call"),
                 ("config", "javaparser", "languageLevel", "JAVA_21"),
                 ("staticEvidence", "wala", "languageLevel", "JAVA_21"),
                 ("staticEvidence", "javaparser", "applicationOnly", True))
        for (location, tool, field, value), projection in product(cases, ("reported", "peer identifies", "unknown")):
            with self.subTest(location=location, tool=tool, field=field, projection=projection):
                before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                if projection == "peer identifies":
                    del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                if projection == "unknown":
                    del after["provenance"]["javaVendor"]
                for index in ((before, after) if projection == "reported" else (after,)):
                    tools = index["config"]["tools"] if location == "config" else index["staticEvidence"]
                    tools[tool][field] = "unknown" if projection == "unknown" else value
                label = "WALA" if tool == "wala" else "JavaParser"
                reasons = ("JAVA_VENDOR_UNKNOWN",)
                if projection == "unknown" and location == "staticEvidence":
                    reasons += ("WALA_SCOPE_UNKNOWN" if tool == "wala" else "JAVAPARSER_CONFIGURATION_UNKNOWN",)
                self.assert_projected_pair(
                    before, after, caller, targets,
                    conflict=None if projection == "unknown" else f"unsupported {label} {field}",
                    reasons=((), reasons))

    def test_foreign_static_tool_fields_distinguish_placeholders_from_reported_values(self):
        def clear_selected_calls(wala):
            selected = method_key(wala["methods"][0])
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != selected]

        fields = (("wala", "WALA", "languageLevel", "JAVA_17", "WALA_SCOPE_UNKNOWN"),
                  ("javaparser", "JavaParser", "reachability", "declaration-scope", "JAVAPARSER_CONFIGURATION_UNKNOWN"),
                  ("javaparser", "JavaParser", "applicationOnly", False, "JAVAPARSER_CONFIGURATION_UNKNOWN"))
        for (layout, adapter), (tool, label, field, concrete, gap), state in product(
            (("flat", "0.2.4"), ("nested", "0.2.5")), fields,
            ("null", "unknown", "list", "mapping", "concrete")
        ):
            with self.subTest(layout=layout, adapter=adapter, tool=tool, field=field, state=state):
                before, after, caller, _, _ = self.pair(layout=layout, edit_before=clear_selected_calls,
                                                       edit_after=clear_selected_calls)
                for index in (before, after):
                    index["config"]["adapter"] = index["provenance"]["adapterVersion"] = adapter
                after["staticEvidence"][tool][field] = {
                    "null": None, "unknown": "UnKnOwN", "list": [], "mapping": {}, "concrete": concrete
                }[state]
                for index in (before, after):
                    pin_projection(index)
                diagnostic = ["WALA_DIAGNOSTIC_SCOPE_UNKNOWN"] if adapter == "0.2.5" else []
                for left, right, affected, healthy in ((before, after, "after", "before"),
                                                        (after, before, "before", "after")):
                    refs = dict(before_ref=reference(left), after_ref=reference(right))
                    if adapter == "0.2.4" and state not in ("null", "unknown"):
                        with self.assertRaisesRegex(ValueError, f"unsupported {label} {field} placement"):
                            compare_call_targets_from_indexes(left, right, caller, **refs)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **refs)
                    complete = state == "null" and not diagnostic
                    self.assertEqual("COMPLETE" if complete else "PARTIAL", result["status"])
                    self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])
                    # Concrete metadata leaves its *peer* unverified when only one side reports it.
                    # A malformed value or unknown marker is a gap on the reporting side itself.
                    if state == "concrete":
                        affected, healthy = healthy, affected
                    self.assert_side_coverage(result, healthy, "unknown" if diagnostic else "complete", diagnostic)
                    verified = state == "null"
                    reasons = diagnostic if verified else sorted([*diagnostic, gap])
                    self.assert_side_coverage(result, affected, "unknown" if reasons else "complete", reasons)
                    if verified:
                        self.assertEqual(explicit_comparison_sha(before), result["configSha256"])
                    else:
                        self.assertIsNone(result["configSha256"])

    def test_reported_extra_static_settings_define_comparison_scope(self):
        fields = (("wala", "WALA", "languageLevel", "JAVA_17", "JAVA_21", "WALA_SCOPE_UNKNOWN"),
                  ("javaparser", "JavaParser", "reachability", "declaration-scope", "source-path-scope",
                   "JAVAPARSER_CONFIGURATION_UNKNOWN"),
                  ("javaparser", "JavaParser", "applicationOnly", False, True, "JAVAPARSER_CONFIGURATION_UNKNOWN"))
        diagnostic = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",)

        def report_later_adapter(provenance):
            provenance["adapterVersion"] = "0.2.5"

        for layout in ("flat", "nested"):
            before, after, caller, refs, targets = self.pair(layout=layout, edit_before_provenance=report_later_adapter,
                                                           edit_after_provenance=report_later_adapter)
            baseline = compare_call_targets_from_indexes(before, after, caller, **refs)
            base_digest = baseline["configSha256"]
            assert isinstance(base_digest, str)
            self.assertRegex(base_digest, r"^[0-9a-f]{64}$")
            for tool, label, field, first, second, gap in fields:
                with self.subTest(layout=layout, tool=tool, field=field):
                    left, right = deepcopy((before, after))
                    left["staticEvidence"][tool][field] = first
                    for marker in (None, "UnKnOwN"):
                        if marker is not None:
                            right["staticEvidence"][tool][field] = marker
                        with self.subTest(marker=marker):
                            self.assert_projected_pair(left, right, caller, targets,
                                                       reasons=(diagnostic, (*diagnostic, gap)))

                    fingerprints = {base_digest}
                    for value in (first, second):
                        for index in (left, right):
                            index["staticEvidence"][tool][field] = value
                            pin_projection(index)
                        forward, reverse = (
                            compare_call_targets_from_indexes(older, newer, caller,
                                                              before_ref=reference(older), after_ref=reference(newer))
                            for older, newer in ((left, right), (right, left))
                        )
                        new_digest = forward["configSha256"]
                        assert isinstance(new_digest, str)
                        self.assertRegex(new_digest, r"^[0-9a-f]{64}$")
                        self.assertEqual(forward["configSha256"], reverse["configSha256"])
                        self.assertEqual(baseline["indexConfigSha256"], forward["indexConfigSha256"])
                        self.assertNotIn(new_digest, fingerprints)
                        fingerprints.add(new_digest)
                        for result in (forward, reverse):
                            self.assertEqual("PARTIAL", result["status"])
                            for side in ("before", "after"):
                                self.assert_nonempty_coverage(result, side, *diagnostic)

                    left["staticEvidence"][tool][field] = first
                    for omit_vendor in (False, True):
                        if omit_vendor:
                            del right["provenance"]["javaVendor"]
                        with self.subTest(omit_vendor=omit_vendor):
                            self.assert_projected_pair(left, right, caller, targets, conflict=f"{label} {field}")

    def test_opaque_javaparser_copied_settings_distinguish_unknown_from_producer_nulls(self):
        absent = object()
        for layout, field, copies, value in product(
            ("flat", "nested"), ("algorithm", "reflectionPolicy", "entrypoints"),
            (("config",), ("graph",), ("config", "graph")), (absent, None, "UnKnOwN", {})
        ):
            with self.subTest(layout=layout, field=field, copies=copies, value="absent" if value is absent else value):
                before, after, caller, _, targets = self.pair(layout=layout)
                for index in (before, after):
                    index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                locations = dict(config=after["config"]["tools"]["javaparser"],
                                 graph=after["staticEvidence"]["javaparser"])
                for copy in copies:
                    if value is absent:
                        locations[copy].pop(field, None)
                    else:
                        locations[copy][field] = value
                verified = value is None or (value is absent and "config" not in copies)
                diagnostic = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",)
                if not verified:
                    self.assert_projected_pair(before, after, caller, targets,
                                               reasons=(diagnostic, (*diagnostic, "JAVAPARSER_CONFIGURATION_UNKNOWN")))
                    continue
                for index in (before, after):
                    pin_projection(index)
                for left, right in ((before, after), (after, before)):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=reference(left), after_ref=reference(right))
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertEqual(explicit_comparison_sha(before), result["configSha256"])
                    for side in ("before", "after"):
                        self.assert_nonempty_coverage(result, side, *diagnostic)

    def test_static_only_configuration_placement_is_independent_of_adapter(self):
        cases = (("0.2.5", "wala", "kind", "different-kind"),
                 ("0.2.5", "wala", "kind", "static-possible-call"),
                 ("unknown", "wala", "reachability", "entrypoint-reachable-call-edges-only"),
                 ("0.2.5", "wala", "applicationOnly", False),
                 ("unknown", "javaparser", "languageLevel", "JAVA_17"),
                 ("0.2.5", "wala", "kind", None),
                 ("0.2.5", "javaparser", "languageLevel", "unknown"))
        for adapter, tool, field, value in cases:
            with self.subTest(adapter=adapter, tool=tool, field=field, value=value):
                before, after, caller, _, (common, old, new) = self.pair()
                for index in (before, after):
                    index["config"]["adapter"] = index["provenance"]["adapterVersion"] = adapter
                unreported = value in (None, "unknown")
                for index in (after,) if unreported else (before, after):
                    index["config"]["tools"][tool][field] = value
                if not unreported:
                    label = "WALA" if tool == "wala" else "JavaParser"
                    self.assert_projected_pair(before, after, caller, (common, old, new),
                                               conflict=f"unsupported {label} {field} placement")
                    continue
                for index in (before, after):
                    pin_projection(index)
                for left, right, targets in ((before, after, (common, old, new)),
                                              (after, before, (common, new, old))):
                    refs = dict(before_ref=reference(left), after_ref=reference(right))
                    result = compare_call_targets_from_indexes(left, right, caller, **refs)
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertEqual(explicit_comparison_sha(before), result["configSha256"])
                    for side in ("before", "after"):
                        self.assert_nonempty_coverage(result, side, "WALA_DIAGNOSTIC_SCOPE_UNKNOWN")
                    self.assertEqual([[method_key(target)[1:]] for target in targets],
                                     [result[k] for k in ("common", "beforeOnly", "afterOnly")])

    def test_javaparser_copies_check_internal_and_cross_index_conflicts(self):
        for field, setting in (("version", "3.28.2"), ("algorithm", "custom-symbols"),
                               ("reflectionPolicy", "custom-reflection"), ("entrypoints", None)):
            for copy, disposition in (("graph", "missing"), ("config", "missing"),
                                      ("graph", "internal conflict"), ("config", "peer conflict")):
                with self.subTest(field=field, copy=copy, disposition=disposition):
                    before, after, caller, _, targets = self.pair(layout="nested")
                    reported = [dict(caller, name="sourceRoot")] if field == "entrypoints" else setting
                    changed = [caller] if field == "entrypoints" else "other-setting"
                    for index in (before, after):
                        if field != "version":
                            index["provenance"]["adapterVersion"] = index["config"]["adapter"] = "0.2.5"
                        index["staticEvidence"]["javaparser"][field] = reported
                        index["config"]["tools"]["javaparser"][field] = reported
                    graph, config = after["staticEvidence"]["javaparser"], after["config"]["tools"]["javaparser"]
                    if disposition == "internal conflict":
                        graph[field] = changed
                    elif disposition == "peer conflict":
                        graph[field], config[field] = changed, None
                    else:
                        (graph if copy == "graph" else config)[field] = None
                    conflict = (f"Invalid .* JavaParser configuration.*{field}" if disposition == "internal conflict"
                                else f"configSha256.*JavaParser {field}" if disposition == "peer conflict" else None)
                    gaps = () if field == "version" else ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",)
                    self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                               reasons=(gaps, (*gaps, "JAVAPARSER_CONFIGURATION_UNKNOWN")))

    def test_inner_schema_requires_v1_independently_of_the_approved_index_schema(self):
        for first, second in (("jjamtong.methods.v1", "jjamtong.methods.v2"),
                              ("jjamtong.methods.v2", "jjamtong.methods.v2"),
                              (None, "jjamtong.methods.v2"), ("jjamtong.methods.v1", None)):
            with self.subTest(schemas=(first, second)):
                before, after, caller, _, targets = self.pair()
                for index, schema in ((before, first), (after, second)):
                    index["config"]["schema"] = schema
                    self.assertEqual("jjamtong.method-index.v1", index["schema"])
                self.assert_projected_pair(before, after, caller, targets,
                                           conflict="Unsupported .* analysis schema" if second else None,
                                           reasons=((), ("ANALYSIS_SCHEMA_UNKNOWN",)))

    def test_pinned_index_cannot_disagree_with_its_adapter_provenance(self):
        before, after, caller, refs, _ = self.pair()
        after["provenance"]["adapterVersion"] = "synthetic-2"
        after["indexSha256"] = digest({key: value for key, value in after.items() if key != "indexSha256"})
        approved = reference(after)
        for left, right, left_ref, right_ref in ((before, after, refs["before_ref"], approved),
                                                 (after, before, approved, refs["before_ref"])):
            with self.assertRaisesRegex(ValueError, "Adapter version differs between index configuration and provenance"):
                compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)

    def test_reported_adapter_conflicts_survive_missing_corroboration(self):
        cases = (
            ("config", "0.2.4", False), ("config", "0.2.3", True),
            ("provenance", "0.2.4", False), ("provenance", "0.2.3", True),
        )
        for layout, synthetic_roots in (("flat", False), ("nested", True)):
            before, after, caller, refs, (common, old, new) = self.pair(layout=layout, synthetic_roots=synthetic_roots)
            for recorded_in, version, conflict in cases:
                # create_index copies the adapter into both records. Model a
                # separately pinned, incomplete v1 publication at this boundary.
                changed = deepcopy(after)
                if recorded_in == "config":
                    del changed["provenance"]["adapterVersion"]
                    changed["config"]["adapter"] = version
                else:
                    del changed["config"]["adapter"]
                    changed["provenance"]["adapterVersion"] = version
                changed["configSha256"] = digest(changed["config"])
                changed["indexSha256"] = digest({key: value for key, value in changed.items() if key != "indexSha256"})
                changed_ref = reference(changed)
                for left, right, left_ref, right_ref, side, left_only, right_only in (
                    (before, changed, refs["before_ref"], changed_ref, "after", old, new),
                    (changed, before, changed_ref, refs["before_ref"], "before", new, old),
                ):
                    with self.subTest(layout=layout, recorded_in=recorded_in, version=version, side=side):
                        approved = dict(before_ref=left_ref, after_ref=right_ref)
                        if conflict:
                            with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: configSha256.*adapter"):
                                compare_call_targets_from_indexes(left, right, caller, **approved)
                            continue
                        result = compare_call_targets_from_indexes(left, right, caller, **approved)
                        self.assertEqual("PARTIAL", result["status"])
                        self.assertIsNone(result["configSha256"])
                        self.assert_nonempty_coverage(result, side, "ADAPTER_VERSION_UNKNOWN")
                        self.assert_nonempty_coverage(result, "before" if side == "after" else "after")
                        self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                         result["indexConfigSha256"])
                        self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                        for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                            self.assertEqual([method_key(target)[1:]], result[field])

    def assert_projected_pair(self, before, after, caller, targets, *, conflict=None, reasons=((), ())):
        for index in (before, after):
            pin_projection(index)
        original = deepcopy((before, after, caller))
        common, old, new = targets
        for left, right, left_only, right_only, coverage_reasons in (
            (before, after, old, new, reasons), (after, before, new, old, reasons[::-1]),
        ):
            with self.subTest(left=left["analysisRunId"]):
                refs = dict(before_ref=reference(left), after_ref=reference(right))
                if conflict is not None:
                    with self.assertRaisesRegex(ValueError, conflict):
                        compare_call_targets_from_indexes(left, right, caller, **refs)
                    continue
                result = compare_call_targets_from_indexes(left, right, caller, **refs)
                self.assertEqual("PARTIAL", result["status"])
                self.assertIsNone(result["configSha256"])
                self.assertEqual([refs["before_ref"], refs["after_ref"]], [result["beforeRef"], result["afterRef"]])
                self.assertEqual([left["buildIdentity"], right["buildIdentity"]],
                                 [result["beforeBuild"], result["afterBuild"]])
                self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                 result["indexConfigSha256"])
                for side, gaps in zip(("before", "after"), coverage_reasons):
                    self.assert_nonempty_coverage(result, side, *gaps, partial="TARGET_OUTSIDE_PACKAGE_SCOPE" in gaps)
                for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                    self.assertEqual([method_key(target)[1:]], result[field])
        self.assertEqual(original, (before, after, caller))

    def test_producer_mode_facts_intersect_even_when_policy_is_missing(self):
        boot = "boot-nested-libraries-from-exact-artifact"
        nested_jar = {"entry": "BOOT-INF/lib/secondary-api.jar", "sha256": sha256(b"synthetic dependency").hexdigest()}
        cases = (
            ("runtime and bytecode conflict", dict(javaVersion="17", maximumBytecodeRelease=21), {},
             "Unsupported WALA javaVersion"),
            ("runtime without bytecode", dict(javaVersion="17"), {}, None),
            ("Boot without runtime vs runtime without policy", dict(dependencyMode=boot), dict(javaVersion="17"),
             "WALA analysis mode"),
            ("either mode can run on JDK 21", dict(dependencyMode=boot), dict(javaVersion="21"), None),
            ("parser levels distinguish modes", dict(javaVersion="21", languageLevel="JAVA_17"),
             dict(javaVersion="21", languageLevel="JAVA_21"), "WALA analysis mode"),
            ("matching parser levels", dict(javaVersion="21", languageLevel="JAVA_17"),
             dict(javaVersion="21", languageLevel="JAVA_17"), None),
            ("parser level absent", dict(javaVersion="21", languageLevel="JAVA_17"), dict(javaVersion="21"), None),
            ("parser level and bytecode conflict", dict(languageLevel="JAVA_17", maximumBytecodeRelease=21), {},
             "WALA languageLevel"),
            ("nested dependencies identify Boot", dict(languageLevel="JAVA_17"),
             dict(dependencyArtifacts=[nested_jar]), "WALA analysis mode"),
            ("valid dependency survives a malformed extra record", dict(languageLevel="JAVA_17"),
             dict(dependencyArtifacts=[None, nested_jar]), "WALA analysis mode"),
            ("dependent archive without a packaging peer", {}, dict(dependencyArtifacts=[nested_jar]), None),
            ("partial Boot dependencies without a packaging peer", {},
             dict(dependencyArtifacts=[nested_jar, dict(nested_jar, entry="invalid.jar")]), None),
            ("unique dependency survives a repeated sibling", dict(languageLevel="JAVA_17"),
             dict(dependencyArtifacts=[nested_jar, nested_jar, dict(nested_jar, entry="BOOT-INF/lib/other.jar")]),
             "WALA analysis mode"),
            ("missing dependencies say nothing about mode", dict(languageLevel="JAVA_21"), {}, None),
            ("empty dependency list is unverified", dict(languageLevel="JAVA_17"), dict(dependencyArtifacts=[]), None),
            ("nested path is unverified", dict(languageLevel="JAVA_17"),
             dict(dependencyArtifacts=[dict(nested_jar, entry="BOOT-INF/lib/nested/invalid.jar")]), None),
            ("invalid dependency digest", dict(languageLevel="JAVA_17"),
             dict(dependencyArtifacts=[dict(nested_jar, sha256="short")]), None),
            ("identical repeats retain Boot evidence", dict(languageLevel="JAVA_17"),
             dict(dependencyArtifacts=[nested_jar, nested_jar]), "WALA analysis mode"),
            ("identical repeats leave Boot inventory incomplete", dict(languageLevel="JAVA_21"),
             dict(dependencyArtifacts=[nested_jar, nested_jar]), None),
            ("checksum bound to the unpacked class input", dict(languageLevel="JAVA_17"),
             dict(classInputSha256=sha256(b"normalized synthetic classes current").hexdigest()), "WALA analysis mode"),
            ("unverified class input checksum", dict(languageLevel="JAVA_17"), dict(classInputSha256="bad"), None),
        )

        def project(index, facts):
            provenance = index["provenance"]
            for field in ("dependencyMode", "javaVersion", "maximumBytecodeRelease"):
                provenance.pop(field, None)
                if field in facts:
                    provenance[field] = facts[field]
            wala = index["staticEvidence"]["wala"]
            del wala["reachability"], wala["entrypoints"], index["config"]["tools"]["wala"]["entrypoints"]
            parser = index["staticEvidence"]["javaparser"]
            del parser["languageLevel"]
            if "languageLevel" in facts:
                parser["languageLevel"] = facts["languageLevel"]
            for field in ("dependencyArtifacts", "classInputSha256"):
                index["input"].pop(field, None)
                if field in facts:
                    index["input"][field] = facts[field]
            return ("WALA_SCOPE_UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN",
                    *(() if "maximumBytecodeRelease" in facts else (BYTECODE_RELEASE_UNKNOWN,)),
                    *(() if "dependencyMode" in facts else ("WALA_DEPENDENCY_MODE_UNKNOWN",)),
                    *(() if "javaVersion" in facts else ("JAVA_VERSION_UNKNOWN",)),
                    *(() if "languageLevel" in facts else (PARSER_LANGUAGE_UNKNOWN,)))

        for layout, (label, left, right, conflict) in product(("flat", "nested"), cases):
            with self.subTest(layout=layout, case=label):
                before, after, caller, _, targets = self.pair(layout=layout)
                reasons = project(before, left), project(after, right)
                if label in ("either mode can run on JDK 21", "dependent archive without a packaging peer",
                             "partial Boot dependencies without a packaging peer", "missing dependencies say nothing about mode",
                             "identical repeats leave Boot inventory incomplete"):
                    reasons = (*reasons[0], DEPENDENCY_ARTIFACTS_UNKNOWN), reasons[1]
                if label in ("either mode can run on JDK 21", "partial Boot dependencies without a packaging peer",
                             "missing dependencies say nothing about mode", "empty dependency list is unverified",
                             "nested path is unverified", "invalid dependency digest",
                             "identical repeats leave Boot inventory incomplete"):
                    reasons = reasons[0], (*reasons[1], DEPENDENCY_ARTIFACTS_UNKNOWN)
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict, reasons=reasons)

    def test_nested_archive_conflicts_and_bounds_use_distinct_facts(self):
        for publication, conflict in (("exact limit", None), ("over limit", "dependencyArtifacts.*256"),
                                      ("repeated record", None), ("contradictory record", "dependencyArtifacts.*digest")):
            with self.subTest(publication=publication):
                before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                records = [dict(entry=f"BOOT-INF/lib/library-{i}.jar", sha256="a" * 64) for i in range(256)]
                if publication == "over limit":
                    records.append(dict(entry="BOOT-INF/lib/extra.jar", sha256="b" * 64))
                elif publication == "repeated record":
                    records.append(records[0])
                elif publication == "contradictory record":
                    records.append(dict(records[0], sha256="b" * 64))
                after["input"]["dependencyArtifacts"] = records
                del after["provenance"]["javaVendor"]
                gaps = (DEPENDENCY_ARTIFACTS_UNKNOWN,) if publication == "repeated record" else ()
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=((), ("JAVA_VENDOR_UNKNOWN", *gaps)))

    def test_nested_archive_facts_are_bound_to_original_artifact_bytes(self):
        for same_artifact, projection in product((True, False), ("same", "digest conflict", "path conflict")):
            with self.subTest(same_artifact=same_artifact, projection=projection):
                before, after, caller, _, targets = self.pair(synthetic_roots=True)
                if same_artifact:
                    original = before["buildIdentity"]["artifactSha256"]
                    after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                    after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                record = dict(before["input"]["dependencyArtifacts"][0])
                if projection == "digest conflict":
                    record["sha256"] = "e" * 64
                elif projection == "path conflict":
                    record["entry"] = "BOOT-INF/lib/extra.jar"
                after["input"]["dependencyArtifacts"] = [None, record]
                del after["provenance"]["javaVendor"]
                conflict = "dependencyArtifacts.*same original" if same_artifact and projection != "same" else None
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=((), ("JAVA_VENDOR_UNKNOWN", DEPENDENCY_ARTIFACTS_UNKNOWN)))

    def test_boot_loading_order_is_comparable_for_complete_lists_of_the_same_artifact(self):
        library = {"entry": "BOOT-INF/lib/adapter.jar", "sha256": "a" * 64}
        for (same_artifact, projection), layout in product(
            ((True, "matching"), (True, "reversed"), (True, "malformed"), (True, "repeated"),
             (False, "reversed")), ("flat", "nested")
        ):
            with self.subTest(same_artifact=same_artifact, projection=projection, layout=layout):
                before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=True)
                if same_artifact:
                    original = before["buildIdentity"]["artifactSha256"]
                    after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                    after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                records = [*before["input"]["dependencyArtifacts"], library]
                before["input"]["dependencyArtifacts"] = records
                projected = records.copy() if projection == "matching" else records[::-1]
                if projection == "malformed":
                    projected.insert(1, None)
                if projection == "repeated":
                    projected.append(library)
                after["input"]["dependencyArtifacts"] = projected
                for index in (before, after):
                    pin_projection(index)
                common, old, new = targets
                for left, right, expected, side in ((before, after, (common, old, new), "after"),
                                                     (after, before, (common, new, old), "before")):
                    refs = dict(before_ref=reference(left), after_ref=reference(right))
                    if same_artifact and projection == "reversed":
                        with self.assertRaisesRegex(ValueError, "dependencyArtifacts.*order.*same original"):
                            compare_call_targets_from_indexes(left, right, caller, **refs)
                    elif projection in ("malformed", "repeated"):
                        result = compare_call_targets_from_indexes(left, right, caller, **refs)
                        self.assertEqual("PARTIAL", result["status"])
                        self.assert_nonempty_coverage(result, side, DEPENDENCY_ARTIFACTS_UNKNOWN)
                        self.assertEqual([[method_key(target)[1:]] for target in expected],
                                         [result[k] for k in ("common", "beforeOnly", "afterOnly")])
                    else:
                        self.assert_delta(left, right, caller, refs, expected)

    def test_direct_boot_member_fingerprints_do_not_depend_on_the_loader_contract(self):
        direct = "BOOT-INF/lib/secondary-api.jar"
        for (adapter, entry), same_artifact, projection in product(
            (("0.2.4", direct), ("0.2.5", direct), ("unknown", direct),
             ("0.2.5", "BOOT-INF/lib/optional/drivers/storage-adapter.jar"),
             ("unknown", "BOOT-INF/lib/extensions/queue-client.jar")), (True, False),
            ("reversed", "different inventory", "changed digest", "partial digest conflict")
        ):
            with self.subTest(adapter=adapter, entry=entry, same_artifact=same_artifact, projection=projection):
                before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                for index in (before, after):
                    index["config"]["adapter"] = index["provenance"]["adapterVersion"] = adapter
                if same_artifact:
                    original = before["buildIdentity"]["artifactSha256"]
                    after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                    after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                records = [dict(before["input"]["dependencyArtifacts"][0], entry=entry),
                           dict(entry="BOOT-INF/lib/launch-support.jar", sha256="d" * 64)]
                before["input"]["dependencyArtifacts"] = records
                changed = dict(records[0], sha256="e" * 64)
                after["input"]["dependencyArtifacts"] = {
                    "reversed": records[::-1], "different inventory": records[1:], "changed digest": [changed, records[1]],
                    "partial digest conflict": [None, changed],
                }[projection]
                del after["provenance"]["javaVendor"]
                conflict = None
                if same_artifact and (projection in ("changed digest", "partial digest conflict")
                                      or (projection == "different inventory" and adapter == "0.2.4")):
                    conflict = "dependencyArtifacts.*same original"
                elif same_artifact and projection == "reversed" and adapter == "0.2.4":
                    conflict = "dependencyArtifacts.*order.*same original"
                gaps = {"0.2.4": (), "0.2.5": ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",),
                        "unknown": ("ADAPTER_VERSION_UNKNOWN",)}[adapter]
                dependency_gap = ((DEPENDENCY_ARTIFACTS_UNKNOWN,)
                                  if adapter == "0.2.4" and projection == "partial digest conflict" else ())
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=(gaps, (*gaps, "JAVA_VENDOR_UNKNOWN", *dependency_gap)))

    def test_original_boot_fingerprints_require_loading_evidence_from_each_side(self):
        direct, nested = "BOOT-INF/lib/queue-client.jar", "BOOT-INF/lib/extensions/storage-adapter.jar"
        for adapter, entry, omit_both, conflict in (
            ("0.2.4", direct, False, "dependencyArtifacts.*same original"),
            ("0.2.4", nested, False, None),
            ("0.2.5", direct, False, None),
            ("0.2.5", nested, False, None),
            ("unknown", direct, False, None),
            ("0.2.5", direct, True, None),
        ):
            with self.subTest(adapter=adapter, entry=entry, omit_both=omit_both):
                before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                original = before["buildIdentity"]["artifactSha256"]
                after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                for index, sha in ((before, "a" * 64), (after, "b" * 64)):
                    index["config"]["adapter"] = index["provenance"]["adapterVersion"] = adapter
                    index["input"]["dependencyArtifacts"] = [dict(entry=entry, sha256=sha)]
                del after["provenance"]["dependencyMode"]
                if omit_both:
                    del before["provenance"]["dependencyMode"]
                gaps = {"0.2.4": (), "0.2.5": ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",),
                        "unknown": ("ADAPTER_VERSION_UNKNOWN",)}[adapter]
                if adapter == "0.2.4" and entry == nested:
                    gaps += (DEPENDENCY_ARTIFACTS_UNKNOWN,)
                missing_mode = "WALA_DEPENDENCY_MODE_UNKNOWN"
                self.assert_projected_pair(
                    before, after, caller, targets, conflict=conflict,
                    reasons=((*gaps, *((missing_mode,) if omit_both else ())), (*gaps, missing_mode)))

    def test_versioned_boot_compares_exact_zip_entries_outside_the_complete_list_shape(self):
        library = dict(entry="BOOT-INF/lib/runtime/clients/codec.jar", sha256="a" * 64)
        changed = dict(library, sha256="b" * 64)
        cases = (
            ("matching entry", True, [library], None),
            ("conflicting digest", True, [changed], "dependencyArtifacts.*same original"),
            ("conflict in partial list", True, [None, changed], "dependencyArtifacts.*same original"),
            ("same basename in a different directory", True,
             [dict(changed, entry="BOOT-INF/lib/extensions/codec.jar")], None),
            ("different original", False, [changed], None),
            ("complete peer list", True, [], None),
            ("subdirectory entries do not count toward the direct list limit", True,
             [dict(library, entry=f"BOOT-INF/lib/runtime/group-{i}/codec.jar") for i in range(257)], None),
        )
        for case, same_artifact, extra_records, conflict in cases:
            with self.subTest(case=case):
                before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                if same_artifact:
                    original = before["buildIdentity"]["artifactSha256"]
                    after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                    after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                before["input"]["dependencyArtifacts"].append(library)
                after["input"]["dependencyArtifacts"].extend(extra_records)
                del after["provenance"]["javaVendor"]
                after_gaps = (DEPENDENCY_ARTIFACTS_UNKNOWN,) if extra_records else ()
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=((DEPENDENCY_ARTIFACTS_UNKNOWN,), (*after_gaps, "JAVA_VENDOR_UNKNOWN")))

    def test_common_boot_mode_keeps_dependency_gaps_on_the_side_without_a_version(self):
        for layout, report_mode, inventory in product(
            ("flat", "nested"), (True, False), ("complete", "absent", "partial")
        ):
            with self.subTest(layout=layout, report_mode=report_mode, inventory=inventory):
                before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=True)
                del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                if not report_mode:
                    del after["provenance"]["dependencyMode"], after["staticEvidence"]["wala"]["reachability"]
                    del after["input"]["classInputSha256"], after["provenance"]["maximumBytecodeRelease"]
                    del after["staticEvidence"]["javaparser"]["languageLevel"]
                    after["staticEvidence"]["wala"]["entrypoints"] = after["config"]["tools"]["wala"]["entrypoints"] = None
                if inventory == "absent":
                    del after["input"]["dependencyArtifacts"]
                elif inventory == "partial":
                    after["input"]["dependencyArtifacts"].append(None)
                gaps = ("ADAPTER_VERSION_UNKNOWN",)
                if not report_mode:
                    gaps += ("WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN", BYTECODE_RELEASE_UNKNOWN,
                             PARSER_LANGUAGE_UNKNOWN, "WALA_ENTRYPOINTS_UNKNOWN")
                if inventory != "complete":
                    gaps += (DEPENDENCY_ARTIFACTS_UNKNOWN,)
                self.assert_projected_pair(before, after, caller, targets, reasons=((), gaps))

    def test_empty_caller_requires_the_versioned_boot_dependency_list(self):
        def clear_selected_calls(wala):
            selected = method_key(wala["methods"][0])
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != selected]

        for layout, projection in product(("flat", "nested"), ("complete", "absent", "null", "empty", "repeated")):
            with self.subTest(layout=layout, projection=projection):
                before, after, caller, _, _ = self.pair(layout=layout, synthetic_roots=True,
                                                       edit_before=clear_selected_calls, edit_after=clear_selected_calls)
                inputs = after["input"]
                if projection == "absent":
                    del inputs["dependencyArtifacts"]
                elif projection != "complete":
                    inputs["dependencyArtifacts"] = {"null": None, "empty": [],
                                                     "repeated": inputs["dependencyArtifacts"] * 2}[projection]
                pin_projection(after)
                for left, right, affected, healthy in ((before, after, "after", "before"),
                                                        (after, before, "before", "after")):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=reference(left), after_ref=reference(right))
                    complete = projection == "complete"
                    self.assertEqual("COMPLETE" if complete else "PARTIAL", result["status"])
                    self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])
                    self.assert_side_coverage(result, healthy, "complete", [])
                    self.assert_side_coverage(result, affected, "complete" if complete else "unknown",
                                              [] if complete else [DEPENDENCY_ARTIFACTS_UNKNOWN])

    def test_boot_class_only_archive_cannot_be_the_peer_boot_original(self):
        before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
        after["input"]["classInputSha256"] = before["buildIdentity"]["artifactSha256"]
        self.assert_projected_pair(before, after, caller, targets,
                                   conflict="classInputSha256.*peer original")

    def test_same_boot_original_class_digest_requires_a_verified_normalization_contract(self):
        def clear_selected_calls(wala):
            selected = method_key(wala["methods"][0])
            wala["calls"] = [call for call in wala["calls"] if method_key(call["caller"]) != selected]

        cases = (
            ("same bytes and matching digest", (), (), None, True),
            ("same bytes and different digest", (), (), "classInputSha256.*same original", True),
            ("different original", (), (), None, True),
            ("missing class digest", (), (), None, True),
            ("invalid class digest", (), (), None, True),
            ("unverified vendor", (), ("JAVA_VENDOR_UNKNOWN",), None, False),
            ("unverified runtime version", (), ("JAVA_VERSION_UNKNOWN",), None, False),
            ("different runtime version", (), (), "WALA javaVersion", False),
            ("opaque adapter", ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",), ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",), None, False),
            ("peer reports the only adapter version", (), ("ADAPTER_VERSION_UNKNOWN",), None, False),
            ("unverified adapter copy", (), ("ADAPTER_VERSION_UNKNOWN",), None, False),
            ("unverified Boot loading", (), ("WALA_DEPENDENCY_MODE_UNKNOWN",), None, False),
        )
        for layout, (case, before_gaps, after_gaps, conflict, verified) in product(("flat", "nested"), cases):
            with self.subTest(layout=layout, case=case):
                before, after, caller, _, _ = self.pair(layout=layout, synthetic_roots=True,
                                                       edit_before=clear_selected_calls, edit_after=clear_selected_calls)
                if case != "different original":
                    original = before["buildIdentity"]["artifactSha256"]
                    after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                if case == "same bytes and matching digest":
                    after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                elif case == "missing class digest":
                    del after["input"]["classInputSha256"]
                elif case == "invalid class digest":
                    after["input"]["classInputSha256"] = "invalid"
                elif case == "unverified vendor":
                    del after["provenance"]["javaVendor"]
                elif case == "unverified runtime version":
                    after["provenance"]["javaVersion"] = "unknown"
                elif case == "different runtime version":
                    after["provenance"]["javaVersion"] = "21.0.12"
                elif case == "opaque adapter":
                    for index in (before, after):
                        index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                elif case == "peer reports the only adapter version":
                    del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                elif case == "unverified adapter copy":
                    del after["provenance"]["adapterVersion"]
                elif case == "unverified Boot loading":
                    del after["provenance"]["dependencyMode"]
                for index in (before, after):
                    pin_projection(index)
                for left, right, gaps in ((before, after, (before_gaps, after_gaps)),
                                          (after, before, (after_gaps, before_gaps))):
                    refs = dict(before_ref=reference(left), after_ref=reference(right))
                    if conflict is not None:
                        with self.assertRaisesRegex(ValueError, conflict):
                            compare_call_targets_from_indexes(left, right, caller, **refs)
                        continue
                    result = compare_call_targets_from_indexes(left, right, caller, **refs)
                    self.assertEqual("COMPLETE" if verified else "PARTIAL", result["status"])
                    self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])
                    if verified:
                        self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                    else:
                        self.assertIsNone(result["configSha256"])
                    for side, side_gaps in zip(("before", "after"), gaps):
                        reasons = [] if verified else sorted((*side_gaps, "WALA_CLASS_INPUT_DIGEST_MISMATCH"))
                        self.assert_side_coverage(result, side, "complete" if verified else "unknown", reasons)

    def test_same_original_archive_bound_intersects_partial_lists(self):
        for last_entry in (256, 257):
            with self.subTest(last_entry=last_entry):
                before, after, caller, _, targets = self.pair(synthetic_roots=True)
                original = before["buildIdentity"]["artifactSha256"]
                after["buildIdentity"]["artifactSha256"] = after["input"]["artifactSha256"] = original
                after["input"]["classInputSha256"] = before["input"]["classInputSha256"]
                for index, entries in ((before, range(128)), (after, range(128, last_entry))):
                    index["input"]["dependencyArtifacts"] = [None, *(
                        dict(entry=f"BOOT-INF/lib/library-{i}.jar", sha256="a" * 64) for i in entries)]
                del after["provenance"]["javaVendor"]
                self.assert_projected_pair(before, after, caller, targets,
                                           conflict="dependencyArtifacts.*same original" if last_entry == 257 else None,
                                           reasons=((DEPENDENCY_ARTIFACTS_UNKNOWN,),
                                                    (DEPENDENCY_ARTIFACTS_UNKNOWN, "JAVA_VENDOR_UNKNOWN")))

    def test_versioned_producer_rejects_concrete_unsupported_settings(self):
        for field, location, invalid, reason in (
            ("languageLevel", "javaparser", "JAVA_11", PARSER_LANGUAGE_UNKNOWN),
            ("dependencyMode", "provenance", "custom-dependencies", "WALA_DEPENDENCY_MODE_UNKNOWN"),
            ("maximumBytecodeRelease", "provenance", 0, BYTECODE_RELEASE_UNKNOWN),
            ("reachability", "wala", "custom-roots", "WALA_SCOPE_UNKNOWN"),
            ("applicationOnly", "wala", False, "WALA_SCOPE_UNKNOWN"),
            ("kind", "wala", "custom-graph", "WALA_SCOPE_UNKNOWN"),
            ("reflectionPolicy", "wala", "inferred", "WALA_REFLECTION_POLICY_UNKNOWN"),
        ):
            for producer, setting in (("known", "invalid"), ("peer identifies", "invalid"),
                                      ("known", "missing"), ("opaque", "invalid")):
                with self.subTest(field=field, producer=producer, setting=setting):
                    before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                    if producer == "opaque":
                        for index in (before, after):
                            index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                    if producer == "peer identifies":
                        del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                    for index in (before, after):
                        tool = index["provenance"] if location == "provenance" else index["staticEvidence"][location]
                        if index is after or producer != "peer identifies":
                            tool[field] = invalid if setting == "invalid" else None
                            if field == "reflectionPolicy":
                                index["config"]["tools"]["wala"][field] = tool[field]
                    if producer == "opaque":
                        # Only the opaque control needs an independent gap for this assertion helper.
                        del after["provenance"]["javaVendor"]
                    opaque = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",) if producer == "opaque" else ()
                    gaps = (() if producer == "opaque" and field in ("languageLevel", "kind") else (reason,))
                    after_gaps = (*opaque, *gaps, *(("JAVA_VENDOR_UNKNOWN",) if producer == "opaque" else ()))
                    self.assert_projected_pair(
                        before, after, caller, targets,
                        conflict=f"WALA {field}" if producer != "opaque" and setting == "invalid" else None,
                        reasons=((*opaque, *gaps), after_gaps))

    def test_versioned_producer_enforces_tool_identity_without_both_adapter_copies(self):
        cases = (("wala", "version", "2.0.0", "WALA_SCOPE_UNKNOWN"),
                 ("wala", "algorithm", "RTA", "WALA_SCOPE_UNKNOWN"),
                 ("javaparser", "version", "3.29.0", "JAVAPARSER_CONFIGURATION_UNKNOWN"),
                 ("javaparser", "kind", "custom-resolution", "JAVAPARSER_CONFIGURATION_UNKNOWN"))
        for (tool, field, invalid, reason), state, layout in product(
            cases, ("both incompatible", "peer identifies", "missing"), ("flat", "nested")
        ):
            with self.subTest(tool=tool, field=field, state=state, layout=layout):
                before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=layout == "nested")
                if state == "peer identifies":
                    del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                settings = {"both incompatible": ((before, invalid), (after, invalid)),
                            "peer identifies": ((before, None), (after, invalid)), "missing": ((after, None),)}
                for index, value in settings[state]:
                    index["staticEvidence"][tool][field] = value
                    if field != "kind":
                        index["config"]["tools"][tool][field] = value
                label = "WALA" if tool == "wala" else "JavaParser"
                self.assert_projected_pair(before, after, caller, targets, reasons=((), (reason,)),
                                           conflict=None if state == "missing" else f"{label} {field}")

    def test_opaque_parser_language_levels_are_compared_and_bound(self):
        for layout in ("flat", "nested"):
            digests = {}
            for first, second in (("JAVA_17", "JAVA_17"), ("JAVA_21", "JAVA_21"), ("JAVA_17", "JAVA_21"),
                                  ("JAVA_21", None), (None, None)):
                with self.subTest(layout=layout, first=first, second=second):
                    before, after, caller, _, targets = self.pair(layout=layout)
                    for index, language in ((before, first), (after, second)):
                        index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                        parser = index["staticEvidence"]["javaparser"]
                        if language is None:
                            del parser["languageLevel"]
                        else:
                            parser["languageLevel"] = language
                        pin_projection(index)
                    diagnostic = "WALA_DIAGNOSTIC_SCOPE_UNKNOWN"
                    if first is None or second is None or first != second:
                        self.assert_projected_pair(
                            before, after, caller, targets, conflict="JavaParser languageLevel" if second else None,
                            reasons=tuple((diagnostic, PARSER_LANGUAGE_UNKNOWN) if level is None else (diagnostic,)
                                          for level in (first, second)))
                        continue
                    for left, right, (common, old, new) in ((before, after, targets),
                                                            (after, before, (targets[0], targets[2], targets[1]))):
                        result = compare_call_targets_from_indexes(left, right, caller,
                                                                   before_ref=reference(left), after_ref=reference(right))
                        self.assertEqual("PARTIAL", result["status"])
                        self.assertIsInstance(result["configSha256"], str)
                        self.assertEqual(digests.setdefault(first, result["configSha256"]), result["configSha256"])
                        for side in ("before", "after"):
                            self.assert_nonempty_coverage(result, side, diagnostic)
                        self.assertEqual([[method_key(target)[1:]] for target in (common, old, new)],
                                         [result[k] for k in ("common", "beforeOnly", "afterOnly")])
            self.assertNotEqual(digests["JAVA_17"], digests["JAVA_21"])

    def test_main_identity_only_constrains_a_single_possible_configured_main_mode(self):
        cases = (
            ("17", None, "different", "configSha256.*entrypoints"),
            ("17", None, "same", None),
            ("17", None, "missing", None),
            ("21", None, "different", None),
            ("21", "JAVA_17", "different", "configSha256.*entrypoints"),
            ("21", "JAVA_21", "different", None),
            ("21", None, "outside include", "configSha256.*entrypoints"),
            ("21", "JAVA_21", "outside include", "WALA analysis mode"),
        )
        for layout, (java, language, main, conflict) in product(("flat", "nested"), cases):
            with self.subTest(layout=layout, java=java, language=language, main=main):
                before, after, caller, _, targets = self.pair(layout=layout)
                for index in (before, after):
                    provenance = index["provenance"]
                    del provenance["dependencyMode"], provenance["maximumBytecodeRelease"]
                    provenance["javaVersion"] = java
                    del index["staticEvidence"]["wala"]["reachability"]
                    del index["input"]["classInputSha256"], index["staticEvidence"]["javaparser"]["languageLevel"]
                if language is not None:
                    before["staticEvidence"]["javaparser"]["languageLevel"] = language
                wala, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                if main in ("different", "outside include"):
                    owner = "demo.launcher.Next" if main == "different" else "launcher.Next"
                    # The original root also serves as a call owner in the fixture.
                    entrypoints = [{**wala["entrypoints"][0], "class": owner}]
                    wala["entrypoints"] = config["entrypoints"] = entrypoints
                elif main == "missing":
                    del wala["entrypoints"], config["entrypoints"]
                other = (BYTECODE_RELEASE_UNKNOWN, "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN")
                before_gaps = {None: (PARSER_LANGUAGE_UNKNOWN,),
                               "JAVA_21": ("WALA_ENTRYPOINTS_UNKNOWN", DEPENDENCY_ARTIFACTS_UNKNOWN)}
                after_gaps = (PARSER_LANGUAGE_UNKNOWN, *(("WALA_ENTRYPOINTS_UNKNOWN",) if main == "missing" else ()))
                if language == "JAVA_21":
                    after_gaps += (DEPENDENCY_ARTIFACTS_UNKNOWN, "WALA_ENTRYPOINTS_UNKNOWN")
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=(other + before_gaps.get(language, ()), other + after_gaps))

    def test_one_adapter_record_restricts_modes_without_verifying_provenance(self):
        for copy_missing, adapter, runtime in product(("config", "provenance"), ("0.2.4", "0.2.3", "unknown"),
                                                       ("17", "21", None)):
            with self.subTest(copy_missing=copy_missing, adapter=adapter, runtime=runtime):
                before, after, caller, _, targets = self.pair(
                    layout="nested", synthetic_roots=True,
                    edit_before_provenance=lambda p: p.update(adapterVersion=adapter),
                    edit_after_provenance=lambda p: p.update(adapterVersion=adapter))
                recorded = ("config", "adapter") if copy_missing == "config" else ("provenance", "adapterVersion")
                del after[recorded[0]][recorded[1]], before["provenance"]["javaVersion"]
                if runtime is None:
                    del after["provenance"]["javaVersion"]
                else:
                    after["provenance"]["javaVersion"] = runtime
                conflict = "Unsupported WALA javaVersion" if adapter == "0.2.4" and runtime == "17" else None
                before_reasons = {"0.2.4": (), "0.2.3": ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",),
                                  "unknown": ("ADAPTER_VERSION_UNKNOWN",)}[adapter]
                after_reasons = ("ADAPTER_VERSION_UNKNOWN",) + (("JAVA_VERSION_UNKNOWN",) if runtime is None else ())
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=((*before_reasons, "JAVA_VERSION_UNKNOWN"), after_reasons))

    def test_opaque_producers_keep_reported_policy_checks_without_packaging_inference(self):
        for adapter, non_main in product(("0.2.3", "unknown"), (False, True)):
            def edit(wala):
                if non_main:
                    # Replace the root record to preserve the call edge that shares it.
                    wala["entrypoints"] = [{**wala["entrypoints"][0], "name": "launch"}]

            before, after, caller, _, targets = self.pair(
                edit_after=edit, edit_before_provenance=lambda p: p.update(adapterVersion=adapter),
                edit_after_provenance=lambda p: p.update(adapterVersion=adapter))
            for index in (before, after):
                index["staticEvidence"]["javaparser"]["languageLevel"] = "JAVA_21"
            after["input"]["dependencyArtifacts"] = [{"entry": "BOOT-INF/lib/api.jar", "sha256": "a" * 64}]
            # Opaque versions keep the reported explicit scope without inferring packaging.
            if not non_main:
                del after["provenance"]["dependencyMode"]
            adapter_gap = ("ADAPTER_VERSION_UNKNOWN" if adapter == "unknown" else "WALA_DIAGNOSTIC_SCOPE_UNKNOWN",)
            self.assert_projected_pair(
                before, after, caller, targets,
                conflict="configSha256.*WALA entrypoints" if non_main else None,
                reasons=(adapter_gap, (*adapter_gap, "WALA_DEPENDENCY_MODE_UNKNOWN")))

    def test_opaque_explicit_entrypoints_compare_jvm_identity_and_list_bounds(self):
        cases = (("complete", "reordered"), ("complete", "different overload"),
                 ("complete", "partial subset"), ("complete", "partial conflict"),
                 ("partial subset", "partial conflict"), ("one copy", "partial conflict"),
                 ("one copy", "reordered"))
        for layout, (before_list, after_list) in product(("flat", "nested"), cases):
            with self.subTest(layout=layout, before_list=before_list, after_list=after_list):
                before, after, caller, _, targets = self.pair(layout=layout)
                primary = dict(caller)
                overload = dict(caller, descriptor="(Z)V")
                other = dict(caller, name="neighborOnly", descriptor="(Z)V")
                for index, shape in ((before, before_list), (after, after_list)):
                    index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                    roots = {"complete": [primary, overload], "reordered": [overload, primary],
                             "different overload": [primary, dict(overload, descriptor="(I)V")],
                             "partial subset": [None, overload],
                             "partial conflict": [None, other], "one copy": [primary, overload]}[shape]
                    index["config"]["tools"]["wala"]["entrypoints"] = roots
                    index["staticEvidence"]["wala"]["entrypoints"] = (
                        None if shape == "one copy" else [dict(root, synthetic=False) if root else None for root in roots])
                diagnostic = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",)
                if (before_list, after_list) != ("complete", "reordered"):
                    gaps = tuple(diagnostic if shape in ("complete", "reordered")
                                 else (*diagnostic, "WALA_ENTRYPOINTS_UNKNOWN") for shape in (before_list, after_list))
                    conflict = after_list == "different overload" or (
                        after_list == "partial conflict" and before_list != "partial subset")
                    self.assert_projected_pair(before, after, caller, targets, reasons=gaps,
                                               conflict="configSha256.*WALA entrypoints" if conflict else None)
                    continue
                for index in (before, after):
                    pin_projection(index)
                fingerprint = None
                for left, right, expected in ((before, after, targets), (after, before, (targets[0], targets[2], targets[1]))):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=reference(left), after_ref=reference(right))
                    self.assertEqual("PARTIAL", result["status"])
                    self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                    fingerprint = fingerprint or result["configSha256"]
                    self.assertEqual(fingerprint, result["configSha256"])
                    for side in ("before", "after"):
                        self.assert_nonempty_coverage(result, side, *diagnostic)
                    self.assertEqual([[method_key(target)[1:]] for target in expected],
                                     [result[k] for k in ("common", "beforeOnly", "afterOnly")])

    def test_partial_configured_main_keeps_known_identity(self):
        wrong_module = symbol("other", "demo.Other", "main", "([Ljava/lang/String;)V")
        cases = ((False, {"name": "main"}), (True, {"name": "main"}), (True, wrong_module))

        def change_main(wala):
            main = wala["entrypoints"][0]
            for declaration in wala["methods"]:
                if method_key(declaration) == method_key(main):
                    declaration["class"] = "demo.launcher.Next"
            main["class"] = "demo.launcher.Next"

        for layout, (different, extra), missing_copy in product(("flat", "nested"), cases, (None, "graph", "config")):
            with self.subTest(layout=layout, different=different, extra=extra, missing_copy=missing_copy):
                before, after, caller, _, targets = self.pair(
                    layout=layout, edit_after=change_main if different else None)
                graph, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                graph["entrypoints"] = config["entrypoints"] = [extra, *graph["entrypoints"]]
                if missing_copy is not None:
                    del (graph if missing_copy == "graph" else config)["entrypoints"]
                self.assert_projected_pair(
                    before, after, caller, targets,
                    conflict="configSha256.*entrypoints" if different else None,
                    reasons=((), ("WALA_ENTRYPOINTS_UNKNOWN",)))

    def test_partial_root_lists_keep_individual_constraints(self):
        cases = (("local contract", "0.2.4", "0.2.4", False), ("common contract", "0.2.4", None, False),
                 ("opaque contract", "0.2.3", None, True), ("opaque contract", "0.2.3", None, False))
        for (contract, primary_adapter, peer_adapter, peer_reports_mode), extra in product(
            cases, ("second main", "non-main", "duplicate", "missing identity")
        ):
            with self.subTest(contract=contract, peer_reports_mode=peer_reports_mode, extra=extra):
                before, after, caller, _, targets = self.pair(
                    layout="nested", edit_before_provenance=lambda p: p.update(adapterVersion=primary_adapter),
                    edit_after_provenance=lambda p: p.update(adapterVersion=peer_adapter))
                graph, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                root = graph["entrypoints"][0]
                incomplete = {"name": "main"}
                additions = {"second main": [dict(root, **{"class": "demo.deploy.Backup"})],
                             "non-main": [dict(root, name="launch")], "duplicate": [root], "missing identity": []}
                config["entrypoints"] = [root, incomplete, *additions[extra]]
                if contract == "local contract":
                    graph["entrypoints"] = config["entrypoints"]
                else:
                    del graph["entrypoints"]
                del graph["reachability"]
                if not peer_reports_mode:
                    del after["provenance"]["dependencyMode"]
                del after["provenance"]["maximumBytecodeRelease"], after["staticEvidence"]["javaparser"]["languageLevel"]
                conflict = None
                if extra in ("second main", "non-main"):
                    if contract == "local contract":
                        conflict = "Invalid WALA entrypoints"
                    elif contract == "common contract":
                        conflict = "Incompatible comparison scope: WALA entrypoints"
                    elif peer_reports_mode:
                        conflict = "configSha256.*WALA entrypoints"
                primary_reasons = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",) if contract == "opaque contract" else ()
                peer_reasons = (("ADAPTER_VERSION_UNKNOWN", PARSER_LANGUAGE_UNKNOWN) if peer_adapter is None
                                else (PARSER_LANGUAGE_UNKNOWN,))
                if not peer_reports_mode:
                    peer_reasons += ("WALA_DEPENDENCY_MODE_UNKNOWN",)
                self.assert_projected_pair(
                    before, after, caller, targets, conflict=conflict,
                    reasons=(primary_reasons, (*peer_reasons, BYTECODE_RELEASE_UNKNOWN, "WALA_SCOPE_UNKNOWN",
                                               "WALA_ENTRYPOINTS_UNKNOWN")))

    def test_class_input_relation_is_validated_against_the_original(self):
        relations = ("same", "different", "malformed", "missing", "original copy missing", "original copy conflicts",
                     "same with nested dependency")
        for layout, relation in product(("flat", "nested"), relations):
            with self.subTest(layout=layout, relation=relation):
                boot, boot_after, caller, _, targets = self.pair(layout=layout, synthetic_roots=True)
                plain, plain_after, _, _, _ = self.pair(layout=layout)
                # Give the peer only the packaging relation, plus a JDK valid
                # in both modes. The candidate change is independent of the JAR.
                after = boot_after if relation == "different" else plain_after
                plain["provenance"]["javaVersion"] = after["provenance"]["javaVersion"] = "21.0.11"
                for field in ("dependencyMode", "maximumBytecodeRelease"):
                    del after["provenance"][field]
                del after["staticEvidence"]["javaparser"]["languageLevel"]
                after["input"].pop("dependencyArtifacts", None)
                graph = after["staticEvidence"]["wala"]
                del graph["reachability"], graph["entrypoints"], after["config"]["tools"]["wala"]["entrypoints"]
                inputs = after["input"]
                if relation == "malformed":
                    inputs["classInputSha256"] = "invalid"
                elif relation == "missing":
                    del inputs["classInputSha256"]
                elif relation == "original copy missing":
                    del inputs["artifactSha256"]
                elif relation == "original copy conflicts":
                    inputs["artifactSha256"] = sha256(b"another original").hexdigest()
                elif relation == "same with nested dependency":
                    inputs["dependencyArtifacts"] = [None, *boot_after["input"]["dependencyArtifacts"]]
                reasons = ((), (BYTECODE_RELEASE_UNKNOWN, "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN",
                                "WALA_ENTRYPOINTS_UNKNOWN", PARSER_LANGUAGE_UNKNOWN))
                artifact_conflict = {"original copy conflicts": "WALA artifactSha256",
                                     "same with nested dependency": "WALA dependencyArtifacts"}.get(relation)
                self.assert_projected_pair(
                    boot, after, caller, targets, reasons=(reasons[0], (*reasons[1], DEPENDENCY_ARTIFACTS_UNKNOWN)),
                    conflict="WALA analysis mode" if relation in ("same", "original copy missing") else artifact_conflict)
                self.assert_projected_pair(plain, after, caller, targets, reasons=reasons,
                                           conflict="WALA analysis mode" if relation == "different" else artifact_conflict)

    def test_common_adapter_constrains_packaging_without_verifying_the_peer_version(self):
        boot_dependency = {"entry": "BOOT-INF/lib/util.jar", "sha256": sha256(b"nested dependency").hexdigest()}
        cases = (("classInputSha256", "plain"), ("classInputSha256", "boot"),
                 ("languageLevel", "plain"), ("languageLevel", "boot"),
                 ("dependencyArtifacts", "boot"), ("dependencyArtifacts", None))
        for primary_adapter, primary_mode, (field, peer_mode) in product(
            ("0.2.4", "0.2.3", None), ("boot", "plain"), cases
        ):
            with self.subTest(adapter=primary_adapter, primary_mode=primary_mode, field=field, peer_mode=peer_mode):
                before, after, caller, _, targets = self.pair(
                    layout="nested", synthetic_roots=primary_mode == "boot",
                    edit_before_provenance=lambda p: p.update(adapterVersion=primary_adapter, javaVersion="21.0.11"))
                provenance, inputs = after["provenance"], after["input"]
                for key in ("adapterVersion", "dependencyMode", "maximumBytecodeRelease"):
                    del provenance[key]
                del after["config"]["adapter"]
                provenance["javaVersion"] = "21.0.11"
                graph, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                del graph["reachability"], graph["entrypoints"], config["entrypoints"]
                parser = after["staticEvidence"]["javaparser"]
                del parser["languageLevel"], inputs["classInputSha256"]
                inputs.pop("dependencyArtifacts", None)
                if field == "classInputSha256":
                    inputs[field] = (inputs["artifactSha256"] if peer_mode == "plain"
                                     else sha256(b"normalized peer classes").hexdigest())
                elif field == "languageLevel":
                    parser[field] = "JAVA_17" if peer_mode == "plain" else "JAVA_21"
                else:
                    inputs[field] = [None, boot_dependency] if peer_mode == "boot" else [None]
                conflict = (f"Incompatible comparison scope: WALA {field}"
                            if primary_adapter == "0.2.4" and peer_mode not in (None, primary_mode) else None)
                if field == "languageLevel" and peer_mode != primary_mode and primary_adapter != "0.2.4":
                    conflict = "JavaParser languageLevel"
                primary_reasons = {"0.2.4": (), "0.2.3": ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",),
                                   None: ("ADAPTER_VERSION_UNKNOWN",)}[primary_adapter]
                parser_gap = () if field == "languageLevel" else (PARSER_LANGUAGE_UNKNOWN,)
                dependency_gap = ((DEPENDENCY_ARTIFACTS_UNKNOWN,)
                                  if primary_adapter == "0.2.4" and primary_mode == "boot" else ())
                self.assert_projected_pair(
                    before, after, caller, targets, conflict=conflict,
                    reasons=(primary_reasons, ("ADAPTER_VERSION_UNKNOWN", BYTECODE_RELEASE_UNKNOWN,
                                               "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN",
                                               "WALA_ENTRYPOINTS_UNKNOWN", *parser_gap, *dependency_gap)))

    def test_original_artifact_identity_is_independent_of_adapter_and_packaging(self):
        for adapter, original in product(("0.2.4", "0.2.3", "unknown"), ("same", "different", "missing")):
            with self.subTest(adapter=adapter, original=original):
                before, after, caller, _, targets = self.pair(
                    edit_before_provenance=lambda p: p.update(adapterVersion=adapter),
                    edit_after_provenance=lambda p: p.update(adapterVersion=adapter))
                inputs = after["input"]
                del inputs["classInputSha256"], after["staticEvidence"]["wala"]["reachability"]
                del after["provenance"]["dependencyMode"], after["provenance"]["maximumBytecodeRelease"]
                if original == "different":
                    inputs["artifactSha256"] = before["buildIdentity"]["artifactSha256"]
                elif original == "missing":
                    del inputs["artifactSha256"]
                adapter_reasons = {"0.2.4": (), "0.2.3": ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",),
                                   "unknown": ("ADAPTER_VERSION_UNKNOWN",)}[adapter]
                self.assert_projected_pair(
                    before, after, caller, targets, conflict="WALA artifactSha256" if original == "different" else None,
                    reasons=(adapter_reasons, (*adapter_reasons, BYTECODE_RELEASE_UNKNOWN,
                                               "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN")))

    def test_versioned_boot_runtime_constrains_a_peer_without_adapter_records(self):
        for layout, java, cap in product(("flat", "nested"), ("17.0.19", "21.0.11", None), (17, 21, None)):
            with self.subTest(layout=layout, java=java, cap=cap):
                before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=True)
                del before["provenance"]["javaVersion"], before["provenance"]["maximumBytecodeRelease"]
                del after["config"]["adapter"], after["provenance"]["adapterVersion"]
                for field, value in (("javaVersion", java), ("maximumBytecodeRelease", cap)):
                    if value is None:
                        del after["provenance"][field]
                    else:
                        after["provenance"][field] = value
                conflict = "WALA maximumBytecodeRelease" if cap == 17 else "WALA javaVersion" if java == "17.0.19" else None
                gaps = ("ADAPTER_VERSION_UNKNOWN", *(() if java is not None else ("JAVA_VERSION_UNKNOWN",)),
                        *(() if cap is not None else (BYTECODE_RELEASE_UNKNOWN,)))
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=(("JAVA_VERSION_UNKNOWN", BYTECODE_RELEASE_UNKNOWN), gaps))

    def test_opaque_root_shape_cannot_replace_unreported_policies(self):
        for layout, adapter, wala_version in (
            ("flat", "0.2.3", "1.9.0"), ("nested", "unknown", "1.9.0"), ("nested", "0.2.4", "2.0.0")
        ):
            with self.subTest(layout=layout, adapter=adapter, wala_version=wala_version):
                before, after, caller, _, targets = self.pair(
                    layout=layout, edit_before_provenance=lambda p: p.update(adapterVersion=adapter),
                    edit_after_provenance=lambda p: p.update(adapterVersion=adapter),
                    edit_before=lambda wala: wala.update(version=wala_version),
                    edit_after=lambda wala: wala.update(version=wala_version))
                graph, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                graph["entrypoints"] = config["entrypoints"] = [dict(graph["entrypoints"][0], name="launch")]
                del graph["reachability"], after["provenance"]["dependencyMode"]
                reason = "ADAPTER_VERSION_UNKNOWN" if adapter == "unknown" else "WALA_DIAGNOSTIC_SCOPE_UNKNOWN"
                self.assert_projected_pair(
                    before, after, caller, targets,
                    conflict="unsupported WALA version" if adapter == "0.2.4" else None,
                    reasons=((reason,), (reason, "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN",
                                          "WALA_ENTRYPOINTS_UNKNOWN")))

    def test_opaque_explicit_roots_require_a_policy_report_on_each_side(self):
        for peer_reachability in (False, True):
            with self.subTest(peer_reachability=peer_reachability):
                before, after, caller, _, targets = self.pair(
                    layout="nested", edit_before_provenance=lambda p: p.update(adapterVersion="0.2.5"),
                    edit_after_provenance=lambda p: p.update(adapterVersion="0.2.5"))
                del before["staticEvidence"]["wala"]["reachability"], after["provenance"]["dependencyMode"]
                graph = after["staticEvidence"]["wala"]
                if not peer_reachability:
                    del graph["reachability"]
                # The non-main root has a reachable declaration in this index.
                graph["entrypoints"] = after["config"]["tools"]["wala"]["entrypoints"] = [dict(caller)]
                diagnostic = "WALA_DIAGNOSTIC_SCOPE_UNKNOWN"
                self.assert_projected_pair(
                    before, after, caller, targets,
                    conflict="configSha256.*WALA entrypoints" if peer_reachability else None,
                    reasons=((diagnostic, "WALA_SCOPE_UNKNOWN"), (diagnostic, "WALA_DEPENDENCY_MODE_UNKNOWN",
                             "WALA_SCOPE_UNKNOWN", "WALA_ENTRYPOINTS_UNKNOWN")))

    def test_remaining_wala_setting_survives_an_unverified_copy(self):
        fields = (("version", "2.0.0", "WALA_SCOPE_UNKNOWN"), ("algorithm", "RTA", "WALA_SCOPE_UNKNOWN"),
                  ("reflectionPolicy", "different-policy", "WALA_REFLECTION_POLICY_UNKNOWN"))
        for (field, different, reason), gap_copy, gap, conflict in product(
            fields, ("graph", "config"), ("absent", "unknown", None), (False, True)
        ):
            with self.subTest(field=field, gap_copy=gap_copy, gap=gap, conflict=conflict):
                before, after, caller, _, targets = self.pair(layout="nested", synthetic_roots=True)
                graph, config = after["staticEvidence"]["wala"], after["config"]["tools"]["wala"]
                unverified, remaining = (graph, config) if gap_copy == "graph" else (config, graph)
                if gap == "absent":
                    del unverified[field]
                else:
                    unverified[field] = gap
                del after["provenance"]["javaVendor"]
                if conflict:
                    remaining[field] = different
                self.assert_projected_pair(before, after, caller, targets,
                                           conflict=f"configSha256.*{field}" if conflict else None,
                                           reasons=((), (reason, "JAVA_VENDOR_UNKNOWN")))

    def test_reported_policy_identifiers_are_compared_even_when_uninterpretable(self):
        for field, peer in product(("dependencyMode", "reachability"), ("custom-a", "custom-b", "unknown", None)):
            with self.subTest(field=field, peer=peer):
                before, after, caller, _, targets = self.pair(
                    edit_before_provenance=lambda p: p.update(adapterVersion="0.2.3"),
                    edit_after_provenance=lambda p: p.update(adapterVersion="0.2.3"))
                for index, setting in ((before, "custom-a"), (after, peer)):
                    provenance, graph = index["provenance"], index["staticEvidence"]["wala"]
                    del provenance["dependencyMode"], graph["reachability"]
                    (provenance if field == "dependencyMode" else graph)[field] = setting
                del after["provenance"]["javaVendor"]
                gaps = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN", "WALA_DEPENDENCY_MODE_UNKNOWN", "WALA_SCOPE_UNKNOWN")
                conflict = f"Incompatible comparison scope: WALA {field}" if peer == "custom-b" else None
                self.assert_projected_pair(before, after, caller, targets, conflict=conflict,
                                           reasons=(gaps, (*gaps, "JAVA_VENDOR_UNKNOWN")))

    def test_shared_digest_binds_a_reported_bytecode_cap_for_an_opaque_adapter(self):
        def set_cap(provenance, cap):
            provenance["adapterVersion"] = "0.2.5"
            if cap is None:
                del provenance["maximumBytecodeRelease"]
            else:
                provenance["maximumBytecodeRelease"] = cap

        for layout in ("flat", "nested"):
            fingerprints = {}
            diagnostic_gap = "WALA_DIAGNOSTIC_SCOPE_UNKNOWN"
            for first, second in ((17, 17), (21, 21), (17, 21), (17, None), (None, True)):
                with self.subTest(layout=layout, caps=(first, second)):
                    before, after, caller, _, (common, old, new) = self.pair(
                        layout=layout, edit_before_provenance=lambda p: set_cap(p, first),
                        edit_after_provenance=lambda p: set_cap(p, second))
                    if (first, second) not in ((17, 17), (21, 21)):
                        gaps = ((diagnostic_gap,), (diagnostic_gap, BYTECODE_RELEASE_UNKNOWN))
                        if first is None:
                            gaps = (gaps[1], gaps[1])
                        self.assert_projected_pair(before, after, caller, (common, old, new), reasons=gaps,
                                                   conflict="WALA maximumBytecodeRelease" if second == 21 else None)
                        continue
                    self.assertEqual(before["configSha256"], after["configSha256"])
                    for left, right, left_only, right_only in ((before, after, old, new), (after, before, new, old)):
                        refs = dict(before_ref=reference(left), after_ref=reference(right))
                        result = compare_call_targets_from_indexes(left, right, caller, **refs)
                        self.assertEqual("PARTIAL", result["status"])
                        self.assertEqual(explicit_comparison_sha(left), result["configSha256"])
                        self.assertEqual([refs["before_ref"], refs["after_ref"]],
                                         [result["beforeRef"], result["afterRef"]])
                        for side in ("before", "after"):
                            self.assert_nonempty_coverage(result, side, diagnostic_gap)
                        self.assertEqual([[method_key(target)[1:]] for target in (common, left_only, right_only)],
                                         [result[field] for field in ("common", "beforeOnly", "afterOnly")])
                        self.assertEqual(fingerprints.setdefault(first, result["configSha256"]), result["configSha256"])
            self.assertNotEqual(fingerprints[17], fingerprints[21])

    def test_invalid_declared_package_scope_leaves_coverage_unknown(self):
        invalid = ("demo.*", "demo.hid den", " demo.hidden", "demo.hidden\n",
                   "demo..hidden", "demo." + "x" * 252)
        for layout, (field, value) in product(("flat", "nested"), (
            *(("includePackage", name) for name in invalid),
            *(("excludedPackages", ["extra.hidden", name]) for name in invalid),
            ("excludedPackages", [f"extra.group{i}" for i in range(257)]),
        )):
            with self.subTest(layout=layout, field=field, value=value[:16]):
                before, after, caller, _, targets = self.pair(layout=layout)
                for index in (before, after):
                    index["config"]["scope"][field] = value
                gap = ("WALA_PACKAGE_SCOPE_UNKNOWN",)
                self.assert_projected_pair(before, after, caller, targets, reasons=(gap, gap))

    def test_declared_package_bounds_keep_valid_scope(self):
        scope = dict(includePackage="demo", excludedPackages=[
            "extra." + "x" * 250, "extra.한글2", *(f"extra.group{i}" for i in range(254)),
        ])
        before, after, caller, refs, targets = self.pair(scope_before=scope, scope_after=scope)
        self.assertEqual(explicit_comparison_sha(before), self.assert_delta(before, after, caller, refs, targets)["configSha256"])

    def test_partial_exclusion_lists_keep_known_rules_and_filter_candidates(self):
        for layout, subpackage, left_rules in product(("flat", "nested"), ("internal", "spi.private"),
                                                      ("empty complete", "different complete", "same complete", "missing", "partial")):
            with self.subTest(layout=layout, package=subpackage, left_rules=left_rules):
                package = "demo." + subpackage

                def add_excluded_candidate(wala):
                    caller, _, candidate_target = wala["methods"][:3]
                    target = dict(candidate_target, **{"class": package + ".Hidden"})
                    wala["methods"].append(target)
                    wala["calls"].append(candidate(declaration_symbol(caller), declaration_symbol(target), 27))

                before, after, caller, _, targets = self.pair(layout=layout, edit_after=add_excluded_candidate)
                before_scope, after_scope = (index["config"]["scope"] for index in (before, after))
                if left_rules == "missing":
                    del before_scope["excludedPackages"]
                else:
                    before_scope["excludedPackages"] = {
                        "empty complete": [], "different complete": ["demo.legacy"],
                        "same complete": [package, "demo.legacy"],
                        "partial": ["demo.legacy", ""],
                    }[left_rules]
                after_scope["excludedPackages"] = ["demo.legacy", "", package]
                scope_gap = ("WALA_PACKAGE_SCOPE_UNKNOWN",)
                self.assert_projected_pair(
                    before, after, caller, targets,
                    conflict="configSha256.*excludedPackages" if left_rules in ("empty complete", "different complete") else None,
                    reasons=(scope_gap if left_rules in ("missing", "partial") else (),
                             (*scope_gap, "TARGET_OUTSIDE_PACKAGE_SCOPE")))

    def test_counterpart_package_filters_bound_partial_call_endpoints(self):
        scope_gap = "WALA_PACKAGE_SCOPE_UNKNOWN"
        for layout, field, endpoint, outside in product(("flat", "nested"), ("includePackage", "excludedPackages"),
                                                        ("caller", "target"), (False, True)):
            with self.subTest(layout=layout, field=field, endpoint=endpoint, outside=outside):
                before, after, caller, _, (common, old, new) = self.pair(layout=layout)
                if field == "includePackage":
                    owner = "democracy.Adapter" if outside else "demo.adapters.Adapter"
                else:
                    before["config"]["scope"][field] = ["demo.hidden", None]
                    owner = "demo.hidden.Adapter" if outside else "demo.hiddenwork.Adapter"
                del after["config"]["scope"][field]
                wala = after["staticEvidence"]["wala"]
                declaration = dict(wala["methods"][0], **{"class": owner})
                added = declaration_symbol(declaration)
                after["methods"].append(added)
                wala["methods"].append(declaration)
                if endpoint == "caller":
                    wala["calls"] = [candidate(added, common, 13)]
                else:
                    wala["calls"].append(candidate(caller, added, 13))
                for index in (before, after):
                    pin_projection(index)

                keys = [method_key(target)[1:] for target in (common, old, new, added)]
                expected = ([], sorted(keys[:2]), []) if endpoint == "caller" else (
                    keys[:1], keys[1:2], keys[2:3] if outside else sorted(keys[2:]))
                for left, right, affected, healthy, sets in (
                    (before, after, "after", "before", expected),
                    (after, before, "before", "after", (expected[0], expected[2], expected[1])),
                ):
                    result = compare_call_targets_from_indexes(left, right, caller,
                                                               before_ref=reference(left), after_ref=reference(right))
                    self.assertIsNone(result["configSha256"])
                    self.assert_nonempty_coverage(result, healthy, *((scope_gap,) if field == "excludedPackages" else ()))
                    if endpoint == "caller" and outside:
                        self.assertEqual("UNRESOLVED", result["status"])
                        self.assert_side_coverage(result, affected, "missing",
                                                  ["CALL_OWNER_UNKNOWN", "WALA_CALLS_UNVERIFIED", scope_gap])
                        sets = (None, None, None)
                    else:
                        self.assertEqual("PARTIAL", result["status"])
                        if endpoint == "caller":
                            self.assert_side_coverage(result, affected, "unknown", [scope_gap])
                        else:
                            gaps = (scope_gap, "TARGET_OUTSIDE_PACKAGE_SCOPE") if outside else (scope_gap,)
                            self.assert_nonempty_coverage(result, affected, *gaps, partial=outside)
                    self.assertEqual(sets, tuple(result[k] for k in ("common", "beforeOnly", "afterOnly")))

    def test_comparison_digest_binds_application_scope(self):
        for layout, synthetic_roots in (("flat", False), ("nested", True)):
            shared_digests = {}
            for first, second in product((True, False), repeat=2):
                before, after, caller, refs, (common, old, new) = self.pair(
                    layout=layout, synthetic_roots=synthetic_roots,
                    edit_before_provenance=lambda p: p.update(adapterVersion="0.2.5"),
                    edit_after_provenance=lambda p: p.update(adapterVersion="0.2.5"),
                    edit_before=lambda wala: wala.update(applicationOnly=first),
                    edit_after=lambda wala: wala.update(applicationOnly=second))
                for left, right, left_ref, right_ref, left_only, right_only in (
                    (before, after, refs["before_ref"], refs["after_ref"], old, new),
                    (after, before, refs["after_ref"], refs["before_ref"], new, old),
                ):
                    with self.subTest(layout=layout, first=first, second=second, build=left["analysisRunId"]):
                        approved = dict(before_ref=left_ref, after_ref=right_ref)
                        if first != second:
                            with self.assertRaisesRegex(ValueError, "Incompatible comparison scope: WALA applicationOnly"):
                                compare_call_targets_from_indexes(left, right, caller, **approved)
                            continue
                        result = compare_call_targets_from_indexes(left, right, caller, **approved)
                        self.assertEqual("PARTIAL", result["status"])
                        shared_sha = result["configSha256"]
                        self.assertIsInstance(shared_sha, str)
                        self.assertEqual(shared_digests.setdefault(first, shared_sha), shared_sha)
                        self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                                         result["indexConfigSha256"])
                        self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
                        for side in ("before", "after"):
                            gaps = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN", *(() if first else ("WALA_SCOPE_UNKNOWN",)))
                            self.assert_nonempty_coverage(result, side, *gaps)
                        for field, target in zip(("common", "beforeOnly", "afterOnly"), (common, left_only, right_only)):
                            self.assertEqual([method_key(target)[1:]], result[field])
            self.assertNotEqual(shared_digests[True], shared_digests[False])

    def test_comparison_digest_binds_wala_kind_for_opaque_producers(self):
        for layout, synthetic_roots in (("flat", False), ("nested", True)):
            fingerprints = {}
            for first, second in (("static-a", "static-a"), ("static-b", "static-b"),
                                  ("static-a", "static-b"), ("static-b", None), (None, None)):
                with self.subTest(layout=layout, first=first, second=second):
                    before, after, caller, _, targets = self.pair(layout=layout, synthetic_roots=synthetic_roots)
                    for index, kind in ((before, first), (after, second)):
                        index["config"]["adapter"] = index["provenance"]["adapterVersion"] = "0.2.5"
                        graph = index["staticEvidence"]["wala"]
                        if kind is None:
                            del graph["kind"]
                        else:
                            graph["kind"] = kind
                        pin_projection(index)
                    diagnostic = ("WALA_DIAGNOSTIC_SCOPE_UNKNOWN",)
                    if first != second or first is None:
                        self.assert_projected_pair(
                            before, after, caller, targets,
                            conflict="WALA kind" if first and second else None,
                            reasons=tuple(diagnostic if kind else (*diagnostic, "WALA_SCOPE_UNKNOWN")
                                          for kind in (first, second)))
                        continue
                    for left, right, expected in ((before, after, targets),
                                                  (after, before, (targets[0], targets[2], targets[1]))):
                        result = compare_call_targets_from_indexes(left, right, caller,
                                                                   before_ref=reference(left), after_ref=reference(right))
                        self.assertEqual("PARTIAL", result["status"])
                        self.assertRegex(str(result["configSha256"]), r"^[0-9a-f]{64}$")
                        self.assertEqual(fingerprints.setdefault(first, result["configSha256"]), result["configSha256"])
                        self.assertEqual([[method_key(target)[1:]] for target in expected],
                                         [result[k] for k in ("common", "beforeOnly", "afterOnly")])
            self.assertNotEqual(fingerprints["static-a"], fingerprints["static-b"])

    def test_synthetic_roots_remain_part_of_the_approved_index(self):
        before, after, caller, refs, _ = self.pair(synthetic_roots=True)
        _, changed, _, changed_refs, _ = self.pair(
            synthetic_roots=True, edit_after=lambda wala: wala["entrypoints"].reverse())
        self.assertNotEqual(after["indexSha256"], changed["indexSha256"])
        with self.assertRaisesRegex(ValueError, "after method index does not match approved reference"):
            compare_call_targets_from_indexes(before, changed, caller, **refs)
        result = compare_call_targets_from_indexes(before, changed, caller, before_ref=refs["before_ref"],
                                                   after_ref=changed_refs["after_ref"])
        self.assertEqual("PARTIAL", result["status"])
        self.assert_nonempty_coverage(result, "after")
        self.assertEqual(changed_refs["after_ref"], result["afterRef"])

    def assert_boot_dispatch_fixture(self, java_home, classpath):
        """Run the existing Java producer on synthetic Boot archives with distinct dispatch scopes."""
        app_source = "demo/app/Reader.java"
        sources = {
            "demo/api/Port.java": "package demo.api; public interface Port { int read(); }",
            "demo/lib/RemotePort.java": (
                "package demo.lib; public class RemotePort implements demo.api.Port { public int read() { return 2; } }"
            ),
            app_source: (
                "package demo.app; public class Reader implements demo.api.Port {"
                "public int read() { return 1; }"
                # JavaParser needs an included source call before WALA can run.
                "public static int probe() { return Reader.seed(); }"
                "private static int seed() { return 7; }"
                "public static int invoke(demo.api.Port port) { return port.read(); } }"
            ),
        }
        work = self.root / "dispatch"
        source_root = work / "app-source"
        paths = []
        for relative, source in sources.items():
            path = (source_root if relative == app_source else work / "library-source") / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(source, encoding="utf-8")
            paths.append(str(path))
        jdk = Path(java_home) / "bin"
        classes = work / "classes"
        classes.mkdir()
        compile_result = subprocess.run(
            [str(jdk / "javac"), "-J-XX:ActiveProcessorCount=2", "-J-XX:-UsePerfData",
             f"-J-Djava.io.tmpdir={work}", "-proc:none", "-d", str(classes), *paths],
            capture_output=True, timeout=12)
        self.assertEqual(0, compile_result.returncode, "Could not compile the synthetic dispatch fixture")

        module = "dispatch"
        caller = symbol(module, "demo.app.Reader", "invoke", "(Ldemo/api/Port;)I")
        target = symbol(module, "demo.app.Reader", "read", "()I")
        probe = symbol(module, "demo.app.Reader", "probe", "()I")
        seed = symbol(module, "demo.app.Reader", "seed", "()I")
        source_files = [{"path": app_source, "sha256": file_digest(source_root / app_source)}]
        published, dependency_digests = [], set()
        for case, library_classes in (("app", ("demo/api/Port.class",)),
                                      ("mixed", ("demo/api/Port.class", "demo/lib/RemotePort.class"))):
            library = work / f"{case}-library.jar"
            with ZipFile(library, "w") as jar:
                for relative in library_classes:
                    jar.write(classes / relative, relative)
            artifact = work / f"{case}.jar"
            with ZipFile(artifact, "w") as jar:
                jar.write(classes / "demo/app/Reader.class", "BOOT-INF/classes/demo/app/Reader.class")
                jar.write(library, "BOOT-INF/lib/api.jar")
            manifest = dict(repository="example/dispatch", revision=case, build=case, module=module,
                            artifactSha256=file_digest(artifact), sourceState="clean", sourceFiles=source_files)
            metadata = work / f"{case}-manifest.json"
            metadata.write_text(json.dumps(manifest), encoding="utf-8")
            analysis_path = work / f"{case}-analysis.json"
            analysis_result = subprocess.run(
                [str(jdk / "java"), "-XX:ActiveProcessorCount=2", "-XX:-UsePerfData", f"-Djava.io.tmpdir={work}",
                 "-cp", classpath, "io.jjamtong.analysis.Main", "--source-root", str(source_root),
                 "--artifact", str(artifact), "--module", module, "--metadata", str(metadata),
                 "--output", str(analysis_path), "--include-package", "demo.app", "--artifact-format", "spring-boot",
                 "--entrypoint-policy", "all-included-methods"], capture_output=True, timeout=15)
            self.assertEqual(0, analysis_result.returncode, f"Java producer failed for the synthetic {case} input")
            analysis = json.loads(analysis_path.read_bytes())
            library_sha = file_digest(library)
            self.assertEqual([{"entry": "BOOT-INF/lib/api.jar", "sha256": library_sha}],
                             analysis["input"]["dependencyArtifacts"])
            dependency_digests.add(library_sha)
            parser = analysis["tools"]["javaparser"]
            self.assertEqual("JAVA_21", parser["languageLevel"])
            provenance = analysis["provenance"]
            self.assertEqual("0.2.4", provenance["adapterVersion"])
            self.assertEqual(21, provenance["maximumBytecodeRelease"])
            self.assertEqual("boot-nested-libraries-from-exact-artifact", provenance["dependencyMode"])
            self.assertNotEqual(analysis["input"]["artifactSha256"], analysis["input"]["classInputSha256"])
            self.assertTrue(any(row["caller"] == probe and row["target"] == seed for row in parser["calls"]))
            wala = analysis["tools"]["wala"]
            emitted = {method_key(row["target"]) for row in wala["calls"] if row["caller"] == caller}
            self.assertEqual({method_key(target)}, emitted)
            self.assertFalse(any(row.get("caller") == caller for field in ("excluded", "unresolved")
                                 for row in wala[field]))
            index = create_index(analysis, manifest, artifact, source_root, f"dispatch-{case}")
            self.assertEqual(provenance["adapterVersion"], index["config"]["adapter"])
            self.assertNotIn("languageLevel", index["config"]["tools"]["javaparser"])
            self.assertEqual("JAVA_21", index["staticEvidence"]["javaparser"]["languageLevel"])
            published.append((index, reference(index)))

        self.assertEqual(2, len(dependency_digests))
        observations = []
        comparison_digests = set()
        for (left, left_ref), (right, right_ref) in (published, published[::-1]):
            result = compare_call_targets_from_indexes(left, right, caller, before_ref=left_ref, after_ref=right_ref)
            self.assertEqual("PARTIAL", result["status"])
            self.assertEqual([[method_key(target)[1:]], [], []],
                             [result[field] for field in ("common", "beforeOnly", "afterOnly")])
            self.assertEqual({"before": left["configSha256"], "after": right["configSha256"]},
                             result["indexConfigSha256"])
            self.assertEqual([left_ref, right_ref], [result["beforeRef"], result["afterRef"]])
            comparison_sha = result["configSha256"]
            self.assertIsInstance(comparison_sha, str)
            comparison_digests.add(comparison_sha)
            for side in ("before", "after"):
                self.assert_nonempty_coverage(result, side)
            observations.append({**candidate_counts(result), "status": result["status"],
                                 "coverage": result["coverage"], "coverageReasons": result["coverageReasons"]})
        self.assertEqual(1, len(comparison_digests))

        first, projected = published[0][0], deepcopy(published[1][0])
        del projected["staticEvidence"]["wala"]["reachability"]
        del projected["provenance"]["dependencyMode"], projected["provenance"]["maximumBytecodeRelease"]
        for language in (None, "JAVA_17"):
            parser = projected["staticEvidence"]["javaparser"]
            if language is None:
                del parser["languageLevel"]
            else:
                parser["languageLevel"] = language
            pin_projection(projected)
            for left, right, projected_side in ((first, projected, "after"), (projected, first, "before")):
                refs = dict(before_ref=reference(left), after_ref=reference(right))
                if language is not None:
                    with self.assertRaisesRegex(ValueError, "WALA classInputSha256"):
                        compare_call_targets_from_indexes(left, right, caller, **refs)
                    continue
                result = compare_call_targets_from_indexes(left, right, caller, **refs)
                self.assertEqual("PARTIAL", result["status"])
                self.assertIsNone(result["configSha256"])
                self.assertEqual([[method_key(target)[1:]], [], []],
                                 [result[field] for field in ("common", "beforeOnly", "afterOnly")])
                self.assertEqual([refs["before_ref"], refs["after_ref"]], [result["beforeRef"], result["afterRef"]])
                self.assert_nonempty_coverage(result, projected_side, BYTECODE_RELEASE_UNKNOWN,
                                              "WALA_SCOPE_UNKNOWN", "WALA_DEPENDENCY_MODE_UNKNOWN", PARSER_LANGUAGE_UNKNOWN)
        return {"appToMixed": observations[0], "mixedToApp": observations[1]}

    def assert_recorded_delta(self, supplied, pair_dir):
        # The opt-in input carries the two full indexes, approvals obtained by
        # the caller and an independent oracle. Index paths can be relative to
        # the private manifest.
        def read_index(value):
            if isinstance(value, str):
                return json.loads((pair_dir / value).read_bytes())
            return value

        before, after = (read_index(supplied[field]) for field in ("before", "after"))
        caller = supplied["caller"]
        before_ref, after_ref = (supplied[field] for field in ("beforeRef", "afterRef"))
        result = compare_call_targets_from_indexes(before, after, caller, before_ref=before_ref, after_ref=after_ref)
        before_build, after_build = result["beforeBuild"], result["afterBuild"]
        assert isinstance(before_build, dict) and isinstance(after_build, dict)
        self.assertTrue(before_build["artifactSha256"] != after_build["artifactSha256"],
                        "The recorded comparison must use two distinct build artifacts")
        self.assertTrue(result["beforeRef"] == before_ref and result["afterRef"] == after_ref,
                        "The recorded comparison must retain both approvals")
        reverse = compare_call_targets_from_indexes(after, before, caller, before_ref=after_ref, after_ref=before_ref)
        self.assertTrue(reverse["beforeRef"] == after_ref and reverse["afterRef"] == before_ref,
                        "The inverse comparison must retain both approvals")
        for comparison in (result, reverse):
            self.assertTrue(comparison["caller"] == caller, "Recorded comparison changed the selected caller")
            self.assertEqual("static-candidates", comparison["basis"])
            self.assertEqual("wala", comparison["analyzer"])
        self.assertTrue(result["configSha256"] == reverse["configSha256"],
                        "Reversing the builds must preserve the shared configuration")
        expected = supplied["expected"]
        for field, inverse_field in (("status", "status"), ("beforeBuild", "afterBuild"), ("afterBuild", "beforeBuild"),
                                     ("indexConfigSha256", "indexConfigSha256"), ("coverage", "coverage"),
                                     ("coverageReasons", "coverageReasons"), ("common", "common"),
                                     ("beforeOnly", "afterOnly"), ("afterOnly", "beforeOnly")):
            value = expected[field]
            self.assertTrue(json.loads(json.dumps(result[field])) == value, f"Recorded result differs for {field}")
            if field in ("indexConfigSha256", "coverage", "coverageReasons"):
                value = {"before": value["after"], "after": value["before"]}
            self.assertTrue(json.loads(json.dumps(reverse[inverse_field])) == value,
                            f"Inverse recorded result differs for {inverse_field}")
        return result, reverse

    def assert_unsupported_prior_evidence(self, supplied, evidence):
        before, after, caller, refs, targets = self.pair(layout="nested", synthetic_roots=True)
        with self.assertRaisesRegex(ValueError, "Unsupported before method index schema"):
            compare_call_targets_from_indexes(supplied, after, caller, **refs)
        join = "absent"
        if isinstance(evidence, dict) and "join" in evidence:
            with self.assertRaisesRegex(ValueError, "Unsupported after method index schema"):
                compare_call_targets_from_indexes(before, evidence["join"], caller, **refs)
            join = "unsupported-container"

        # The checked-in Boot experiment has a real graph projection for one
        # build and summary counts for the other, without either full index.
        report_path = Path(__file__).resolve().parents[1] / "docs/experiments/boot-method-evidence-results.json"
        with report_path.open(encoding="utf-8") as stream:
            report = json.load(stream)
        graph = report["graphs"]["wala"]
        first, second = report["staticSnapshots"]
        self.assertTrue(first["indexSha256"] == graph["request"]["ref"]["index_sha256"])
        self.assertTrue(first["indexSha256"] != second["indexSha256"])
        for recorded in (graph, first, second):
            with self.assertRaisesRegex(ValueError, "Unsupported after method index schema"):
                compare_call_targets_from_indexes(before, recorded, caller, **refs)
        proof = {"input": "unsupported-container", "join": join, "recordedBoot": "projection-and-summaries-only"}
        return proof, self.assert_delta(before, after, caller, refs, targets)

    def test_z_prior_evidence(self):
        path = os.environ.get("FLOW_PROOF_INPUT")
        if path is None:
            self.skipTest("FLOW_PROOF_INPUT is unset")
        prior = Path(path)
        supplied = json.loads(prior.read_bytes())
        pair_dir = prior.parent
        evidence = supplied.get("evidence") if isinstance(supplied, dict) else None
        join = evidence.get("join") if isinstance(evidence, dict) else None
        fields = {"before", "after", "caller", "beforeRef", "afterRef", "expected"}
        pair = next((item for item in (supplied, join) if isinstance(item, dict) and fields.issubset(item)), None)
        result, reverse = None, None
        comparison_key = "syntheticProducerComparison"
        if pair is None:
            proof, result = self.assert_unsupported_prior_evidence(supplied, evidence)
            # Keep the prior flow input available for its own consumer. The
            # caller can supply an approved full pair independently of that flow.
            pair_path = os.environ.get("FLOW_PROOF_INDEX_PAIR")
            if pair_path is None:
                proof["recordedInput"] = "absent"
            else:
                pair_file = Path(pair_path)
                pair = json.loads(pair_file.read_bytes())
                pair_dir = pair_file.parent
                if not isinstance(pair, dict) or not fields.issubset(pair):
                    self.fail("The recorded pair requires both indexes, caller, approvals, and expected results")
                proof["recordedInput"] = "pinned-index-pair"
        else:
            proof = {"input": "pinned-index-pair" if pair is supplied else "pinned-index-pair-in-join"}
        if pair is not None:
            result, reverse = self.assert_recorded_delta(pair, pair_dir)
            comparison_key = "recordedIndexComparison"
        assert result is not None
        status = result["status"]
        assert isinstance(status, str)
        comparison: dict[str, object] = {"status": status, **candidate_counts(result)}
        if reverse is not None:
            comparison.update(coverage=result["coverage"], coverageReasons=result["coverageReasons"],
                              inverseStatus=reverse["status"], inverseCoverage=reverse["coverage"],
                              inverseCoverageReasons=reverse["coverageReasons"], inverseCounts=candidate_counts(reverse),
                              candidateSetsMatched=True, buildProvenanceMatched=True,
                              originalConfigDigestsMatched=True, approvalsMatched=True)
        payload: dict[str, object] = {**proof, comparison_key: comparison}
        java_home, classpath = os.environ.get("FLOW_PROOF_JAVA_HOME"), os.environ.get("FLOW_PROOF_WALA_CLASSPATH")
        if java_home is not None or classpath is not None:
            self.assertTrue(java_home and classpath, "The dispatch fixture requires a JDK and the existing adapter")
            assert java_home is not None and classpath is not None
            payload["syntheticBootDispatch"] = self.assert_boot_dispatch_fixture(java_home, classpath)
        print("FLOW_PROOF " + json.dumps(payload, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
