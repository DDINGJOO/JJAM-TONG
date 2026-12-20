from collections import ChainMap, UserDict, UserString, defaultdict
from collections.abc import Mapping
import json
import os
from pathlib import Path
from types import MappingProxyType
from typing import cast
import unittest

from jjamtong.tools.service_analysis.session_binding import compare_session_binding


class _OpaqueMapping(UserDict[str, str]):
    def __getitem__(self, key: str) -> str:
        raise AssertionError("An opaque mapping lookup must not run.")


def _expected(status, coverage, *mismatches):
    return dict(status=status, coverage=coverage, mismatchedFields=list(mismatches),
                sourceAuthentication="NOT_INDEPENDENTLY_AUTHENTICATED")


class SessionBindingTest(unittest.TestCase):
    def setUp(self):
        self.approved = dict(buildFingerprint="bundle/v2:alpha", sessionId="jvm-a", requestId="first")

    def test_matching_projections_do_not_authenticate_origin(self):
        for selection in (self.approved, dict(buildFingerprint="b" * 64, sessionId="作業/3",
                                             requestId="worker:09")):
            observed = dict(reversed(list(selection.items())))
            self.assertEqual(compare_session_binding(approved=selection, observed=observed),
                             _expected("match", "complete"))
        self.assertEqual(compare_session_binding(approved=None, observed=self.approved),
                         _expected("insufficient_evidence", "absent"))
        claimed = dict(self.approved, sourceAuthentication="verified")
        self.assertEqual(compare_session_binding(approved=self.approved, observed=claimed),
                         _expected("insufficient_evidence", "unsupported"))

    def test_differences_report_only_field_names_in_contract_order(self):
        changes = dict(requestId="first ", sessionId="JVM-a", buildFingerprint="bundle/v3:alpha")
        for field, value in changes.items():
            with self.subTest(field=field):
                observed = dict(self.approved, **{field: value})
                self.assertEqual(compare_session_binding(approved=self.approved, observed=observed),
                                 _expected("mismatch", "complete", field))
        self.assertEqual(compare_session_binding(approved=self.approved, observed=changes),
                         _expected("mismatch", "complete", "buildFingerprint", "sessionId", "requestId"))

    def test_missing_fields_on_either_side_cannot_match(self):
        for field in self.approved:
            partial = dict(self.approved)
            del partial[field]
            for approved, observed in ((self.approved, partial), (partial, self.approved)):
                with self.subTest(field=field, missing_from_approved=approved is partial):
                    self.assertEqual(compare_session_binding(approved=approved, observed=observed),
                                     _expected("insufficient_evidence", "partial"))
        blanks = dict(buildFingerprint=None, sessionId="", requestId=" \t")
        self.assertEqual(compare_session_binding(approved=blanks, observed=blanks),
                         _expected("insufficient_evidence", "absent"))

    def test_missing_fields_do_not_erase_confirmed_differences(self):
        for changed, missing in (("requestId", "sessionId"), ("sessionId", "requestId")):
            with self.subTest(changed=changed, missing=missing):
                observed = dict(self.approved, **{changed: "another", missing: None})
                self.assertEqual(compare_session_binding(approved=self.approved, observed=observed),
                                 _expected("mismatch", "partial", changed))
                self.assertEqual(compare_session_binding(approved=observed, observed=self.approved),
                                 _expected("mismatch", "partial", changed))

    def test_defaulted_lookups_do_not_supply_evidence(self):
        for field, changed in (("requestId", "sessionId"), ("sessionId", "requestId")):
            matching = self.approved[field]
            cases = (
                (False, False, matching, "match", "complete"),
                (False, True, matching, "mismatch", "complete"),
                (True, False, matching, "insufficient_evidence", "partial"),
                (True, False, "generated", "insufficient_evidence", "partial"),
                (True, True, matching, "mismatch", "partial"),
            )
            for omit, differ, fallback, status, coverage in cases:
                entries = dict(self.approved)
                if omit:
                    del entries[field]
                if differ:
                    entries[changed] = "another"
                side = defaultdict(lambda: fallback, entries)
                mismatches = (changed,) if differ else ()
                for approved, observed in ((self.approved, side), (side, self.approved)):
                    with self.subTest(
                        field=field, omitted=omit, differs=differ,
                        matching_default=fallback == matching, default_on_approved=approved is side,
                    ):
                        self.assertEqual(compare_session_binding(approved=approved, observed=observed),
                                         _expected(status, coverage, *mismatches))
                        self.assertEqual(list(side.items()), list(entries.items()))

    def test_chain_reads_stored_pairs_without_resolving_defaults_or_aliases(self):
        cases: tuple[tuple[str, dict[object, object], str, str, bool], ...] = (
            ("later match", {}, "first", "complete", False),
            ("later mismatch", {}, "second", "complete", True),
            ("earlier match", {"requestId": "first"}, "second", "complete", False),
            ("earlier mismatch", {"requestId": "second"}, "first", "complete", True),
            ("earlier null", {"requestId": None}, "second", "partial", False),
            ("unrecognized field", {"extra": "value"}, "second", "unsupported", True),
            ("alias before mismatch", {UserString("requestId"): "first"}, "second", "unsupported", False),
            ("alias before match", {UserString("requestId"): "second"}, "first", "unsupported", False),
        )
        for case, front_request, back_request, coverage, request_differs in cases:
            for session_differs in (False, True):
                front_entries: dict[object, object] = {
                    "buildFingerprint": self.approved["buildFingerprint"],
                    "sessionId": "another" if session_differs else self.approved["sessionId"],
                }
                front_entries.update(front_request)
                front = defaultdict(lambda: self.approved["requestId"], front_entries)
                back: dict[object, object] = {"requestId": back_request}
                chain = ChainMap(front, back)
                side = cast(Mapping[str, object], chain)
                mismatches: list[str] = []
                if session_differs:
                    mismatches.append("sessionId")
                if request_differs:
                    mismatches.append("requestId")
                status = "match" if coverage == "complete" else "insufficient_evidence"
                if mismatches:
                    status = "mismatch"
                for approved, observed in ((self.approved, side), (side, self.approved)):
                    with self.subTest(case=case, session_differs=session_differs,
                                      chain_on_approved=approved is side):
                        self.assertEqual(compare_session_binding(approved=approved, observed=observed),
                                         _expected(status, coverage, *mismatches))
                        self.assertEqual(list(front.items()), list(front_entries.items()))
                        self.assertEqual(back, {"requestId": back_request})
                        self.assertIs(chain.maps[0], front)
                        self.assertIs(chain.maps[1], back)

    def test_chain_layer_structure_distinguishes_absence_from_unsupported(self):
        empty: ChainMap[str, str] = ChainMap()
        malformed: ChainMap[str, str] = ChainMap()
        malformed.maps.clear()
        cases = (
            ("empty", empty, _expected("insufficient_evidence", "absent")),
            ("multiple empty layers", ChainMap({}, {}), _expected("insufficient_evidence", "absent")),
            ("no layers", malformed, _expected("insufficient_evidence", "unsupported")),
            ("later match", ChainMap({}, {"sessionId": self.approved["sessionId"]}),
             _expected("insufficient_evidence", "partial")),
            ("later mismatch", ChainMap({}, {"sessionId": "another"}),
             _expected("mismatch", "partial", "sessionId")),
        )
        for case, side, expected in cases:
            for approved, observed in ((self.approved, side), (side, self.approved)):
                with self.subTest(case=case, chain_on_approved=approved is side):
                    self.assertEqual(compare_session_binding(approved=approved, observed=observed), expected)

    def test_opaque_mapping_requires_caller_projection(self):
        entries = dict(self.approved, sessionId="another")
        del entries["requestId"]
        custom = _OpaqueMapping(entries)
        proxy = MappingProxyType(custom)
        explicit = {"sessionId": "another"}
        cases = (
            (custom, "insufficient_evidence", "unsupported", ()),
            (proxy, "insufficient_evidence", "unsupported", ()),
            (ChainMap(explicit, custom), "mismatch", "unsupported", ("sessionId",)),
            (ChainMap(custom, explicit), "insufficient_evidence", "unsupported", ()),
            (dict(custom.data.items()), "mismatch", "partial", ("sessionId",)),
        )
        for side, status, coverage, mismatches in cases:
            for approved, observed in ((self.approved, side), (side, self.approved)):
                with self.subTest(container=type(side).__name__, status=status,
                                  opaque_on_approved=approved is side):
                    self.assertEqual(compare_session_binding(approved=approved, observed=observed),
                                     _expected(status, coverage, *mismatches))

    def test_only_builtin_string_keys_supply_evidence(self):
        class StringKey(str):
            pass

        cases = (
            (str, False, False, "match", "complete", ()),
            (str, True, True, "mismatch", "complete", ("sessionId", "requestId")),
            (UserString, False, False, "insufficient_evidence", "unsupported", ()),
            (UserString, True, False, "insufficient_evidence", "unsupported", ()),
            (UserString, False, True, "mismatch", "unsupported", ("sessionId",)),
            (UserString, True, True, "mismatch", "unsupported", ("sessionId",)),
            (StringKey, True, True, "mismatch", "unsupported", ("sessionId",)),
        )
        for key_type, request_differs, session_differs, status, coverage, mismatches in cases:
            entries: dict[object, str] = {
                "buildFingerprint": self.approved["buildFingerprint"],
                "sessionId": "another" if session_differs else self.approved["sessionId"],
                key_type("requestId"): "another" if request_differs else self.approved["requestId"],
            }
            # Pass the deliberately malformed key types through the public runtime boundary.
            side = cast(Mapping[str, object], entries)
            for approved, observed in ((self.approved, side), (side, self.approved)):
                with self.subTest(key_type=key_type.__name__, request_differs=request_differs,
                                  session_differs=session_differs, key_on_approved=approved is side):
                    self.assertEqual(compare_session_binding(approved=approved, observed=observed),
                                     _expected(status, coverage, *mismatches))

    def test_malformed_inputs_do_not_match(self):
        for value in (False, 0, [], {}, b"first"):
            malformed = dict(self.approved, requestId=value)
            with self.subTest(type=type(value).__name__):
                self.assertEqual(compare_session_binding(approved=malformed, observed=malformed),
                                 _expected("insufficient_evidence", "unsupported"))
        for invalid_container in ([], "bundle"):
            result = compare_session_binding(
                approved=self.approved,
                observed=invalid_container,  # pyright: ignore[reportArgumentType]
            )
            self.assertEqual(result, _expected("insufficient_evidence", "unsupported"))
        unsupported = {"traceSha256": "b" * 64}
        self.assertEqual(compare_session_binding(approved=self.approved, observed=unsupported),
                         _expected("insufficient_evidence", "unsupported"))
        mixed = dict(self.approved, sessionId=0, requestId="another")
        self.assertEqual(compare_session_binding(approved=self.approved, observed=mixed),
                         _expected("mismatch", "unsupported", "requestId"))

    def test_workflow_evidence(self):
        path = os.environ.get("FLOW_PROOF_INPUT")
        if path is None and os.environ.get("FLOW_PROOF_REQUIRED") != "1":
            self.skipTest("No JSON evidence was supplied.")
        if not path:
            self.fail("A JSON evidence path is required.")
        try:
            artifact: object = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            raise self.failureException("Could not read the supplied JSON evidence.") from None

        if not isinstance(artifact, dict) or artifact.get("schema") != "jjamtong.flow.v1":
            self.fail("Expected a flow evidence object.")
        container = compare_session_binding(approved=None, observed=artifact)
        self.assertTrue(container == _expected("insufficient_evidence", "unsupported"),
                        "A flow container must be projected before comparison.")

        evidence = artifact.get("evidence")
        if not isinstance(evidence, dict):
            self.fail("Expected flow evidence fields.")
        if artifact.get("stage") == "join":
            join = artifact
            approved = None
        else:
            join = evidence.get("join")
            analysis = evidence.get("analysis")
            if not isinstance(analysis, dict):
                self.fail("Expected the selected analysis build.")
            selected_build = analysis.get("buildSha256")
            if not isinstance(selected_build, str) or not selected_build.strip():
                self.fail("The selected analysis build is missing.")
            approved = {"buildFingerprint": selected_build}

        if not isinstance(join, dict) or join.get("schema") != "jjamtong.flow.v1" or join.get("stage") != "join":
            self.fail("Expected a join projection source.")
        joined = join.get("evidence")
        if not isinstance(joined, dict) or joined.get("origin") != "recorded":
            self.fail("Expected recorded join evidence.")
        stored = joined.get("stored")
        if not isinstance(stored, dict):
            self.fail("Expected stored join evidence.")
        build = stored.get("buildSha256")
        if not isinstance(build, str) or not build.strip():
            self.fail("The recorded build is missing.")
        self.assertTrue("sessionId" not in stored and "requestId" not in stored,
                        "The build-only projection expects no recorded session or request ID.")
        observed = {"buildFingerprint": build}
        comparison = compare_session_binding(approved=approved, observed=observed)
        expected = _expected("insufficient_evidence", "absent" if approved is None else "partial")
        if approved is not None and approved["buildFingerprint"] != build:
            expected = _expected("mismatch", "partial", "buildFingerprint")
        self.assertTrue(comparison == expected, "Unexpected verdict for the recorded build-only inputs.")
        proof = dict(container=container, origin=joined["origin"], comparison=comparison)
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
