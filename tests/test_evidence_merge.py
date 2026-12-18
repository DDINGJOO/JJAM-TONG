"""#14. Merge a projection of already authorized synthetic evidence."""
import unittest


def merge(rows):
    groups = {}
    missing = 0
    for row in rows:
        key = tuple(row.get(field) for field in ("source", "originalRef", "version"))
        if not all(isinstance(part, str) and part.strip() for part in key):
            missing += 1
            continue
        groups.setdefault(key, set()).add(row["deployment"])

    visible = []
    conflicts = []
    for key, deployments in sorted(groups.items()):
        if len(deployments) == 1:
            visible.append((*key, next(iter(deployments))))
        else:
            conflicts.append(key)
    return visible, conflicts, missing


class EvidenceMergeTest(unittest.TestCase):
    def test_each_identity_component_separates_records(self):
        row = dict(source="east", originalRef="7", version="1", deployment="blue")
        rows = [row, dict(row, source="west"), dict(row, originalRef="8"),
                dict(row, version="2", deployment="green"), row.copy()]
        expected = ([("east", "7", "1", "blue"), ("east", "7", "2", "green"),
                     ("east", "8", "1", "blue"), ("west", "7", "1", "blue")], [], 0)
        self.assertEqual(merge(rows), expected)
        self.assertEqual(merge(rows[::-1]), expected)

    def test_retransmission_does_not_resolve_conflict(self):
        row = dict(source="audit", originalRef="a/b", version="4", deployment="blue")
        rows = [row, dict(row, deployment="green"), row.copy(), dict(row, source="trace")]
        expected = ([("trace", "a/b", "4", "blue")], [("audit", "a/b", "4")], 0)
        self.assertEqual(merge(rows), expected)
        self.assertEqual(merge(rows[::-1]), expected)

    def test_missing_identity_is_reported_separately(self):
        row = dict(source="feed", originalRef="9", version="3", deployment="red")
        rows = [dict(originalRef="9", version="3", deployment="red"),
                dict(row, originalRef=" "), dict(row, version=None), row]
        self.assertEqual(merge(rows), ([("feed", "9", "3", "red")], [], 3))
