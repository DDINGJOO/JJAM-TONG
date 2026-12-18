"""#31: one explicit expiry per synthetic catalog link."""

import unittest
from typing import NamedTuple


class Link(NamedTuple):
    environment: str
    resource_id: str
    service: str
    deployment: str
    revision: str
    source: str
    valid_from: int
    collected_at: int


class Expiry(NamedTuple):
    target: Link
    valid_until: int
    collected_at: int


def active_links(links, expiry, valid_at, known_at, grants):
    visible = []
    for link in links:
        if (link.environment, link.resource_id) not in grants:
            continue
        if link.collected_at > known_at or link.valid_from > valid_at:
            continue
        if (expiry.target == link and expiry.collected_at <= known_at
                and expiry.valid_until <= valid_at):
            continue
        visible.append(link)
    return tuple(visible)


class SharedResourceExpiryTest(unittest.TestCase):
    def setUp(self):
        self.first = Link("east", "queue-7", "orders", "d1", "m2", "catalog", 2, 3)
        self.peer = self.first._replace(service="reports", deployment="d2")
        self.other = self.first._replace(environment="west")
        self.links = (self.first, self.peer, self.other)
        self.notice = Expiry(self.first, valid_until=6, collected_at=9)
        self.east = {("east", "queue-7")}

    def test_late_notice_changes_only_the_expired_link(self):
        self.assertEqual(active_links(self.links, self.notice, 6, 8, self.east),
                         (self.first, self.peer))
        self.assertEqual(active_links(self.links, self.notice, 6, 9, self.east),
                         (self.peer,))

    def test_history_preserves_original_evidence(self):
        self.assertEqual(active_links(self.links, self.notice, 5, 10, self.east),
                         (self.first, self.peer))
        self.assertEqual(active_links(self.links, self.notice, 2, 2, self.east), ())
        self.assertEqual(active_links(self.links, self.notice, 2, 3, self.east),
                         (self.first, self.peer))

    def test_same_resource_name_in_another_environment(self):
        both = self.east | {("west", "queue-7")}
        self.assertEqual(active_links(self.links, self.notice, 7, 10, both),
                         (self.peer, self.other))

    def test_current_permission_also_limits_history(self):
        self.assertEqual(active_links(self.links, self.notice, 5, 10, set()), ())
        self.assertEqual(active_links(self.links, self.notice, 5, 10,
                                      {("west", "queue-7")}), (self.other,))


if __name__ == "__main__":
    unittest.main()
