"""Cross-check the synthetic CMDB examples against their source facts and BDD."""

from datetime import datetime
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "specs/examples/cmdb-counterexamples-v1.json"


def utc(value):
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")


class CmdbCounterexamplesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        cls.entities = cls.fixture["entities"]
        cls.claims = cls.fixture["claims"]
        cls.lookups = cls.fixture["lookups"]

    def claim_ids_as_of(self, lookup):
        valid_at = utc(lookup["validAt"])
        known_at = utc(lookup["knownAt"])
        return [
            claim_id
            for claim_id, claim in self.claims.items()
            if claim["subject"] == lookup["subject"]
            and claim["relation"] == lookup["relation"]
            and utc(claim["validFrom"]) <= valid_at
            and (claim["validTo"] is None or valid_at < utc(claim["validTo"]))
            and utc(claim["knownAt"]) <= known_at
        ]

    def test_traceability_and_open_decisions(self):
        self.assertEqual(self.fixture["schema"], "jjamtong.cmdb-counterexamples.v1")
        self.assertIs(self.fixture["syntheticInputOnly"], True)
        self.assertTrue(self.fixture["issue"].endswith("/issues/26"))
        scenarios = self.fixture["scenarioSources"]
        used = {lookup["scenario"] for lookup in self.lookups.values()}
        used.add(self.fixture["replacement"]["scenario"])
        self.assertEqual(used, {"BDD-CMDB-001", "BDD-CMDB-002", "BDD-CMDB-003", "BDD-AGT-004"})
        self.assertEqual(set(scenarios), used)
        for scenario, path in scenarios.items():
            with self.subTest(scenario=scenario):
                feature = (ROOT / path).read_text(encoding="utf-8")
                self.assertRegex(feature, rf"(?m)^\s*Scenario(?: Outline)?: {re.escape(scenario)}\b")
        decisions = self.fixture["openDecisions"]
        self.assertCountEqual(
            [decision["topic"] for decision in decisions],
            ["syncCadence", "conflictResolution", "accessScope"],
        )
        self.assertTrue(all(decision["question"].strip().endswith("?") for decision in decisions))
        statuses = {lookup["expected"]["status"] for lookup in self.lookups.values()}
        self.assertEqual(set(self.fixture["displayByStatus"]), statuses)
        self.assertEqual(len(set(self.fixture["displayByStatus"].values())), len(statuses))

    def test_conflict_needs_both_valid_and_known_claims(self):
        before = self.lookups["before-conflict-is-known"]
        conflict = self.lookups["conflict"]
        after = self.lookups["conflict-window-ended"]
        self.assertEqual(before["validAt"], conflict["validAt"])
        self.assertEqual(after["validAt"], self.claims["alternate"]["validTo"])
        for lookup, status, target, claim_ids in (
            (before, "MATCH", "asset", ["register"]),
            (conflict, "CONFLICT", None, ["register", "alternate"]),
            (after, "MATCH", "asset", ["register"]),
        ):
            with self.subTest(status=status, known_at=lookup["knownAt"]):
                self.assertEqual(lookup["access"], "ALLOWED")
                self.assertCountEqual(self.claim_ids_as_of(lookup), claim_ids)
                self.assertEqual(lookup["expected"], {"status": status, "target": target, "claimIds": claim_ids})
        claims = [self.claims[claim_id] for claim_id in conflict["expected"]["claimIds"]]
        assets = [self.entities[claim["object"]] for claim in claims]
        self.assertEqual(assets[0]["nativeId"], assets[1]["nativeId"])
        self.assertNotEqual(assets[0]["provider"], assets[1]["provider"])
        self.assertNotEqual(claims[0]["source"]["provider"], claims[1]["source"]["provider"])
        self.assertTrue(all(claim["source"]["originalRef"] for claim in claims))

    def test_denied_lookup_does_not_reveal_whether_a_claim_exists(self):
        no_match = {"status": "NO_MATCH_IN_KNOWN_EVIDENCE", "target": None, "claimIds": []}
        denied = {"status": "AUTHORIZATION_RESTRICTED", "target": None, "claimIds": []}
        registered = self.entities[self.lookups["conflict"]["subject"]]
        unregistered = self.entities[self.lookups["unregistered"]["subject"]]
        self.assertEqual(registered["nativeId"], unregistered["nativeId"])
        self.assertNotEqual(registered["provider"], unregistered["provider"])
        for name in ("unregistered", "owner-not-yet-known"):
            with self.subTest(lookup=name):
                lookup = self.lookups[name]
                self.assertEqual(lookup["access"], "ALLOWED")
                self.assertEqual(self.claim_ids_as_of(lookup), [])
                self.assertEqual(lookup["expected"], no_match)
        for name, claim_ids in (
            ("asset-query-denied", ["register", "alternate"]),
            ("unregistered-query-denied", []),
            ("owner-query-denied", ["second-assignment"]),
        ):
            with self.subTest(lookup=name):
                lookup = self.lookups[name]
                self.assertEqual(lookup["access"], "DENIED")
                self.assertCountEqual(self.claim_ids_as_of(lookup), claim_ids)
                self.assertEqual(lookup["expected"], denied)

    def test_failed_refresh_and_late_deletion_have_different_results(self):
        delayed = self.lookups["refresh-delayed"]
        deleted = self.lookups["deletion-confirmed"]
        refresh = self.fixture["refresh"]
        deletion = refresh["deletion"]
        self.assertEqual(delayed["validAt"], deleted["validAt"])
        self.assertEqual(refresh["failure"], "SOURCE_UNAVAILABLE")
        self.assertLess(utc(refresh["lastConfirmedAt"]), utc(deletion["effectiveAt"]))
        self.assertLessEqual(utc(deletion["effectiveAt"]), utc(deleted["validAt"]))
        self.assertLessEqual(utc(refresh["failedAttemptAt"]), utc(delayed["knownAt"]))
        self.assertLess(utc(delayed["knownAt"]), utc(deletion["knownAt"]))
        self.assertLessEqual(utc(deletion["knownAt"]), utc(deleted["knownAt"]))
        self.assertTrue(deletion["source"]["originalRef"])
        self.assertEqual(self.claims["register"]["object"], refresh["asset"])
        self.assertEqual(deletion["source"]["provider"], self.entities[refresh["asset"]]["provider"])
        for lookup, status, details in (
            (delayed, "STALE_CURRENT_UNKNOWN", {"reason": refresh["failure"]}),
            (deleted, "DELETED", {"deletionEvidence": deletion}),
        ):
            with self.subTest(status=status):
                self.assertEqual(lookup["access"], "ALLOWED")
                self.assertEqual(self.claim_ids_as_of(lookup), ["register"])
                last_check = {**lookup, "validAt": refresh["lastConfirmedAt"], "knownAt": refresh["lastConfirmedAt"]}
                last_owner = {**last_check, "subject": refresh["asset"], "relation": "ASSET_OWNER"}
                self.assertEqual(lookup["expected"], {
                    "status": status, "target": None, "claimIds": [],
                    "lastConfirmedAt": refresh["lastConfirmedAt"],
                    "historicalClaimIds": self.claim_ids_as_of(last_check) + self.claim_ids_as_of(last_owner),
                    **details,
                })

    def test_replacement_retains_identity_provenance_history_and_scope_or_stays_unsupported(self):
        replacement = self.fixture["replacement"]
        original = replacement["original"]
        crosswalk = replacement["assetCrosswalk"]
        self.assertEqual(crosswalk["canonicalAsset"], original["asset"])
        self.assertTrue(crosswalk["source"]["originalRef"])
        self.assertNotEqual(crosswalk["replacementId"], self.entities[original["asset"]])
        claims = [self.claims[claim_id] for claim_id in original["ownershipClaimIds"]]
        for claim in claims:
            self.assertEqual(claim["subject"], original["asset"])
            self.assertEqual(claim["relation"], "ASSET_OWNER")
        history = [
            {
                "team": claim["object"], "window": [claim["validFrom"], claim["validTo"]],
                "learnedAt": claim["knownAt"], "origin": claim["source"],
            }
            for claim in claims
        ]
        self.assertEqual(len({row["team"] for row in history}), 2)
        self.assertEqual(history[0]["window"][1], history[1]["window"][0])
        cases = replacement["cases"]
        preserved = cases["fully-representable"]
        self.assertEqual(preserved["replacementId"], crosswalk["replacementId"])
        self.assertEqual(replacement["replacementHistories"][preserved["history"]], history)
        self.assertEqual(replacement["roleCrosswalk"][preserved["readerRole"]], original["readScopes"])
        self.assertEqual(preserved["expected"], {
            "status": "PRESERVED", "canonicalAsset": original["asset"],
            "ownershipClaimIds": original["ownershipClaimIds"], "readScopes": original["readScopes"], "reasons": [],
        })

        no_asset = cases["equal-local-id-without-crosswalk"]
        self.assertEqual(no_asset["replacementId"]["nativeId"], self.entities[original["asset"]]["nativeId"])
        self.assertNotEqual(no_asset["replacementId"]["provider"], self.entities[original["asset"]]["provider"])
        self.assertNotEqual(no_asset["replacementId"], crosswalk["replacementId"])
        self.assertEqual(no_asset["history"], preserved["history"])
        self.assertEqual(no_asset["readerRole"], preserved["readerRole"])
        lossy = cases["history-loss"]
        self.assertEqual(lossy["replacementId"], preserved["replacementId"])
        self.assertEqual(lossy["readerRole"], preserved["readerRole"])
        self.assertEqual(replacement["replacementHistories"][lossy["history"]], [{"team": history[-1]["team"]}])
        unmapped = cases["permission-unmapped"]
        self.assertEqual(unmapped["replacementId"], preserved["replacementId"])
        self.assertEqual(unmapped["history"], preserved["history"])
        self.assertNotIn(unmapped["readerRole"], replacement["roleCrosswalk"])
        expanded = cases["permission-expanded"]
        self.assertEqual(expanded["replacementId"], preserved["replacementId"])
        self.assertEqual(expanded["history"], preserved["history"])
        self.assertGreater(set(replacement["roleCrosswalk"][expanded["readerRole"]]), set(original["readScopes"]))
        for case, asset, reasons in (
            (no_asset, None, ["ASSET_IDENTITY_UNMAPPED"]),
            (lossy, original["asset"], [
                "ORIGINAL_REFERENCE_UNAVAILABLE", "VALID_TIME_UNAVAILABLE", "RELATIONSHIP_HISTORY_UNAVAILABLE",
            ]),
            (unmapped, None, ["READ_SCOPE_UNMAPPED"]),
            (expanded, None, ["READ_SCOPE_EXPANDED"]),
        ):
            with self.subTest(reasons=reasons):
                self.assertEqual(case["expected"], {
                    "status": "UNSUPPORTED", "canonicalAsset": asset,
                    "ownershipClaimIds": [], "readScopes": [], "reasons": reasons,
                })


if __name__ == "__main__":
    unittest.main()
