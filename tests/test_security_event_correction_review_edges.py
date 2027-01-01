"""Adverse inputs for the public security-event correction review API."""

import json
import unittest

from jjamtong.tools.evidence_web.security_events import (
    Scope, query_event_correction_review, query_security_events,
)

from tests.test_security_event_correction_review import correction, event, grant


class CorrectionReviewEdgesTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("elm-monitoring", "qa", "archive")
        self.first = ("eu.feed/v2", "X-41")
        self.second = ("ap/collector", "A-7")
        self.notice = ("reclassify/v3", "up/21")
        self.alternate = ("triage", "amend/2")
        self.originals = [event(self.scope, *self.first, 20, 25),
                          event(self.scope, *self.second, 21, 27)]
        self.change = correction(self.scope, *self.notice, self.first, issued=50, known=70)
        self.options = dict(
            events=self.originals, corrections=[self.change], scope=self.scope,
            permissions={self.scope: grant(self.first, self.second)},
            start=18, end=29, previous_known_at=70, known_at=100,
            coverage="complete", correction_coverage="complete",
            correction_permissions={self.scope: grant(self.notice, self.alternate)},
            correction_authority={
                (self.scope, self.first[0]): {(self.notice[0], self.first[1]),
                                              (self.alternate[0], self.first[1])},
                (self.scope, self.second[0]): {(self.notice[0], self.second[1])},
            },
        )

    def review(self, **changes):
        return query_event_correction_review(**dict(self.options, **changes))

    def test_out_of_order_multiple_publishers_and_duplicate_replicas(self):
        competing = correction(self.scope, *self.alternate, self.first, issued=61, known=80)
        replica = dict(self.change, origin=dict(self.change["origin"], body="other hidden data"))
        feed = [competing, self.change, replica]
        result = self.review(corrections=iter(feed))
        self.assertEqual(result, self.review(corrections=reversed(feed)))
        self.assertEqual(result["reasons"], ["correction_conflict"])
        first, second = result["events"]
        self.assertEqual(first["previous"]["status"], "corrected")
        self.assertEqual(first["current"]["status"], "conflict")
        self.assertEqual([row["reference"] for row in first["current"]["corrections"]],
                         [self.notice[1], self.alternate[1]])
        self.assertEqual(second["current"], {"status": "original"})
        self.assertEqual(result["review"], [dict(source=self.first[0], reference=self.first[1])])
        revoked = {self.scope: grant(self.notice)}
        self.assertEqual(self.review(corrections=iter(feed), correction_permissions=revoked),
                         self.review(correction_permissions=revoked))

    def test_missing_scope_cannot_turn_a_conflict_into_a_complete_correction(self):
        competing = correction(self.scope, *self.alternate, self.first, issued=61, known=80)
        baseline = self.review()
        conflict = self.review(corrections=[self.change, competing])
        self.assertEqual(conflict["reasons"], ["correction_conflict"])
        self.assertEqual(conflict["events"][0]["current"]["status"], "conflict")

        missing = dict(competing)
        del missing["scope"]
        for row in (missing, dict(competing, scope=None),
                    dict(competing, scope=self.scope._replace(service=" "))):
            with self.subTest(scope=row.get("scope"), has_scope="scope" in row):
                self.assertEqual(self.review(corrections=[row, self.change], known_at=79),
                                 dict(baseline, knownAt=79))
                at = self.review(corrections=iter([row, self.change]), known_at=80)
                self.assertEqual(at["status"], "partial")
                self.assertEqual(at["reasons"], ["correction_scope_unknown"])
                affected, unrelated = at["events"]
                self.assertEqual(affected["previous"], baseline["events"][0]["previous"])
                self.assertEqual(affected["current"],
                                 dict(baseline["events"][0]["current"], status="unconfirmed"))
                self.assertEqual(unrelated, baseline["events"][1])
                self.assertEqual(at["review"], [])
                self.assertNotIn(self.alternate[1], json.dumps(at))
                later = self.review(corrections=[self.change, row], previous_known_at=80)
                self.assertEqual(later["events"][0]["previous"], affected["current"])

    def test_unknown_scope_gap_requires_eligible_references_in_the_query_scope(self):
        competing = correction(None, *self.alternate, self.first, issued=61, known=80)
        baseline = self.review()
        for row in (
            dict(competing, scope=self.scope._replace(organization="opaque-tenant")),
            dict(competing, scope=self.scope._replace(organization=None, service="other-service")),
            dict(competing, origin=dict(competing["origin"], reference="hidden-notice")),
            dict(competing, corrects=(self.second[0], self.first[1])),
        ):
            with self.subTest(row=row):
                self.assertEqual(self.review(corrections=[self.change, row]), baseline)

        for policy in (
            dict(correction_permissions={self.scope: grant(self.notice)}),
            dict(correction_authority={(self.scope, self.first[0]): {
                (self.notice[0], self.first[1]), (self.alternate[0], self.second[1]),
            }}),
        ):
            with self.subTest(policy=policy):
                self.assertEqual(self.review(corrections=[self.change, competing], **policy),
                                 self.review(**policy))

    def test_same_correction_address_with_disagreeing_time_or_target_conflicts(self):
        divergent = dict(self.change, origin=dict(self.change["origin"], knownAt=71))
        result = self.review(corrections=[self.change, divergent])
        self.assertEqual(result["events"][0]["current"]["status"], "conflict")
        self.assertEqual(len(result["events"][0]["current"]["corrections"]), 2)

        changed_target = correction(self.scope, *self.notice, self.second, issued=50, known=71)
        result = self.review(corrections=[self.change, changed_target])
        self.assertEqual([row["previous"]["status"] for row in result["events"]],
                         ["corrected", "original"])
        self.assertEqual([row["current"]["status"] for row in result["events"]],
                         ["conflict", "conflict"])
        self.assertEqual(len(result["review"]), 2)

    def test_identical_notice_reference_from_two_publishers_stays_distinct(self):
        alternate = (self.alternate[0], self.notice[1])
        competing = correction(self.scope, *alternate, self.first, issued=50, known=70)
        result = self.review(corrections=[competing, self.change],
                             correction_permissions={self.scope: grant(self.notice, alternate)})
        state = result["events"][0]["current"]
        self.assertEqual(state["status"], "conflict")
        self.assertEqual([row["source"] for row in state["corrections"]],
                         [self.notice[0], alternate[0]])

    def test_output_window_does_not_hide_a_conflicting_target(self):
        changed_target = correction(self.scope, *self.notice, self.second, issued=50, known=71)
        options = dict(corrections=[self.change, changed_target])
        both = self.review(**options)
        self.assertEqual(both["status"], "partial")
        for start, end, index in ((18, 21, 0), (21, 29, 1)):
            with self.subTest(start=start, end=end):
                visible = self.review(start=start, end=end, **options)
                self.assertEqual(visible["status"], "partial")
                self.assertEqual(visible["reasons"], ["correction_conflict"])
                self.assertEqual(visible["events"], [both["events"][index]])
                self.assertEqual(visible["review"], [both["review"][index]])

    def test_late_original_replica_preserves_the_historical_correction(self):
        replica = event(self.scope, *self.first, 34, 90)
        feed = [replica, *self.originals]
        direct = self.review(events=iter(feed), known_at=70)
        self.assertEqual(direct["events"][0]["current"]["status"], "corrected")
        before = self.review(events=iter(feed), known_at=89)
        self.assertEqual(before["events"], direct["events"])
        self.assertEqual(before["review"], [])

        at = self.review(events=reversed(feed), known_at=90)
        self.assertEqual(at["reasons"], ["unconfirmed_correction"])
        self.assertEqual(at["events"][0]["previous"], direct["events"][0]["current"])
        self.assertEqual(at["events"][0]["current"], {"status": "unconfirmed"})
        self.assertEqual(at["events"][1], direct["events"][1])
        self.assertEqual(at["review"], [dict(source=self.first[0], reference=self.first[1])])

        later = self.review(events=iter(feed), previous_known_at=90)
        self.assertEqual(later["events"][0]["previous"], at["events"][0]["current"])
        self.assertEqual(later["review"], [])

    def test_inside_replica_conflicts_apply_at_each_cutoff(self):
        replica = event(self.scope, *self.first, 20, 90)
        original = self.originals[0]
        duplicate = dict(original, origin=dict(original["origin"], body="other hidden data"))
        feed = [replica, *self.originals, duplicate]
        direct = self.review(events=iter(feed), known_at=89)
        self.assertEqual(direct, self.review(known_at=89))

        at = self.review(events=iter(feed), previous_known_at=89, known_at=90)
        self.assertEqual(at, self.review(events=reversed(feed), previous_known_at=89, known_at=90))
        self.assertEqual(at["reasons"], ["replica_conflict", "unconfirmed_correction"])
        affected, unaffected = at["events"]
        self.assertEqual(affected["original"], direct["events"][0]["original"])
        self.assertEqual(affected["previous"], direct["events"][0]["current"])
        self.assertEqual(affected["current"], {"status": "unconfirmed"})
        self.assertEqual(unaffected, direct["events"][1])
        key = dict(source=self.first[0], reference=self.first[1])
        self.assertEqual(at["review"], [key])

        later = self.review(events=iter(feed), previous_known_at=90)
        self.assertEqual(later["events"][0]["original"], key)
        self.assertEqual(later["events"][0]["previous"], affected["current"])
        self.assertEqual(later["review"], [])

        plain = query_security_events(iter(feed), self.options["permissions"], self.scope,
                                      18, 29, 90, coverage="complete", deduplicate=True)
        self.assertEqual(plain, {"status": "partial", "reason": "replica_conflict"})

    def test_late_replica_of_an_outside_target_preserves_a_historical_conflict(self):
        replica = event(self.scope, *self.second, 42, 90)
        moved = correction(self.scope, *self.notice, self.second, issued=50, known=71)
        events = [*self.originals, replica]
        corrections = [moved, self.change]
        direct = self.review(end=21, events=iter(events), corrections=iter(corrections), known_at=89)
        self.assertEqual(direct["events"][0]["current"]["status"], "conflict")

        at = self.review(end=21, events=reversed(events), corrections=reversed(corrections),
                         previous_known_at=89, known_at=90)
        self.assertEqual(at["reasons"], ["unconfirmed_correction"])
        self.assertEqual(at["events"][0]["previous"], direct["events"][0]["current"])
        self.assertEqual(at["events"][0]["current"]["status"], "corrected")
        self.assertEqual(at["review"], [dict(source=self.first[0], reference=self.first[1])])
        self.assertNotIn(self.second[1], json.dumps(at))

    def test_outside_target_requires_current_access_authority_and_knowledge(self):
        changed_target = correction(self.scope, *self.notice, self.second, issued=50, known=71)
        baseline = self.review(end=21)
        feed = [self.change, changed_target]
        late = event(self.scope, *self.second, 21, 90)
        for inputs in (
            dict(known_at=70),
            dict(events=[self.originals[0], late], known_at=89),
            dict(events=[self.originals[0], dict(late, scope=self.scope._replace(service="other"))]),
            dict(permissions={self.scope: grant(self.first)}),
            dict(correction_authority={(self.scope, self.first[0]): {(self.notice[0], self.first[1])}}),
        ):
            with self.subTest(inputs=inputs):
                result = self.review(end=21, corrections=iter(feed), **inputs)
                self.assertEqual(result, dict(baseline, knownAt=inputs.get("known_at", 100)))

        known = self.review(end=21, events=iter([late, self.originals[0]]),
                            corrections=reversed(feed), known_at=90)
        self.assertEqual(known["reasons"], ["correction_conflict"])
        self.assertEqual(known["events"][0]["previous"]["status"], "corrected")
        self.assertEqual(known["events"][0]["current"]["status"], "conflict")
        self.assertEqual(known["review"], [dict(source=self.first[0], reference=self.first[1])])
        self.assertNotIn(self.second[1], json.dumps(known))

    def test_uncertain_outside_target_only_affects_a_related_visible_claim(self):
        replica = event(self.scope, *self.second, 23, 28)
        events = [replica, *self.originals]
        changed_target = correction(self.scope, *self.notice, self.second, issued=50, known=71)
        result = self.review(events=iter(events), corrections=[changed_target, self.change], end=21)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["reasons"], ["unconfirmed_correction"])
        self.assertEqual(result["events"], self.review(end=21)["events"])
        self.assertNotIn(self.second[1], json.dumps(result))

        unrelated = dict(changed_target, origin=dict(changed_target["origin"], reference="different"))
        self.assertEqual(self.review(events=iter(events), corrections=[unrelated, self.change],
                                     end=21, correction_permissions={
            self.scope: grant(self.notice, (self.notice[0], "different")),
        }), self.review(end=21))

    def test_unknown_publishers_or_timestamps_keep_verified_record_separate(self):
        baseline = self.review()
        pending = correction(self.scope, *self.alternate, self.first, issued=61, known=80)
        for change in (dict(pending, publisher=None),
                       dict(pending, origin=dict(pending["origin"], knownAt=None)),
                       dict(pending, origin=dict(pending["origin"], knownAt=True)),
                       dict(pending, origin=dict(pending["origin"], occurredAt=81))):
            with self.subTest(change=change):
                result = self.review(corrections=[self.change, change])
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["reasons"], ["unconfirmed_correction"])
                self.assertEqual(result["events"][0]["previous"], baseline["events"][0]["previous"])
                self.assertEqual(result["events"][0]["current"], {
                    "status": "unconfirmed", "corrections": baseline["events"][0]["current"]["corrections"],
                })
                self.assertEqual(result["events"][1], baseline["events"][1])
                self.assertEqual(result["review"], [])
                self.assertNotIn(self.alternate[1], json.dumps(result))
        impostor = dict(pending, publisher=self.notice[0])
        self.assertEqual(self.review(corrections=[self.change, impostor]), baseline)

    def test_lookup_failure_and_truncated_feed_preserve_authorized_records(self):
        class PartialAuthority(dict):
            def __getitem__(self, key):
                if key[1] == "ap/collector":
                    raise OSError("private provider error")
                return super().__getitem__(key)

            def get(self, key, default=None):
                try:
                    return self[key]
                except KeyError:
                    return default

        changed_target = correction(self.scope, *self.notice, self.second, issued=56, known=77)
        authority = PartialAuthority(self.options["correction_authority"])
        unscoped = changed_target.copy()
        del unscoped["scope"]
        unknown = self.review(correction_authority=authority, corrections=[unscoped])
        self.assertEqual(unknown["status"], "partial")
        self.assertEqual(unknown["events"][1]["current"], {"status": "unconfirmed"})
        self.assertEqual(unknown["reasons"], ["correction_authority_unavailable"])
        self.assertNotIn(self.notice[1], json.dumps(unknown))

        result = self.review(correction_authority=authority, corrections=[self.change, changed_target])
        self.assertEqual(result["reasons"], ["correction_authority_unavailable"])
        self.assertEqual(result["events"][0]["current"]["status"], "corrected")
        self.assertEqual(result["events"][1]["previous"], {"status": "original"})
        self.assertEqual(result["events"][1]["current"], {"status": "unconfirmed"})
        self.assertNotIn("private provider error", json.dumps(result))
        narrow = self.review(correction_authority=authority, corrections=[self.change, changed_target],
                             end=21)
        self.assertEqual(narrow, dict(result, events=result["events"][:1]))

        def failing_feed():
            yield self.change
            raise OSError("private feed error")

        result = self.review(corrections=failing_feed())
        self.assertEqual(result["reasons"], ["correction_read_unavailable"])
        self.assertEqual(result["events"][0]["current"]["status"], "unconfirmed")
        self.assertEqual(result["events"][0]["current"]["corrections"][0]["reference"], self.notice[1])
        self.assertNotIn("private feed error", json.dumps(result))

    def test_one_shot_mutable_rows_keep_their_own_scope_identity_and_time(self):
        wrong_scope = self.scope._replace(organization="other-tenant")
        wrong = dict(self.change, scope=wrong_scope, origin=dict(self.change["origin"], knownAt=72))

        def recycling_feed(rows):
            reused, origin = {}, {}
            for row in rows:
                origin.clear()
                origin.update(row["origin"])
                reused.clear()
                reused.update(row, origin=origin)
                yield reused
            reused.clear()
            origin.clear()

        expected = self.review()
        for ordered in ([wrong, self.change], [self.change, wrong]):
            with self.subTest(ordered=ordered):
                self.assertEqual(self.review(events=recycling_feed(self.originals),
                                             corrections=recycling_feed(ordered)), expected)

    def test_incomplete_feeds_and_legacy_query(self):
        incomplete = self.review(correction_coverage="delayed")
        self.assertEqual(incomplete["reasons"], ["correction_coverage_delayed"])
        self.assertEqual(incomplete["review"], [])
        self.assertEqual(incomplete["events"][0]["current"], {"status": "unconfirmed"})
        self.assertEqual(self.review(corrections=None)["reasons"], ["correction_coverage_gap"])
        self.assertEqual(self.review(events=None), {"status": "partial", "reason": "gap"})
        self.assertEqual(self.review(correction_authority=None)["reasons"],
                         ["correction_authority_unavailable"])
        self.assertEqual(self.review(correction_permissions=None)["reasons"],
                         ["correction_access_unavailable"])
        with self.assertRaises(ValueError):
            self.review(previous_known_at=101)
        plain = query_security_events(self.originals, self.options["permissions"], self.scope,
                                      18, 29, 100, coverage="complete")
        self.assertEqual(plain, dict(status="complete", count=2, events=[
            row["original"] for row in incomplete["events"]
        ]))

    def test_original_unknown_at_prior_investigation_is_not_a_re_review(self):
        result = self.review(previous_known_at=24)
        self.assertEqual([row["previous"]["status"] for row in result["events"]], ["not_known"] * 2)
        self.assertEqual(result["events"][0]["current"]["status"], "corrected")
        self.assertEqual(result["review"], [])
