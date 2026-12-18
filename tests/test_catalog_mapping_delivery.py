"""#32. Replay one exclusive deployment link per scoped resource and source."""
import unittest
from itertools import permutations
from typing import NamedTuple


class Report(NamedTuple):
    resource: tuple
    source: str
    checked: int
    received: int
    result: str
    deployment: str = ""


def observe(reports, resource, sources, until, resources, links):
    """Read one resource. Link grants cover its whole history for one source."""
    evidence = {}
    status = "partial"
    if resource in resources:
        for source in sorted(sources):
            if (resource, source) not in links:
                continue
            checks = {(r.checked, r.result, r.deployment) for r in reports
                      if r.resource == resource and r.source == source and r.received <= until}
            facts = sorted(c for c in checks if (c[1] == "observed" and c[2])
                           or (c[1] == "deleted" and not c[2]))
            gaps = sorted(checks.difference(facts))
            last = [c for c in facts if c[0] == facts[-1][0]]
            evidence[source] = (last, gaps)
        outcomes = {fact[1:] for last, _ in evidence.values() for fact in last}
        if len(outcomes) > 1:
            status = "conflict"
        elif (outcomes and evidence.keys() == sources
              and all(last and (not gaps or gaps[-1][0] < last[0][0])
                      for last, gaps in evidence.values())):
            status = next(iter(outcomes))[0]
    return status, {resource: evidence} if evidence else {}


POD = ("east", "pod", "7")
OTHER = ("west", "pod", "7")
SOURCES = {"inventory", "probe"}
LINKS = {(POD, s) for s in SOURCES}
OLD = (1, "observed", "blue")
MOVE = (4, "observed", "green")
GAP = (3, "disconnected", "")
DELETE = (6, "deleted", "")


class DeliveryTest(unittest.TestCase):
    reports = [
        Report(POD, "inventory", 1, 1, "observed", "blue"),
        Report(POD, "probe", 1, 2, "observed", "blue"),
        Report(POD, "probe", 3, 3, "disconnected"),
        Report(POD, "inventory", 4, 4, "observed", "green"),
        Report(POD, "probe", 4, 5, "observed", "green"),
        Report(POD, "inventory", 6, 6, "deleted"),
        Report(POD, "probe", 6, 7, "deleted"),
        Report(POD, "probe", 2, 8, "observed", "blue"),
        Report(POD, "inventory", 3, 9, "observed", "blue"),
        Report(OTHER, "probe", 9, 9, "observed", "blue"),
    ]

    def test_move_loss_recovery_and_explicit_deletion(self):
        old, moved, gone = ([OLD], []), ([MOVE], []), ([DELETE], [])
        for tick, status, inventory, probe in [
            (1, "partial", old, ([], [])),
            (2, "observed", old, old),
            (3, "partial", old, ([OLD], [GAP])),
            (4, "conflict", moved, ([OLD], [GAP])),
            (5, "observed", moved, ([MOVE], [GAP])),
            (6, "conflict", gone, ([MOVE], [GAP])),
            (7, "deleted", gone, ([DELETE], [GAP])),
            (9, "deleted", gone, ([DELETE], [GAP])),
        ]:
            for rows in (self.reports, self.reports[::-1], self.reports * 2):
                self.assertEqual(observe(rows, POD, SOURCES, tick, {POD}, LINKS),
                                 (status, {POD: {"inventory": inventory, "probe": probe}}))

    def test_equal_check_times_keep_both_claims(self):
        rows = [self.reports[3], self.reports[4],
                Report(POD, "probe", 4, 6, "deleted")]
        for order in permutations(rows):
            self.assertEqual(observe(order, POD, SOURCES, 6, {POD}, LINKS),
                             ("conflict", {POD: {"inventory": ([MOVE], []),
                                                 "probe": ([(4, "deleted", ""), MOVE], [])}}))

    def test_late_gap_cannot_erase_recovery_or_prove_deletion(self):
        for result in ("permission-denied", "missing-tag", "unknown", "observed"):
            for at in (3, 4, 5):
                rows = self.reports[3:5] + [Report(POD, "probe", at, 7, result)]
                self.assertEqual(observe(rows, POD, SOURCES, 7, {POD}, LINKS),
                                 ("observed" if at < 4 else "partial",
                                  {POD: {"inventory": ([MOVE], []),
                                         "probe": ([MOVE], [(at, result, "")])}}))

    def test_restricted_history_does_not_disclose_conflict_or_gaps(self):
        for allowed, links in [(set(), LINKS), ({OTHER}, LINKS), ({POD}, set())]:
            self.assertEqual(observe(self.reports, POD, SOURCES, 4, allowed, links),
                             ("partial", {}))
        self.assertEqual(observe(self.reports, POD, SOURCES, 4, {POD}, {(POD, "inventory")}),
                         ("partial", {POD: {"inventory": ([MOVE], [])}}))
