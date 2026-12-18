from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.test_audit_checkpoint_completion import _inputs
from tests.test_audit_pair_rotation import _generation
from tests.test_store_audit_outbox import audit_outbox_sample
from jjamtong.tools.evidence_web.flow_store import FlowStore


def _arguments(root, completed, batch):
    manifest, args, pair, saved = _generation(root, batch)
    params = dict(completion_path=root / "completion",
                  completion_sha256=completed["completionSha256"],
                  confirmed_receipts_sha256=completed["receiptsSha256"],
                  allowed_completions=[completed["completionSha256"]],
                  next_manifest=manifest, next_digest=saved["digest"],
                  next_primary=args["primary_path"], next_replica=args["replica_path"],
                  audits=args["audits"], received=[], allowed_refs=args["allowed_refs"])
    return params, pair, saved


def link_sample(evidence):
    prior = evidence["parallel"]["pm_ops_audit_completion_successor"]
    completed = prior["priorCompletion"]
    if (prior["origin"] != "synthetic" or prior["status"] != "rotated"
            or completed["status"] != "complete" or completed["redeliveryRequired"] is not False):
        raise ValueError("expected synthetic completion and successor")
    with TemporaryDirectory(dir=".") as directory:
        root = Path(directory)
        args, pair, saved = _arguments(root, completed, prior["synthetic"])
        marker = dict(schema="jjamtong.audit-completion.v1",
                      manifestSha256=completed["manifestSha256"],
                      receiptsSha256=completed["receiptsSha256"])
        raw = json.dumps(marker, sort_keys=True, separators=(",", ":")).encode()
        restarted = FlowStore(args["next_manifest"]).resume_audit_pair(
            args["next_digest"], args["next_primary"], args["next_replica"],
            args["audits"], [], allowed_refs=args["allowed_refs"])
        if (pair != prior["pair"] or saved != prior["saved"] or restarted != prior["restarted"]
                or sha256(raw).hexdigest() != completed["completionSha256"]
                or not FlowStore(args["completion_path"])._publish(raw)):
            raise ValueError("previous handoff mismatch")
        originals = {p: p.read_bytes() for p in root.iterdir()}
        link = root / "link"

        def reopen(**changes):
            return FlowStore(link).audit_successor_link(**dict(args, **changes))

        with patch.object(FlowStore, "_publish", side_effect=OSError):
            failure = reopen(publish=True)
        if (failure.get("reason") != "write_error" or link.exists()
                or any(p.read_bytes() != raw for p, raw in originals.items())):
            raise ValueError("failed publication changed original")
        published = reopen(publish=True)
        args["link_sha256"] = published["linkSha256"]
        restored = reopen()
        if (published != restored or restored["batch"] != prior["synthetic"]
                or any(p.read_bytes() != raw for p, raw in originals.items())):
            raise ValueError("link restart mismatch")
        return dict(origin="synthetic", priorCompletion=completed, pair=pair, saved=saved,
                    receiptSource="synthetic_digest_replay", synthetic=restored["batch"],
                    published=published, restarted=restored, failure=failure,
                    missing=reopen(next_manifest=root / "missing"),
                    unconfirmed=reopen(confirmed_receipts_sha256=None),
                    restricted=reopen(allowed_completions=[]),
                    matched=reopen(received=args["audits"]))


def _batch(numbers):
    refs = ["%08d-0000-4000-8000-000000000000" % n for n in numbers]
    return dict(status="ready", records=audit_outbox_sample(refs), duplicate=[], conflict=[])


class SuccessorLinkTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory(dir=".")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.completed = self.complete(self.root, 9)
        self.batch = _batch([1, 2, 3])
        self.args, self.pair, self.saved = _arguments(self.root, self.completed, self.batch)
        self.link = self.root / "link"

    def complete(self, root, n):
        older = root / "previous"
        older.mkdir()
        index, params, _, _ = _inputs(older, _batch([n]))
        params["completion_path"] = root / "completion"
        return FlowStore(index).audit_checkpoint_completion(
            received=params["audits"], publish=True, **params)

    def read(self, **changes):
        return FlowStore(self.link).audit_successor_link(**dict(self.args, **changes))

    def test_failure_retry_and_restart(self):
        prior = dict(origin="synthetic", priorCompletion=self.completed, status="rotated",
                     pair=self.pair, saved=self.saved, synthetic=self.batch,
                     restarted=dict(status="ready", selected="primary",
                                    verifiedCopies=2, batch=self.batch))
        result = link_sample(dict(parallel=dict(pm_ops_audit_completion_successor=prior)))
        self.assertEqual(result["matched"]["batch"]["records"], [])
        self.assertEqual(result["missing"]["reason"], "invalid_manifest")
        self.assertEqual(result["unconfirmed"]["status"], "unknown")
        self.assertEqual(result["restricted"], {"status": "restricted"})

    def test_fresh_receipts_and_access(self):
        pin = self.read(publish=True)["linkSha256"]
        self.args["link_sha256"] = pin
        rows = self.batch["records"]
        self.assertEqual(self.read(received=rows[1:])["batch"]["records"], rows[:1])
        self.assertEqual(self.read(received=None), {"status": "unknown"})
        self.assertEqual(self.read(received=rows * 2), {"status": "partial"})
        self.assertEqual(self.read(allowed_refs=self.args["allowed_refs"][1:]),
                         {"status": "restricted"})
        self.link.write_bytes(b"invalid")
        self.assertEqual(self.read()["reason"], "invalid_link")

    def test_other_completed_batch(self):
        pin = self.read(publish=True)["linkSha256"]
        other = self.root / "elsewhere"
        other.mkdir()
        marker = self.complete(other, 8)
        self.args.update(completion_path=other / "completion", link_sha256=pin,
                         completion_sha256=marker["completionSha256"],
                         confirmed_receipts_sha256=marker["receiptsSha256"],
                         allowed_completions=[marker["completionSha256"]])
        self.assertEqual(self.read()["reason"], "link_mismatch")
        self.assertEqual(self.read(publish=True)["reason"], "occupied")
        self.assertEqual(sha256(self.link.read_bytes()).hexdigest(), pin)
