"""Synthetic catalog history for #31. All records are visible to the reader."""

import unittest
from typing import NamedTuple, Optional


class Identity(NamedTuple):
    source: str
    environment: str
    uid: Optional[str]


class Resource(NamedTuple):
    identity: Identity
    name: str
    created: int


class Deletion(NamedTuple):
    target: Identity
    name: str
    effective: int
    received: int


def history(resources, links, notices, valid_at, known_at):
    """Creations and links are recorded immediately in this example."""
    deleted = {
        notice.target for notice in notices
        if notice.target.uid and notice.received <= known_at
        and notice.effective <= valid_at
    }
    return {
        resource: links.get(resource.identity)
        for resource in resources
        if resource.created <= min(valid_at, known_at)
        and resource.identity not in deleted
    }


class ResourceReuseTest(unittest.TestCase):
    def setUp(self):
        self.old = Resource(Identity("inventory", "east", "r1"), "inbox", 2)
        self.new = Resource(Identity("inventory", "east", "r2"), "inbox", 6)
        self.resources = (self.old, self.new)
        self.links = {self.old.identity: "orders"}
        self.late = Deletion(self.old.identity, "inbox", 5, 9)

    def test_deletion_gap_and_recreation_boundaries(self):
        def at(t):
            return history(self.resources, self.links, (self.late,), t, 9)

        self.assertEqual(at(4), {self.old: "orders"})
        self.assertEqual(at(5), {})
        self.assertEqual(at(6), {self.new: None})
        self.assertEqual(at(7), {self.new: None})

    def test_late_and_duplicate_deletions_preserve_new_link(self):
        links = {**self.links, self.new.identity: "reports"}
        notices = (self.late, self.late._replace(received=10))
        self.assertEqual(history(self.resources, links, notices, 7, 8),
                         {self.old: "orders", self.new: "reports"})
        self.assertEqual(history(self.resources, links, notices, 7, 9),
                         {self.new: "reports"})
        self.assertEqual(history(self.resources, links, notices, 7, 10),
                         {self.new: "reports"})

    def test_unmatched_notices_leave_both_records_intact(self):
        key = self.new.identity
        notices = (
            Deletion(key._replace(uid=None), "inbox", 7, 8),
            Deletion(key._replace(environment="west"), "inbox", 7, 8),
            Deletion(key._replace(source="mirror"), "inbox", 7, 8),
        )
        self.assertEqual(history(self.resources, self.links, notices, 7, 8),
                         {self.old: "orders", self.new: None})

    def test_name_change_does_not_block_an_identified_deletion(self):
        notice = self.late._replace(name="former-inbox")
        self.assertEqual(history(self.resources, self.links, (notice,), 7, 9),
                         {self.new: None})
