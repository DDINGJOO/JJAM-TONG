"""Replay the public #324 API from the repository root with Python stdlib.

The subprocess replays a JSON feed with late corrections, a replica moved
across the occurrence boundary, a missing correction scope, and revoked access.

python3 -B -m unittest discover -s tests -p 'test_security_event_correction_review*.py' -v
"""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.security_events import Scope, query_event_correction_review


def grant(*references):
    return dict(original=True, current=True, mapped=True, references=set(references))


def event(scope, source, reference, occurred, known):
    return dict(scope=scope, origin=dict(source=source, reference=reference,
                                        occurredAt=occurred, knownAt=known, body="hidden-body"))


def correction(scope, publisher, reference, target, *, issued=18, known=30):
    return dict(event(scope, publisher, reference, issued, known), corrects=target,
                publisher=publisher, action="hidden-action", cause="hidden-cause")


class CorrectionReviewTest(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("cedar", "sandbox", "orders")
        self.target = ("archive", "incident-7")
        self.other = ("stream", "incident-7")
        self.notice = ("attest", "notice-9")
        self.originals = [event(self.scope, *self.target, 10, 12),
                          event(self.scope, *self.other, 11, 13)]
        self.change = correction(self.scope, *self.notice, self.target)
        self.options = dict(
            events=self.originals, corrections=[self.change],
            permissions={self.scope: grant(self.target, self.other)},
            scope=self.scope, start=10, end=15, previous_known_at=20, known_at=30,
            coverage="complete", correction_coverage="complete",
            correction_permissions={self.scope: grant(self.notice)},
            correction_authority={(self.scope, self.target[0]): {(self.notice[0], self.target[1])}},
        )

    def review(self, **changes):
        return query_event_correction_review(**dict(self.options, **changes))

    def test_two_incidents_only_one_requires_review_at_knowledge_boundary(self):
        before = self.review(known_at=29)
        at = self.review()
        self.assertEqual((before["status"], before["review"]), ("complete", []))
        self.assertEqual(at["status"], "complete")
        self.assertEqual(at["review"], [{"source": "archive", "reference": "incident-7"}])
        corrected, unchanged = at["events"]
        self.assertEqual(corrected["original"], {
            "source": "archive", "reference": "incident-7", "occurredAt": 10, "knownAt": 12,
        })
        self.assertEqual(corrected["previous"], {"status": "original"})
        self.assertEqual(corrected["current"], {"status": "corrected", "corrections": [{
            "source": "attest", "reference": "notice-9", "occurredAt": 18, "knownAt": 30,
        }]})
        self.assertEqual(unchanged, before["events"][1])
        self.assertEqual(unchanged["current"], {"status": "original"})
        self.assertNotIn("hidden-", json.dumps(at))
        same = self.review(previous_known_at=30)
        self.assertEqual(same["review"], [])
        self.assertEqual(same["events"][0]["previous"], same["events"][0]["current"])

    def test_current_read_grants_and_publisher_authority_are_independent(self):
        absent = self.review(corrections=[])
        for grants in ({}, {self.scope: dict(grant(self.notice), current=False)},
                       {self.scope: grant((self.notice[0], "different"))},
                       {self.scope: dict(grant(self.notice), fields={"reference"})}):
            with self.subTest(grants=grants):
                self.assertEqual(self.review(correction_permissions=grants), absent)
        for authority in ({}, {(self.scope, "stream"): {(self.notice[0], self.target[1])}},
                          {(self.scope, "archive"): {("another-publisher", self.target[1])}},
                          {(self.scope, "archive"): {(self.notice[0], "another-event")}}):
            with self.subTest(authority=authority):
                self.assertEqual(self.review(correction_authority=authority), absent)
        revoked = {self.scope: dict(grant(self.target, self.other), current=False)}
        self.assertEqual(self.review(permissions=revoked), {"status": "restricted"})
        self.assertEqual(self.review(permissions={self.scope: grant(self.other)}),
                         {"status": "restricted"})

    def test_same_reference_across_tenants_services_environments_and_sources(self):
        absent = self.review(corrections=[])
        for other_scope in (self.scope._replace(organization="birch"),
                            self.scope._replace(service="returns"),
                            self.scope._replace(environment="staging")):
            with self.subTest(scope=other_scope):
                self.assertEqual(self.review(corrections=[dict(self.change, scope=other_scope)]), absent)
                self.assertEqual(self.review(correction_authority={
                    (other_scope, self.target[0]): {(self.notice[0], self.target[1])},
                }), absent)
        self.assertEqual(self.review(corrections=[dict(self.change, corrects=self.other)]), absent)

    def test_legacy_records_and_missing_coverage(self):
        result = self.review(corrections=[])
        self.assertEqual(result["status"], "complete")
        self.assertEqual([row["current"]["status"] for row in result["events"]], ["original"] * 2)
        self.assertEqual(result["review"], [])
        self.assertEqual(self.review(scope=None), {"status": "restricted"})
        self.assertEqual(self.review(coverage="unknown"), {"status": "partial", "reason": "gap"})
        unknown = self.review(correction_coverage="unknown")
        self.assertEqual(unknown["status"], "partial")
        self.assertEqual(unknown["reasons"], ["correction_coverage_gap"])
        self.assertEqual(unknown["events"][0]["original"], result["events"][0]["original"])
        self.assertEqual(unknown["events"][0]["current"], {"status": "unconfirmed"})
        self.assertEqual(unknown["review"], [])

    def test_public_consumer_replays_knowledge_conflict_replica_and_revocation(self):
        script = """
import json
from pathlib import Path
from jjamtong.tools.evidence_web.security_events import Scope, query_event_correction_review

data = json.loads(Path('synthetic.json').read_text())
scope = Scope(*data['scope'])
first, second, unaffected = map(tuple, data['targets'])
notice = tuple(data['notice'])
alternate = tuple(data['alternate'])
grants = dict(original=True, current=True, mapped=True)

def row(key, occurred, known):
    return dict(scope=scope, origin=dict(source=key[0], reference=key[1],
                                        occurredAt=occurred, knownAt=known))

def correction_feed():
    for record in data['corrections']:
        if 'scope' in record:
            record['scope'] = Scope(*record['scope'])
        yield dict(record, corrects=tuple(record['corrects']))

events = [row(first, 1, 2), row(second, 4, 5), row(unaffected, 2, 3),
          row(first, data['replicaOccurredAt'], 12)]
result = query_event_correction_review(
    reversed(events) if data['reverse'] else iter(events),
    correction_feed(),
    {scope: dict(grants, references={first, second, unaffected})}, scope, 0, 4,
    data['previousKnownAt'], data['knownAt'],
    correction_permissions={scope: dict(grants, current=data['readable'],
                                        references={notice, alternate})},
    correction_authority={
        (scope, first[0]): {(notice[0], first[1]), (alternate[0], first[1])},
        (scope, second[0]): {(notice[0], second[1])},
    },
    coverage='complete', correction_coverage='complete',
)
print(json.dumps(result))
"""
        root = str(Path(__file__).resolve().parents[1])
        with TemporaryDirectory() as directory:
            data = Path(directory, "synthetic.json")
            snapshots = {}
            unaffected = None
            scope = Scope("ash", "lab", "rooms")
            first, second, peer = ("ingest", "i/1"), ("audit", "a/3"), ("edge", "i/1")
            notice, alternate = ("issuer", "n/2"), ("resolver", "amendment/5")
            for variant, previous, cutoff, occurred, reverse, readable, current, reasons, review in (
                ("outside", 4, 8, 6, False, True, "original", [], False),
                ("outside", 4, 9, 6, False, True, "corrected", [], True),
                ("outside", 4, 10, 6, False, True, "conflict", ["correction_conflict"], True),
                ("outside", 9, 12, 6, False, True, "unconfirmed", ["unconfirmed_correction"], True),
                ("outside", 9, 12, 0, False, True, "unconfirmed",
                 ["replica_conflict", "unconfirmed_correction"], True),
                ("outside", 9, 12, 0, True, True, "unconfirmed",
                 ["replica_conflict", "unconfirmed_correction"], True),
                ("outside", 9, 12, 6, False, False, "original", [], False),
                ("outside", 9, 12, 0, True, False, "unconfirmed", ["replica_conflict"], False),
                ("same", 9, 10, 6, False, True, "conflict", ["correction_conflict"], True),
                ("unscoped", 9, 9, 6, False, True, "corrected", [], False),
                ("unscoped", 9, 10, 6, False, True, "unconfirmed", ["correction_scope_unknown"], False),
                ("unscoped", 9, 10, 6, False, False, "original", [], False),
            ):
                with self.subTest(variant=variant, cutoff=cutoff, occurred=occurred,
                                  reverse=reverse, readable=readable):
                    next_notice, target = (notice, second) if variant == "outside" else (alternate, first)
                    competing = correction(scope, *next_notice, target, issued=8, known=10)
                    if variant == "unscoped":
                        del competing["scope"]
                    data.write_text(json.dumps(dict(
                        scope=scope, targets=[first, second, peer], notice=notice, alternate=alternate,
                        corrections=[correction(scope, *notice, first, issued=8, known=9), competing],
                        readable=readable, replicaOccurredAt=occurred, reverse=reverse,
                        previousKnownAt=previous, knownAt=cutoff,
                    )), encoding="utf-8")
                    output = subprocess.run(
                        [sys.executable, "-B", "-c", f"import sys; sys.path.insert(0, {root!r})\n{script}"],
                        cwd=directory, capture_output=True, text=True, check=True,
                    )
                    result = json.loads(output.stdout)
                    self.assertEqual(result["status"], "partial" if reasons else "complete")
                    self.assertEqual(result.get("reasons", []), reasons)
                    affected, other = result["events"]
                    self.assertEqual(affected["original"], dict(
                        source="ingest", reference="i/1", occurredAt=1, knownAt=2,
                    ))
                    earlier = snapshots.get(previous, {"status": "original"}) if readable else {
                        "status": "original",
                    }
                    self.assertEqual(affected["previous"], earlier)
                    self.assertEqual(affected["current"]["status"], current)
                    if cutoff == 9:
                        snapshots[cutoff] = affected["current"]
                    if unaffected is None:
                        unaffected = other
                    self.assertEqual(other, unaffected)
                    self.assertEqual(other["original"]["source"], "edge")
                    self.assertEqual(other["current"], {"status": "original"})
                    expected = [dict(source="ingest", reference="i/1")] if review else []
                    self.assertEqual(result["review"], expected)
                    self.assertEqual(notice[1] in output.stdout, readable and cutoff >= 9)
                    self.assertEqual(alternate[1] in output.stdout, variant == "same")
                    self.assertNotIn("a/3", output.stdout)
                    self.assertNotIn("hidden-", output.stdout)
