"""Synthetic BDD-UPD-004 example for one fixed analysis input."""

import unittest
from dataclasses import dataclass


INPUT = ("build-1", "artifact-1", "analyzer-1", "schema-1", "config-1")
REQUIRED = ("core", "port")
COMPLETE = {"core": True, "port": True}
EDGE = ("core.open", "port.read")


@dataclass
class Report:
    source: tuple  # provider, run number, collection time
    modules: dict
    edges: frozenset = frozenset()
    analysis: tuple = INPUT


def compare(left, right):
    sources = (left.source, right.source)
    if left.analysis != right.analysis:
        return "unknown", sources, "different input"
    gaps = {
        (report.source[0], module)
        for report in (left, right)
        for module in REQUIRED
        if report.modules.get(module) is not True
    }
    if gaps:
        return "unknown", sources, gaps
    delta = left.edges ^ right.edges
    return "different" if delta else "equal", sources, delta


class EdgeParity(unittest.TestCase):
    def test_complete_empty_preserves_both_sources(self):
        left = Report(("a", 7, 10), COMPLETE)
        right = Report(("b", 7, 12), COMPLETE)
        self.assertEqual(compare(left, right),
                         ("equal", (("a", 7, 10), ("b", 7, 12)), set()))

    def test_one_sided_and_reversed_calls(self):
        left = Report(("a", 7, 10), COMPLETE, frozenset({EDGE}))
        right = Report(("b", 7, 12), COMPLETE)
        sources = (left.source, right.source)
        self.assertEqual(compare(left, right), ("different", sources, {EDGE}))
        reverse = ("port.read", "core.open")
        right.edges = frozenset({reverse})
        self.assertEqual(compare(left, right), ("different", sources, {EDGE, reverse}))

    def test_missing_or_partial_module_prevents_empty_match(self):
        left = Report(("a", 7, 10), COMPLETE)
        right = Report(("b", 7, 12), {"core": True})
        sources = (left.source, right.source)
        self.assertEqual(compare(left, right), ("unknown", sources, {("b", "port")}))
        right.modules = COMPLETE
        left.modules = {"core": False, "port": True}
        self.assertEqual(compare(left, right), ("unknown", sources, {("a", "core")}))
