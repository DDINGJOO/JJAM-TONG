"""Compare synthetic observations against a separately authored relationship oracle."""
import json
import unittest
from pathlib import Path


FIXTURE = Path(__file__).resolve().parents[1] / "specs/examples/relationship-fixtures-v1.json"


def relations(data):
    methods = data["methods"]
    identities = [tuple(value) for value in methods.values()]
    if len(identities) != len(set(identities)):
        raise ValueError("merged declarations")
    for profile, *_ in identities:
        if data["profiles"][profile][3] == "unsupported":
            raise ValueError("unsupported declaration")

    for caller, kind, target in data["sites"]:
        if caller not in methods or (target is not None and target not in methods):
            raise ValueError("unknown declaration")
        if target is None:
            yield "unresolved", caller, kind
        else:
            yield "candidate", caller, kind, target

    for run, events in data["runs"].items():
        seen = {}
        for event, method, kind, ref in events:
            if event in seen or data["profiles"][methods[method][0]][5] == "unsupported":
                raise ValueError("duplicate or unsupported event")
            if kind in ("parent", "link"):
                yield run, kind, ref, seen[ref], event, method
            elif kind in (None, "unknown") and ref is None:
                yield run, kind or "root", event, method
            else:
                raise ValueError("invalid reference")
            seen[event] = method
    for run, method, reason in data["gaps"]:
        yield run, "unobserved", method, reason


EXPECTED = [
    ("candidate", "entry", "private", "check"),
    ("candidate", "entry", "branch", "ok"),
    ("candidate", "entry", "branch", "no"),
    ("candidate", "ok", "direct", "ok"),
    ("candidate", "entry", "submit", "job"),
    ("candidate", "pay", "direct", "fee"),
    ("unresolved", "entry", "reflection"),
    ("unresolved", "entry", "proxy"),
    ("normal", "root", 1, "entry"),
    ("normal", "parent", 1, "entry", 2, "check"),
    ("normal", "parent", 1, "entry", 3, "ok"),
    ("normal", "parent", 3, "ok", 4, "ok"),
    ("normal", "parent", 4, "ok", 5, "ok"),
    ("normal", "parent", 1, "entry", 6, "hook"),
    ("normal", "link", 1, "entry", 7, "job"),
    ("lost-context", "root", 1, "entry"),
    ("lost-context", "unknown", 2, "job"),
    ("sampled", "root", 1, "entry"),
    ("sampled", "unobserved", "check", "sampling"),
    ("sampled", "unobserved", "ok", "excluded"),
    ("sampled", "unobserved", "job", "loss"),
]


class RelationshipFixtures(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def test_expected_relationships(self):
        self.assertCountEqual(relations(self.data), EXPECTED)

    def test_declarations(self):
        order = ["shop", "orders", "com.example.shop.OrderService"]
        self.assertEqual(self.data["methods"], {
            "entry": order + ["place", "(Ljava/lang/String;I)V"],
            "short": order + ["place", "(Ljava/lang/String;)V"],
            "other": ["shop", "legacy", order[2], "place", "(Ljava/lang/String;I)V"],
            "check": order + ["validate", "()V"],
            "ok": order + ["reserve", "()V"],
            "no": order + ["reject", "()V"],
            "hook": ["shop", "ext", "com.example.shop.Plugin", "apply", "()V"],
            "job": ["shop", "queue", "com.example.shop.Work", "run", "()V"],
            "pay": ["billing", "invoice", "pay"],
            "fee": ["billing", "rates", "fee"],
        })

    def test_overload_and_module_are_distinct(self):
        for wrong in ("short", "other"):
            self.data["runs"]["normal"][0][1] = wrong
            with self.assertRaises(AssertionError):
                self.assertCountEqual(relations(self.data), EXPECTED)

    def test_false_evidence_fails_comparison(self):
        runs = self.data["runs"]
        for run, index, replacement in [
            ("normal", 1, [2, "no", "parent", 1]),
            ("normal", 4, [5, "ok", "parent", 3]),
            ("normal", 6, [7, "job", "parent", 1]),
            ("lost-context", 1, [2, "job", "parent", 1]),
        ]:
            with self.subTest(replacement=replacement, run=run):
                original = runs[run][index]
                runs[run][index] = replacement
                with self.assertRaises(AssertionError):
                    self.assertCountEqual(relations(self.data), EXPECTED)
                runs[run][index] = original

    def test_unknowns_cannot_be_promoted(self):
        for site in self.data["sites"]:
            if site[2] is None:
                site[2] = "hook"
                with self.assertRaises(AssertionError):
                    self.assertCountEqual(relations(self.data), EXPECTED)
                site[2] = None
        self.data["gaps"][0][2] = "not-executed"
        with self.assertRaises(AssertionError):
            self.assertCountEqual(relations(self.data), EXPECTED)

    def test_support_is_explicit(self):
        self.assertEqual(self.data["schema"], "relationship-fixtures-v1")
        self.assertEqual(self.data["source"], {
            "repository": "synthetic/shop", "revision": "r1",
            "build": "b1", "configuration": "include-shop-v1",
        })
        self.assertEqual(self.data["profiles"], {
            "shop": ["Java", "JDK 21", "mock-static@1", "partial", "mock-trace@2", "partial"],
            "billing": ["Python", "CPython 3.12", "mock-ast@1", "supported", None, "unsupported"],
            "archive": ["Lua", "Lua 5.4", None, "unsupported", None, "unsupported"],
        })
        self.data["runs"]["extra"] = [[1, "pay", None, None]]
        with self.assertRaisesRegex(ValueError, "unsupported event"):
            list(relations(self.data))
