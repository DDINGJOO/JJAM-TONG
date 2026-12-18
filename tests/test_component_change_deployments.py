from dataclasses import replace
from hashlib import sha256
import json
import unittest

from tests.test_component_site_changes import change_sample
from jjamtong.tools.evidence_web.flow_join import (
    ChangeDeployment, query_component_change_deployments, query_component_site_changes,
)


def deployment_sample(evidence=None):
    prior = None if evidence is None else dict(
        evidence, parallel={"pm_core_component_caller_sites": evidence["componentCallerSites"]})
    data, kw = change_sample(prior)
    page = (query_component_site_changes(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_component_site_changes"]["synthetic"])
    selected = next(r for r in page["references"] if r["changeSha256"] == sha256(b"rev-a").hexdigest())
    source = kw["change_manifest"]
    repo = "acme/library"
    grants = {(repo, source.execution)}
    assets = set()
    candidates = []
    for name, letter in (("export", "d"), ("archive", "e"), ("search", "f")):
        run = replace(source.execution, service=name, deployment=name+"-canary", build=letter*64,
                      resource=("kubernetes", "east", name))
        link = replace(kw["impact_links"][0], execution=run, source="monitor")
        claim = replace(kw["impact_assets"][0][1], service=name, deployment=run.deployment,
                        resource=("east", "queue", name), source="inventory", valid_from=8,
                        valid_until=12, collected_at=11)
        manifest = replace(source, execution=run, source="builder-"+name,
                           changes=("rev-b",) if name == "search" else ("rev-a",))
        candidates.append(ChangeDeployment(repo, link, manifest, (claim,)))
        grants.add((repo, run))
        assets.add((run.organization, run.environment, claim.resource))
    return data, dict(kw, changes_page=page, selected_change=selected, repository=repo,
                      deployments=candidates, deployment_grants=grants,
                      deployment_asset_grants=assets, deployment_coverage="complete")


def deployment_results(evidence):
    data, kw = deployment_sample(evidence)
    first, second, other = kw["deployments"]

    def query(**changes):
        return query_component_change_deployments(data, **dict(kw, **changes))

    return dict(actual=query_component_change_deployments(data), synthetic=query(),
                empty=query(deployments=[other]), gap=query(deployment_coverage="partial"),
                missing=query(deployments=[second, replace(first, manifest=None)]),
                late=query(deployments=[replace(first, manifest=replace(first.manifest, collected_at=13))]),
                mismatch=query(selected_change=dict(kw["selected_change"], collectedAt=1)),
                restricted=query(deployment_grants=set()))


class ChangeDeploymentsTest(unittest.TestCase):
    def test_other_builds(self):
        results = deployment_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["synthetic"]
        self.assertEqual(("complete", 2, 9, "unknown", "unknown"),
                         tuple(page[k] for k in ("status", "count", "deploymentAt", "propagation", "causation")))
        def digest(s):
            return sha256(s.encode()).hexdigest()
        for name, letter in (("export", "d"), ("archive", "e")):
            row = next(r for r in page["references"] if r["deploymentSha256"] == digest(name+"-canary"))
            self.assertEqual(digest(letter*64), row["buildIdentitySha256"])
            self.assertEqual(digest(json.dumps(["east", "queue", name], separators=(",", ":"))), row["assetSha256"])
            self.assertEqual(digest("builder-"+name), row["manifestSourceSha256"])
            self.assertEqual(digest("monitor"), row["linkSourceSha256"])
            self.assertEqual(digest("inventory"), row["assetSourceSha256"])
        self.assertEqual("empty", results["empty"]["status"])
        self.assertEqual(dict(origin="synthetic", status="restricted"), results["restricted"])
        for key, reason in (("missing", "missing_manifest"), ("gap", "deployment_gap"),
                            ("late", "late_manifest"), ("mismatch", "unverified_change")):
            self.assertEqual(reason, results[key]["reason"])
            self.assertNotIn("references", results[key])

    def test_scope_and_validity(self):
        data, kw = deployment_sample()
        item, second, other = kw["deployments"]
        def query(**patch):
            return query_component_change_deployments(data, **dict(kw, **patch))
        link = item.link
        excluded = [replace(item, repository="unrelated"),
                    replace(item, link=replace(link, valid_from=7, valid_until=9)),
                    replace(item, claims=(replace(item.claims[0], valid_until=9),))]
        for patch in (dict(organization="foreign"), dict(environment="dev"),
                      dict(build=kw["change_manifest"].execution.build)):
            excluded.append(replace(item, link=replace(link, execution=replace(link.execution, **patch))))
        self.assertEqual("empty", query(deployments=excluded)["status"])
        self.assertEqual(1, query(deployments=[second, second, other])["count"])
        self.assertEqual("missing_manifest", query(deployments=[replace(item, manifest=second.manifest)])["reason"])
        self.assertEqual("unverified_change", query(changes_page=dict(kw["changes_page"], knownAt=1))["reason"])
        for k in ("change_grants", "deployment_asset_grants", "deployment_grants"):
            self.assertEqual(dict(origin="synthetic", status="restricted"), query(**{k: set()}))
