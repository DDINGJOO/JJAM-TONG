"""Produce a real receipt and restore from a terminal with Python's unittest.

Run ``python3 -B -m unittest -v tests.test_store_collection_reverse_recovery``.
All generated collections, receipts and consumer files live in a temporary tree.
"""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.collection_restore import (
    CollectionRestoreAccess,
    CollectionRestoreDestinationGrant,
)
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _digest(raw):
    return sha256(raw).hexdigest()


def _compact(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":")).encode()


class RecoveryWorkspace:
    def __init__(self, root, *, nested=False, encoding="canonical", original_name=None):
        if nested:
            self.original = root / "work" / "nightly" / "interval.json"
            self.receipt = root / "archive" / "decisions" / "2024" / "done"
            self.store = root / "verified" / "store"
            self.target = root / "output" / "second pass" / "restored.json"
            starts = (900, 110, 600)
        else:
            self.original = root / "capture" / "original"
            self.receipt = root / "completion"
            self.store = root / "saved" / "current"
            self.target = root / "output" / "restored"
            starts = (30,)
        if original_name is not None:
            self.original = self.original.with_name(original_name)
        for path in (self.original, self.receipt, self.store, self.target):
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.evidence = dict(status="matched", buildSha256=_digest(b"build"),
                             sourceSha256=_digest(b"manifest"), logSha256=_digest(b"requests"),
                             matchedSpans=sum(range(1, len(starts) + 1)), mismatchedSpans=0,
                             rejectedBatches=0, conflictingSpans=0, traces=[
                                 dict(traceSha256=_digest(str(start).encode()), spanCount=count,
                                      startUnixNano=str(start), endUnixNano=str(start + count))
                                 for count, start in enumerate(starts, 1)])
        document = dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                        evidence=self.evidence)
        if encoding == "whitespace":
            self.raw = json.dumps(document, sort_keys=True, indent=2).encode() + b"\n"
        elif encoding == "key-order":
            self.raw = json.dumps(document, separators=(",", ":")).encode()
        else:
            self.raw = _compact(document)
        self.original.write_bytes(self.raw)
        self.original.chmod(0o600)
        self.collection_pin = _digest(self.raw)
        # Produce the store pin through the normal writer, then create an actual
        # recovery pair in a fresh location with the forward API.
        initial = root / "previous store"
        self.store_pin = FlowStore(initial).save(self.original, self.collection_pin)
        initial.unlink()
        producer = FlowStore(self.store)
        forward = (self.original, self.receipt, self.collection_pin, self.store_pin)
        grants = {(self.original, self.store, self.receipt, self.collection_pin, self.store_pin)}
        completed = producer.recover_collection(*forward, allowed_recoveries=grants)
        self.store_raw, self.receipt_raw = self.store.read_bytes(), self.receipt.read_bytes()
        self.receipt_pin = _digest(self.receipt_raw)
        if completed != dict(status="complete", **self.pins):
            raise AssertionError(completed)
        if producer.read_collection_recovery(*forward, allowed_recoveries=grants) != completed:
            raise AssertionError("The forward completion could not be reopened")
        self.original.unlink()
        self.original.parent.rmdir()

    @property
    def pins(self):
        return dict(collectionSha256=self.collection_pin, storeSha256=self.store_pin,
                    receiptSha256=self.receipt_pin)

    def access(self, *, target=None):
        return CollectionRestoreAccess(reads={(self.receipt, self.receipt_pin),
                                              (self.store, self.store_pin)},
                                       writes={(self.original, target or self.target,
                                                self.collection_pin)})

    @contextmanager
    def destination_grant(self, target=None, *, directory=None, leaf=None):
        target = target or self.target
        fd = os.open(directory or target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            grant = CollectionRestoreDestinationGrant(fd, leaf or target.name)
        finally:
            os.close(fd)
        with grant:
            yield grant

    def call(self, *, read=False, target=None, **options):
        store = FlowStore(self.store)
        action = store.read_collection_restore if read else store.restore_collection
        target = target or self.target
        options.setdefault("access", self.access(target=target))
        args = (self.receipt, target, self.collection_pin, self.store_pin, self.receipt_pin)
        if read or "destination_grant" in options:
            return action(*args, original=self.original, **options)
        with self.destination_grant(target) as grant:
            return action(*args, original=self.original, destination_grant=grant, **options)


class CollectionReverseRecoveryTest(unittest.TestCase):
    def test_fresh_consumer_reopens_and_replay_keeps_inode(self):
        for nested in (False, True):
            with self.subTest(nested=nested), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                case = RecoveryWorkspace(root, nested=nested)
                expected = dict(status="restored", **case.pins)
                self.assertEqual(case.call(read=True), {"status": "destination-missing"})
                self.assertEqual(list(case.target.parent.iterdir()), [])
                self.assertEqual(case.call(), expected)
                before = case.target.stat()
                self.assertEqual(case.target.read_bytes(), case.raw)
                saved = root / "new consumer store"
                consumer_pin = FlowStore(saved).save(case.target, case.collection_pin)
                self.assertEqual(consumer_pin, case.store_pin)
                self.assertEqual(FlowStore(saved).load(consumer_pin, case.collection_pin), case.evidence)
                self.assertEqual(case.call(read=True), expected)
                self.assertEqual(case.call(), expected)
                after = case.target.stat()
                self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
                self.assertEqual(case.store.read_bytes(), case.store_raw)
                self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)
                self.assertFalse(case.original.parent.exists())

    def test_valid_completions_for_noncanonical_inputs_do_not_publish(self):
        for encoding in ("whitespace", "key-order"):
            with self.subTest(encoding=encoding), TemporaryDirectory() as folder:
                case = RecoveryWorkspace(Path(folder).resolve(), nested=True, encoding=encoding)
                self.assertEqual(case.call(), {"status": "collection-mismatch"})
                self.assertEqual(case.call(read=True), {"status": "collection-mismatch"})
                self.assertEqual(list(case.target.parent.iterdir()), [])
                self.assertEqual(case.store.read_bytes(), case.store_raw)
                self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)

    def test_public_consumer_loses_first_reply_in_a_separate_process(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            case = RecoveryWorkspace(root, nested=True)
            script = """
import os
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from jjamtong.tools.evidence_web.collection_restore import (
    CollectionRestoreAccess, CollectionRestoreDestinationGrant,
)
from jjamtong.tools.evidence_web.flow_store import FlowStore
store, receipt, original, target = map(Path, sys.argv[3:7])
collection, stored, completed = sys.argv[7:]
access = CollectionRestoreAccess(reads={(store, stored), (receipt, completed)},
                                 writes={(original, target, collection)})
args = (receipt, target, collection, stored, completed)
options = dict(original=original, access=access)
expected = dict(status='restored', collectionSha256=collection, storeSha256=stored,
                receiptSha256=completed)
mode = sys.argv[2]
if mode == 'path-only':
    result = FlowStore(store).restore_collection(*args, **options)
    if result != {'status': 'unsupported'}:
        raise RuntimeError(result)
    sys.exit(0)
directory = receipt.parent if mode == 'unrelated' else target.parent
fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
try:
    grant = CollectionRestoreDestinationGrant(fd, target.name)
finally:
    os.close(fd)
with grant:
    options['destination_grant'] = grant
    if mode == 'unrelated':
        result = FlowStore(store).restore_collection(*args, **options)
        if result != {'status': 'restricted'}:
            raise RuntimeError(result)
        sys.exit(0)
    if mode == 'publish':
        FlowStore(store).restore_collection(*args, **options)
        os._exit(0)
    opened = FlowStore(store).read_collection_restore(*args, **options)
    if opened != expected:
        raise RuntimeError(opened)
    if FlowStore(store).restore_collection(*args, **options) != expected:
        raise RuntimeError('Restore did not return the independently retained pins')
"""
            command = [sys.executable, "-I", "-B", "-c", script,
                       str(Path(__file__).resolve().parents[1])]
            args = [str(case.store), str(case.receipt), str(case.original), str(case.target),
                    case.collection_pin, case.store_pin, case.receipt_pin]
            scratch = root / "scratch"
            scratch.mkdir(mode=0o700)
            runner = dict(cwd=root, env=dict(os.environ, TMPDIR=str(scratch)),
                          check=True, timeout=15, capture_output=True)
            for mode in ("path-only", "unrelated"):
                subprocess.run([*command, mode, *args], **runner)
                self.assertEqual(list(case.target.parent.iterdir()), [])
                self.assertEqual(set(case.receipt.parent.iterdir()), {case.receipt})
                self.assertEqual(list(scratch.iterdir()), [])
            response = subprocess.run([*command, "publish", *args], **runner)
            self.assertEqual(response.stdout, b"")
            before = case.target.stat()
            subprocess.run([*command, "retry", *args], **runner)
            after = case.target.stat()
            self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
            self.assertEqual(case.target.read_bytes(), case.raw)
            self.assertEqual(_digest(case.target.read_bytes()), case.collection_pin)
            self.assertEqual(case.store.read_bytes(), case.store_raw)
            self.assertEqual(case.receipt.read_bytes(), case.receipt_raw)
            self.assertEqual(list(scratch.iterdir()), [])
            self.assertFalse(case.original.parent.exists())
