"""Regression coverage for the public declaration lookup in #350."""

from itertools import permutations
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from jjamtong.tools.method_evidence.declaration_lookup import lookup_declaration


KEY = ("orders", "example.Stock", "load", "(I)V")
SOURCE = "source/java/example/Stock.java"


def declaration(key: tuple[str, ...] = KEY, source: object = SOURCE, line: object = 14):
    return dict(zip(("module", "class", "name", "descriptor"), key), source=source, line=line)


class DeclarationLookupTest(unittest.TestCase):
    def test_only_the_full_key_matches(self):
        alternatives = [
            declaration(("archive", *KEY[1:]), source="/elsewhere/Stock.java"),
            declaration((KEY[0], "example.OldStock", *KEY[2:]), line=None),
            declaration((*KEY[:2], "save", KEY[3]), line=3),
            declaration((*KEY[:3], "(Ljava/lang/String;)V"), line=4),
            declaration((*KEY[:3], "(I)I"), line=5),
            declaration((*KEY[:3], KEY[3] + " "), line=6),
        ]
        self.assertEqual(lookup_declaration(alternatives, KEY),
                         {"status": "NOT_INDEXED", "reason": "DECLARATION_NOT_INDEXED"})
        self.assertEqual(lookup_declaration([*alternatives, declaration()], list(KEY)),
                         {"status": "MATCHED", "source": SOURCE, "line": 14})

    def test_relocated_declaration_in_a_separately_selected_analysis(self):
        generated = "generated sources/nested/재고/Stock$Inner.java"
        older = [declaration(line=None)]
        newer = [declaration(source=generated, line=1)]
        self.assertEqual(lookup_declaration(older, KEY),
                         {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"})
        self.assertEqual(lookup_declaration(newer, KEY),
                         {"status": "MATCHED", "source": generated, "line": 1})

    def test_agreement_and_conflicts_are_order_independent(self):
        row = declaration()
        self.assertEqual(lookup_declaration([row, row.copy()], KEY),
                         {"status": "MATCHED", "source": SOURCE, "line": 14})
        for other in (declaration(line=15), declaration(source="different/Stock.java")):
            for rows in ([row, other], [other, row]):
                with self.subTest(rows=rows):
                    self.assertEqual(lookup_declaration(rows, KEY), {
                        "status": "AMBIGUOUS", "reason": "CONFLICTING_DECLARATION_LOCATIONS",
                    })

    def test_conflicts_follow_the_full_key_despite_unusable_location_fields(self):
        ambiguous = {"status": "AMBIGUOUS", "reason": "CONFLICTING_DECLARATION_LOCATIONS"}
        partial = {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"}
        invalid = {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_LOCATION"}
        layouts = (
            (KEY, SOURCE, "other/Stock.java"),
            (("billing:ledger", "sample.tax.Rate$Entry", "quote", "(J)I"),
             "generated sources/세율/Rate.java", "Rate.java"),
        )
        for key, source, moved in layouts:
            complete = declaration(key, source=source)
            matched = {"status": "MATCHED", "source": source, "line": 14}
            for bad_path, bad_line, unresolved in ((None, None, partial), ("../Other.java", "14", invalid)):
                same_path = declaration(key, source=source, line=bad_line)
                same_line = declaration(key, source=bad_path)
                moved_path = declaration(key, source=moved, line=bad_line)
                moved_line = declaration(key, source=bad_path, line=15)
                cases = (
                    (complete, moved_path, ambiguous),
                    (complete, moved_line, ambiguous),
                    (same_path, moved_path, ambiguous),
                    (same_line, moved_line, ambiguous),
                    (complete, same_path, unresolved),
                    (complete, same_line, unresolved),
                    (same_path, same_line, unresolved),
                    (complete, dict(moved_path, module="archive"), matched),
                    (complete, dict(moved_line, descriptor="(Z)V"), matched),
                )
                for first, second, expected in cases:
                    for rows in ([first, second], [second, first]):
                        with self.subTest(key=key, rows=rows):
                            self.assertEqual(lookup_declaration(rows, key), expected)

    def test_invalid_identity_cannot_hide_or_supply_a_known_conflict(self):
        complete = declaration()
        malformed = declaration((*KEY[:3], KEY[3] + "\n"), source="unattributed/Stock.java", line=99)
        ambiguous = {"status": "AMBIGUOUS", "reason": "CONFLICTING_DECLARATION_LOCATIONS"}
        unknown = {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_IDENTITY"}
        for other, expected in (
            (declaration(source="other/Stock.java", line="14"), ambiguous),
            (declaration(source="../Other.java", line=15), ambiguous),
            (declaration(source="other/Stock.java"), ambiguous),
            (declaration(), unknown),
            (declaration(line=None), unknown),
            (declaration(source="../Other.java"), unknown),
        ):
            for rows in permutations((complete, other, malformed)):
                with self.subTest(rows=rows):
                    self.assertEqual(lookup_declaration(list(rows), KEY), expected)

    def test_invalid_locations_cannot_be_used_or_hidden_by_a_valid_row(self):
        invalid = {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_LOCATION"}
        for source in ("/Stock.java", "src/../Stock.java", "../Stock.java", "C:/src/Stock.java",
                       "C:Stock.java", r"\src\Stock.java", r"\\server\share\Stock.java",
                       r"src\..\Stock.java", "src//Stock.java", "./Stock.java", "",
                       "src/Stock.java\0", "src/Stock.java\n", [SOURCE],
                       "class Stock { void load() {} }/Stock.java", "generated/Stock.txt"):
            malformed = declaration(source=source)
            complete = declaration()
            for rows in ([malformed], [complete, malformed], [malformed, complete]):
                with self.subTest(rows=rows):
                    self.assertEqual(lookup_declaration(rows, KEY), invalid)
        for line in (True, "14", 14.0, -2):
            with self.subTest(line=line):
                self.assertEqual(lookup_declaration([declaration(line=line)], KEY), invalid)

    def test_incomplete_matching_rows_cannot_be_filled_in_from_other_rows(self):
        for row in (declaration(source=None), declaration(line=None), declaration(line=0),
                    declaration(line=-1), {"module": KEY[0], "class": KEY[1],
                                           "name": KEY[2], "descriptor": KEY[3]}):
            for rows in ([row], [declaration(), row], [row, declaration()]):
                with self.subTest(rows=rows):
                    self.assertEqual(lookup_declaration(rows, KEY),
                                     {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"})

    def test_absent_unsupported_and_unidentifiable_inputs(self):
        self.assertEqual(lookup_declaration(None, KEY),
                         {"status": "MISSING", "reason": "DECLARATIONS_NOT_PROVIDED"})
        self.assertEqual(lookup_declaration([], KEY),
                         {"status": "NOT_INDEXED", "reason": "DECLARATION_NOT_INDEXED"})
        for value in ({"methods": [declaration()]}, "not a declaration list", (declaration(),)):
            with self.subTest(value=value):
                self.assertEqual(lookup_declaration(value, KEY),
                                 {"status": "UNSUPPORTED", "reason": "EXPECTED_DECLARATION_LIST"})
        for invalid in (None, {}, {"module": KEY[0]}, declaration((*KEY[:3], " "))):
            with self.subTest(invalid=invalid):
                self.assertEqual(lookup_declaration([declaration(), invalid], KEY),
                                 {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_IDENTITY"})
        for key in (None, KEY[:3], (*KEY[:3], 14), (*KEY[:3], ""), declaration()):
            with self.subTest(key=key):
                self.assertEqual(lookup_declaration([declaration()], key),
                                 {"status": "UNSUPPORTED", "reason": "INVALID_METHOD_KEY"})

    def test_query_and_declaration_keys_follow_index_text_rules(self):
        for field, value in enumerate(KEY):
            for suffix in ("\n", "\r", "\0", "x" * 4096):
                malformed = (*KEY[:field], value + suffix, *KEY[field + 1:])
                with self.subTest(field=field, suffix_length=len(suffix), first_character=suffix[0]):
                    self.assertEqual(lookup_declaration([declaration(malformed)], malformed),
                                     {"status": "UNSUPPORTED", "reason": "INVALID_METHOD_KEY"})
                    self.assertEqual(lookup_declaration([declaration(malformed)], KEY),
                                     {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_IDENTITY"})

    def test_only_declaration_metadata_is_consulted_in_memory(self):
        row = dict(declaration(), exceptionLine=61, callSite={"source": "Caller.java", "line": 80})
        with patch("builtins.open", side_effect=AssertionError("unexpected file read")), \
             patch.object(Path, "open", side_effect=AssertionError("unexpected file read")), \
             patch("os.open", side_effect=AssertionError("unexpected file read")):
            self.assertEqual(lookup_declaration([row], KEY),
                             {"status": "MATCHED", "source": SOURCE, "line": 14})
            del row["source"], row["line"]
            self.assertEqual(lookup_declaration([row], KEY),
                             {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"})


@unittest.skipUnless("FLOW_PROOF_INPUT" in os.environ, "prior evidence was not supplied")
class PrivateEvidenceTest(unittest.TestCase):
    def test_prior_evidence_does_not_claim_a_declaration(self):
        limit = 10 * 1024 * 1024
        try:
            with Path(os.environ["FLOW_PROOF_INPUT"]).open("rb") as stream:
                payload = stream.read(limit + 1)
            self.assertLessEqual(len(payload), limit, "prior evidence exceeded the read limit")
            container = json.loads(payload)
        except (OSError, ValueError):
            self.fail("Prior evidence could not be read as JSON.")

        # The pinned envelope and its join describe observation evidence.
        expected = {"status": "UNSUPPORTED", "reason": "EXPECTED_DECLARATION_LIST"}
        prior = lookup_declaration(container, KEY)
        self.assertTrue(prior == expected, "prior envelope must be unsupported")
        self.assertTrue(isinstance(container, dict), "prior envelope must be an object")
        evidence = container.get("evidence")
        self.assertTrue(isinstance(evidence, dict) and "join" in evidence, "prior join is absent")
        joined = lookup_declaration(evidence["join"], KEY)
        self.assertTrue(joined == expected, "prior join must be unsupported")

        synthetic = lookup_declaration([declaration()], KEY)
        self.assertEqual(synthetic, {"status": "MATCHED", "source": SOURCE, "line": 14})
        proof = {"prior": prior, "joined": joined, "synthetic": {"status": synthetic["status"]}}
        print("FLOW_PROOF " + json.dumps(proof, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
