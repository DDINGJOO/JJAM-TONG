from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore, _audit_batch_bytes


def _transition(scope, pin, successor):
    digest = sha256(_audit_batch_bytes(successor)).hexdigest()
    next_pin = sha256(("next:" + digest).encode()).hexdigest()
    link = dict(organization=scope["org"], previous=scope["partition_digest"],
                successor=next_pin, batchSha256=digest)
    refs = sorted(set(scope["allowed_refs"]) | {r["auditRef"] for r in successor["records"]})
    return dict(scope, checkpoint_digest=pin, next_partition_digest=next_pin,
                next_batch=successor, trusted_link=link, allowed_refs=refs)


def migrate_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_org_reconcile"]
    if prior["origin"] != "synthetic":
        raise ValueError("expected synthetic reconciliation")
    batch = prior["restarted"]
    scope = _scope(batch, prior["partitionSha256"], "west")
    with TemporaryDirectory(dir=".") as directory:
        source, target = [Path(directory) / name for name in ("source", "next")]
        saved = FlowStore(source).audit_org_checkpoint(**scope, received=batch["records"])
        if saved != prior["retry"] or saved != prior["complete"]:
            raise ValueError("merged checkpoint mismatch")
        original = source.read_bytes()
        added = _batch([902])["records"]
        successor = dict(batch, records=batch["records"] + added)
        args = _transition(scope, saved["digest"], successor)

        def migrate(**changes):
            return FlowStore(source).migrate_audit_org_checkpoint(target, **dict(args, **changes))

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = migrate()
        if failure.get("reason") != "write_error" or target.exists() or source.read_bytes() != original:
            raise ValueError("failed migration changed checkpoint")
        retry = migrate()
        next_scope = _scope(successor, args["next_partition_digest"], scope["org"])
        restored = FlowStore(target).audit_org_checkpoint(**next_scope, checkpoint_digest=retry["digest"])
        if restored != dict(successor, records=added) or source.read_bytes() != original:
            raise ValueError("migration did not preserve receipts")
        return dict(origin="synthetic", saved=saved, failure=failure, retry=retry,
                    partitionSha256=args["next_partition_digest"], restarted=successor,
                    synthetic=restored, revoked=migrate(allowed_orgs=[]), missing=migrate(trusted_link=None))


class MigrationTest(unittest.TestCase):
    def test_unreceived_and_new(self):
        batch = _batch([12, 13, 15])
        first, second, third = batch["records"]
        added = _batch([19])["records"][0]
        scope = _scope(batch, "a"*64, "east")
        with TemporaryDirectory(dir=".") as directory:
            old, new = [Path(directory) / name for name in ("old", "new")]
            pin = FlowStore(old).audit_org_checkpoint(**scope, received=[first, third])["digest"]
            successor = dict(batch, records=[second, added, first])
            args = _transition(scope, pin, successor)

            def migrate(**changes):
                return FlowStore(old).migrate_audit_org_checkpoint(new, **dict(args, **changes))

            for rows in ([first, added], [second, dict(first, atUnix=105)],
                         [dict(second, decision="restricted"), first]):
                changed = _transition(scope, pin, dict(batch, records=rows))
                self.assertEqual(migrate(**changed), {"status": "unknown"})
            for patch_args in (dict(trusted_link=None), dict(checkpoint_digest="0"*64),
                               dict(next_partition_digest="b"*64), dict(next_batch=batch),
                               dict(org="north", allowed_orgs=["north"]),
                               dict(trusted_link=dict(args["trusted_link"], organization="west"))):
                self.assertEqual(migrate(**patch_args), {"status": "unknown"})
            self.assertEqual(migrate(allowed_orgs=[]), {"status": "restricted"})
            self.assertEqual(migrate(allowed_refs=scope["allowed_refs"]), {"status": "restricted"})
            self.assertFalse(new.exists())
            saved = migrate()
            self.assertEqual(saved["received"], 1)
            after = _scope(successor, args["next_partition_digest"], scope["org"])
            result = FlowStore(new).audit_org_checkpoint(**after, checkpoint_digest=saved["digest"])
            self.assertEqual(result["records"], [second, added])
            old.write_bytes(old.read_bytes() + b" ")
            self.assertEqual(migrate(), {"status": "unknown"})

    def test_merged_replay(self):
        batch = _batch([1, 3])
        scope = _scope(batch, "e"*64, "west")
        with TemporaryDirectory(dir=".") as directory:
            saved = FlowStore(Path(directory) / "merged").audit_org_checkpoint(
                **scope, received=batch["records"])
            prior = dict(origin="synthetic", restarted=batch, partitionSha256=scope["partition_digest"],
                         retry=saved, complete=saved)
            result = migrate_sample(dict(parallel=dict(pm_ops_audit_org_reconcile=prior)))
            self.assertEqual(result["retry"]["remaining"], 1)
            self.assertEqual(result["missing"], {"status": "unknown"})
            self.assertEqual(result["revoked"], {"status": "restricted"})
