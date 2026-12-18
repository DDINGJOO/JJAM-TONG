from dataclasses import replace
from hashlib import sha256
import unittest

from tests.test_component_change_deployments import deployment_sample
from jjamtong.tools.evidence_web.flow_join import (
    ChangeReplacement, query_component_change_deployments, query_component_change_replacement,
)


def replacement_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_site_changes": evidence["componentSiteChanges"]})
    data, kw = deployment_sample(prior)
    page = (query_component_change_deployments(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_change_deployments"]["synthetic"])
    first = kw["deployments"][0]
    previous = first.link.execution
    selected = next(row for row in page["references"]
                    if row["deploymentSha256"] == sha256(previous.deployment.encode()).hexdigest())
    run = replace(previous, deployment="next", build="9"*64, resource=("kubernetes", "west", "pod-2"))
    link = replace(first.link, execution=run, valid_from=10, valid_until=16, collected_at=11)
    claim = replace(first.claims[0], deployment=run.deployment, resource=("west", "queue", "next"),
                    source="mapping-v2", valid_from=10)
    manifest = replace(first.manifest, execution=run, source="release-v2", collected_at=12)
    successor = replace(first, link=link, claims=(claim,), manifest=manifest)
    kw["deployment_grants"].add((first.repository, run))
    kw["deployment_asset_grants"].add((run.organization, run.environment, claim.resource))
    return data, dict(kw, deployments_page=page, selected_deployment=selected,
                      replacements=[ChangeReplacement(previous, successor)], replacement_coverage="complete")


def replacement_results(evidence):
    data, kw = replacement_sample(evidence)
    event = kw["replacements"][0]
    item = event.successor

    def query(**patch):
        return query_component_change_replacement(data, **dict(kw, **patch))

    def changed(**patch):
        return replace(event, successor=replace(item, **patch))

    excluded = changed(manifest=replace(item.manifest, changes=("unrelated",)))
    return dict(actual=query_component_change_replacement(data), synthetic=query(),
                excluded=query(replacements=[excluded]), empty=query(replacements=[]),
                conflict=query(replacements=[event, excluded]), gap=query(replacement_coverage="unknown"),
                missing=query(replacements=[changed(manifest=None)]),
                late=query(replacements=[changed(manifest=replace(item.manifest, collected_at=13))]),
                mismatch=query(selected_deployment=dict(kw["selected_deployment"], assetKnownAt=0)),
                restricted=query(deployment_grants=kw["deployment_grants"] - {(item.repository, item.link.execution)}))


class ChangeReplacementTest(unittest.TestCase):
    def test_change_state(self):
        results = replacement_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        for name, state in (("synthetic", "retained"), ("excluded", "excluded")):
            page = results[name]
            self.assertEqual(("complete", state, 9, 10, "unknown", "unknown"),
                             tuple(page[k] for k in ("status", "changeState", "deploymentAt",
                                                     "replacementAt", "rollbackIntent", "incidentResolution")))
            before, after = page["selectedDeployment"], page["references"][0]
            self.assertEqual(sha256(b"export-canary").hexdigest(), before["deploymentSha256"])
            self.assertEqual(sha256(b"next").hexdigest(), after["deploymentSha256"])
            self.assertEqual(sha256(b"release-v2").hexdigest(), after["manifestSourceSha256"])
            self.assertEqual(sha256(b"mapping-v2").hexdigest(), after["assetSourceSha256"])
            self.assertNotEqual(before["assetSha256"], after["assetSha256"])
        for case, reason in (("conflict", "ambiguous_replacement"), ("empty", "no_replacement"),
                             ("missing", "missing_manifest"), ("late", "late_manifest"),
                             ("mismatch", "unverified_deployment"), ("gap", "replacement_gap")):
            self.assertEqual(reason, results[case]["reason"])
            self.assertNotIn("changeState", results[case])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])

    def test_history_scope(self):
        data, kw = replacement_sample()
        event = kw["replacements"][0]
        item = event.successor

        def query(*items, **patch):
            return query_component_change_replacement(
                data, **dict(kw, replacements=[replace(event, successor=i) for i in items], **patch))

        others = [replace(item, repository="other")]
        for patch in (dict(organization="other"), dict(environment="stage"), dict(service="export-beta")):
            others.append(replace(item, link=replace(item.link, execution=replace(item.link.execution, **patch))))
        self.assertEqual("empty", query(*others)["status"])
        self.assertEqual(1, query(*others, item, item)["count"])
        expired = replace(item.claims[0], valid_from=8, valid_until=10)
        self.assertEqual("missing_asset", query(replace(item, claims=(expired,)))["reason"])
        self.assertEqual("restricted", query(item, deployment_asset_grants={
            (c.organization, c.environment, c.resource) for d in kw["deployments"] for c in d.claims})["status"])
        self.assertEqual("unverified_deployment", query(item, deployments_page={})["reason"])
