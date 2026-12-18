from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _prepare(root, scope):
    rows = scope["batch"]["records"]
    old = FlowStore(root / "backup").audit_org_checkpoint(**scope, received=rows[:-1])
    final = FlowStore(root / "final")
    done = final.audit_org_checkpoint(**scope, received=rows)
    saved = final.audit_anchor_retire(root / "replica", **scope,
                                      checkpoint_digest=done["digest"], publish=True)
    return old, saved


def retirement_restore_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_anchor_retire"]
    if prior["origin"] != "synthetic" or prior["backup"]["remaining"] != 1:
        raise ValueError("expected synthetic retirement")
    scope = prior["scope"]
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        primary, replica, target = (root / name for name in ("primary", "replica", "restored"))
        old, saved = _prepare(root, scope)
        if old != prior["backup"] or saved != prior["saved"]:
            raise ValueError("retirement input mismatch")
        args = dict(scope, checkpoint_digest=old["digest"], marker_digest=prior["saved"]["digest"])
        backup = FlowStore(root / "backup")
        before = replica.read_bytes()
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = backup.restore_audit_retirement(primary, replica, target, **args)
        if failure.get("reason") != "write_error" or target.exists() or replica.read_bytes() != before:
            raise ValueError("replica preservation failed")
        revoked = backup.restore_audit_retirement(primary, replica, target, **dict(args, allowed_refs=[]))
        retry = backup.restore_audit_retirement(primary, replica, target, **args)
        restarted = FlowStore(root / "backup").audit_anchor_retire(target, **args)
        if (retry != dict(status="recovered", source="replica", digest=saved["digest"])
                or revoked != dict(status="restricted") or restarted != dict(status="retired", records=[])
                or restarted != prior["restarted"] or primary.exists()):
            raise ValueError("replay guard mismatch")
        return dict(origin="synthetic", scope=scope, backup=old, saved=saved, failure=failure,
                    retry=retry, restarted=restarted, revoked=revoked, actual="unverified")


class RetirementRestoreTest(unittest.TestCase):
    def test_retry_and_restart(self):
        scope = _scope(_batch([4, 8, 23]), "b"*64, "south")
        with TemporaryDirectory(dir=".") as directory:
            old, saved = _prepare(Path(directory), scope)
        prior = dict(origin="synthetic", scope=scope, backup=old, saved=saved,
                     restarted=dict(status="retired", records=[]))
        result = retirement_restore_sample(dict(parallel=dict(pm_ops_audit_anchor_retire=prior)))
        self.assertEqual(result["restarted"]["records"], [])

    def test_untrusted_or_unavailable_copies(self):
        batch = _batch([2, 11])
        scope = _scope(batch, "c"*64, "east")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            old, saved = _prepare(root, scope)
            primary, replica, target = (root / name for name in ("bad", "replica", "target"))
            primary.write_bytes(b"broken")
            primary.chmod(0o600)
            store = FlowStore(root / "backup")
            args = dict(scope, checkpoint_digest=old["digest"], marker_digest=saved["digest"])
            paths = primary, replica, target
            for change in (dict(marker_digest=None), dict(marker_digest="a"*64),
                           dict(checkpoint_digest=None), dict(allowed_orgs=[])):
                result = store.restore_audit_retirement(*paths, **dict(args, **change))
                self.assertIn(result, (dict(status="unknown"), dict(status="restricted")))
                self.assertFalse(target.exists())
            for other in (_scope(batch, "c"*64, "west"), _scope(_batch([2, 12]), "c"*64, "east")):
                peer = FlowStore(root / other["org"])
                pin = peer.audit_org_checkpoint(**other, received=[])["digest"]
                self.assertEqual(peer.restore_audit_retirement(*paths, **other, checkpoint_digest=pin,
                                                               marker_digest=saved["digest"]),
                                 dict(status="unknown"))
                self.assertFalse(target.exists())
            self.assertEqual(store.restore_audit_retirement(*paths, **args)["source"], "replica")
            self.assertEqual(store.restore_audit_retirement(*paths, **args)["reason"], "occupied")
            replica.write_bytes(b"broken")
            self.assertEqual(store.restore_audit_retirement(primary, replica, root / "new", **args),
                             dict(status="unknown"))
            self.assertFalse((root / "new").exists())
