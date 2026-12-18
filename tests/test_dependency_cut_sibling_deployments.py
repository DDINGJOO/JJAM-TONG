from dataclasses import replace
import unittest

from tests.test_dependency_cut_contacts import contact_inputs, cut_contacts_sample, digest, version
from jjamtong.tools.evidence_web.flow_join import (
    query_dependency_common_edges, query_dependency_component_paths, query_dependency_cut_assets,
    query_dependency_cut_contacts, query_dependency_cut_sibling_deployments,
)


def grant(use):
    return use.link.execution, use.claim.resource, use.generation


def sibling_sample(evidence=None):
    previous = None if evidence is None else dict(
        evidence, parallel={"pm_core_dependency_cut_assets": evidence["componentDependencyCutAssets"]})
    data, kw = cut_contacts_sample(previous)
    contacts = (query_dependency_cut_contacts(data, **kw) if evidence is None else
                evidence["parallel"]["pm_core_dependency_cut_contacts"]["converging"])
    observed = kw["dependency_uses"][1]
    run = replace(observed.link.execution, deployment="canary", resource=("eks", "central", "pod-8"))
    candidate = replace(observed, link=replace(observed.link, execution=run, source="pod-record"),
                        claim=replace(observed.claim, deployment=run.deployment, source="disk-record"))
    return data, dict(kw, cut_contacts_page=contacts, sibling_uses=[candidate],
                      sibling_coverage="complete", sibling_grants={grant(candidate)})


def sibling_results(evidence):
    data, kw = sibling_sample(evidence)
    candidate, = kw["sibling_uses"]
    late = replace(candidate, claim=replace(candidate.claim, collected_at=kw["cut_contacts_page"]["knownAt"] + 1))
    changed = replace(candidate, generation="replacement")

    def query(**patch):
        return query_dependency_cut_sibling_deployments(data, **dict(kw, **patch))

    return dict(actual=query_dependency_cut_sibling_deployments(data), converging=query(),
                empty=query(sibling_uses=[]), gap=query(sibling_coverage="unknown"),
                late=query(sibling_uses=[late]), mismatch=query(cut_contacts_page={}),
                conflict=query(sibling_uses=[changed], sibling_grants={grant(changed)}),
                restricted=query(sibling_grants=set()))


class SiblingDeploymentsTest(unittest.TestCase):
    def test_candidate_not_failure(self):
        results = sibling_results(None)
        self.assertEqual("missing_scope", results["actual"]["reason"])
        page = results["converging"]
        self.assertEqual("complete", page["status"])
        self.assertEqual({"after"}, set(page["sides"]))
        side = page["sides"]["after"]
        self.assertEqual(digest("green"), side["observedCall"]["deploymentSha256"])
        candidate, = side["candidates"]
        self.assertEqual("inspection_candidate", candidate["status"])
        self.assertEqual("unknown", candidate["request"])
        self.assertEqual(digest("canary"), candidate["deploymentSha256"])
        self.assertTrue(candidate["sharedWithObserved"])
        self.assertEqual(digest("pod-record"), candidate["linkSourceSha256"])
        self.assertEqual(digest("disk-record"), candidate["assetSourceSha256"])
        self.assertEqual(side["observedCall"]["generationSha256"], candidate["generationSha256"])
        self.assertEqual("empty", results["empty"]["status"])
        for key, status in (("gap", "partial"), ("late", "partial"), ("mismatch", "unknown"),
                            ("conflict", "conflict"), ("restricted", "restricted")):
            self.assertEqual(status, results[key]["status"])
            self.assertNotIn("sides", results[key])

    def test_scope_and_generation(self):
        data, kw = sibling_sample()
        candidate, = kw["sibling_uses"]

        def query(**patch):
            return query_dependency_cut_sibling_deployments(data, **dict(kw, **patch))

        for field in ("organization", "environment", "service", "build"):
            run = replace(candidate.link.execution, **{field: "elsewhere"})
            other = replace(candidate, link=replace(candidate.link, execution=run))
            self.assertEqual("empty", query(sibling_uses=[other])["status"])
        expired = replace(candidate, generation="former", claim=replace(
            candidate.claim, valid_from=0, valid_until=candidate.claim.valid_from))
        self.assertEqual(query(), query(sibling_uses=[expired, candidate, candidate]))
        separate = replace(candidate, generation="new", claim=replace(candidate.claim, resource=("west", "disk", "x")))
        result = query(sibling_uses=[separate], sibling_grants={grant(separate)})
        self.assertFalse(result["sides"]["after"]["candidates"][0]["sharedWithObserved"])
        self.assertEqual("restricted", query(cut_team_grants=set())["status"])
        self.assertEqual("unverified_cut_assets", query(cut_page={})["reason"])

    def test_partial_bypass_cannot_create_candidate(self):
        data, kw = sibling_sample()
        args = {k: v for k, v in kw.items() if not k.startswith(("sibling_", "cut_")) and
                k not in ("paths_page", "common_page", "selected_cut", "selected_side", "reached_version_sha256")}
        graphs = []
        for i, graph in enumerate(args["declarations"]):
            shared, middle, changed, _ = graph.inventory.components
            edges = ((None, middle), (middle, shared), (middle, changed))
            graphs.append(replace(graph, edges=edges + (((None, shared),) if i else ())))
        args["declarations"] = graphs
        args["paths_page"] = query_dependency_component_paths(data, **args)
        page = query_dependency_common_edges(data, **args)
        edge, = version(page, "before", "1")["commonEdges"]
        args.update(common_page=page, selected_side="before", reached_version_sha256=digest("1"), selected_cut=edge)
        args = contact_inputs(args, query_dependency_cut_assets(data, **args))
        args["cut_contacts_page"] = query_dependency_cut_contacts(data, **args)
        result = query_dependency_cut_sibling_deployments(data, **args, sibling_coverage="complete",
                                                          sibling_uses=kw["sibling_uses"], sibling_grants=set())
        self.assertEqual({"before"}, set(result["sides"]))
        self.assertEqual("empty", result["status"])
