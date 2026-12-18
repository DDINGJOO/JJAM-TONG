"""Compare the saved claim, release and notes of a local continuation cycle."""

import argparse
import hashlib
import json
from pathlib import Path
import re

if __package__:
    from . import issue_dispatch as dispatch
else:
    import issue_dispatch as dispatch


MAX_BYTES = 256 * 1024
TOKEN = re.compile(r"[a-f0-9]{32}")


def _read(path):
    return dispatch._read_review_file(path, MAX_BYTES, "cycle")[0]


def _canonical(record):
    return json.dumps(record, sort_keys=True, allow_nan=False).encode()


def _validate_claim(claim, token):
    if (not claim or claim.get("token") != token or claim.get("status") != "planning_only"
            or not dispatch.COMMIT.fullmatch(claim.get("head", ""))
            or not dispatch.IDENTITY.fullmatch(claim.get("handoff_id", ""))
            or type(claim.get("started_at")) is not int or claim["started_at"] <= 0):
        raise ValueError("invalid claim")
    inputs = {k: v for k, v in claim.items() if k not in ("token", "started_at", "run_key")}
    if ({"finished_at", "notes_sha256", "action"} & inputs.keys()
            or hashlib.sha256(_canonical(inputs)).hexdigest() != claim.get("run_key")):
        raise ValueError("inconsistent claim")


def _inspect(state, token):
    claim_path = state / "claims" / (token + ".json")
    receipt_path = state / "runs" / (token + ".json")
    claim = dispatch._decode_record(_read(claim_path), "claim")
    _validate_claim(claim, token)
    active = dispatch._decode_record(_read(state / "active.json"), "owner")
    if active is not None:
        owner = active.get("token")
        if not TOKEN.fullmatch(owner):
            raise ValueError("invalid owner")
        if owner == token:
            if _canonical(active) != _canonical(claim):
                raise ValueError("owner changed")
            # Release writes the receipt before returning ownership. A crash in
            # this window still needs recovery, even if the notes already exist.
            return {"status": "unconfirmed", "reason": "owner_or_recovery_pending"}

    receipt = dispatch._decode_record(_read(receipt_path), "release")
    if receipt is None:
        return {"status": "unconfirmed", "reason": "missing_release"}
    action = receipt.pop("action", None)
    finished = receipt.pop("finished_at", None)
    digest = receipt.pop("notes_sha256", None)
    if (action not in ("finish", "park") or type(finished) is not int
            or finished < claim["started_at"] or _canonical(receipt) != _canonical(claim)):
        raise ValueError("inconsistent release")
    notes = _read(receipt_path.with_suffix(".md"))
    if not notes or not notes.decode().strip() or hashlib.sha256(notes).hexdigest() != digest:
        raise ValueError("inconsistent notes")
    return {"status": "recorded", "action": action, "head": claim["head"], "run_key": claim["run_key"],
            "handoff_id": claim["handoff_id"], "started_at": claim["started_at"],
            "finished_at": finished, "notes_sha256": digest}


def inspect_cycle(state, token):
    """Check record consistency only. No success, acceptance or liveness inference."""
    try:
        if not TOKEN.fullmatch(token):
            raise ValueError("invalid token")
        state = Path(state).absolute()
        result = _inspect(state, token)
        if result["status"] == "recorded" and _inspect(state, token) != result:
            raise ValueError("cycle changed")
        return result
    except (OSError, ValueError, TypeError, RecursionError):
        return {"status": "invalid", "reason": "cycle_evidence_unverified"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--token", required=True, help="local cycle identifier from claim")
    args = parser.parse_args(argv)
    result = inspect_cycle(args.state_dir, args.token)
    print(json.dumps(result, sort_keys=True))
    return {"recorded": 0, "unconfirmed": 1, "invalid": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
