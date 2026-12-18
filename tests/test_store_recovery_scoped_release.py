from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_store import FlowStore


KEYS = [sha256(name.encode()).hexdigest() for name in ("fern", "oak", "ash", "pine")]
ROWS = [dict(traceSha256=key, spanCount=1, startUnixNano=str(i), endUnixNano=str(i+1))
        for i, key in enumerate(KEYS, 1)]


def _recover(root, partial=False):
    data = dict(status="partial" if partial else "matched", buildSha256="a"*64,
                sourceSha256="b"*64, logSha256="c"*64, traces=ROWS, matchedSpans=len(ROWS),
                mismatchedSpans=0, conflictingSpans=0, rejectedBatches=int(partial))
    source = root / "collection"
    source.write_bytes(json.dumps(dict(schema="jjamtong.flow.v1", stage="collect",
                                      previous=None, evidence=data)).encode())
    collection = sha256(source.read_bytes()).hexdigest()
    replica, restored = root / "replica", root / "restored"
    store = FlowStore(replica).save(source, collection)
    result = FlowStore(root / "missing").recover_primary(replica, restored, store, collection)
    if result != dict(status="recovered", storeSha256=store):
        raise AssertionError(result)
    pins = dict(storeSha256=store, collectionSha256=collection, buildSha256=data["buildSha256"])
    policy = dict(**pins, revision="r1", allowed=KEYS[:3], deleted=KEYS[1:2])
    return restored, pins, policy


def _read(path, pins, policy, **options):
    return FlowStore(path).release_recovery(**options, store_sha256=pins["storeSha256"],
                                            collection_sha256=pins["collectionSha256"],
                                            build_sha256=pins["buildSha256"], policy=policy)


def sample(previous_path):
    """The previous flow provides neither a trusted policy nor a recovery grant."""
    path = Path(previous_path)
    raw = path.read_bytes()
    previous = json.loads(raw)
    evidence = previous["evidence"]
    observed = FlowStore(path).release_recovery(
        sha256(raw).hexdigest(), previous.get("previous"), evidence.get("buildSha256"),
        requested_traces=evidence.get("requestedTraces"))
    with TemporaryDirectory(dir=".") as folder:
        restored, pins, policy = _recover(Path(folder))
        selected = _read(restored, pins, policy, current_revision="r1",
                         requested_traces=[KEYS[0], KEYS[1], KEYS[3]])
    return dict(snapshot="unsupported" if previous["stage"] != "store" else "unverified",
                currentPolicy="missing", observed=observed, synthetic=selected)


class ScopedReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path, self.pins, self.policy = _recover(self.root)
        self.good = self.path.read_bytes()

    def tearDown(self):
        self.assertEqual(self.path.read_bytes(), self.good)
        self.assertEqual((self.root / "replica").read_bytes(), self.good)

    def read(self, **options):
        return _read(self.path, self.pins, self.policy, current_revision="r1", **options)

    def test_selection_is_additional_to_policy(self):
        self.assertEqual(self.read(), dict(status="released", traces=ROWS[::2]))
        missing = "f"*64
        self.policy["allowed"] = self.policy["allowed"] + [missing]
        for key in (missing, KEYS[1], KEYS[3]):
            self.assertEqual(self.read(requested_traces=[key]), dict(status="released", traces=[]))
            self.assertEqual(self.read(requested_traces=[key, KEYS[2]]),
                             dict(status="released", traces=[ROWS[2]]))

    def test_no_fallback_for_invalid_selection(self):
        for selection in (None, [], False, KEYS[0], {}, [KEYS[0], None], [KEYS[0], []],
                          [KEYS[0], "A"*64], [KEYS[0]]*2, [f"{i:064x}" for i in range(513)]):
            self.assertEqual(self.read(requested_traces=selection), dict(status="restricted"))

    def test_read_failure_then_new_revision(self):
        with patch("jjamtong.tools.evidence_web.flow_store._read", side_effect=OSError):
            self.assertEqual(self.read(requested_traces=KEYS),
                             dict(status="unavailable", reason="read_error"))
        fresh = dict(self.policy, revision="r2", allowed=KEYS[:2], deleted=[KEYS[0]])
        self.assertEqual(_read(self.path, self.pins, self.policy, current_revision="r2",
                               requested_traces=KEYS), dict(status="restricted"))
        self.assertEqual(_read(self.path, self.pins, fresh, current_revision="r2",
                               requested_traces=KEYS), dict(status="released", traces=[ROWS[1]]))

    def test_other_build_and_partial_snapshot(self):
        wrong = dict(self.pins, buildSha256="d"*64)
        self.assertEqual(_read(self.path, wrong, dict(self.policy, **wrong),
                               current_revision="r1", requested_traces=KEYS),
                         dict(status="unavailable", reason="different_build"))
        part = self.root / "partial"
        part.mkdir()
        path, pins, policy = _recover(part, partial=True)
        self.assertEqual(_read(path, pins, policy, current_revision="r1", requested_traces=KEYS),
                         dict(status="unavailable", reason="incomplete_generation"))
