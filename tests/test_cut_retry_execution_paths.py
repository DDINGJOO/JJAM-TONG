from dataclasses import replace
import unittest
from unittest.mock import patch

from tests.test_cut_consumer_successor import successor_inputs
from tests.test_cut_interval_retry_lineage import digest, lineage_inputs
from jjamtong.tools.evidence_web.flow_join import (
    RetryExecutionMapping, query_cut_interval_retry_lineage, query_cut_retry_execution_paths,
)


def path_inputs(evidence=None):
    previous = None if evidence is None else dict(evidence, parallel={
        "pm_core_cut_interval_request_outcomes": evidence["componentDependencyCutIntervalRequestOutcomes"]})
    data, kw = lineage_inputs(previous)
    page = (query_cut_interval_retry_lineage(data, **kw) if evidence is None else
            evidence["parallel"]["pm_core_cut_interval_retry_lineage"]["converging"])
    uses = kw["retired_use"], kw["successor_uses"][0]
    rows = [RetryExecutionMapping(row.request, use) for row, use in zip(kw["retry_pair"], uses)]
    return data, dict(kw, lineage_page=page, execution_mappings=rows, execution_coverage="complete",
                      retry_execution_grants=set(kw["retry_grants"]))


def unchanged_build_inputs(evidence=None):
    # Vary only the synthetic input factory. Rebuild every dependent page through
    # its real producer, including team grants, event records and request lineage.
    data, kw = successor_inputs(evidence)
    use, = kw["successor_uses"]
    run = replace(use.link.execution, build=kw["retired_use"].link.execution.build)
    kw["successor_uses"] = [replace(use, link=replace(use.link, execution=run))]
    kw["successor_requests"] = [replace(r, execution=run) for r in kw["successor_requests"]]
    kw["successor_grants"] = {(run, *grant[1:]) for grant in kw["successor_grants"]}
    return data, kw


def sample(evidence=None):
    data, kw = path_inputs(evidence)
    left, right = kw["execution_mappings"]
    first, _, ok, _ = kw["interval_requests"]
    replay = {k: v for k, v in kw.items() if k not in (
        "lineage_page", "execution_mappings", "execution_coverage", "retry_execution_grants")}
    independent = (query_cut_interval_retry_lineage(data, **dict(replay, retry_pair=(first, ok)))
                   if evidence is None else evidence["parallel"]["pm_core_cut_interval_retry_lineage"]["independent"])

    def query(**patches):
        return query_cut_retry_execution_paths(data, **dict(kw, **patches))

    with patch("tests.test_cut_successor_owners.successor_inputs", unchanged_build_inputs):
        other, args = path_inputs()
    return dict(actual=query_cut_retry_execution_paths(data), converging=query(),
                sameBuild=query_cut_retry_execution_paths(other, **args),
                independent=query(retry_pair=(first, ok), lineage_page=independent),
                missing=query(retry_records=[]), gap=query(execution_mappings=[left]),
                conflict=query(execution_mappings=[left, right, replace(right, use=left.use)]),
                mismatch=query(lineage_page={}), restricted=query(retry_execution_grants=set()))


class RetryPathsTest(unittest.TestCase):
    def test_comparison(self):
        result = sample()
        self.assertEqual("missing_scope", result["actual"]["reason"])
        for key, changed in (("converging", True), ("sameBuild", False)):
            page = result[key]
            self.assertEqual(("complete", changed, True, True, "unknown", "unknown"),
                             tuple(page[k] for k in ("status", "buildChanged", "deploymentChanged",
                                                     "assetChanged", "causation", "recovery")))
            old, new = page["prior"], page["following"]
            self.assertEqual((13, 14), (old["occurredAt"], new["occurredAt"]))
            self.assertEqual((14, 14), (old["validUntil"], new["validFrom"]))
            self.assertEqual((digest("delayed"), digest("new-14")),
                             (old["referenceSha256"], new["referenceSha256"]))
            self.assertEqual(digest("new"), new["deploymentSha256"])
            self.assertEqual(digest("switch"), new["linkSourceSha256"])
            self.assertEqual(digest("new-claim"), new["assetSourceSha256"])
            self.assertEqual(digest("rebuild") if changed else old["buildIdentitySha256"],
                             new["buildIdentitySha256"])
        for key, reason in (("independent", "independent_request"), ("missing", "missing_retry_evidence"),
                            ("gap", "execution_mapping_gap"), ("conflict", "ambiguous_execution_path"),
                            ("mismatch", "unverified_retry_lineage")):
            self.assertEqual(reason, result[key]["reason"])
            self.assertNotIn("prior", result[key])
        self.assertEqual({"origin": "synthetic", "status": "restricted"}, result["restricted"])

    def test_binding(self):
        data, kw = path_inputs()
        left, right = kw["execution_mappings"]
        use = right.use
        for change in (replace(use, claim=replace(use.claim, valid_from=15)),
                       replace(use, link=replace(use.link, valid_until=14)),
                       replace(use, claim=replace(use.claim, organization="another")),
                       replace(use, claim=replace(use.claim, environment="another")),
                       replace(use, link=replace(use.link, execution=left.use.link.execution))):
            rows = [left, replace(right, use=change)]
            result = query_cut_retry_execution_paths(data, **dict(kw, execution_mappings=rows))
            self.assertEqual("execution_binding_mismatch", result["reason"])
        for grant in ("retry_grants", "execution_grants", "retry_execution_grants", "interval_request_grants"):
            result = query_cut_retry_execution_paths(data, **dict(kw, **{grant: set()}))
            self.assertEqual("restricted", result["status"])
