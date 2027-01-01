"""Replay synthetic time, authority, and checklist counterexamples through the public API."""

from copy import deepcopy
import unittest

from jjamtong.tools.evidence_web.agent_evidence import (
    Scope,
    query_agent_evidence,
    query_investigation_readiness,
)


class InvestigationReadinessEdgesTest(unittest.TestCase):
    scope = Scope("kiln", "sandbox", "calibration", "rev-49", 50)

    def setUp(self):
        self.row = dict(scope=self.scope, source="gauges", originalRef="sample/9", version="v2",
                        evidenceType="measurement", kind="observed", collectedAt=52, knownAt=56)
        self.check = dict(requirementId="sample", evidenceType="measurement", sources=["gauges"],
                          requiresObservation=True)
        self.checklist = [dict(questionId="what-was-measured", requirements=[self.check])]

    def read(self, rows, **options):
        settings = dict(questions=self.checklist, source_grants={"gauges": True, "registry": True},
                        source_coverage={"gauges": "complete", "registry": "complete"},
                        source_versions={"gauges": "v2", "registry": "rev-33"},
                        as_of=55, known_at=58, max_age=7, limit=2)
        return query_investigation_readiness(rows, {self.scope: True}, self.scope,
                                             **dict(settings, **options))

    def progress(self, rows, **options):
        return self.read(rows, **options)["questions"][0]["requirements"][0]

    def read_point(self, rows, **selectors):
        return query_agent_evidence(
            rows, {self.scope: True}, self.scope, coverage="complete", limit=1,
            as_of=55, known_at=58, max_age=7, **selectors,
        )

    def test_other_organizations_builds_environments_and_revisions_equal_absence(self):
        decoys = [dict(self.row, scope=self.scope._replace(**{field: value}),
                       originalRef=f"decoy/{field}")
                  for field, value in zip(Scope._fields, ("other", "lab", "sensor", "rev-48", 51))]
        decoys += [dict(self.row, version="v3", originalRef="decoy/revision"),
                   dict(self.row, source="private", originalRef="decoy/source"),
                   dict(self.row, source=None, originalRef="decoy/unattributed")]
        self.assertEqual(self.read(decoys), self.read([]))
        self.assertEqual(self.read(decoys + [self.row]), self.read([self.row]))

    def test_later_known_rows_cannot_change_historical_records_gaps_or_checks(self):
        late = dict(self.row, originalRef="late/actual", knownAt=59)
        # Also ensure late rows cannot create any diagnostic or fill the limit.
        decoys = [late, dict(late, kind=None), dict(late, originalRef=None),
                  dict(late, collectedAt=None), dict(late, collectedAt=48)]
        for original in ([], [self.row]):
            with self.subTest(original=bool(original)):
                self.assertEqual(self.read(decoys + original), self.read(original))
        self.assertEqual(self.read([late], known_at=59)["status"], "ready")
        future_snapshot = dict(self.row, collectedAt=56, knownAt=56)
        self.assertEqual(self.read([future_snapshot]), self.read([]))
        self.assertEqual(self.read([future_snapshot], as_of=56)["status"], "ready")

    def test_in_snapshot_conflict_is_reported_before_staleness_and_excludes_reference(self):
        corrupt = dict(self.row, originalRef="invalid-clock", collectedAt=52, knownAt=51)
        gathered = self.progress([corrupt], max_age=0)
        self.assertEqual(gathered["sources"]["gauges"]["records"], [])
        self.assertEqual(gathered["sources"]["gauges"]["gaps"], ["collection-after-acquisition"])
        self.assertEqual(gathered["nextChecks"][0]["reasons"], ["collection-after-acquisition"])
        self.assertEqual(self.read([self.row, corrupt])["status"], "needs-evidence")
        self.assertEqual(self.read([corrupt], known_at=50), self.read([], known_at=50))
        self.assertEqual(self.read([corrupt], as_of=51), self.read([], as_of=51))

    def test_static_snapshot_can_predate_event_but_observation_cannot(self):
        candidate = dict(self.row, kind="candidate", collectedAt=48, knownAt=49)
        hypothesis = dict(candidate, kind="hypothesis")
        self.assertEqual(self.progress([candidate, hypothesis])["status"], "needs-evidence")
        self.check["requiresObservation"] = False
        self.assertEqual(self.progress([hypothesis])["status"], "needs-evidence")
        self.assertEqual(self.progress([candidate])["status"], "confirmed")
        self.assertEqual(self.read([candidate], known_at=48), self.read([], known_at=48))
        early = self.progress([dict(candidate, kind="observed")])
        self.assertEqual(early["status"], "needs-evidence")
        self.assertEqual(early["nextChecks"][0]["reasons"], ["observation-before-event"])
        at_event = dict(self.row, collectedAt=self.scope.tick, knownAt=self.scope.tick)
        self.assertEqual(self.progress([at_event])["status"], "confirmed")

    def test_excluded_kinds_do_not_contribute_gaps(self):
        hypothesis = dict(self.row, kind="hypothesis", knownAt=None)
        hypothesis_without_origin = dict(self.row, kind="hypothesis", originalRef=None)
        candidate = dict(self.row, kind="candidate", collectedAt=None)
        for allowed in ([], [self.row]):
            with self.subTest(has_observation=bool(allowed)):
                self.assertEqual(self.read([hypothesis, *allowed, hypothesis_without_origin,
                                            candidate]), self.read(allowed))

        self.check["requiresObservation"] = False
        self.assertEqual(self.read([hypothesis, self.row, hypothesis_without_origin]),
                         self.read([self.row]))
        result = self.progress([candidate, self.row])
        self.assertEqual(result["status"], "needs-evidence")
        self.assertEqual(result["nextChecks"][0]["reasons"], ["freshness-unknown"])

    def test_shared_read_reports_time_gaps_only_after_selection(self):
        ref = self.row["originalRef"]
        other_ref = "archive/3"
        undated = dict(self.row, knownAt=None)
        undated_hypothesis = dict(undated, kind="hypothesis", collectedAt=None)
        variants = (
            (dict(expected_ref=ref), dict(undated, originalRef=other_ref)),
            (dict(expected_kind_refs={("observed", ref), ("candidate", other_ref)}),
             dict(undated, originalRef=other_ref)),
            (dict(expected_ref_collections={(ref, 52)}), dict(undated, collectedAt=51)),
            (dict(expected_kind_collections={("observed", 52), ("candidate", 52)}),
             undated_hypothesis),
            (dict(collected_since=51), dict(undated, collectedAt=51)),
        )
        for selectors, excluded in variants:
            with self.subTest(selectors=selectors):
                baseline = self.read_point([self.row], **selectors)
                self.assertEqual(baseline["status"], "complete")
                self.assertEqual(self.read_point([excluded, self.row], **selectors), baseline)
                self.assertEqual(self.read_point([excluded], **selectors), self.read_point([], **selectors))
                partial = self.read_point([self.row, undated], **selectors)
                self.assertEqual(partial["status"], "partial")
                self.assertEqual(partial["gaps"], ["knowledge-time-unknown"])
                self.assertEqual(partial["records"], baseline["records"])

    def test_shared_read_checks_selected_kind_before_origin_diagnostics(self):
        ref, version = self.row["originalRef"], self.row["version"]
        missing_origin = dict(self.row, originalRef=None)
        excluded = dict(missing_origin, kind="candidate", knownAt=None)
        for selector in (
            dict(expected_kind="observed"),
            dict(expected_kinds={"observed", "hypothesis"}),
            dict(expected_kind_refs={("observed", ref)}),
            dict(expected_kind_versions={("observed", version)}),
            dict(expected_kind_version_refs={("observed", version, ref)}),
            dict(expected_kind_collections={("observed", 52)}),
        ):
            with self.subTest(selector=selector):
                baseline = self.read_point([self.row], **selector)
                self.assertEqual(baseline["status"], "complete")
                self.assertEqual(self.read_point([excluded, self.row], **selector), baseline)
                partial = self.read_point([self.row, missing_origin], **selector)
                self.assertEqual(partial["status"], "partial")
                self.assertEqual(partial["gaps"], ["missing-origin"])
                self.assertEqual(partial["records"], baseline["records"])

    def test_missing_times_coverage_version_and_stale_data_are_unconfirmed(self):
        cases = [([dict(self.row, knownAt=True)], {}, "knowledge-time-unknown"),
                 ([dict(self.row, collectedAt=None)], {}, "freshness-unknown"),
                 ([dict(self.row, originalRef="")], {}, "missing-origin"),
                 ([dict(self.row, kind=None)], {}, "kind-unknown"),
                 ([self.row], {"source_coverage": {}}, "unknown"),
                 ([self.row], {"source_coverage": {"gauges": "expired"}}, "expired"),
                 ([self.row], {"source_versions": {}}, "version-unknown"),
                 ([self.row], {"max_age": 2}, "stale"),
                 ([], {}, "no-data")]
        for rows, settings, reason in cases:
            with self.subTest(reason=reason):
                outcome = self.progress(rows, **settings)
                self.assertEqual(outcome["status"], "needs-evidence")
                self.assertEqual(outcome["nextChecks"][0]["reasons"], [reason])

    def test_required_types_can_share_a_source_and_sources_can_be_alternatives(self):
        self.check["sources"].insert(0, "registry")
        registry = dict(self.row, source="registry", version="rev-33", originalRef="reading/2")
        mark = dict(self.row, evidenceType="attestation", kind="candidate", originalRef="seal/1")
        self.checklist[0]["requirements"].append(dict(self.check, requirementId="seal",
            evidenceType="attestation", requiresObservation=False, sources=["gauges"]))
        self.assertEqual(self.read([registry])["questions"][0]["status"], "needs-evidence")
        result = self.read([registry, mark, dict(mark, evidenceType="attestation-v2")], limit=1)
        self.assertEqual(result["status"], "ready")
        measurement, attestation = result["questions"][0]["requirements"]
        self.assertEqual(measurement["sources"]["gauges"]["status"], "no-data")
        self.assertEqual(measurement["sources"]["registry"]["records"][0]["originalRef"], "reading/2")
        self.assertEqual(attestation["sources"]["gauges"]["records"][0]["originalRef"], "seal/1")

    def test_denied_rows_never_change_diagnostics_or_limits(self):
        self.check["sources"].append("registry")
        revoked = {"gauges": True, "registry": False}
        hidden = dict(self.row, source="registry", knownAt=None, originalRef="hidden/6")
        empty = self.read([self.row], source_grants=revoked, limit=1)
        self.assertEqual(self.read([hidden, hidden, self.row], source_grants=revoked, limit=1), empty)
        self.assertEqual(set(empty["questions"][0]["requirements"][0]["sources"]), {"gauges"})
        denied = {"status": "authorization-restricted", "records": []}
        self.assertEqual(self.read(None, source_grants={"gauges": 1}), denied)
        self.assertEqual(query_investigation_readiness(
            None, {}, self.scope, questions=None, source_grants=None, source_coverage=None,
            source_versions=None, as_of=None, known_at=None, max_age=None), denied)

    def test_invalid_or_empty_checklists_cannot_pass(self):
        duplicate = deepcopy(self.checklist)
        duplicate[0]["requirements"].append(self.check)
        for checklist in ([], duplicate, [dict(questionId="q", requirements=[])],
                          [dict(questionId="q", requirements=[dict(self.check, sources=[])])],
                          [dict(questionId="q", requirements=[dict(self.check, requiresObservation=1)])]):
            with self.subTest(checklist=checklist), self.assertRaises(ValueError):
                self.read([], questions=checklist)


if __name__ == "__main__":
    unittest.main()
