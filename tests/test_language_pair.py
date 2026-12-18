"""Synthetic support lookup for #5, BDD-REL-004."""
import unittest
from typing import NamedTuple, Optional


class Profile(NamedTuple):
    service: str
    language: str
    runtime: Optional[str]
    analyzer: str
    instrumenter: str
    config: str


SUPPORT = {
    Profile("orchard", "Leaf", "v1", "scan@1", "trace@2", "cfg@3"):
        ("supported", "unsupported"),
    Profile("orchard", "Leaf", "v2", "scan@1", "trace@2", "cfg@3"):
        ("partial", "supported"),
}


def lookup(profile):
    static, instrumentation = SUPPORT.get(profile, ("unknown", "unknown"))
    return profile, static, instrumentation


class LanguagePairTest(unittest.TestCase):
    base = Profile("orchard", "Leaf", "v1", "scan@1", "trace@2", "cfg@3")

    def test_only_runtime_changes(self):
        updated = self.base._replace(runtime="v2")
        self.assertEqual(lookup(self.base), (self.base, "supported", "unsupported"))
        self.assertEqual(lookup(updated), (updated, "partial", "supported"))

    def test_unregistered_runtime(self):
        request = self.base._replace(runtime="v3")
        self.assertEqual(lookup(request), (request, "unknown", "unknown"))

    def test_missing_runtime(self):
        request = self.base._replace(runtime=None)
        self.assertEqual(lookup(request), (request, "unknown", "unknown"))
