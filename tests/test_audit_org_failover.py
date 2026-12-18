from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def failover_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_backup"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic backup")
    batch = prior["restarted"]
    scope = _scope(batch, prior["partitionSha256"], "west")
    received = [row for row in batch["records"] if row not in prior["synthetic"]["records"]]
    args = dict(scope, checkpoint_digest=prior["retry"]["digest"])
    with TemporaryDirectory(dir=".") as directory:
        first, second, target = [Path(directory) / name for name in ("one", "two", "new")]
        saved = FlowStore(first).audit_org_checkpoint(**scope, received=received)
        if saved != prior["retry"] or FlowStore(first).backup_audit_org_checkpoint(second, **args) != saved:
            raise ValueError("backup differs from pinned progress")
        first.write_bytes(b"broken")
        raw = second.read_bytes()
        recover = FlowStore(target).failover_audit_org_checkpoint
        revoked = recover(first, second, **dict(args, allowed_orgs=[]))
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = recover(first, second, **args)
        if (failure.get("reason") != "write_error" or target.exists()
                or first.read_bytes() != b"broken" or second.read_bytes() != raw):
            raise ValueError("failed recovery changed files")
        retry = recover(first, second, **args)
        reopened = FlowStore(target).audit_org_checkpoint(**args)
        if retry != dict(saved, copyNumber=2, skipped=["corrupt"]) or reopened != prior["synthetic"]:
            raise ValueError("wrong copy or progress")
        return dict(origin="synthetic", partitionSha256=scope["partition_digest"], restarted=batch,
                    failure=failure, retry=retry, synthetic=reopened, revoked=revoked)


class FailoverTest(unittest.TestCase):
    def test_damaged_first_copy(self):
        batch = _batch([11, 28, 44])
        scope = _scope(batch, "a"*64, "west")
        with TemporaryDirectory(dir=".") as directory:
            store = FlowStore(Path(directory) / "current")
            saved = store.audit_org_checkpoint(**scope, received=batch["records"][:1])
            pending = store.audit_org_checkpoint(**scope, checkpoint_digest=saved["digest"])
        prior = dict(origin="synthetic", partitionSha256=scope["partition_digest"],
                     restarted=batch, retry=saved, synthetic=pending)
        result = failover_sample(dict(parallel=dict(pm_ops_audit_org_backup=prior)))
        self.assertEqual(result["revoked"], {"status": "restricted"})
        self.assertEqual(result["synthetic"]["records"], batch["records"][1:])

    def test_pinned_pair(self):
        batch = _batch([7, 13])
        scope = _scope(batch, "b"*64, "north")
        with TemporaryDirectory(dir=".") as directory:
            a, b, target, source = [Path(directory) / name for name in ("a", "b", "new", "source")]
            saved = FlowStore(source).audit_org_checkpoint(**scope, received=batch["records"])
            args = dict(scope, checkpoint_digest=saved["digest"])

            def recover(first=a, second=b, **changes):
                return FlowStore(target).failover_audit_org_checkpoint(first, second, **dict(args, **changes))

            self.assertEqual(recover()["skipped"], ["missing", "missing"])
            FlowStore(a).audit_org_checkpoint(**scope, received=[])
            self.assertEqual(recover()["skipped"], ["digest_mismatch", "missing"])
            self.assertEqual(recover(a, a)["reason"], "alias")
            self.assertEqual(recover(target, a)["reason"], "alias")
            self.assertEqual(recover(checkpoint_digest=None)["reason"], "missing_pin")
            self.assertEqual(FlowStore(source).backup_audit_org_checkpoint(b, **args), saved)
            self.assertEqual(recover(org="south", allowed_orgs=["south"])["reason"], "scope_mismatch")
            self.assertEqual(recover(partition_digest="c"*64)["reason"], "scope_mismatch")
            self.assertEqual(recover(allowed_refs=scope["allowed_refs"][:1]), {"status": "restricted"})
            a.chmod(0o400)
            self.assertEqual(recover(), {"status": "restricted"})
            a.chmod(0o600)
            self.assertFalse(target.exists())
            self.assertEqual(recover(), dict(saved, copyNumber=2, skipped=["digest_mismatch"]))
            self.assertEqual(FlowStore(target).audit_org_checkpoint(**args)["status"], "matched")
            self.assertEqual(recover(b, a)["reason"], "occupied")
            target.unlink()
            self.assertEqual(recover(b, a), dict(saved, copyNumber=1, skipped=[]))
