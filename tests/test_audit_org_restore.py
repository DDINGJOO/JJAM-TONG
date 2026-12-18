from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def restore_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_migrate"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic migration")
    batch = prior["restarted"]
    scope = _scope(batch, prior["partitionSha256"], "west")
    received = [row for row in batch["records"] if row not in prior["synthetic"]["records"]]
    with TemporaryDirectory(dir=".") as directory:
        original, replica, target = [Path(directory) / name for name in ("original", "copy", "restored")]
        saved = FlowStore(replica).audit_org_checkpoint(**scope, received=received)
        if saved != prior["retry"]:
            raise ValueError("successor checkpoint mismatch")
        raw = replica.read_bytes()
        args = dict(scope, checkpoint_digest=saved["digest"])

        def restore(**changes):
            return FlowStore(original).restore_audit_org_checkpoint(replica, target, **dict(args, **changes))

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = restore()
        if failure.get("reason") != "write_error" or target.exists() or replica.read_bytes() != raw:
            raise ValueError("failed restore changed files")
        retry = restore()
        reopened = FlowStore(target).audit_org_checkpoint(**args)
        if retry != saved or reopened != prior["synthetic"] or original.exists() or replica.read_bytes() != raw:
            raise ValueError("restored receipts differ")
        return dict(origin="synthetic", partitionSha256=scope["partition_digest"], restarted=batch,
                    failure=failure, retry=retry, synthetic=reopened, revoked=restore(allowed_orgs=[]))


class RestoreTest(unittest.TestCase):
    def test_missing_and_retry(self):
        batch = _batch([42, 13, 21])
        scope = _scope(batch, "a"*64, "west")
        with TemporaryDirectory(dir=".") as directory:
            saved = FlowStore(Path(directory) / "pin").audit_org_checkpoint(
                **scope, received=batch["records"][1:])
        prior = dict(origin="synthetic", restarted=batch, partitionSha256=scope["partition_digest"],
                     synthetic=dict(batch, records=batch["records"][:1]), retry=saved)
        result = restore_sample(dict(parallel=dict(pm_ops_audit_org_migrate=prior)))
        self.assertEqual(result["revoked"], {"status": "restricted"})
        self.assertEqual(result["retry"]["remaining"], 1)

    def test_corruption_and_boundaries(self):
        batch = _batch([3, 6])
        scope = _scope(batch, "b"*64, "north")
        with TemporaryDirectory(dir=".") as directory:
            original, replica, target, stale = [Path(directory) / name for name in ("old", "copy", "new", "stale")]
            saved = FlowStore(replica).audit_org_checkpoint(**scope, received=batch["records"])
            FlowStore(stale).audit_org_checkpoint(**scope, received=[])
            args = dict(scope, checkpoint_digest=saved["digest"])

            def restore(source=replica, dest=target, **changes):
                return FlowStore(original).restore_audit_org_checkpoint(source, dest, **dict(args, **changes))

            for changes in (dict(source=stale), dict(source=Path(directory) / "missing"),
                            dict(org="south", allowed_orgs=["south"]), dict(partition_digest="c"*64),
                            dict(batch=_batch([3])), dict(checkpoint_digest=None),
                            dict(dest=original), dict(dest=replica)):
                self.assertEqual(restore(**changes), {"status": "unknown"})
            self.assertEqual(restore(allowed_refs=[]), {"status": "restricted"})
            self.assertFalse(original.exists())
            original.write_bytes(replica.read_bytes())
            original.chmod(0o600)
            self.assertEqual(restore()["reason"], "original_available")
            original.write_bytes(b"broken")
            self.assertFalse(target.exists())
            self.assertEqual(restore(), saved)
            self.assertEqual(original.read_bytes(), b"broken")
            self.assertEqual(FlowStore(target).audit_org_checkpoint(**args)["status"], "matched")
            self.assertEqual(restore(), saved)
