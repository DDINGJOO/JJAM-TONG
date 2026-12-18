from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_successor_link import _arguments, _batch
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _marker(root, manifest, receipts):
    raw = json.dumps(dict(schema="jjamtong.audit-completion.v1", manifestSha256=manifest,
                          receiptsSha256=receipts), sort_keys=True, separators=(",", ":")).encode()
    if not FlowStore(root / "completion")._publish(raw):
        raise ValueError("occupied")
    return dict(status="complete", redeliveryRequired=False, manifestSha256=manifest,
                receiptsSha256=receipts, completionSha256=sha256(raw).hexdigest())


def _branch(root, completed, batch):
    root.mkdir()
    args, pair, saved = _arguments(root, completed, batch)
    args["completion_path"] = root.parent / "completion"
    link = root / "link"
    result = FlowStore(link).audit_successor_link(publish=True, **args)
    branch = dict(link_path=link, link_sha256=result["linkSha256"],
                  **{k: v for k, v in args.items() if k.startswith("next_")})
    return branch, result, pair, saved


def _params(root, completed, branches, rows):
    return dict(branches=branches, completion_path=root / "completion",
                completion_sha256=completed["completionSha256"],
                confirmed_receipts_sha256=completed["receiptsSha256"],
                allowed_completions=[completed["completionSha256"]],
                allowed_refs=[r["auditRef"] for r in rows], audits=rows, received=rows[-1:])


def merge_sample(prior):
    completed = prior["priorCompletion"]
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        if (prior["origin"] != "synthetic" or completed != _marker(
                root, completed["manifestSha256"], completed["receiptsSha256"])):
            raise ValueError("completion mismatch")
        batch = prior["synthetic"]
        left, result, pair, saved = _branch(root / "left", completed, batch)
        if (result != prior["published"] or result != prior["restarted"]
                or pair != prior["pair"] or saved != prior["saved"]):
            raise ValueError("link mismatch")
        rows = batch["records"] + _batch([81, 82])["records"]
        right, *_ = _branch(root / "right", completed, dict(batch, records=rows[-3:]))
        args = _params(root, completed, [left, right], rows)
        originals = {p: p.read_bytes() for p in root.glob("**/*") if p.is_file()}
        path = root / "merged"

        def merge(**changes):
            return FlowStore(path).merge_audit_successors(**dict(args, **changes))

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = merge()
        if path.exists() or failure.get("reason") != "write_error":
            raise ValueError("unexpected write result")
        saved = merge()
        restarted = FlowStore(path).resume_audit_outbox(
            saved["digest"], rows, args["received"], allowed_refs=args["allowed_refs"])
        expected = sorted(rows[:-1], key=lambda row: row["auditRef"])
        if (restarted != dict(batch, records=expected)
                or any(p.read_bytes() != raw for p, raw in originals.items())):
            raise ValueError("restart mismatch")
        return dict(origin="synthetic", receiptSource="synthetic_digest_replay",
                    links=[left["link_sha256"], right["link_sha256"]], priorCompletion=completed,
                    failure=failure, saved=saved, restarted=restarted, synthetic=restarted,
                    restricted=merge(allowed_refs=[]), unknown=merge(received=None),
                    matched=merge(received=rows))


class MergeSuccessorsTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=".")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.completed = _marker(self.root, "1" * 64, "2" * 64)
        self.batch = _batch([1, 2])
        self.left, self.result, self.pair, self.saved = _branch(
            self.root / "one", self.completed, self.batch)
        self.path = self.root / "out"

    def test_retry_restart_and_access(self):
        result = merge_sample(dict(origin="synthetic", priorCompletion=self.completed,
                                   synthetic=self.batch, published=self.result,
                                   restarted=self.result, pair=self.pair, saved=self.saved))
        self.assertEqual(result["saved"]["count"], 3)
        self.assertEqual(result["restricted"], dict(status="restricted"))
        self.assertEqual(result["unknown"], dict(status="unknown"))
        self.assertEqual(result["matched"], dict(status="matched"))

    def test_disagreement_even_after_receipt(self):
        rows = self.batch["records"]
        right, *_ = _branch(self.root / "two", self.completed,
                            dict(self.batch, records=[dict(rows[-1], atUnix=88)]))
        params = _params(self.root, self.completed, [self.left, right], rows)
        self.assertEqual(FlowStore(self.path).merge_audit_successors(**params)["status"], "unknown")
        self.assertFalse(self.path.exists())

    def test_other_completion_and_revocation(self):
        other = self.root / "other"
        other.mkdir()
        marker = _marker(other, "3" * 64, "2" * 64)
        rows = self.batch["records"]
        right, *_ = _branch(other / "two", marker, dict(self.batch, records=rows[1:]))
        params = _params(self.root, self.completed, [self.left, right], rows)
        merge = FlowStore(self.path).merge_audit_successors
        self.assertEqual(merge(**params)["reason"], "link_mismatch")
        self.assertEqual(merge(**dict(params, allowed_completions=[])), dict(status="restricted"))
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
