from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_downstream_contacts import contact_sample
from jjamtong.tools.evidence_web.flow_join import (
    AssetUse, query_downstream_contacts, query_downstream_shared_users,
)


def shared_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_change_failure_downstream": evidence["componentChangeFailureDownstream"]})
    data, kw = contact_sample(prior)
    contacts = (query_downstream_contacts(data, **kw) if evidence is None else
                evidence["parallel"]["pm_core_downstream_contacts"]["synthetic"])
    link, asset = kw["mappings"][0]
    target = link.execution
    run = replace(target, service="ledger", deployment="batch", build="c"*64,
                  resource=("vm", "zone", "worker", "v2"))
    peer = AssetUse(replace(link, execution=run, source="probe", valid_from=9, valid_until=15,
                            collected_at=10),
                    replace(asset, service=run.service, deployment=run.deployment, source="registry",
                            valid_from=8, valid_until=11, collected_at=12), "second")
    return data, dict(kw, downstream_contacts_page=contacts, selected_use=AssetUse(link, asset, "second"),
                      shared_uses=[peer], shared_coverage="complete",
                      shared_grants={(r, asset.resource, "second") for r in (target, run)})


def shared_results(evidence):
    data, kw = shared_sample(evidence)
    peer, = kw["shared_uses"]
    run = peer.link.execution
    alternate = replace(run, build="alternate")
    stale = replace(peer, claim=replace(peer.claim, valid_until=9))
    other = replace(peer, link=replace(peer.link, execution=alternate))
    call = kw["downstream_contacts_page"]["selectedCall"]

    def query(**patch):
        return query_downstream_shared_users(data, **dict(kw, **patch))

    return dict(actual=query_downstream_shared_users(data), synthetic=query(),
                empty=query(shared_uses=[stale, replace(peer, generation="first")]),
                gap=query(shared_coverage="unknown"), missing=query(selected_use=None),
                late=query(shared_uses=[replace(peer, claim=replace(peer.claim, collected_at=13))]),
                conflict=query(shared_uses=[peer, other], shared_grants=kw["shared_grants"] |
                               {(alternate, peer.claim.resource, peer.generation)}),
                mismatch=query(downstream_contacts_page=dict(kw["downstream_contacts_page"], selectedCall=dict(
                    call, assetSourceSha256="0"*64))),
                restricted=query(shared_grants={g for g in kw["shared_grants"] if g[0] != run}))


class SharedUsersTest(unittest.TestCase):
    def test_shared_mapping(self):
        results = shared_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 1, "unknown"), (page["status"], page["count"], page["propagation"]))
        row, = page["references"]
        for key, value in (("service", b"ledger"), ("deployment", b"batch"), ("buildIdentity", b"c"*64),
                           ("linkSource", b"probe"), ("assetSource", b"registry")):
            self.assertEqual(sha256(value).hexdigest(), row[key+"Sha256"])
        self.assertEqual((9, 11, 10, 12), tuple(row[k] for k in (
            "validFrom", "validUntil", "linkKnownAt", "assetKnownAt")))
        self.assertEqual("empty", results["empty"]["status"])
        for key, status in (("gap", "partial"), ("missing", "partial"), ("late", "partial"),
                            ("conflict", "conflict"), ("mismatch", "unknown"), ("restricted", "restricted")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("references", results[key])
        self.assertEqual("late_shared_mapping", results["late"]["reason"])

    def test_scope_and_replay(self):
        data, kw = shared_sample()
        peer, = kw["shared_uses"]

        def query(**patch):
            return query_downstream_shared_users(data, **dict(kw, **patch))

        for key in ("organization", "environment"):
            other = replace(peer.link.execution, **{key: "foreign"})
            use = replace(peer, link=replace(peer.link, execution=other),
                          claim=replace(peer.claim, **{key: "foreign"}))
            self.assertEqual("empty", query(shared_uses=[use])["status"])
        self.assertEqual(1, query(shared_uses=[peer, peer, kw["selected_use"]])["count"])
        self.assertEqual("unknown", query(downstream_page=dict(kw["downstream_page"], knownAt=15))["status"])
        self.assertEqual("restricted", query(ownership_permissions=set())["status"])
        self.assertEqual("restricted", query(selected_use=replace(kw["selected_use"], generation="old"))["status"])
        self.assertEqual("partial", query(shared_uses=[replace(peer, generation="")])["status"])
