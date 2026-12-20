"""Independent consumer of the public static call target comparison API."""

import json
import os
from pathlib import Path
import sys
import unittest

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from jjamtong.tools.method_evidence.call_target_delta import compare_call_targets


def symbol(module, owner, name, descriptor="()V"):
    return {"module": module, "class": owner, "name": name, "descriptor": descriptor}


def call(caller, target, *, kind="declared-call", **location):
    return {"kind": kind, "caller": caller, "target": target, **location}


def snapshot(caller, calls, *, version="a", coverage="complete"):
    return {
        "buildIdentity": dict(repository="example/workbench", revision=version,
                              build=version, module=caller["module"], artifactSha256=version * 64),
        "caller": caller,
        "analyzer": "example-static-analyzer",
        "configSha256": "c" * 64,
        "coverage": coverage,
        "calls": calls,
    }


class CallTargetDeltaTest(unittest.TestCase):
    def test_sets_follow_full_jvm_identity_and_ignore_call_sites(self):
        # Vary the caller and module layout and use different descriptor structures.
        for module, owner, overloads in (
            ("catalog", "demo.Lookup", ("(I)V", "(J)V")),
            ("services/jobs/runner", "work.Outer$Worker", ("([[Lwork/Queue;)J", "([[Lwork/Queue;)[J")),
        ):
            with self.subTest(module=module):
                caller = symbol(module, "app.Reader", "load")
                old = symbol(module, owner, "find", overloads[0])
                new = symbol(module, owner, "find", overloads[1])
                stable = symbol(module, owner, "find")
                other_owner = symbol(module, "aaa.Alternate", "find")
                other_name = symbol(module, owner, "archive")
                before = snapshot(caller, [call(caller, old, line=3), call(caller, stable, line=5),
                                           call(caller, other_owner), call(caller, old, line=8),
                                           call(caller, stable, line=5)])
                after = snapshot(caller, [call(caller, stable, source="moved/New.java", line=80),
                                          call(caller, new, bytecodeIndex=40),
                                          call(caller, other_name), call(caller, other_owner)], version="b")
                result = compare_call_targets(before, after)
                self.assertEqual("COMPLETE", result["status"])
                self.assertEqual("static-candidates", result["basis"])
                self.assertEqual([("aaa.Alternate", "find", "()V"), (owner, "find", "()V")], result["common"])
                self.assertEqual([(owner, "find", overloads[0])], result["beforeOnly"])
                self.assertEqual([(owner, "archive", "()V"), (owner, "find", overloads[1])], result["afterOnly"])
                self.assertEqual(before["buildIdentity"], result["beforeBuild"])
                self.assertEqual(after["buildIdentity"], result["afterBuild"])
                self.assertEqual(result, compare_call_targets(dict(before, calls=before["calls"][::-1]),
                                                               dict(after, calls=after["calls"][::-1])))
                swapped = compare_call_targets(after, before)
                self.assertEqual(result["common"], swapped["common"])
                self.assertEqual(result["beforeOnly"], swapped["afterOnly"])
                self.assertEqual(result["afterOnly"], swapped["beforeOnly"])

    def test_complete_empty_partial_unknown_and_missing_are_distinct(self):
        caller = symbol("jobs", "demo.Work", "run")
        target = symbol("jobs", "demo.Helper", "<init>", "(I)V")
        before = snapshot(caller, [call(caller, target, kind="declared-constructor-call")])
        empty = snapshot(caller, [], version="b")
        result = compare_call_targets(empty, empty)
        self.assertEqual("COMPLETE", result["status"])
        self.assertEqual([[], [], []], [result[k] for k in ("common", "beforeOnly", "afterOnly")])
        known = [("demo.Helper", "<init>", "(I)V")]
        self.assertEqual(known, compare_call_targets(before, empty)["beforeOnly"])
        for coverage in ("partial", "unknown"):
            with self.subTest(coverage=coverage):
                result = compare_call_targets(before, dict(empty, coverage=coverage))
                self.assertEqual("PARTIAL", result["status"])
                self.assertEqual({"before": "complete", "after": coverage}, result["coverage"])
                self.assertEqual(known, result["beforeOnly"])
        result = compare_call_targets(dict(before, coverage="partial"), before)
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(known, result["common"])
        for left, right, coverage in (
            (before, dict(empty, coverage="missing", calls=None), {"before": "complete", "after": "missing"}),
            (dict(before, coverage="missing", calls=None), empty, {"before": "missing", "after": "complete"}),
        ):
            result = compare_call_targets(left, right)
            self.assertEqual("UNRESOLVED", result["status"])
            self.assertEqual(coverage, result["coverage"])
            self.assertEqual([None, None, None], [result[k] for k in ("common", "beforeOnly", "afterOnly")])

    def test_result_retains_shared_scope_across_coverage_states(self):
        module = "jobs/runner"
        caller = symbol(module, "app.Worker", "run", "(I)V")
        target = symbol(module, "app.Task$Queue", "poll", "()J")
        analyzer = "example-static-analyzer"
        config = "c" * 64
        for scope_case, selected, tool, settings in (
            ("baseline", caller, analyzer, config),
            ("caller overload", dict(caller, descriptor="(J)V"), analyzer, config),
            ("analyzer", caller, "another-static-analyzer", config),
            ("configuration", caller, analyzer, "d" * 64),
        ):
            scope = dict(caller=selected, analyzer=tool, configSha256=settings)
            populated = dict(snapshot(selected, [call(selected, target)]), **scope)
            for coverage, status in (
                ("complete", "COMPLETE"), ("partial", "PARTIAL"),
                ("unknown", "PARTIAL"), ("missing", "UNRESOLVED"),
            ):
                absent = coverage == "missing"
                calls = None if absent else []
                other = dict(snapshot(selected, calls, version="b", coverage=coverage), **scope)
                other["caller"] = dict(selected, source="ignored.java")
                empty = None if absent else []
                only = None if absent else [("app.Task$Queue", "poll", "()J")]
                for orientation, left, right, before_only, after_only in (
                    ("forward", populated, other, only, empty), ("reverse", other, populated, empty, only),
                ):
                    with self.subTest(scope=scope_case, coverage=coverage, orientation=orientation):
                        result = compare_call_targets(left, right)
                        self.assertEqual(scope, {field: result[field] for field in scope})
                        self.assertEqual(status, result["status"])
                        self.assertEqual([empty, before_only, after_only],
                                         [result[key] for key in ("common", "beforeOnly", "afterOnly")])

    def test_scope_checks_apply_with_empty_or_missing_lists(self):
        caller = symbol("jobs", "demo.Work", "run", "(I)V")
        before = snapshot(caller, [])
        after = snapshot(caller, [], version="b")
        foreign_module = dict(caller, module="external")
        for mismatch, other in (
            ("repository", dict(after, buildIdentity=dict(after["buildIdentity"], repository="other/workbench"))),
            ("module", snapshot(foreign_module, [], version="b")),
            ("caller", dict(after, caller=dict(caller, descriptor="(J)V"))),
            ("analyzer", dict(after, analyzer="another-static-analyzer")),
            ("configSha256", dict(after, configSha256="d" * 64)),
        ):
            for coverage, calls in (("complete", []), ("missing", None)):
                invalid = dict(other, coverage=coverage, calls=calls)
                with self.subTest(mismatch=mismatch, coverage=coverage):
                    with self.assertRaisesRegex(ValueError, f"^Incompatible comparison scope: {mismatch}$"):
                        compare_call_targets(before, invalid)
                    with self.assertRaisesRegex(ValueError, f"^Incompatible comparison scope: {mismatch}$"):
                        compare_call_targets(invalid, before)

    def test_invalid_or_unscoped_records_raise_without_returning_empty_delta(self):
        caller = symbol("jobs", "demo.Work", "run")
        before = snapshot(caller, [])
        target = symbol("jobs", "demo.Work", "schedule")
        good = call(caller, target)
        missing_revision = {k: v for k, v in before["buildIdentity"].items() if k != "revision"}
        missing_descriptor = {k: v for k, v in target.items() if k != "descriptor"}
        for reason, invalid in (
            ("Unsupported", {"evidence": {}}),
            ("build identity", dict(before, buildIdentity=[])),
            ("revision", dict(before, buildIdentity=missing_revision)),
            ("caller module", dict(before, caller=dict(caller, module="foreign"))),
            ("configSha256", dict(before, configSha256=None)),
            ("coverage or calls", dict(before, coverage=True)),
            ("coverage or calls", dict(before, calls=None)),
            ("coverage or calls", dict(before, calls={})),
            ("coverage or calls", dict(before, coverage="missing")),
            ("static call record", dict(before, calls=[None])),
            ("static call record", dict(before, calls=[dict(good, kind="observed-call")])),
            ("target method identity", dict(before, calls=[dict(good, target=missing_descriptor)])),
            ("target module", dict(before, calls=[dict(good, target=dict(target, module="foreign"))])),
            ("selected caller", dict(before, calls=[dict(good, caller=dict(caller, name="another"))])),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                compare_call_targets(before, invalid)
        for invalid_descriptor in ("method(int)", "(V)V", "([V)V", "(Lpkg.Type;)V", "()Vextra", "()", []):
            invalid = dict(good, target=dict(target, descriptor=invalid_descriptor))
            with self.subTest(descriptor=invalid_descriptor), self.assertRaisesRegex(ValueError, "JVM descriptor"):
                compare_call_targets(before, dict(before, calls=[invalid]))

    def test_jvm_identity_rules_apply_to_each_method_role(self):
        params_254 = "JD" * 63 + "I[J"
        params_255 = params_254 + "Lother/Queue;"
        for name, descriptor, invalid_field, invalid_value in (
            ("dispatch", "(Lother/With Space;)V", "class", "demo..Work"),
            ("dispatch", "()V", "class", ".app.Handler"),
            ("dispatch", "()V", "class", "app.Handler."),
            ("dispatch", "(Lother/Queue;)V", "class", "app/Handler"),
            ("dispatch", "()V", "class", "app.Handler;"),
            ("dispatch", "()V", "class", "app.Handler[Proxy"),
            ("dispatch", "(Lother/With Space;)V", "name", "run/other"),
            ("read+write", "([[Lother/Layout (V2);)Lview/Row Type;", "name", "read<write"),
            ("<clinit>", "()V", "descriptor", "()I"),
            ("<clinit>", "()V", "descriptor", "(I)V"),
            ("<init>", "()V", "descriptor", "()I"),
            ("dispatch", f"({params_255})D", "descriptor", "(" + "J" * 128 + ")V"),
            ("<init>", f"({params_254})V", "descriptor", f"({params_255})V"),
        ):
            caller = symbol("services/worker", "Worker$Reader", name, descriptor)
            target = symbol("services/worker", "app.jobs.With Space$Handler", name, descriptor)
            kind = "possible-call"
            candidate = snapshot(caller, [call(caller, target, kind=kind)], version="b")
            change = {invalid_field: invalid_value}
            bad_caller = call(dict(caller, **change), target, kind=kind)
            bad_target = call(caller, dict(target, **change), kind=kind)
            cases = (
                ("caller", dict(candidate, caller=dict(caller, **change))),
                (r"calls\[0\] caller", dict(candidate, calls=[bad_caller])),
                (r"calls\[0\] target", dict(candidate, calls=[bad_target])),
            )
            for coverage, calls, status in (("complete", [], "COMPLETE"), ("missing", None, "UNRESOLVED")):
                anchor = snapshot(caller, calls, coverage=coverage)
                expected = [(target["class"], name, descriptor)] if coverage == "complete" else None
                with self.subTest(name=name, descriptor=descriptor, coverage=coverage):
                    forward = compare_call_targets(anchor, candidate)
                    reverse = compare_call_targets(candidate, anchor)
                    self.assertEqual(status, forward["status"])
                    self.assertEqual(status, reverse["status"])
                    self.assertEqual(expected, forward["afterOnly"])
                    self.assertEqual(expected, reverse["beforeOnly"])
                for field, broken in cases:
                    diagnostic = f"{field} method identity or JVM descriptor$"
                    with self.subTest(name=name, coverage=coverage, role=field,
                                      identity_field=invalid_field, invalid=invalid_value):
                        with self.assertRaisesRegex(ValueError, f"^Invalid before {diagnostic}"):
                            compare_call_targets(broken, anchor)
                        with self.assertRaisesRegex(ValueError, f"^Invalid after {diagnostic}"):
                            compare_call_targets(anchor, broken)

    def test_static_call_kind_validates_target_even_with_incomplete_peers(self):
        caller = symbol("batch/worker", "batch.Worker", "run")
        for kind, name, valid in (
            ("declared-constructor-call", "schedule", False),
            ("declared-constructor-call", "<clinit>", False),
            ("declared-constructor-call", "<init>", True),
            ("declared-call", "schedule", True),
            ("declared-call", "<clinit>", False),
            ("declared-call", "<init>", False),
            ("possible-call", "schedule", True),
            ("possible-call", "<clinit>", True),
            ("possible-call", "<init>", True),
        ):
            target = symbol("batch/worker", "batch.Task", name)
            candidate = snapshot(caller, [call(caller, target, kind=kind)], version="b")
            for coverage, calls, status in (
                ("complete", [], "COMPLETE"), ("partial", [], "PARTIAL"), ("missing", None, "UNRESOLVED"),
            ):
                anchor = snapshot(caller, calls, coverage=coverage)
                expected = None if coverage == "missing" else [("batch.Task", name, "()V")]
                for side, left, right, result_field in (
                    ("before", candidate, anchor, "beforeOnly"),
                    ("after", anchor, candidate, "afterOnly"),
                ):
                    with self.subTest(kind=kind, name=name, coverage=coverage, side=side):
                        if valid:
                            result = compare_call_targets(left, right)
                            self.assertEqual(status, result["status"])
                            self.assertEqual(expected, result[result_field])
                        else:
                            diagnostic = rf"^Invalid {side} calls\[0\] target for {kind}$"
                            with self.assertRaisesRegex(ValueError, diagnostic):
                                compare_call_targets(left, right)

    def test_artifact_digest_is_checked_on_each_side_even_with_missing_coverage(self):
        caller = symbol("jobs", "demo.Work", "run")
        anchor = snapshot(caller, [])
        cases = (
            ({}, "Missing or invalid build field: artifactSha256"),
            ({"artifactSha256": ""}, "Missing or invalid build field: artifactSha256"),
            ({"artifactSha256": "b" * 63}, "Invalid artifact digest"),
            ({"artifactSha256": "z" * 64}, "Invalid artifact digest"),
        )
        for coverage, calls, status in (("complete", [], "COMPLETE"), ("missing", None, "UNRESOLVED")):
            candidate = snapshot(caller, calls, version="b", coverage=coverage)
            identity = candidate["buildIdentity"]
            valid = dict(candidate, buildIdentity=dict(identity, artifactSha256="B" * 64))
            self.assertEqual(compare_call_targets(anchor, candidate), compare_call_targets(anchor, valid))
            self.assertEqual(status, compare_call_targets(valid, anchor)["status"])

            identity_fields = {key: value for key, value in identity.items() if key != "artifactSha256"}
            for digest_fields, diagnostic in cases:
                invalid = dict(candidate, buildIdentity={**identity_fields, **digest_fields})
                with self.subTest(coverage=coverage, digest_fields=digest_fields):
                    with self.assertRaisesRegex(ValueError, f"^Invalid before build identity: {diagnostic}$"):
                        compare_call_targets(invalid, anchor)
                    with self.assertRaisesRegex(ValueError, f"^Invalid after build identity: {diagnostic}$"):
                        compare_call_targets(anchor, invalid)

    def test_z_recorded_evidence(self):
        input_path = os.environ.get("FLOW_PROOF_INPUT")
        if input_path is None:
            self.skipTest("FLOW_PROOF_INPUT is unset")
        with Path(input_path).open(encoding="utf-8") as stream:
            supplied = json.load(stream)
        with self.assertRaisesRegex(ValueError, "Unsupported before static candidate snapshot"):
            compare_call_targets(supplied, supplied)
        evidence = supplied.get("evidence", {}) if isinstance(supplied, dict) else {}
        join_status = "absent"
        if isinstance(evidence, dict) and "join" in evidence:
            with self.assertRaisesRegex(ValueError, "Unsupported after static candidate snapshot"):
                # Place the join on the second side so both input paths are exercised.
                compare_call_targets(snapshot(symbol("demo", "demo.App", "run"), []), evidence["join"])
            join_status = "unsupported-container"

        # The published Boot report records a bounded WALA graph for one build.
        # The second build has summary counts and no caller-level call list.
        path = Path(__file__).resolve().parents[1] / "docs/experiments/boot-method-evidence-results.json"
        with path.open(encoding="utf-8") as stream:
            report = json.load(stream)
        analyzer = "wala"
        graph = report["graphs"][analyzer]
        request = graph["request"]
        primary, secondary = report["staticSnapshots"]
        self.assertEqual("PARTIAL", graph["status"])
        self.assertEqual(primary["analysisRunId"], request["ref"]["run_id"])
        self.assertEqual(primary["indexSha256"], request["ref"]["index_sha256"])
        self.assertNotEqual(primary["buildIdentity"]["artifactSha256"], secondary["buildIdentity"]["artifactSha256"])
        caller = symbol(*request["root"])
        calls = [record for record in graph["calls"] if record["caller"] == caller]
        first = dict(buildIdentity=primary["buildIdentity"], caller=caller, analyzer=request["analyzer"],
                     configSha256=primary["configSha256"], coverage="partial", calls=calls)
        replay = compare_call_targets(first, dict(first, calls=calls[::-1]))
        self.assertEqual("PARTIAL", replay["status"])
        replay_counts = {}
        for field in ("common", "beforeOnly", "afterOnly"):
            candidates = replay[field]
            if not isinstance(candidates, list):
                self.fail(f"Expected a candidate list for {field}")
            replay_counts[field] = len(candidates)
        self.assertEqual({"common": 3, "beforeOnly": 0, "afterOnly": 0}, replay_counts)

        self.assertIsInstance(secondary["analyzers"][analyzer]["calls"], int)
        second = dict(first, buildIdentity=secondary["buildIdentity"], configSha256=secondary["configSha256"],
                      coverage="missing", calls=None)
        across_builds = compare_call_targets(first, second)
        self.assertEqual("UNRESOLVED", across_builds["status"])
        self.assertEqual(primary["buildIdentity"], across_builds["beforeBuild"])
        self.assertEqual(secondary["buildIdentity"], across_builds["afterBuild"])
        self.assertEqual({"before": "partial", "after": "missing"}, across_builds["coverage"])
        self.assertEqual([None, None, None], [across_builds[k] for k in ("common", "beforeOnly", "afterOnly")])
        for result in (replay, across_builds):
            self.assertEqual(caller, result["caller"])
            self.assertEqual(request["analyzer"], result["analyzer"])
            self.assertEqual(primary["configSha256"], result["configSha256"])
        proof = {
            "input": "unsupported-container",
            "join": join_status,
            "recordedReplay": {"status": replay["status"], **replay_counts},
            "recordedCrossBuild": {"status": across_builds["status"], "coverage": across_builds["coverage"]},
        }
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
