"""Independent synthetic expectations for T11 deployment/runtime evidence."""
from dataclasses import replace
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest

from .model import (ApplicabilityEvidence, Claim, ClaimLog, EntityKind, EntityRef,
                    EvidenceMode, EvidenceRef, NodeEvent, QueryRequest, RelationKind, RequestNodeQuery)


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
        cls.expected_applicability = expected["applicabilityEvidence"]
        cls.expected_request_node = expected["requestNodeEvidence"]
        cls.refs = {
            name: EntityRef(EntityKind[value["kind"]], TENANT, value["provider"],
                            value["nativeId"], value.get("incarnation", ""))
            for name, value in cls.input["entities"].items()
        }
        cls.log = ClaimLog()
        cls.claims = {}
        for item in cls.input["claims"]:
            evidence = item.get("evidence", {"provider": "synthetic-collector", "nativeId": "infra-snapshot",
                                             "originalRef": "record:" + item["id"]})
            claim = Claim(
                claim_id=item["id"],
                tenant=TENANT,
                subject=cls.refs[item["subject"]],
                relation=RelationKind[item["relation"]],
                object=cls.refs[item["object"]],
                mode=EvidenceMode[item["mode"]],
                evidence=EvidenceRef(TENANT, evidence["provider"], evidence["nativeId"], evidence["originalRef"]),
                valid_from=datetime.fromisoformat(item["validFrom"]),
                known_at=datetime.fromisoformat(item["knownAt"]),
                valid_to=datetime.fromisoformat(item["validTo"]) if item.get("validTo") else None,
            )
            cls.log.append(claim)
            cls.claims[item["id"]] = claim
        cls.events = {}
        for name, item in cls.input["nodeEvents"].items():
            evidence = item["evidence"]
            cls.events[name] = NodeEvent(
                cls.refs[item["node"]], EvidenceRef(TENANT, evidence["provider"], evidence["nativeId"], evidence["originalRef"]),
                datetime.fromisoformat(item["validAt"]), datetime.fromisoformat(item["knownAt"]),
            )
        cls.applicability = {}
        for name, item in cls.input["applicabilityEvidence"].items():
            evidence = item["evidence"]
            record = ApplicabilityEvidence(
                subject=cls.refs[item["subject"]],
                relation=RelationKind[item["relation"]],
                applicable=item["applicable"],
                evidence=EvidenceRef(TENANT, evidence["provider"], evidence["nativeId"], evidence["originalRef"]),
                valid_from=datetime.fromisoformat(item["validFrom"]),
                known_at=datetime.fromisoformat(item["knownAt"]),
                valid_to=datetime.fromisoformat(item["validTo"]) if "validTo" in item else None,
            )
            cls.log.append_applicability(record)
            cls.applicability[name] = record

    def request(self, name):
        item = self.input["queries"][name]
        relation_name = item["relation"]
        # Pass unsupported relation names to the model's request validator.
        relation = RelationKind.__members__.get(relation_name, relation_name)
        return QueryRequest(
            tenant=TENANT,
            subject=self.refs[item["subject"]],
            relation=relation,
            valid_at=datetime.fromisoformat(item["validAt"]),
            known_at=datetime.fromisoformat(item["knownAt"]),
            allowed_refs=frozenset(self.refs.values()),
            visibility_complete=item.get("visibilityComplete", True),
            allowed_applicability_refs=frozenset(
                self.applicability[key].evidence for key in item.get("allowedApplicability", ())
            ),
        )

    def query(self, name):
        return self.log.query(self.request(name))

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

    def node_query(self, name):
        item = self.input["requestNodeQueries"][name]
        evidence = {name: claim.evidence for name, claim in self.claims.items()}
        evidence.update({name: event.evidence for name, event in self.events.items()})
        return RequestNodeQuery(
            **{name: self.refs[item[name]] for name in ("request", "service", "deployment", "workload", "pod")},
            event=self.events[item["event"]], valid_at=datetime.fromisoformat(item["validAt"]),
            known_at=datetime.fromisoformat(item["knownAt"]),
            allowed_refs=frozenset(ref for name, ref in self.refs.items()
                                   if name not in item.get("restrictedEntities", ())),
            allowed_evidence_refs=frozenset(ref for name, ref in evidence.items()
                                            if name not in item.get("restrictedEvidence", ())),
            visibility_complete=item.get("visibilityComplete", True),
        )

    def log_without(self, *excluded):
        log = ClaimLog()
        for name, claim in self.claims.items():
            if name not in excluded:
                log.append(claim)
        return log

    def test_exact_node_map_time_only_gap_and_authorization_are_distinct(self):
        for name, expected in self.expected_request_node.items():
            with self.subTest(name=name):
                result = self.log.query_request_node(self.node_query(name))
                actual = result.to_dict()
                actual["claimIds"] = [claim["claimId"] for claim in actual.pop("claims")]
                self.assertEqual(actual, expected)
                self.assertEqual(result.claims, tuple(self.claims[claim_id] for claim_id in expected["claimIds"]))
        catalog = self.assert_query("catalog-assets")
        self.assertIn(self.refs["clusterNode"], catalog.object_refs)

    def test_node_path_uses_both_clocks_and_requires_observed_request_placement(self):
        query = self.node_query("mapped-node-event")
        placement = self.claims["place-pod-new"]
        before_placement = self.log.query_request_node(replace(query, known_at=placement.known_at - timedelta(seconds=1)))
        self.assertEqual((before_placement.status, before_placement.missing_relations),
                         ("UNRESOLVED", (RelationKind.PLACED_ON_NODE,)))
        self.assertEqual(self.log.query_request_node(replace(query, known_at=placement.known_at)).status, "MAPPED")
        before_event = self.log.query_request_node(replace(query, known_at=query.event.known_at - timedelta(seconds=1)))
        self.assertEqual((before_event.status, before_event.reasons), ("UNRESOLVED", ("EVENT_NOT_KNOWN_AT_CUTOFF",)))
        self.assertNotIn("timeContext", before_event.to_dict())

        at_valid_boundary = self.log_without(placement.claim_id)
        at_valid_boundary.append(replace(placement, valid_to=query.valid_at))
        self.assertEqual(at_valid_boundary.query_request_node(query), before_placement)
        no_execution = self.log_without("execute-mapped-request").query_request_node(query)
        self.assertEqual((no_execution.status, no_execution.missing_relations),
                         ("UNRESOLVED", (RelationKind.EXECUTED_IN_POD,)))
        for claim_id in (placement.claim_id, "execute-mapped-request"):
            with self.subTest(claim_id=claim_id), self.assertRaisesRegex(ValueError, "invalid for relation"):
                replace(self.claims[claim_id], mode=EvidenceMode.INFERRED)

    def test_authorization_limits_depend_on_scope_not_hidden_rows(self):
        restricted = self.node_query("restricted-node-event")
        limited = self.log.query_request_node(restricted)
        self.assertEqual(limited, ClaimLog().query_request_node(restricted))
        self.assertEqual(limited, self.log.query_request_node(replace(restricted, visibility_complete=True)))
        mapped = self.node_query("mapped-node-event")
        event_restricted = replace(mapped, allowed_evidence_refs=mapped.allowed_evidence_refs - {mapped.event.evidence})
        self.assertEqual(limited, self.log.query_request_node(event_restricted))

        placement = self.claims["place-pod-new"]
        source_restricted = replace(mapped, allowed_evidence_refs=mapped.allowed_evidence_refs - {placement.evidence})
        unknown = self.log.query_request_node(source_restricted)
        self.assertEqual(unknown, self.log_without(placement.claim_id).query_request_node(source_restricted))
        self.assertEqual((unknown.status, unknown.missing_relations), ("UNRESOLVED", (RelationKind.PLACED_ON_NODE,)))
        self.assertNotIn(placement.evidence.original_ref, json.dumps(unknown.to_dict()))
        self.assertEqual(limited, self.log.query_request_node(replace(source_restricted, visibility_complete=False)))

    def test_placement_keeps_cluster_namespace_and_incarnation_distinct(self):
        query = self.node_query("mapped-node-event")
        placement = self.claims["place-pod-new"]
        for changes in ({"provider": "kubernetes:cluster-south"}, {"native_id": "workshop/orders-7d"},
                        {"incarnation": "pod-uid-replacement"}):
            with self.subTest(changes=changes):
                other = replace(placement.subject, **changes)
                log = self.log_without(placement.claim_id)
                log.append(replace(placement, subject=other))
                result = log.query_request_node(replace(query, allowed_refs=query.allowed_refs | {other}))
                self.assertEqual((result.status, result.missing_relations), ("UNRESOLVED", (RelationKind.PLACED_ON_NODE,)))
        other_workload = replace(query.workload, incarnation="rollout-other")
        workload_membership = self.claims["pod-new"]
        log = self.log_without(workload_membership.claim_id)
        log.append(replace(workload_membership, subject=other_workload))
        result = log.query_request_node(replace(query, allowed_refs=query.allowed_refs | {other_workload}))
        self.assertEqual((result.status, result.missing_relations), ("UNRESOLVED", (RelationKind.HAS_POD,)))

    def test_conflicting_node_placement_does_not_choose_the_event_node(self):
        query = self.node_query("mapped-node-event")
        placement = self.claims["place-pod-new"]
        other = replace(placement.object, native_id="worker-92", incarnation="node-uid-92")
        log = self.log_without()
        log.append(replace(placement, claim_id="other-placement", object=other))
        conflict = log.query_request_node(replace(query, allowed_refs=query.allowed_refs | {other}))
        self.assertEqual((conflict.status, conflict.reasons), ("UNRESOLVED", ("CONFLICTING_SINGLE_VALUE",)))
        self.assertEqual(conflict.missing_relations, ())
        self.assertNotIn(placement, conflict.claims)

    def test_cluster_scope_prevents_same_name_merge(self):
        self.assert_query("eks-pod")
        self.assert_query("generic-pod")
        self.assertNotEqual(self.refs["eksPod"], self.refs["genericPod"])

    def test_applicability_includes_exact_scope_and_respects_both_clocks(self):
        result = self.assert_query("vm-pod-applicability")
        self.assertEqual(result.to_dict()["applicabilityEvidence"],
                         self.expected_applicability["vm-pod-applicability"])
        self.assertEqual(result.claims, ())
        self.assertNotIn("applicabilityEvidence", self.assert_query("vm-pod-before-knowledge").to_dict())

        request = self.request("vm-pod-applicability")
        record = self.applicability["vm-pod-excluded"]
        at_start = replace(request, valid_at=record.valid_from, known_at=record.known_at)
        self.assertEqual(self.log.query(at_start), result)
        for at in (record.valid_from - timedelta(seconds=1), record.valid_to):
            with self.subTest(valid_at=at):
                expired = self.log.query(replace(request, valid_at=at))
                self.assertEqual(expired.status, "NO_MATCH_IN_KNOWN_EVIDENCE")
                self.assertEqual(expired.applicability_evidence, ())

    def test_applicability_requires_exact_subject_identity_and_relation(self):
        request = self.request("ecs-pod-excluded-without-match")
        record = self.applicability["task-pod-excluded"]
        for changes in ({"provider": "on-prem:another-site"}, {"native_id": "task-0457"},
                        {"incarnation": "job-recreated"}, {"incarnation": ""}, {"kind": EntityKind.RESOURCE}):
            with self.subTest(changes=changes):
                subject = replace(request.subject, **changes)
                other = replace(request, subject=subject, allowed_refs=frozenset({subject}))
                self.assertEqual(self.log.query(other), ClaimLog().query(other))
        log = ClaimLog()
        log.append_applicability(record)
        other_relation = replace(request, relation=RelationKind.HOSTS_RUNTIME)
        self.assertEqual(log.query(other_relation), ClaimLog().query(other_relation))

        foreign = replace(request.subject, tenant="synthetic-tenant-b")
        foreign_ref = replace(record.evidence, tenant=foreign.tenant)
        foreign_request = replace(request, tenant=foreign.tenant, subject=foreign,
                                  allowed_refs=frozenset({foreign}),
                                  allowed_applicability_refs=frozenset({foreign_ref}))
        self.assertEqual(log.query(foreign_request), ClaimLog().query(foreign_request))
        log.append_applicability(replace(record, subject=foreign, evidence=foreign_ref, applicable=True))
        self.assertEqual(log.query(foreign_request).reasons,
                         ("NO_MATCH_IN_KNOWN_EVIDENCE", "RELATION_APPLICABLE"))
        self.assertEqual(log.query(request).status, "NOT_APPLICABLE")

    def test_applicability_write_rejects_unsupported_relation_for_either_assertion(self):
        workload = EntityRef(EntityKind.WORKLOAD, TENANT, "edge-orchestrator:zone-d", "job:nightly", "run-7")
        record = replace(self.applicability["task-pod-applicable"], subject=workload,
                         relation=RelationKind.HOSTS_RUNTIME)
        request = replace(self.request("ecs-pod-applicable-without-match"), subject=workload,
                          relation=record.relation, allowed_refs=frozenset({workload}))
        for applicable in (True, False):
            with self.subTest(applicable=applicable):
                log = ClaimLog()
                with self.assertRaisesRegex(ValueError, "applicability is only supported for HAS_POD"):
                    log.append_applicability(replace(record, applicable=applicable))
                self.assertEqual(log.query(request), ClaimLog().query(request))

    def test_positive_pod_applicability_requires_a_workload_subject(self):
        resource = EntityRef(EntityKind.RESOURCE, TENANT, "edge-orchestrator:zone-d", "vm:cache", "boot-7")
        record = replace(self.applicability["vm-pod-excluded"], subject=resource)
        request = replace(self.request("vm-pod-applicability"), subject=resource,
                          allowed_refs=frozenset({resource}))
        log = ClaimLog()
        with self.assertRaisesRegex(ValueError, "positive applicability subject must match a relation source endpoint"):
            log.append_applicability(replace(record, applicable=True))
        self.assertEqual(log.query(request), ClaimLog().query(request))

        # The rejected positive did not reserve this evidence identity or manufacture a negative.
        log.append_applicability(record)
        confirmed = log.query(request)
        self.assertEqual((confirmed.status, confirmed.reasons), ("NOT_APPLICABLE", ("RELATION_NOT_APPLICABLE",)))
        self.assertEqual(confirmed.applicability_evidence, (record,))

    def test_only_authorized_applicability_sources_can_affect_status_or_provenance(self):
        self.assert_query("ecs-pod-excluded-without-match")
        applicable = self.assert_query("ecs-pod-applicable-without-match")
        granted = self.applicability["task-pod-applicable"]
        baseline = ClaimLog()
        baseline.append_applicability(granted)
        scoped_request = self.request("ecs-pod-applicable-without-match")
        self.assertEqual(applicable.to_dict(), baseline.query(scoped_request).to_dict())
        baseline.append_applicability(replace(
            granted, applicable=False, evidence=replace(granted.evidence, original_ref="record:restricted")
        ))
        self.assertEqual(applicable.to_dict(), baseline.query(scoped_request).to_dict())
        conflict = self.assert_query("ecs-pod-conflicting-sources")
        self.assertEqual(
            [(record.applicable, record.evidence.original_ref) for record in conflict.applicability_evidence],
            [(False, "record:task-0456-excluded"), (True, "record:task-0456-applicable")],
        )
        request = self.request("ecs-pod-conflicting-sources")
        limited = self.log.query(replace(request, limit=1))
        self.assertEqual((limited.status, limited.reasons), ("PARTIAL", ("QUERY_LIMIT", "CONFLICTING_APPLICABILITY")))
        self.assertEqual(limited.applicability_evidence, conflict.applicability_evidence[:1])
        restricted = self.log.query(replace(request, allowed_refs=frozenset()))
        self.assertEqual((restricted.status, restricted.reasons), ("INCOMPLETE", ("INCOMPLETE_VISIBILITY",)))
        self.assertNotIn("applicabilityEvidence", restricted.to_dict())

    def test_incomplete_visibility_and_mode_filters_prevent_an_absence_decision(self):
        self.assertNotIn("applicabilityEvidence", self.assert_query("vm-pod-incomplete-visibility").to_dict())
        request = replace(self.request("vm-pod-applicability"), modes=frozenset({EvidenceMode.DECLARED}))
        self.assertEqual(self.log.query(request), ClaimLog().query(request))

    def test_authorized_observed_pod_result_takes_precedence(self):
        request = self.request("generic-pod")
        observed = self.query("generic-pod")
        record = replace(self.applicability["task-pod-excluded"], subject=request.subject,
                         valid_from=request.valid_at, known_at=request.known_at)
        log = ClaimLog()
        log.append(observed.claims[0])
        log.append_applicability(record)
        self.assertEqual(log.query(replace(request, allowed_applicability_refs=frozenset({record.evidence}))), observed)

    def test_unscoped_or_malformed_applicability_evidence_is_rejected(self):
        record = self.applicability["vm-pod-excluded"]
        for changes in ({"subject": replace(record.subject, incarnation="")}, {"applicable": "false"},
                        {"relation": "HAS_POD"}, {"evidence": replace(record.evidence, tenant="other")},
                        {"valid_to": record.valid_from}, {"known_at": record.known_at.replace(tzinfo=None)}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(record, **changes)
        with self.assertRaisesRegex(ValueError, "same-tenant evidence refs"):
            replace(self.request("vm-pod-applicability"),
                    allowed_applicability_refs=frozenset({replace(record.evidence, tenant="other")}))

    def test_applicability_rejects_duplicate_source_for_a_valid_subject_and_relation(self):
        record = self.applicability["task-pod-applicable"]
        log = ClaimLog()
        log.append_applicability(record)
        for duplicate in (record, replace(record, applicable=False)):
            with self.subTest(applicable=duplicate.applicable):
                with self.assertRaisesRegex(ValueError, "already recorded"):
                    log.append_applicability(duplicate)
        self.assertEqual(log.query(self.request("ecs-pod-applicable-without-match")).applicability_evidence, (record,))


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
