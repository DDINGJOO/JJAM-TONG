from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_org_progress import _scope
from tests.test_audit_retirement_restore import _prepare, retirement_restore_sample
from tests.test_audit_successor_link import _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _entry(scope, backup, saved):
    return dict(org=scope["org"], partition_digest=scope["partition_digest"], batch=scope["batch"],
                checkpoint_digest=backup["digest"], marker_digest=saved["digest"])


def retirement_inventory_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_retirement_restore"]
    anchor = {key: prior[key] for key in ("origin", "scope", "backup", "saved", "restarted")}
    if retirement_restore_sample(dict(parallel=dict(pm_ops_audit_anchor_retire=anchor))) != prior:
        raise ValueError("retirement restore mismatch")
    first = prior["scope"]
    second = _scope(_batch([73124, 73125]), "f"*64, first["org"])
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        peer = root / "second"
        peer.mkdir()
        backup, saved = _prepare(root, first)
        other, marker = _prepare(peer, second)
        trusted = [_entry(first, backup, saved), _entry(second, other, marker)]
        target = peer / "restored"
        paths = {saved["digest"]: (root / "backup", root / "replica"),
                 marker["digest"]: (peer / "backup", target)}
        grants = dict(allowed_orgs=[first["org"]], allowed_refs=first["allowed_refs"] + second["allowed_refs"])

        def inspect():
            return FlowStore.audit_retirement_inventory(first["org"], trusted, paths, **grants)

        def repair():
            return FlowStore(peer / "backup").restore_audit_retirement(
                peer / "missing", peer / "replica", target, **trusted[1], **grants)

        preserved = [root / "replica", root / "backup", peer / "replica", peer / "backup"]
        before = [p.read_bytes() for p in preserved]
        initial = inspect()
        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = repair()
        after = inspect()
        if (initial != dict(status="partial", batches=["retired", "unknown"], unresolved=1, records=[])
                or initial != after or target.exists() or failure.get("reason") != "write_error"
                or before != [p.read_bytes() for p in preserved]):
            raise ValueError("inventory preservation failed")
        retry = repair()
        restarted = inspect()
        if (retry.get("status") != "recovered"
                or restarted != dict(status="complete", batches=["retired"]*2, unresolved=0, records=[])):
            raise ValueError("inventory verification failed")
        return dict(origin="synthetic", actual="unverified", initial=initial, failure=failure,
                    after=after, retry=retry, restarted=restarted, trusted=trusted)


class RetirementInventoryTest(unittest.TestCase):
    def test_failed_write_retry_and_fresh_read(self):
        scope = _scope(_batch([6, 8, 13]), "c"*64, "south")
        with TemporaryDirectory(dir=".") as directory:
            old, saved = _prepare(Path(directory), scope)
        anchor = dict(origin="synthetic", scope=scope, backup=old, saved=saved,
                      restarted=dict(status="retired", records=[]))
        prior = retirement_restore_sample(dict(parallel=dict(pm_ops_audit_anchor_retire=anchor)))
        result = retirement_inventory_sample(dict(parallel=dict(pm_ops_audit_retirement_restore=prior)))
        self.assertEqual(result["restarted"]["unresolved"], 0)

    def test_invalid_list_and_fresh_grants(self):
        scope = _scope(_batch([31, 42]), "d"*64, "coast")
        with TemporaryDirectory(dir=".") as directory:
            root = Path(directory)
            entry = _entry(scope, *_prepare(root, scope))
            paths = {entry["marker_digest"]: [root / "backup", root / "replica"]}

            def check(entries, copies=paths, **changes):
                grants = dict(allowed_refs=scope["allowed_refs"], allowed_orgs=["coast", "east"])
                return FlowStore.audit_retirement_inventory("coast", entries, copies, **dict(grants, **changes))

            for missing in (None, []):
                self.assertEqual(check(missing), dict(status="unknown"))
            self.assertEqual(check([entry], {})["batches"], ["unknown"])
            self.assertEqual(check([entry], allowed_refs=scope["allowed_refs"][:1]), dict(status="restricted"))
            self.assertEqual(check([entry], allowed_orgs=[]), dict(status="restricted"))
            self.assertEqual(check([dict(entry, org="east")]), dict(status="restricted"))
            for change in ({}, dict(marker_digest="0"*64), dict(checkpoint_digest="0"*64)):
                self.assertEqual(check([entry, dict(entry, **change)]), dict(status="conflict"))
            self.assertEqual(check([dict(entry, checkpoint_digest="0"*64)])["unresolved"], 1)
