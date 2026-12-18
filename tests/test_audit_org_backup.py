from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def backup_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_restore"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic restoration")
    batch = prior["restarted"]
    scope = _scope(batch, prior["partitionSha256"], "west")
    received = [row for row in batch["records"] if row not in prior["synthetic"]["records"]]
    with TemporaryDirectory(dir=".") as directory:
        source, first, second, target = [Path(directory) / name for name in ("current", "a", "b", "restored")]
        current = FlowStore(source)
        saved = current.audit_org_checkpoint(**scope, received=received)
        args = dict(scope, checkpoint_digest=prior["retry"]["digest"])
        if saved != prior["retry"] or current.audit_org_checkpoint(**args) != prior["synthetic"]:
            raise ValueError("restored progress differs")
        raw = source.read_bytes()
        if current.backup_audit_org_checkpoint(first, **args) != saved or source.samefile(first):
            raise ValueError("independent copy required")
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = current.backup_audit_org_checkpoint(second, **args)
        if (failure.get("reason") != "write_error" or second.exists()
                or source.read_bytes() != raw or first.read_bytes() != raw):
            raise ValueError("failed backup changed files")
        revoked = current.backup_audit_org_checkpoint(second, **dict(args, allowed_orgs=[]))
        retry = current.backup_audit_org_checkpoint(second, **args)
        if retry != saved or FlowStore(second).audit_org_checkpoint(**args) != prior["synthetic"]:
            raise ValueError("retry did not preserve progress")
        source.unlink()
        restored = FlowStore(source).restore_audit_org_checkpoint(first, target, **args)
        reopened = FlowStore(target).audit_org_checkpoint(**args)
        if restored != saved or reopened != prior["synthetic"]:
            raise ValueError("previous copy did not recover progress")
        return dict(origin="synthetic", partitionSha256=scope["partition_digest"], restarted=batch,
                    failure=failure, retry=retry, restored=restored, synthetic=reopened, revoked=revoked)


class BackupTest(unittest.TestCase):
    def test_previous_copy(self):
        batch = _batch([17, 24, 31])
        scope = _scope(batch, "c"*64, "west")
        with TemporaryDirectory(dir=".") as directory:
            store = FlowStore(Path(directory) / "snapshot")
            saved = store.audit_org_checkpoint(**scope, received=batch["records"][:1])
            pending = store.audit_org_checkpoint(**scope, checkpoint_digest=saved["digest"])
        prior = dict(origin="synthetic", partitionSha256=scope["partition_digest"],
                     restarted=batch, retry=saved, synthetic=pending)
        result = backup_sample(dict(parallel=dict(pm_ops_audit_org_restore=prior)))
        self.assertEqual(result["revoked"], {"status": "restricted"})
        self.assertEqual(result["synthetic"]["records"], batch["records"][1:])

    def test_complete_and_boundaries(self):
        batch = _batch([5, 13])
        scope = _scope(batch, "b"*64, "south")
        with TemporaryDirectory(dir=".") as directory:
            source, dest, old, target = [Path(directory) / n for n in ("s", "d", "old", "new")]
            store = FlowStore(source)
            stale = FlowStore(old).audit_org_checkpoint(**scope, received=[])
            saved = store.audit_org_checkpoint(**scope, received=batch["records"])
            args = dict(scope, checkpoint_digest=saved["digest"])

            def backup(path=dest, **changes):
                return store.backup_audit_org_checkpoint(path, **dict(args, **changes))

            self.assertEqual(backup(source)["reason"], "alias")
            self.assertEqual(backup(old)["reason"], "occupied")
            self.assertEqual(backup(allowed_refs=[]), {"status": "restricted"})
            self.assertEqual(backup(checkpoint_digest=stale["digest"])["reason"], "digest_mismatch")
            for changes in (dict(org="other", allowed_orgs=["other"]), dict(partition_digest="a"*64),
                            dict(batch=_batch([5]))):
                self.assertEqual(backup(**changes)["reason"], "scope_mismatch")
            self.assertFalse(dest.exists())
            self.assertEqual(backup(), saved)
            self.assertEqual(FlowStore(dest).audit_org_checkpoint(**args)["status"], "matched")
            source.write_bytes(b"broken")
            self.assertEqual(backup(target)["reason"], "corrupt")
            source.unlink()
            self.assertEqual(backup(target)["reason"], "missing")
            self.assertEqual(store.restore_audit_org_checkpoint(old, target, **args), {"status": "unknown"})
            self.assertFalse(target.exists())
