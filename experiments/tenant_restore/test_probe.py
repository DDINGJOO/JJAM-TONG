import unittest

from .probe import check_catalog


FIRST = ("north", "run-a", "a" * 64)
SECOND = ("north", "run-b", "b" * 64)


def catalog(*rows):
    return 200, {
        "hasMore": False,
        "snapshots": [
            {"ref": {"tenant": tenant, "run_id": run, "index_sha256": digest}}
            for tenant, run, digest in rows
        ],
    }


class CatalogTests(unittest.TestCase):
    def test_visible_order_and_empty_result(self):
        check_catalog(catalog(SECOND, FIRST), [FIRST, SECOND])
        check_catalog(catalog(), [])

    def test_scope_and_identity_must_match_even_at_same_count(self):
        for replacement in [
            ("south", FIRST[1], FIRST[2]),
            (FIRST[0], "run-c", FIRST[2]),
            (FIRST[0], FIRST[1], SECOND[2]),
            SECOND,
        ]:
            with self.subTest(replacement=replacement), self.assertRaises(AssertionError):
                check_catalog(catalog(replacement, SECOND), [FIRST, SECOND])

    def test_missing_extra_and_partial_data(self):
        _, body = catalog(FIRST, SECOND)
        for response in [
            catalog(FIRST),
            catalog(FIRST, SECOND, FIRST),
            (200, dict(body, hasMore=True)),
            (200, {"snapshots": body["snapshots"]}),
            (503, body),
        ]:
            with self.subTest(response=response), self.assertRaises(AssertionError):
                check_catalog(response, [FIRST, SECOND])

    def test_revocation_requires_explicit_denial_without_evidence(self):
        denied = {"error": "ACCESS_DENIED"}
        check_catalog((403, denied), None)
        check_catalog((403, dict(denied, message="Denied")), None)
        for response in [
            catalog(),
            catalog(FIRST),
            (503, denied),
            (403, {"error": "HISTORY_NOT_COLLECTED"}),
            (403, dict(denied, snapshots=catalog(FIRST)[1]["snapshots"])),
            (403, dict(denied, methods=["example"])),
        ]:
            with self.subTest(response=response), self.assertRaises(AssertionError):
                check_catalog(response, None)
        with self.assertRaises(AssertionError):
            check_catalog((403, denied), [])
