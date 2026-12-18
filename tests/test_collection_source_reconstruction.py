from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from jjamtong.tools.evidence_web.flow_collect import collect, reconstruct_collection
from jjamtong.tools.evidence_web.flow_store import FlowStore


class SourceReconstructionTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.source, self.log = root / "manifest", root / "events"
        (root / "restored").mkdir()
        self.target = root / "restored" / "snapshot"
        self.identity = dict(repository="demo", module="consumer", revision="abc",
                             build="build-a", artifactSha256="b" * 64)
        self.source.write_text(json.dumps(dict(buildIdentity=self.identity)))
        attributes = [
            dict(key="jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key),
                 value=dict(stringValue=value)) for key, value in self.identity.items()
        ]
        span = dict(traceId="d" * 32, spanId="e" * 16, name="sample",
                    startTimeUnixNano="30", endTimeUnixNano="51")
        self.log.write_text(json.dumps(dict(resource=dict(attributes=attributes),
                                            scopeSpans=[dict(spans=[span])])) + "\n")
        self.evidence = collect(self.source, self.log)
        doc = dict(schema="jjamtong.flow.v1", stage="collect", previous=None,
                   evidence=self.evidence)
        self.raw = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
        self.pin = sha256(self.raw).hexdigest()
        self.pins = dict(collection_pin=self.pin, source_pin=self.evidence["sourceSha256"],
                         log_pin=self.evidence["logSha256"], build_pin=self.evidence["buildSha256"])

    def restore(self, **changes):
        pins = dict(self.pins, **changes)
        pins.setdefault("allowed_inputs", {(self.source, pins["source_pin"]),
                                           (self.log, pins["log_pin"])})
        return reconstruct_collection(self.source, self.log, self.target, **pins)

    def test_reopen_with_fresh_store_and_replay(self):
        self.assertEqual(self.restore(), dict(status="restored", collectionSha256=self.pin))
        self.assertEqual(self.target.read_bytes(), self.raw)
        inode = self.target.stat().st_ino
        store = self.target.with_name("generation")
        saved = FlowStore(store).save(self.target, self.pin)
        self.assertEqual(self.restore()["status"], "restored")
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertEqual(FlowStore(store).load(saved, self.pin), self.evidence)

    def test_grants_precede_reads_and_both_inputs_are_required(self):
        with patch("jjamtong.tools.evidence_web.flow_collect._read") as read:
            for grants in (None, {(self.source, self.pins["source_pin"])},
                           {(self.log, self.pins["log_pin"]), (self.source, "1" * 64)}):
                self.assertEqual(self.restore(allowed_inputs=grants), {"status": "restricted"})
            read.assert_not_called()
        self.log.unlink()
        self.assertEqual(self.restore()["status"], "read-error")
        self.assertFalse(self.target.exists())

    def test_mixed_inputs_and_partial_collection_are_never_published(self):
        self.assertEqual(self.restore(collection_pin="1" * 64)["status"], "collection-mismatch")
        original = self.source.read_bytes()
        self.source.write_bytes(original + b" ")
        self.assertEqual(self.restore()["status"], "source-mismatch")
        new_source = sha256(self.source.read_bytes()).hexdigest()
        self.assertEqual(self.restore(source_pin=new_source)["status"], "collection-mismatch")
        self.source.write_text(json.dumps(dict(buildIdentity=dict(self.identity, module="other"))))
        other = sha256(self.source.read_bytes()).hexdigest()
        self.assertEqual(self.restore(source_pin=other)["status"], "different-build")
        self.source.write_bytes(original)
        self.log.write_bytes(self.log.read_bytes() + b"bad {\n")
        self.assertEqual(self.restore()["status"], "log-mismatch")
        partial = sha256(self.log.read_bytes()).hexdigest()
        self.assertEqual(self.restore(log_pin=partial), dict(status="incomplete", coverage="partial"))
        self.assertFalse(self.target.exists())

    def test_failed_write_then_lost_acknowledgement(self):
        with patch("jjamtong.tools.evidence_web.flow_store.os.link", side_effect=OSError):
            self.assertEqual(self.restore()["status"], "retry-required")
        self.assertEqual(list(self.target.parent.iterdir()), [])
        publish = FlowStore._publish

        def lost(store, raw):
            publish(store, raw)
            raise OSError

        with patch.object(FlowStore, "_publish", lost):
            self.assertEqual(self.restore()["status"], "retry-required")
        inode = self.target.stat().st_ino
        self.assertEqual(self.restore()["status"], "restored")
        self.assertEqual(self.target.stat().st_ino, inode)
        self.assertEqual(sha256(self.target.read_bytes()).hexdigest(), self.pin)

    def test_existing_destination_and_inputs_survive_conflicts(self):
        self.target.write_bytes(b"prior")
        self.target.chmod(0o600)
        self.assertEqual(self.restore()["status"], "conflict")
        self.assertEqual(self.target.read_bytes(), b"prior")
        self.target = self.source
        self.assertEqual(self.restore()["status"], "conflict")
        self.assertEqual(sha256(self.source.read_bytes()).hexdigest(), self.pins["source_pin"])
