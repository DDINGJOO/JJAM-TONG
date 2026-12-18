"""Verify concurrent graph diagnostics across the loss of a disposable primary."""
import argparse
import json
from pathlib import Path

from experiments.analysis_concurrency.probe import compare, pairs
from experiments.workspace_checks.failover import _source
from experiments.workspace_checks.lab import Lab
from experiments.workspace_checks.readers import _catalog
from jjamtong.platform.evidence.postgres import PREFIX
from jjamtong.tools.evidence_web.failover import FailoverReader
from jjamtong.tools.evidence_web.service import EvidenceWorkspace


def check_rejection(response, source):
    code, body = response
    if (code != 409 or source != "primary" or not isinstance(body, dict)
            or set(body) != {"error", "message"} or body["error"] != "VERSION_MISMATCH"
            or not isinstance(body["message"], str) or not body["message"].strip()):
        raise AssertionError("Expected a version error without activating the incomplete standby")


def check_rows(primary, partial, missing):
    if (len(set(primary)) != len(primary) or missing not in primary
            or partial != [key for key in primary if key != missing]):
        raise AssertionError("Expected exactly the selected call to be missing")


def rows(db):
    with db.connect() as conn:
        analysis = conn.execute("SELECT * FROM " + PREFIX + "analysis ORDER BY run_id").fetchall()
        calls = conn.execute("SELECT run_id, analyzer, ordinal FROM " + PREFIX
                             + "call ORDER BY run_id, analyzer, ordinal").fetchall()
    return analysis, calls


def remove_call(db, key):
    with db.connect() as conn:
        deleted = conn.execute("DELETE FROM " + PREFIX + "call WHERE tenant_id=%s "
                               "AND run_id=%s AND analyzer=%s AND ordinal=%s", (db.tenant, *key))
        if deleted.rowcount != 1:
            raise AssertionError("Expected one call in the disposable restore")


def run(inputs):
    groups = pairs(inputs)
    with Lab(inputs).open() as lab:
        archive = lab.dump()
        analysis, calls = rows(lab)
        if len(analysis) != len(inputs) or not calls:
            raise AssertionError("Need all analyses and at least one indexed call")
        with lab.restored(archive) as full, lab.restored(archive) as partial:
            if rows(full) != (analysis, calls) or rows(partial) != (analysis, calls):
                raise AssertionError("Restore differs before the counterexample")
            missing = calls[len(calls) // 2]
            remove_call(partial, missing)
            metadata, remaining = rows(partial)
            if metadata != analysis:
                raise AssertionError("The counterexample changed analysis metadata")
            check_rows(calls, remaining, missing)
            _catalog(partial, inputs)

            def endpoint(db):
                reader = FailoverReader(lab.store, db.store, lab.tenant)
                return reader, lab.serve(EvidenceWorkspace(reader, lab.tenant, catalog=reader))

            good, normal = endpoint(full)
            bad, negative = endpoint(partial)
            with normal as client, negative as rejected:
                _catalog(rejected, inputs)
                before = [compare(client, group) for group in groups]
                _source(client, "primary")
                lab.interrupt()
                # A catalog request needs no graph walk, so a missing edge cannot
                # trigger rejection through the selected path alone.
                response = rejected.get("/api/snapshots", {})
                check_rejection(response, bad.source)
                after = [compare(client, group) for group in groups]
                _source(client, "standby")
                if before != after:
                    raise AssertionError("Graph outcomes changed across failover")
                return {"primary": before, good.source: after, "calls": len(calls),
                        "remaining": len(remaining), "incompleteStatus": response[0]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("indexes", nargs=4, type=Path)
    print(json.dumps(run([json.loads(p.read_bytes()) for p in parser.parse_args().indexes])))
