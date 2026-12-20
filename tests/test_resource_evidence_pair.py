from collections import UserString
from collections.abc import Mapping
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType
from typing import Optional
import unittest
from unittest.mock import Mock

from jjamtong.tools.evidence_web.resource_evidence_pair import query_resource_evidence_pair


class _UnhashableText(str):
    # Python disables hashing when a subclass defines equality on its own.
    def __eq__(self, other: object) -> bool:
        return super().__eq__(other)


class _ComparingText(str):
    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    def __str__(self) -> str:
        return "rewritten"


class ResourceEvidencePairTest(unittest.TestCase):
    def setUp(self):
        self.target = dict(organization="garden", environment="stage", request="request-a",
                           build="build-a", deployment="release-a", generation="first",
                           resource=("yard", "valve", "inlet"))
        self.grant = dict(self.target)
        self.observed = self.snapshot("complete", cutoff=12, source="sensor", count=2)
        self.valid = self.snapshot("valid", cutoff=15, source="registry")
        self.withdrawn = self.snapshot("withdrawn", cutoff=20, source="registry",
                                       reference="withdrawal-1")

    def snapshot(self, status, *, cutoff, source, **fields):
        return dict(dict(target=dict(self.target), valid_at=10, known_at=cutoff, status=status,
                         origin="synthetic", source=source, reference="result-1"), **fields)

    def read(self, **changes):
        args = dict(target=self.target, authorized_target=self.grant, valid_at=10, known_at=20,
                    observation=self.observed, declaration=self.withdrawn)
        return query_resource_evidence_pair(**dict(args, **changes))

    def pair(self, **changes):
        result = self.read(**changes)
        if "status" in result:
            self.fail("Expected observation and declaration results for the requested target")
        return result

    def test_declaration_withdrawal_preserves_execution_evidence(self):
        before = self.pair(known_at=15, declaration=self.valid)
        after = self.pair()
        self.assertEqual(set(after), {"target", "valid_at", "known_at", "observation", "declaration"})
        self.assertEqual(before["valid_at"], after["valid_at"])
        self.assertEqual((before["known_at"], after["known_at"]), (15, 20))
        self.assertEqual(before["target"], after["target"])
        self.assertEqual(before["observation"], after["observation"])
        self.assertEqual(after["observation"], dict(status="observed", count=2, known_at=12,
                                                   source="sensor", reference="result-1",
                                                   origin="synthetic"))
        self.assertEqual(before["declaration"]["status"], "valid")
        self.assertEqual(after["declaration"], dict(status="withdrawn", known_at=20,
                                                   source="registry", reference="withdrawal-1",
                                                   origin="synthetic"))

    def test_same_native_id_has_independent_generations_and_provider_scopes(self):
        # An in-memory caller can use a tuple and a read-only grant. A source can
        # supply the equivalent target as a JSON object with a resource array.
        next_generation = dict(self.target, generation="second")
        serialized = json.loads(json.dumps(next_generation))
        observation = dict(self.observed, target=serialized, count=0)
        declaration = dict(self.valid, target=serialized, known_at=20)
        args = dict(target=next_generation, authorized_target=MappingProxyType(next_generation),
                    observation=observation)
        other = self.pair(**args, declaration=declaration)
        self.assertEqual(other["target"]["resource"], list(self.target["resource"]))
        self.assertEqual(other["target"]["generation"], "second")
        self.assertEqual(other["observation"]["status"], "empty")
        self.assertEqual(other["declaration"]["status"], "valid")
        self.assertEqual(self.pair(**args)["declaration"],
                         dict(status="mismatch", reason="different_target", field="generation"))
        for resource in (("shed", "valve", "inlet"), ("yard", "queue", "inlet")):
            with self.subTest(resource=resource):
                other_read = dict(self.observed, target=dict(self.target, resource=resource))
                self.assertEqual(self.pair(observation=other_read)["observation"],
                                 dict(status="mismatch", reason="different_target", field="resource"))

    def test_completed_zero_missing_and_incomplete_are_distinct(self):
        completed = self.pair(observation=dict(self.observed, count=0), declaration=None)
        self.assertEqual(completed["observation"], dict(status="empty", count=0, known_at=12,
                                                       source="sensor", reference="result-1",
                                                       origin="synthetic"))
        self.assertEqual(completed["declaration"], dict(status="missing", reason="snapshot_missing"))
        absent = self.pair(observation=None, declaration=dict(self.valid, known_at=20))
        self.assertEqual(absent["observation"], dict(status="missing", reason="snapshot_missing"))
        self.assertEqual(absent["declaration"]["status"], "valid")
        for status, reason in (("missing", "evidence_missing"),
                               ("unknown", "evidence_unresolved"), ("conflict", "conflicting_evidence"),
                               ("unsupported", "unsupported_evidence")):
            with self.subTest(status=status):
                result = self.pair(observation=dict(self.observed, status=status, count=0))
                self.assertEqual(result["observation"], dict(status=status, reason=reason))
                self.assertEqual(result["declaration"]["status"], "withdrawn")

    def test_partial_snapshots_keep_only_scoped_time_and_provenance(self):
        control = self.pair()
        gap = dict(status="partial", reason="incomplete_coverage")
        for cutoff in (12, 19):
            for generation in ("first", "other"):
                with self.subTest(cutoff=cutoff, generation=generation):
                    observed = dict(self.observed, status="partial", known_at=cutoff, count=0,
                                    target=dict(self.target, generation=generation))
                    result = self.pair(observation=observed)
                    if generation == "first":
                        expected = dict(gap, known_at=cutoff, origin="synthetic", source="sensor",
                                        reference="result-1")
                    else:
                        expected = dict(status="mismatch", reason="different_target", field="generation")
                    self.assertEqual(result["observation"], expected)
                    self.assertEqual(result["declaration"], control["declaration"])
        later = dict(self.observed, status="partial", known_at=21)
        self.assertEqual(self.pair(observation=later)["observation"],
                         dict(status="mismatch", reason="different_snapshot_time"))
        declared_gap = dict(self.withdrawn, status="partial")
        result = self.pair(declaration=declared_gap)
        self.assertEqual(result["observation"], control["observation"])
        self.assertEqual(result["declaration"], dict(gap, known_at=20, origin="synthetic",
                                                     source="registry", reference="withdrawal-1"))
        for side in ("observation", "declaration"):
            snapshot = self.observed if side == "observation" else self.withdrawn
            restricted = dict(snapshot, status="restricted", reference="private")
            self.assertEqual(self.pair(**{side: restricted})[side], dict(status="restricted"))

    def test_partial_provenance_is_preserved_field_by_field(self):
        control = self.pair()
        malformed = dict(status="unsupported", reason="provenance_shape")
        missing = dict(status="unknown", reason="missing_provenance")
        provenance_fields = ("source", "reference", "origin")
        for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
            for origin in ("recorded", "synthetic"):
                partial = dict(snapshot, status="partial", origin=origin, count=0)
                full = dict(status="partial", reason="incomplete_coverage", known_at=snapshot["known_at"],
                            source=snapshot["source"], reference=snapshot["reference"], origin=origin)
                with self.subTest(side=side, origin=origin, metadata="complete"):
                    self.assertEqual(self.pair(**{side: partial}), dict(control, **{side: full}))
                for field in provenance_fields:
                    without_other_fields = {key: None for key in provenance_fields if key != field}
                    with self.subTest(side=side, origin=origin, available=field):
                        only_one: dict[str, object] = dict(partial, **without_other_fields)
                        single_field = dict(status="partial", reason="incomplete_coverage",
                                            known_at=snapshot["known_at"], **{field: full[field]})
                        self.assertEqual(self.pair(**{side: only_one}), dict(control, **{side: single_field}))
                    remaining = dict(full)
                    del remaining[field]
                    for metadata, changes, expected in (
                        ("omitted", {}, remaining),
                        ("null", {field: None}, remaining),
                        ("blank", {field: " \t"}, remaining),
                        ("malformed", {field: []}, malformed),
                    ):
                        with self.subTest(side=side, origin=origin, field=field, metadata=metadata):
                            variant: dict[str, object] = dict(partial)
                            del variant[field]
                            variant.update(changes)
                            result = self.pair(**{side: variant})
                            self.assertEqual(result, dict(control, **{side: expected}))
                            variant["status"] = snapshot["status"]
                            result = self.pair(**{side: variant})
                            self.assertEqual(result, dict(control, **{
                                side: malformed if metadata == "malformed" else missing,
                            }))

    def test_partial_provenance_is_hidden_outside_authorized_scope(self):
        control = self.pair()
        restricted = dict(status="restricted")
        wrong_build = dict(self.target, build="build-b")
        wrong_generation = dict(self.target, generation="second")
        mismatch = dict(status="mismatch", reason="different_snapshot_time")
        cases = (
            (dict(status="restricted"), restricted),
            (dict(target=wrong_build), dict(status="mismatch", reason="different_target", field="build")),
            (dict(target=wrong_generation), dict(status="mismatch", reason="different_target", field="generation")),
            (dict(known_at=21), mismatch),
            (dict(valid_at=None, known_at=21, source=[]), mismatch),
            (dict(valid_at=None, known_at=20), dict(status="unknown", reason="missing_snapshot_time")),
            (dict(known_at="20"), dict(status="unsupported", reason="invalid_snapshot_time")),
        )
        for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
            for origin in ("recorded", "synthetic"):
                partial = dict(snapshot, status="partial", origin=origin, reference=None)
                self.assertEqual(self.read(authorized_target=wrong_build, **{side: partial}), restricted)
                for changes, expected in cases:
                    with self.subTest(side=side, origin=origin, changes=changes):
                        result = self.pair(**{side: dict(partial, **changes)})
                        self.assertEqual(result, dict(control, **{side: expected}))

    def test_exact_current_grant_and_both_target_bindings(self):
        restricted = dict(status="restricted")
        self.assertEqual(self.read(authorized_target=None), restricted)
        self.assertEqual(self.read(authorized_target={}), restricted)
        for field in self.target:
            with self.subTest(field=field):
                value = ("shed", "valve", "inlet") if field == "resource" else "other"
                other = dict(self.target, **{field: value})
                self.assertEqual(self.read(authorized_target=other), restricted)
                mismatch = dict(status="mismatch", reason="different_target", field=field)
                actual = self.pair(observation=dict(self.observed, target=other))
                self.assertEqual(actual["observation"], mismatch)
                self.assertEqual(actual["declaration"]["status"], "withdrawn")
                actual = self.pair(declaration=dict(self.withdrawn, target=other))
                self.assertEqual(actual["observation"]["status"], "observed")
                self.assertEqual(actual["declaration"], mismatch)
        for side in ("observation", "declaration"):
            self.assertEqual(self.pair(**{side: dict(status="restricted", reference="private")})[side],
                             restricted)

    def test_string_subclass_scope_matches_only_literal_text(self):
        control = self.pair()
        restricted = dict(status="restricted")
        for field, same, different in (
                ("build", _ComparingText("build-a"), _ComparingText("build-b")),
                ("resource", ["yard", "valve", _ComparingText("inlet")],
                 ["yard", "valve", _ComparingText("outlet")])):
            with self.subTest(field=field):
                matching = dict(self.target, **{field: same})
                alternate = dict(self.target, **{field: different})
                selected = self.pair(target=matching)
                value = selected["target"][field]
                self.assertIs(type(value[2] if isinstance(value, list) else value), str)
                self.assertEqual(selected, control)
                self.assertEqual(self.pair(authorized_target=matching), control)
                self.assertEqual(self.read(target=alternate), restricted)
                self.assertEqual(self.read(authorized_target=alternate), restricted)
                mismatch = dict(status="mismatch", reason="different_target", field=field)
                for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
                    self.assertEqual(self.pair(**{side: dict(snapshot, target=matching)}), control)
                    self.assertEqual(self.pair(**{side: dict(snapshot, target=alternate)}),
                                     dict(control, **{side: mismatch}))

    def test_string_subclass_status_and_provenance_use_literal_text(self):
        control = self.pair()
        for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
            partial = dict(status="partial", reason="incomplete_coverage", known_at=snapshot["known_at"],
                           source=snapshot["source"], reference=snapshot["reference"], origin="synthetic")
            statuses = (
                (_UnhashableText("partial"), "synthetic", partial),
                (_ComparingText("partial"), _ComparingText("synthetic"), partial),
                (_ComparingText("partial"), _ComparingText("inferred"),
                 dict(status="unsupported", reason="provenance_shape")),
                (_ComparingText("legacy"), "synthetic", dict(status="unsupported", reason="snapshot_status")),
                (_ComparingText("restricted"), "synthetic", dict(status="restricted")),
            )
            for status, origin, expected in statuses:
                with self.subTest(side=side, status=repr(status), origin=repr(origin)):
                    modified = dict(snapshot, status=status, origin=origin,
                                    source=_ComparingText(snapshot["source"]),
                                    reference=_ComparingText(snapshot["reference"]))
                    actual = self.pair(**{side: modified})
                    evidence = actual[side]
                    self.assertIs(type(evidence["status"]), str)
                    if expected["status"] == "partial":
                        for field in ("source", "reference", "origin"):
                            self.assertIs(type(evidence.get(field)), str)
                    self.assertEqual(actual, dict(control, **{side: expected}))

    def test_claimed_types_are_rejected_at_request_grant_and_snapshot_boundaries(self):
        control = self.pair()
        restricted = dict(status="restricted")
        candidate = MappingProxyType(dict(self.target, build=_ComparingText("build-a"),
                                         resource=["yard", "valve", _ComparingText("inlet")]))
        self.assertEqual(self.pair(target=candidate, authorized_target=candidate), control)
        cases = (
            ("target container", Mock(spec=Mapping), "target_shape"),
            ("build", dict(self.target, build=Mock(spec=str)), "target_shape"),
            ("resource slot", dict(self.target, resource=("yard", "valve", Mock(spec=str))),
             "resource_shape"),
            ("resource container", dict(self.target, resource=Mock(spec=list)), "resource_shape"),
        )
        for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
            readonly = MappingProxyType(dict(snapshot, target=candidate))
            self.assertEqual(self.pair(**{side: readonly}), control)
            for field, malformed, reason in cases:
                with self.subTest(side=side, field=field):
                    expected = dict(status="unsupported", reason=reason)
                    self.assertEqual(self.read(target=malformed), expected)
                    self.assertEqual(self.read(authorized_target=malformed), restricted)
                    modified = MappingProxyType(dict(snapshot, target=malformed))
                    self.assertEqual(self.pair(**{side: modified}), dict(control, **{side: expected}))
            detail_cases = (
                ("snapshot container", Mock(spec=Mapping), "snapshot_shape"),
                ("status", dict(snapshot, status=Mock(spec=str)), "snapshot_status"),
                ("source", dict(snapshot, source=Mock(spec=str)), "provenance_shape"),
                ("reference", dict(snapshot, reference=Mock(spec=str)), "provenance_shape"),
                ("origin", dict(snapshot, origin=Mock(spec=str)), "provenance_shape"),
            )
            for field, modified, reason in detail_cases:
                with self.subTest(side=side, field=field):
                    expected = dict(status="unsupported", reason=reason)
                    self.assertEqual(self.pair(**{side: modified}), dict(control, **{side: expected}))

    def test_snapshot_times_do_not_admit_later_or_stale_declarations(self):
        mismatch = dict(status="mismatch", reason="different_snapshot_time")
        self.assertEqual(self.pair(known_at=15)["declaration"], mismatch)
        self.assertEqual(self.pair(declaration=self.valid)["declaration"], mismatch)
        self.assertEqual(self.pair(known_at=11)["observation"], mismatch)
        self.assertEqual(self.pair(observation=dict(self.observed, valid_at=9))["observation"], mismatch)
        self.assertEqual(self.pair(declaration=dict(self.withdrawn, valid_at=9))["declaration"], mismatch)
        at_execution = self.pair(known_at=10, observation=dict(self.observed, known_at=10),
                                 declaration=dict(self.valid, known_at=10))
        self.assertEqual(at_execution["observation"]["status"], "observed")
        self.assertEqual(at_execution["declaration"]["status"], "valid")

    def test_present_snapshot_times_are_checked_before_missing_times_and_details(self):
        control = self.pair()
        mismatch = dict(status="mismatch", reason="different_snapshot_time")
        missing = dict(status="unknown", reason="missing_snapshot_time")
        invalid = dict(status="unsupported", reason="invalid_snapshot_time")
        bad_origin = dict(status="unsupported", reason="provenance_shape")
        cases = (
            # Execution time, snapshot cutoff, observation result, declaration result.
            (9, None, mismatch, mismatch),
            (10, None, missing, missing),
            (None, 9, mismatch, mismatch),
            (None, 10, missing, mismatch),
            (None, 19, missing, mismatch),
            (None, 20, missing, missing),
            (None, 21, mismatch, mismatch),
            (9, "20", invalid, invalid),
            (False, 21, invalid, invalid),
            (10, 9, invalid, invalid),
            (21, 20, invalid, invalid),
        )
        for at, cutoff, observed, declared in cases:
            for side, snapshot, time_result in (("observation", self.observed, observed),
                                                ("declaration", self.withdrawn, declared)):
                for origin, expected in (("synthetic", time_result),
                                         ([], bad_origin if time_result == missing else time_result)):
                    with self.subTest(side=side, valid_at=at, known_at=cutoff, origin=origin):
                        modified = dict(snapshot, valid_at=at, known_at=cutoff, origin=origin)
                        result = self.pair(**{side: modified})
                        self.assertEqual(result, dict(control, **{side: expected}))

    def test_missing_snapshot_status_is_classified_after_scope_and_time(self):
        control = self.pair()
        missing_status = dict(status="unknown", reason="missing_snapshot_status")
        missing_time = dict(status="unknown", reason="missing_snapshot_time")
        invalid_time = dict(status="unsupported", reason="invalid_snapshot_time")
        different_time = dict(status="mismatch", reason="different_snapshot_time")
        different_target = dict(status="mismatch", reason="different_target", field="generation")
        incomplete_target = dict(status="unknown", reason="incomplete_target")
        cases = (
            # Snapshot changes and scope errors for observation and declaration.
            (dict(known_at="20"), invalid_time, invalid_time),
            (dict(known_at=21), different_time, different_time),
            (dict(known_at=20), None, None),
            (dict(known_at=19), None, different_time),
            (dict(known_at=None), missing_time, missing_time),
            (dict(target=None, known_at="20"), incomplete_target, incomplete_target),
            (dict(target=dict(self.target, generation="other"), known_at="20"),
             different_target, different_target),
        )
        for changes, observed_error, declared_error in cases:
            for side, snapshot, scope_error in (("observation", self.observed, observed_error),
                                                 ("declaration", self.withdrawn, declared_error)):
                modified = dict(snapshot, **changes)
                del modified["status"]
                unknown = scope_error or missing_status
                status_cases = (
                    ({}, unknown),
                    (dict(status=None), unknown),
                    (dict(status=" \t"), unknown),
                    (dict(status=snapshot["status"]),
                     scope_error or dict(control[side], known_at=changes["known_at"])),
                    (dict(status="restricted"), dict(status="restricted")),
                )
                for status_fields, expected in status_cases:
                    with self.subTest(side=side, changes=changes, status_fields=status_fields):
                        result = self.pair(**{side: dict(modified, **status_fields)})
                        self.assertEqual(result, dict(control, **{side: expected}))

    def test_query_and_both_snapshot_times_distinguish_missing_from_invalid(self):
        control = self.pair()
        cases = (
            (dict(valid_at=None), True), (dict(known_at=None), True),
            (dict(valid_at="10"), False), (dict(known_at="20"), False),
            (dict(valid_at=False), False), (dict(known_at=True), False),
            (dict(known_at=9), False), (dict(valid_at=None, known_at="20"), False),
        )
        for changes, missing in cases:
            with self.subTest(changes=changes):
                status = "unknown" if missing else "unsupported"
                reason = "missing" if missing else "invalid"
                query = dict(status=status, reason=f"{reason}_query_time")
                self.assertEqual(self.read(**changes), query)
                self.assertEqual(self.read(authorized_target=None, **changes), dict(status="restricted"))
                snapshot_error = dict(status=status, reason=f"{reason}_snapshot_time")
                for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
                    actual = self.pair(**{side: dict(snapshot, **changes)})
                    self.assertEqual(actual, dict(control, **{side: snapshot_error}))

    def test_unsupported_inputs_and_incomplete_provenance_do_not_become_facts(self):
        self.assertEqual(self.read(target={"schema": "unrelated"}),
                         dict(status="unsupported", reason="target_shape"))
        malformed_keys = {**self.target, 1: "extra"}
        self.assertEqual(self.read(target=malformed_keys), dict(status="unsupported", reason="target_shape"))
        self.assertEqual(self.read(authorized_target=malformed_keys), dict(status="restricted"))
        self.assertEqual(self.read(target=dict(self.target, generation=" ")),
                         dict(status="unknown", reason="incomplete_target"))
        for resource, expected in ((None, dict(status="unknown", reason="incomplete_resource")),
                                   (("inlet",), dict(status="unknown", reason="incomplete_resource")),
                                   ({"id": "inlet"}, dict(status="unsupported", reason="resource_shape")),
                                   (("yard", "valve", 4), dict(status="unsupported", reason="resource_shape"))):
            with self.subTest(resource=resource):
                target = dict(self.target, resource=resource)
                self.assertEqual(self.read(target=target), expected)
                self.assertEqual(self.read(authorized_target=target), dict(status="restricted"))
                self.assertEqual(self.pair(observation=dict(self.observed, target=target))["observation"],
                                 expected)
                self.assertEqual(self.pair(declaration=dict(self.withdrawn, target=target))["declaration"],
                                 expected)
        self.assertEqual(self.pair(observation=[])["observation"],
                         dict(status="unsupported", reason="snapshot_shape"))
        self.assertEqual(self.pair(declaration={**self.withdrawn, 1: "extra"})["declaration"],
                         dict(status="unsupported", reason="snapshot_shape"))
        self.assertEqual(self.pair(observation={"status": "complete"})["observation"],
                         dict(status="unknown", reason="incomplete_target"))
        for side in ("observation", "declaration"):
            accepted = "complete" if side == "observation" else "withdrawn"
            for status in ("legacy", [], UserString("restricted"), UserString(accepted)):
                with self.subTest(side=side, status=status):
                    self.assertEqual(self.pair(**{side: {"status": status}})[side],
                                     dict(status="unsupported", reason="snapshot_status"))
        self.assertEqual(self.pair(observation=self.valid)["observation"],
                         dict(status="unsupported", reason="snapshot_status"))

    def test_complete_observation_count_is_independent_of_declaration_state(self):
        observed = self.pair()["observation"]
        cases = (
            (None, dict(status="unknown", reason="missing_observation_count")),
            (True, dict(status="unsupported", reason="invalid_observation_count")),
            ("0", dict(status="unsupported", reason="invalid_observation_count")),
            (-1, dict(status="unsupported", reason="invalid_observation_count")),
            (0, dict(observed, status="empty", count=0)),
            (2, observed),
        )
        for cutoff, declaration in ((15, self.valid), (20, self.withdrawn)):
            control = self.pair(known_at=cutoff, declaration=declaration)
            for count, expected in cases:
                with self.subTest(cutoff=cutoff, count=count):
                    result = self.pair(known_at=cutoff, declaration=declaration,
                                       observation=dict(self.observed, count=count))
                    self.assertEqual(result, dict(control, observation=expected))

    def test_snapshot_format_errors_precede_missing_fields_after_scope_checks(self):
        control = self.pair()
        provenance_shape = dict(status="unsupported", reason="provenance_shape")
        missing_time = dict(status="unknown", reason="missing_snapshot_time")
        for side, snapshot in (("observation", self.observed), ("declaration", self.withdrawn)):
            cases = (
                (dict(known_at=None, origin=[]), provenance_shape),
                (dict(known_at=None, origin=Mock(spec=str)), provenance_shape),
                (dict(known_at=None, origin=None), missing_time),
                (dict(known_at=9, origin=None), dict(status="unsupported", reason="invalid_snapshot_time")),
                (dict(known_at=21, origin=[]), dict(status="mismatch", reason="different_snapshot_time")),
                (dict(status="partial", known_at=None, origin=[]), provenance_shape),
                (dict(status="partial", valid_at=9, known_at=None, origin=[]),
                 dict(status="mismatch", reason="different_snapshot_time")),
                (dict(status="missing", origin=[]), dict(status="missing", reason="evidence_missing")),
                (dict(status="missing", valid_at=None, known_at=21),
                 dict(status="mismatch", reason="different_snapshot_time")),
                (dict(status="restricted", valid_at=9, known_at=None, origin=[]), dict(status="restricted")),
                (dict(target=dict(self.target, generation=None), valid_at=9, known_at=None, origin=[]),
                 dict(status="unknown", reason="incomplete_target")),
                (dict(target=dict(self.target, generation="other"), valid_at=9, known_at=None, origin=[]),
                 dict(status="mismatch", reason="different_target", field="generation")),
            )
            for changes, expected in cases:
                with self.subTest(side=side, changes=changes):
                    result = self.pair(**{side: dict(snapshot, **changes)})
                    self.assertEqual(result, dict(control, **{side: expected}))

        count_cases = (
            (dict(reference=None, count="0"), dict(status="unsupported", reason="invalid_observation_count")),
            (dict(known_at=None, count=False), dict(status="unsupported", reason="invalid_observation_count")),
            (dict(reference=[], count=None), provenance_shape),
            (dict(reference=None, count=0), dict(status="unknown", reason="missing_provenance")),
            (dict(known_at=None, count=None), missing_time),
            (dict(reference="result-1", count=0), dict(control["observation"], status="empty", count=0)),
        )
        for changes, expected in count_cases:
            with self.subTest(side="observation", changes=changes):
                result = self.pair(observation=dict(self.observed, **changes))
                self.assertEqual(result, dict(control, observation=expected))

    def test_provenance_format_applies_to_both_sides_without_changing_the_other(self):
        control = self.pair(observation=dict(self.observed, count=0))
        unknown = dict(status="unknown", reason="missing_provenance")
        unsupported = dict(status="unsupported", reason="provenance_shape")
        for field, value, expected in (("reference", "", unknown), ("source", None, unknown),
                                       ("origin", None, unknown), ("origin", "inferred", unsupported),
                                       ("origin", UserString("recorded"), unsupported),
                                       ("source", ["sensor"], unsupported)):
            with self.subTest(field=field):
                empty = dict(self.observed, count=0, **{field: value})
                withdrawn = dict(self.withdrawn, **{field: value})
                actual = self.pair(observation=empty)
                self.assertEqual(actual["observation"], expected)
                self.assertEqual(actual["declaration"], control["declaration"])
                actual = self.pair(observation=dict(self.observed, count=0), declaration=withdrawn)
                self.assertEqual(actual["observation"], control["observation"])
                self.assertEqual(actual["declaration"], expected)
        recorded = self.pair(observation=dict(self.observed, count=0, origin="recorded"))
        self.assertEqual(recorded["observation"], dict(control["observation"], origin="recorded"))
        self.assertEqual(recorded["declaration"], control["declaration"])


class SuppliedEvidenceTest(unittest.TestCase):
    """Read recorded evidence on opt-in. Set FLOW_PROOF_REQUIRED=1 to require it."""

    def read_proof_input(self, path: Optional[str], *, required: bool = False) -> object:
        if path is None and not required:
            self.skipTest("No optional recorded evidence input supplied")
        if not path:
            self.fail("Recorded evidence input is required")
        limit = 512 * 1024
        try:
            with Path(path).open("rb") as source:
                raw = source.read(limit + 1)
        except (OSError, ValueError):
            raise self.failureException("Could not read supplied evidence") from None
        self.assertLessEqual(len(raw), limit, "Supplied evidence exceeds the test read limit")
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise self.failureException("Supplied evidence is not valid JSON") from None

    def recorded_proof(self, document: object):
        from jjamtong.tools.evidence_web.flow_join import query_request_asset_retractions

        if not isinstance(document, dict):
            self.fail("Supplied JSON does not contain an applicable recorded join")
        try:
            join = document if document.get("stage") == "join" else document["evidence"]["join"]
            evidence = join["evidence"]
            stored = evidence["stored"]
            relation = evidence["relations"][0]
            trace_digest = relation["traceSha256"]
            deployment = relation["deployment"]
            if (join.get("stage") != "join" or evidence["origin"] != "recorded"
                    or not isinstance(trace_digest, str) or not isinstance(deployment, dict)):
                raise ValueError
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            raise self.failureException(
                "Supplied JSON does not contain an applicable recorded join") from None

        container = query_resource_evidence_pair(document, authorized_target=None)
        self.assertTrue(container == dict(status="unsupported", reason="target_shape"),
                        "Expected the resource pair query to reject the join container")
        try:
            prior = query_request_asset_retractions(stored, trace_sha256=trace_digest)
        except (KeyError, TypeError, ValueError):
            raise self.failureException("Existing request query rejected the recorded collection") from None

        observation = prior.get("observation")
        if not isinstance(observation, dict):
            self.fail("The recorded query did not return an observation")
        self.assertTrue(observation in stored["traces"] and observation.get("traceSha256") == trace_digest,
                        "The recorded observation does not match its stored trace")
        self.assertTrue(prior.get("origin") == evidence["origin"] and
                        prior.get("collectionStatus") == stored["status"],
                        "The prior query did not preserve recorded collection provenance")
        self.assertTrue(prior.get("status") == deployment.get("status") == "unknown" and
                        prior.get("reason") == deployment.get("reason") == "missing_scope",
                        "The recorded deployment must preserve its missing scope")

        build_digest = prior.get("buildSha256")
        self.assertTrue(isinstance(build_digest, str) and build_digest == stored["buildSha256"],
                        "The recorded query did not retain the stored build")
        target = dict(request=observation.get("traceSha256"), build=build_digest)
        pair = query_resource_evidence_pair(target, authorized_target=None, observation=prior)
        self.assertTrue(pair == dict(status="unknown", reason="incomplete_target"),
                        "The recorded join has insufficient scope for a resource pair")
        return dict(container=container, recorded=dict(origin=prior["origin"],
                    collection_status=prior["collectionStatus"], deployment_status=prior["status"],
                    deployment_reason=prior["reason"], resource_pair=pair))

    def test_input_failures_distinguish_missing_unreadable_malformed_and_rejected(self):
        with self.assertRaisesRegex(unittest.SkipTest, "No optional recorded evidence"):
            self.read_proof_input(None)
        for path in (None, ""):
            with self.assertRaisesRegex(self.failureException, "Recorded evidence input is required"):
                self.read_proof_input(path, required=True)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "input.json"
            with self.assertRaisesRegex(self.failureException, "Could not read supplied evidence"):
                self.read_proof_input(str(path))
            path.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(self.failureException, "not valid JSON"):
                self.read_proof_input(str(path))
        with self.assertRaisesRegex(self.failureException, "applicable recorded join"):
            self.recorded_proof(dict(stage="join", evidence=[]))
        invalid = dict(stage="join", evidence=dict(origin="recorded", stored={}, relations=[
            dict(traceSha256="trace", deployment={})]))
        with self.assertRaisesRegex(self.failureException, "Existing request query rejected"):
            self.recorded_proof(invalid)

    def test_read_supplied_join_without_inventing_a_resource_pair(self):
        document = self.read_proof_input(os.environ.get("FLOW_PROOF_INPUT"),
                                         required=os.environ.get("FLOW_PROOF_REQUIRED") == "1")
        proof = self.recorded_proof(document)
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
