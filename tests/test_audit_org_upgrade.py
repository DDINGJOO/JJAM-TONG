from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _receipt, _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def upgrade_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_failover"]
    if prior["origin"] != "synthetic" or prior["retry"]["status"] != "saved":
        raise ValueError("expected restored synthetic progress")
    batch, pending = prior["restarted"], prior["synthetic"]
    scope = _scope(batch, prior["partitionSha256"], "west")
    received = [row for row in batch["records"] if row not in pending["records"]]
    with TemporaryDirectory(dir=".") as directory:
        source, upgraded, latest, rollback = [Path(directory) / x for x in ("v1", "v2", "next", "old")]
        saved = FlowStore(source).audit_org_checkpoint(**scope, received=received)
        if saved["digest"] != prior["retry"]["digest"] or not pending["records"]:
            raise ValueError("restored checkpoint differs or has no pending receipts")
        original = source.read_bytes()
        migrated = FlowStore(source).convert_audit_org_checkpoint(
            upgraded, **scope, checkpoint_digest=saved["digest"], source_version=1, target_version=2)
        args = dict(scope, checkpoint_digest=migrated["digest"], version=2)
        before = FlowStore(upgraded).audit_org_checkpoint(**args)
        if before != pending:
            raise ValueError("upgrade changed pending records")
        advanced = FlowStore(upgraded).advance_audit_org_checkpoint(
            latest, **args, receipts=[_receipt(scope, pending["records"][0])])
        current = latest.read_bytes()
        reopened = FlowStore(latest).audit_org_checkpoint(**scope, version=2, checkpoint_digest=advanced["digest"])
        if reopened["records"] != pending["records"][1:]:
            raise ValueError("unexpected pending records after restart")
        convert = FlowStore(latest).convert_audit_org_checkpoint
        args = dict(scope, source_version=2, target_version=1, checkpoint_digest=advanced["digest"])
        revoked = convert(rollback, **dict(args, allowed_refs=[]))
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = convert(rollback, **args)
        if (failure.get("reason") != "write_error" or rollback.exists()
                or source.read_bytes() != original or current != latest.read_bytes()):
            raise ValueError("failed rollback changed a checkpoint")
        retry = convert(rollback, **args)
        result = FlowStore(rollback).audit_org_checkpoint(**scope, checkpoint_digest=retry["digest"])
        if result != reopened or source.read_bytes() != original or latest.read_bytes() != current:
            raise ValueError("rollback changed progress")
        return dict(origin="synthetic", partitionSha256=scope["partition_digest"], restarted=batch,
                    upgraded=migrated, before=before, advanced=advanced, reopened=reopened,
                    failure=failure, retry=retry, synthetic=result, revoked=revoked)


class AuditUpgradeTest(unittest.TestCase):
    def test_partial_and_complete(self):
        for numbers in ([17, 23, 51, 73], [18, 42]):
            batch = _batch(numbers)
            scope = _scope(batch, "e"*64, "west")
            with TemporaryDirectory(dir=".") as directory:
                store = FlowStore(Path(directory) / "restored")
                saved = store.audit_org_checkpoint(**scope, received=batch["records"][1:2])
                pending = store.audit_org_checkpoint(**scope, checkpoint_digest=saved["digest"])
            prior = dict(origin="synthetic", restarted=batch, retry=saved, synthetic=pending,
                         partitionSha256=scope["partition_digest"])
            result = upgrade_sample(dict(parallel=dict(pm_ops_audit_org_failover=prior)))
            self.assertEqual(result["synthetic"]["records"], batch["records"][2:])
            self.assertEqual(result["synthetic"]["status"], "ready" if len(numbers) > 2 else "matched")
            self.assertEqual(result["retry"]["received"], 2)
            self.assertEqual(result["revoked"], {"status": "restricted"})

    def test_fail_closed(self):
        scope = _scope(_batch([12, 14, 31]), "f"*64, "north")
        with TemporaryDirectory(dir=".") as directory:
            source, target = Path(directory) / "current", Path(directory) / "new"
            store = FlowStore(source)
            saved = store.audit_org_checkpoint(**scope, version=2, received=[])
            args = dict(scope, source_version=2, target_version=1, checkpoint_digest=saved["digest"])

            def convert(**changes):
                return store.convert_audit_org_checkpoint(target, **dict(args, **changes))

            for patch_args in (dict(org="south", allowed_orgs=["south"]), dict(partition_digest="0"*64),
                               dict(source_version=1), dict(target_version=3), dict(checkpoint_digest=None),
                               dict(batch=_batch([12, 14]))):
                self.assertEqual(convert(**patch_args)["status"], "unknown")
            self.assertEqual(convert(allowed_orgs=[]), {"status": "restricted"})
            self.assertEqual(convert(allowed_refs=scope["allowed_refs"][:2]), {"status": "restricted"})
            doc = json.loads(source.read_bytes())
            for changes in (dict(schema="jjamtong.audit-org-checkpoint.v3"), dict(pending=[])):
                raw = json.dumps(dict(doc, **changes), sort_keys=True, separators=(",", ":")).encode()
                source.write_bytes(raw)
                self.assertEqual(convert()["status"], "unknown")
                self.assertEqual(convert(checkpoint_digest=sha256(raw).hexdigest())["status"], "unknown")
            self.assertFalse(target.exists())
