"""Independent synthetic expectations for T11 deployment/runtime evidence."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest

from .model import Claim, ClaimLog, EntityKind, EntityRef, EvidenceMode, EvidenceRef, QueryRequest, RelationKind


ROOT = Path(__file__).resolve().parents[2]
INPUT = ROOT / "specs/examples/deployment-runtime-evidence-v1.json"
EXPECTED = ROOT / "specs/examples/deployment-runtime-evidence-expected-v1.json"
TENANT = "synthetic-tenant"


class DeploymentRuntimeContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.input = json.loads(INPUT.read_text())
        expected = json.loads(EXPECTED.read_text())
        cls.expected = expected["expected"]
        cls.expected_provenance = expected["provenance"]
        cls.refs = {
            name: EntityRef(EntityKind[value["kind"]], TENANT, value["provider"],
                            value["nativeId"], value.get("incarnation", ""))
            for name, value in cls.input["entities"].items()
        }
        cls.log = ClaimLog()
        for item in cls.input["claims"]:
            cls.log.append(Claim(
                claim_id=item["id"],
                tenant=TENANT,
                subject=cls.refs[item["subject"]],
                relation=RelationKind[item["relation"]],
                object=cls.refs[item["object"]],
                mode=EvidenceMode[item["mode"]],
                evidence=EvidenceRef(TENANT, "synthetic-collector", "infra-snapshot", "record:" + item["id"]),
                valid_from=datetime.fromisoformat(item["validFrom"]),
                known_at=datetime.fromisoformat(item["knownAt"]),
                valid_to=datetime.fromisoformat(item["validTo"]) if item.get("validTo") else None,
            ))

    def query(self, name):
        item = self.input["queries"][name]
        relation_name = item["relation"]
        # Pass unsupported relation names to the model's request validator.
        relation = RelationKind.__members__.get(relation_name, relation_name)
        return self.log.query(QueryRequest(
            tenant=TENANT,
            subject=self.refs[item["subject"]],
            relation=relation,
            valid_at=datetime.fromisoformat(item["validAt"]),
            known_at=datetime.fromisoformat(item["knownAt"]),
            allowed_refs=frozenset(self.refs.values()),
            visibility_complete=item.get("visibilityComplete", True),
        ))

    def assert_query(self, name):
        result = self.query(name)
        self.assertEqual({
            "status": result.status,
            "claimIds": list(result.claim_ids),
            "targetIds": [value.native_id for value in result.object_refs],
            "providers": [value.provider for value in result.object_refs],
            "incarnations": [value.incarnation for value in result.object_refs],
            "reasons": list(result.reasons),
        }, self.expected[name], name)
        return result

    def assert_rejected_query(self, name):
        with self.assertRaises(ValueError) as raised:
            self.query(name)
        self.assertEqual(str(raised.exception), self.expected[name]["error"], name)

    def test_rolling_release_and_reused_pod_are_time_and_uid_scoped(self):
        self.assert_query("release-before")
        self.assert_query("release-after")
        self.assert_query("pod-before")
        self.assert_query("pod-after")

    def test_same_event_time_respects_the_knowledge_cutoff(self):
        self.assert_query("release-before-knowledge")
        result = self.assert_query("release-after")
        provenance_fields = ("claimId", "mode", "evidence", "validFrom", "validTo", "knownAt")
        actual_provenance = [
            {field: claim[field] for field in provenance_fields}
            for claim in result.to_dict()["claims"]
        ]
        self.assertEqual(actual_provenance, self.expected_provenance["release-after"])

    def test_ecs_replacement_requires_its_own_build_evidence(self):
        self.assert_query("ecs-task-before")
        self.assert_query("ecs-task-after")
        self.assert_query("ecs-runtime-before")
        self.assert_query("ecs-runtime-after")
        self.assert_query("ecs-runtime-build")
        self.assert_query("ecs-replacement-build")
        self.assert_query("ecs-replacement-pod")
        self.assert_rejected_query("ecs-host-applicability")

    def test_vm_asset_pod_endpoint_is_outside_the_typed_contract(self):
        self.assert_query("catalog-assets")
        self.assert_query("vm-runtime-build")
        self.assert_query("vm-pod-applicability")
        self.assert_query("pod-incomplete-visibility")
        pod_claim = self.assert_query("eks-pod").claims[0]
        with self.assertRaises(ValueError) as raised:
            replace(pod_claim, subject=self.refs["vmHost"])
        self.assertEqual(str(raised.exception), self.expected["vm-pod-endpoint"]["error"])

    def test_nearby_node_event_has_no_supported_causal_query(self):
        case = self.input["queries"]["unresolved-node-event"]
        request_at = datetime.fromisoformat(case["validAt"])
        node_event = case["nodeEvent"]
        node_event_at = datetime.fromisoformat(node_event["validAt"])
        self.assertLessEqual(timedelta(0), request_at - node_event_at)
        self.assertLess(request_at - node_event_at, timedelta(minutes=1))
        self.assert_query("pod-after")
        catalog = self.assert_query("catalog-assets")
        self.assertIn(self.refs[node_event["subject"]], catalog.object_refs)
        self.assert_rejected_query("unresolved-node-event")

    def test_cluster_scope_prevents_same_name_merge(self):
        self.assert_query("eks-pod")
        self.assert_query("generic-pod")
        self.assertNotEqual(self.refs["eksPod"], self.refs["genericPod"])


class RuntimeHostingContractTests(unittest.TestCase):
    def test_observed_workload_hosting_is_provider_independent(self):
        at = datetime.fromisoformat("2026-11-14T12:00:00+00:00")
        job = EntityRef(EntityKind.WORKLOAD, TENANT, "onprem-scheduler", "jobs/quarterly", "run-17")
        process = EntityRef(EntityKind.RUNTIME, TENANT, "runtime-observer", "process-42", "boot-3")
        claim = Claim(
            claim_id="job-process-observation",
            tenant=TENANT,
            subject=job,
            relation=RelationKind.HOSTS_RUNTIME,
            object=process,
            mode=EvidenceMode.OBSERVED,
            evidence=EvidenceRef(TENANT, "runtime-observer", "job-events", "record:process-start"),
            valid_from=at,
            known_at=at,
        )
        log = ClaimLog()
        log.append(claim)
        result = log.query(QueryRequest(
            tenant=TENANT,
            subject=job,
            relation=RelationKind.HOSTS_RUNTIME,
            valid_at=at,
            known_at=at,
            allowed_refs=frozenset({job, process}),
            visibility_complete=True,
        ))
        self.assertEqual(result.status, "MATCH")
        self.assertEqual(result.claim_ids, ("job-process-observation",))
        self.assertEqual(result.object_refs, (process,))

        with self.assertRaisesRegex(ValueError, "^relation endpoint mismatch$"):
            replace(claim, subject=replace(job, kind=EntityKind.RESOURCE))
        with self.assertRaisesRegex(ValueError, "^evidence mode is invalid for relation$"):
            replace(claim, mode=EvidenceMode.DECLARED)
