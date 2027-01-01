"""Boundary and failure checks through the public observation upgrade API."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_observation_upgrade

if __package__:
    from .test_observation_upgrade_readiness import SCOPE_KEYS, fixture, grants, mapping_checks
else:
    from test_observation_upgrade_readiness import SCOPE_KEYS, fixture, grants, mapping_checks


def unreadable_history():
    raise AssertionError("Analysis history was read before permission or sample validation")
    yield


class ObservationUpgradeReadinessEdgesTest(unittest.TestCase):
    def assert_unconfirmed(self, reply):
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["counts"], {
            "retained": 0, "newly-explained": 0, "explanation-gap": 0, "unknown": 3,
        })

    def test_check_both_run_permissions_and_every_request_permission_before_reading(self):
        args = fixture()
        self.assertEqual(compare_observation_upgrade(**args)["status"], "compared")
        args["analyses"] = unreadable_history()
        for name in ("request_grants", "run_grants"):
            for grant in args[name]:
                with self.subTest(grant=grant):
                    result = compare_observation_upgrade(**dict(args, **{name: args[name] - {grant}}))
                    self.assertEqual(result, {"status": "restricted"})

    def test_database_cursor_failure_rechecks_grants(self):
        import sqlite3
        from contextlib import closing

        for grant in (None, "run_grants", "request_grants"):
            with self.subTest(grant=grant), closing(sqlite3.connect(":memory:")) as db:
                args = fixture()

                def history():
                    cursor = db.execute("SELECT 0 UNION ALL SELECT 1")
                    yield args["analyses"][next(cursor)[0]]
                    cursor.close()
                    if grant:
                        args[grant].clear()
                    yield from cursor

                expected = ({"status": "restricted"} if grant else
                            {"status": "unknown", "reason": "analysis-history-unavailable"})
                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history())), expected)

    def test_closed_cursor_does_not_bypass_final_authorization(self):
        for grant in (None, "run_grants", "request_grants"):
            with self.subTest(grant=grant):
                args = fixture()

                def closed_cursor():
                    yield args["analyses"][0]
                    if grant:
                        args[grant].clear()
                    raise RuntimeError("history cursor closed")

                expected = ({"status": "restricted"} if grant else
                            {"status": "unknown", "reason": "analysis-history-unavailable"})
                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=closed_cursor())), expected)

    def test_history_reader_can_revoke_grants_before_the_response(self):
        for case in ("frozen-request", "alternate-request-artifact", "empty-after",
                     "undated-publication", "incomplete-header"):
            with self.subTest(case=case):
                args = fixture()
                requests, history = args["requests"], args["analyses"]
                after = history[1]
                if case == "alternate-request-artifact":
                    requests[0]["artifact_digest"] = "alternate-request-artifact"
                elif case == "empty-after":
                    after.update(mapping_count=0, methods=[])
                elif case == "undated-publication":
                    history.append(dict(after, artifact_digest="alternate-run-artifact", known_at=None))
                elif case == "incomplete-header":
                    history.insert(0, {"run": after["run"], "known_at": after["known_at"]})
                    mapping = after["methods"][1]
                    after["methods"].append(dict(mapping, module="regional/reindex", method="find",
                                                 source="catalog-b/reindex"))

                if case in ("frozen-request", "alternate-request-artifact"):
                    scope = dict(args["scope"], artifact_digest=requests[0]["artifact_digest"])
                    name = "request_grants"
                    keys = grants(scope, requests[:1], args["before"], args["after"])[name]
                else:
                    scope = dict(args["scope"], artifact_digest=history[-1]["artifact_digest"])
                    name = "run_grants"
                    keys = grants(scope, [], args["before"], args["after"])[name]
                    keys = {key for key in keys if key[-1] == after["run"]}
                key, = keys
                args[name].add(key)

                baseline = compare_observation_upgrade(**args)
                if case == "empty-after":
                    self.assertEqual(baseline["counts"]["explanation-gap"], 2)
                elif case == "frozen-request":
                    self.assertEqual(baseline["counts"]["retained"], 1)
                else:
                    self.assertEqual(baseline["status"], "partial")
                if case == "incomplete-header":
                    method = baseline["requests"][0]["after"]["methods"][0]
                    self.assertEqual(method["status"], "conflict")

                def read_history():
                    yield from history
                    if case == "frozen-request":
                        requests.pop(0)
                    args[name].remove(key)

                reply = compare_observation_upgrade(**dict(args, analyses=read_history()))
                self.assertEqual(reply, {"status": "restricted"})

    def test_request_limit_precedes_iteration_and_discloses_no_row_permissions(self):
        args = fixture()
        sample = [dict(args["requests"][0], request_id=str(i)) for i in range(257)]
        args.update(requests=sample[:256], **grants(args["scope"], sample, args["before"], args["after"]))
        result = compare_observation_upgrade(**args)
        self.assertEqual((result["status"], result["counts"]["retained"]), ("compared", 256))

        args.update(requests=sample, analyses=unreadable_history())
        limited = {"status": "partial", "reason": "batch-limit"}
        self.assertEqual(compare_observation_upgrade(**args), limited)
        denied = next(key for key in args["request_grants"] if key[-1] == "256")
        args["request_grants"].remove(denied)
        self.assertEqual(compare_observation_upgrade(**args), limited)
        args["requests"] = [*sample[:255], sample[-1]]
        self.assertEqual(compare_observation_upgrade(**args), {"status": "restricted"})

        class UnreadableSample(list):
            def __iter__(self):
                self.fail_access()

            def __getitem__(self, key):
                self.fail_access()

            def fail_access(self):
                raise AssertionError("Oversized request sample was inspected")

        for size in (257, 100_001):
            with self.subTest(size=size):
                args["requests"] = UnreadableSample([sample[0]] * size)
                self.assertEqual(compare_observation_upgrade(**args), limited)
                self.assertEqual(compare_observation_upgrade(**dict(args, run_grants=set())),
                                 {"status": "restricted"})

    def test_history_reader_cannot_change_the_authorized_sample(self):
        args = fixture()
        baseline = compare_observation_upgrade(**args)
        sample = args["requests"]
        history = args["analyses"]

        def read_history():
            sample[0]["source"] = "ungranted-source"
            sample[0]["observed_method_ids"].append("runtime:unexpected")
            sample.extend([sample[0]] * 257)
            yield from history

        self.assertEqual(compare_observation_upgrade(**dict(args, analyses=read_history())), baseline)

    def test_authorization_and_response_use_the_same_request_snapshot(self):
        args = fixture()
        expected = compare_observation_upgrade(**args)
        sample = args["requests"]
        first, second, _ = sample

        class ChangingGrants(set):
            def __contains__(self, key):
                allowed = super().__contains__(key)
                if key[-1] == first["request_id"] and key[-2] == first["source"]:
                    sample[0] = dict(first, source="ungranted/region", request_id="ungranted-request",
                                     observed_method_ids=["runtime:parse"])
                    second["observed_method_ids"][:] = ["runtime:lookup"]
                return allowed

        args["request_grants"] = ChangingGrants(args["request_grants"])
        self.assertEqual(compare_observation_upgrade(**args), expected)
        self.assertEqual(sample[0]["request_id"], "ungranted-request")
        self.assertEqual(second["observed_method_ids"], ["runtime:lookup"])

    def test_snapshot_captures_each_row_before_advancing_the_sample(self):
        args = fixture()
        expected = compare_observation_upgrade(**args)

        class BufferedSample(list):
            def __iter__(self):
                record, methods = {}, []
                for original in super().__iter__():
                    methods[:] = original["observed_method_ids"]
                    record.update(original, observed_method_ids=methods)
                    yield record
                record.clear()
                methods.clear()

        args["requests"] = BufferedSample(args["requests"])
        self.assertEqual(compare_observation_upgrade(**args), expected)

    def test_request_appended_after_snapshot_is_not_compared(self):
        args = fixture()
        base = args["requests"][0]
        sample = [dict(base, request_id=f"survey-{i}") for i in range(256)]
        extra = dict(base, request_id="late-survey")

        class AppendingGrants(set):
            def __contains__(self, key):
                if key[-1] == sample[255]["request_id"] and len(sample) == 256:
                    sample.append(extra)
                return super().__contains__(key)

        args.update(requests=sample, **grants(args["scope"], [*sample, extra],
                                             args["before"], args["after"]))
        args["request_grants"] = AppendingGrants(args["request_grants"])
        reply = compare_observation_upgrade(**args)
        self.assertEqual(len(sample), 257)
        self.assertEqual(reply["status"], "compared")
        self.assertEqual(reply["counts"], {
            "retained": 256, "newly-explained": 0, "explanation-gap": 0, "unknown": 0,
        })
        self.assertEqual([row["observations"][0]["request_id"] for row in reply["requests"]],
                         [row["request_id"] for row in sample[:256]])

    def test_request_appended_during_iteration_hits_batch_limit(self):
        for allow_extra in (True, False):
            with self.subTest(allow_extra=allow_extra):
                args = fixture()
                base = args["requests"][0]
                extra = dict(base, request_id="extra-end", source="capture/new-shard")

                class GrowingSample(list):
                    def __iter__(self):
                        rows = super().__iter__()
                        yield next(rows)
                        self.append(extra)
                        yield from rows
                        raise AssertionError("Sample was advanced past the 257th row")

                sample = GrowingSample(dict(base, request_id=f"capture-{i}") for i in range(256))
                records = sample[:] + ([extra] if allow_extra else [])
                args.update(requests=sample, analyses=unreadable_history(),
                            **grants(args["scope"], records, args["before"], args["after"]))
                self.assertEqual(compare_observation_upgrade(**args),
                                 {"status": "partial", "reason": "batch-limit"})
                self.assertEqual(len(sample), 257)

    def test_history_reader_cannot_rewrite_a_yielded_mapping(self):
        for future in (True, False):
            with self.subTest(future=future):
                args = fixture()
                cutoff = args["known_at"]
                history = args["analyses"]
                mapping = history[1]["methods"][1]
                mapping["known_at"] = cutoff + int(future)
                expected = compare_observation_upgrade(**dict(
                    args, analyses=json.loads(json.dumps(history))))
                if future:
                    self.assert_unconfirmed(expected)
                    self.assertNotIn(mapping["source"], repr(expected))
                    change = {"known_at": cutoff}
                else:
                    self.assertEqual(expected["counts"], {
                        "retained": 1, "newly-explained": 1, "explanation-gap": 1, "unknown": 0,
                    })
                    change = dict(module="region/catalog/rebuilt", method="lookup::v2",
                                  source="rewritten/position-31", artifact_digest="ungranted")

                def read_history():
                    yield from history
                    mapping.update(change)

                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=read_history())),
                                 expected)

    def test_request_method_budget_bounds_expansion_across_the_sample(self):
        args = fixture()
        for run in args["analyses"]:
            run.update(mapping_count=0, methods=[])
        ids = [f"worker/{index}:dispatch" for index in range(1024)]
        sample = [dict(args["requests"][0], source=f"capture/{index % 2}",
                       request_id=str(index), observed_method_ids=ids) for index in range(8)]
        args.update(requests=sample, **grants(args["scope"], sample, args["before"], args["after"]))
        reply = compare_observation_upgrade(**args)
        self.assertEqual(reply["counts"], {
            "retained": 0, "newly-explained": 0, "explanation-gap": 0, "unknown": 8,
        })
        self.assertEqual(sum(len(row[side]["methods"]) for row in reply["requests"]
                             for side in ("before", "after")), 16_384)

        over_limit = {"status": "partial", "reason": "request-method-limit"}
        sample[-1]["observed_method_ids"] = [*ids, "runtime:extra"]
        self.assertEqual(compare_observation_upgrade(**args), over_limit)
        sample[-1]["observed_method_ids"] = ids

        # A future copy contributes no IDs until the cutoff reaches it. Even
        # a repeated raw ID consumes budget once the copy becomes visible.
        sample.append(dict(sample[0], known_at=13, observed_method_ids=[ids[0]]))
        self.assertEqual(compare_observation_upgrade(**args), reply)
        args["known_at"] = 13
        self.assertEqual(compare_observation_upgrade(**args), over_limit)

        denied = dict(args["analyses"][1], artifact_digest="ungranted-artifact", known_at=None)
        args["analyses"].append(denied)
        self.assertEqual(compare_observation_upgrade(**args), {"status": "restricted"})

    def test_request_method_budget_counts_ids_added_while_reading(self):
        args = fixture()

        class GrowingMethods(list):
            def __iter__(self):
                methods = super().__iter__()
                yield next(methods)
                self.append("runtime:parse")
                yield from methods
                raise AssertionError("Methods were advanced past the 8193rd entry")

        request = args["requests"][0]
        request["observed_method_ids"] = GrowingMethods(["runtime:lookup"] * 8192)
        args["requests"] = [request]
        self.assertEqual(compare_observation_upgrade(**args),
                         {"status": "partial", "reason": "request-method-limit"})

    def test_partial_request_and_partial_analysis_do_not_count_as_success(self):
        args = fixture()
        args["requests"][0]["coverage"] = "partial"
        reply = compare_observation_upgrade(**args)
        self.assertEqual(reply["counts"], {
            "retained": 0, "newly-explained": 1, "explanation-gap": 1, "unknown": 1,
        })
        self.assertEqual(reply["requests"][0]["reason"], "incomplete-request-coverage")
        args["requests"][0]["coverage"] = "complete"
        args["analyses"][1]["coverage"] = "partial"
        reply = compare_observation_upgrade(**args)
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["records"][0]["coverage"], "partial")
        method = reply["requests"][0]["after"]["methods"][0]
        check, = mapping_checks(reply, "after", method)
        self.assertEqual((method["status"], check["record"]["source"]),
                         ("candidate", "catalog-b/row-4"))
        self.assertEqual(reply["requests"][2]["after"]["methods"][0]["status"], "unknown")

    def test_truncated_or_unbound_mapping_cannot_prove_absence(self):
        for change in ("truncated", "missing", "foreign", "wrong-artifact", "unbound-artifact"):
            with self.subTest(change=change):
                args = fixture()
                after = args["analyses"][1]
                if change == "truncated":
                    after["methods"].pop()
                elif change == "missing":
                    del after["methods"]
                elif change == "foreign":
                    after["methods"][1].update(org="foreign", source="secret")
                elif change == "unbound-artifact":
                    mapping = after["methods"][1]
                    mapping.pop("artifact_digest")
                    mapping.update(source="secret", module="concealed/module", method="concealed_method")
                else:
                    after["methods"][1]["artifact_digest"] = "b" * 64
                    hidden = compare_observation_upgrade(**args)
                    self.assert_unconfirmed(hidden)
                    self.assertNotIn("catalog-b/row-4", repr(hidden))
                    scope = dict(args["scope"], artifact_digest="b" * 64)
                    args["run_grants"].update(grants(scope, [], args["before"],
                                                      args["after"])["run_grants"])
                reply = compare_observation_upgrade(**args)
                self.assert_unconfirmed(reply)
                self.assertEqual(reply["runs"]["after"]["reason"], "incomplete-method-map")
                self.assertNotIn("secret", repr(reply))
                method = reply["requests"][0]["after"]["methods"][0]
                if change == "unbound-artifact":
                    self.assertNotIn("concealed", repr(reply))
                    self.assertEqual(mapping_checks(reply, "after", method), [])
                if change == "wrong-artifact":
                    evidence, = mapping_checks(reply, "after", method)
                    self.assertEqual(evidence["differences"], ["artifact_digest"])

    def test_compare_inclusive_knowledge_time_and_late_conflicts(self):
        args = fixture()
        after = args["analyses"][1]
        later = dict(after, config="filtered-later", source="later-copy", known_at=13)
        args["analyses"].append(later)
        early = compare_observation_upgrade(**dict(args, known_at=11))
        self.assert_unconfirmed(early)
        self.assertEqual(early["runs"]["after"]["reason"], "no-analysis-snapshot")
        self.assertNotIn("releases/scan-11", repr(early))
        self.assertEqual(compare_observation_upgrade(**args)["status"], "compared")
        late = compare_observation_upgrade(**dict(args, known_at=13))
        self.assert_unconfirmed(late)
        self.assertEqual(late["runs"]["after"]["status"], "conflict")
        self.assertEqual({row["config"] for row in late["runs"]["after"]["records"]},
                         {"filtered-later", "batched"})
        after["methods"][1]["known_at"] = 13
        missing_method = compare_observation_upgrade(**args)
        self.assert_unconfirmed(missing_method)
        self.assertNotIn("catalog-b/row-4", repr(missing_method))
        after["known_at"] = None
        undated = compare_observation_upgrade(**args)
        self.assert_unconfirmed(undated)
        self.assertEqual(undated["runs"]["after"]["reason"], "missing-analysis-time")

    def test_same_publication_reordered_and_reobserved_is_one_snapshot(self):
        args = fixture()
        baseline = compare_observation_upgrade(**args)
        after = args["analyses"][1]
        reordered = dict(after, methods=list(reversed(after["methods"])))
        replayed = dict(reordered, known_at=16, methods=[
            dict(method, known_at=16) for method in reordered["methods"]
        ])
        equivalent = dict(args, analyses=[replayed, reordered, *args["analyses"]], known_at=16)
        self.assertEqual(compare_observation_upgrade(**equivalent), dict(baseline, known_at=16))
        only_replay = compare_observation_upgrade(**dict(args, analyses=[args["analyses"][0], replayed]))
        self.assert_unconfirmed(only_replay)
        self.assertEqual(only_replay["runs"]["after"]["reason"], "no-analysis-snapshot")
        replayed["methods"][0]["observed_method_id"] = "runtime:replacement"
        conflict = compare_observation_upgrade(**equivalent)
        self.assert_unconfirmed(conflict)
        self.assertEqual(conflict["runs"]["after"]["reason"], "conflicting-publications")

    def test_late_mapping_copy_cannot_supersede_complete_visible_publication(self):
        args = fixture()
        baseline = compare_observation_upgrade(**args)
        before, after = args["analyses"]
        first, delayed, *rest = after["methods"]
        copy = dict(after, methods=[*rest, dict(delayed, known_at=13), first])
        for position, history in enumerate(([before, copy, after], [before, after, copy])):
            with self.subTest(copy_position=position):
                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history)), baseline)
                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history, known_at=13)),
                                 dict(baseline, known_at=13))

        other_copy = dict(after, methods=[dict(first, known_at=13), delayed, *rest])
        reply = compare_observation_upgrade(**dict(args, analyses=[before, copy, other_copy]))
        self.assert_unconfirmed(reply)

        missing_date = dict(after, methods=[first, dict(delayed, known_at=None), *rest])
        reply = compare_observation_upgrade(**dict(args, analyses=[before, missing_date, after]))
        self.assert_unconfirmed(reply)

        changed = dict(first, module="chart/decoder/v2", source="relocated/decoder")
        visible_difference = dict(copy, methods=[changed, *copy["methods"][:-1]])
        reply = compare_observation_upgrade(**dict(args, analyses=[before, after, visible_difference]))
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "conflicting-publications")

        published_later = dict(after, methods=[dict(changed, known_at=13), delayed, *rest])
        history = [before, after, published_later]
        self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history)), baseline)
        reply = compare_observation_upgrade(**dict(args, analyses=history, known_at=13))
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "conflicting-publications")

    def test_corroborated_copy_preserves_earliest_visible_method_and_header(self):
        args = fixture()
        before, after = args["analyses"]
        first, delayed, *rest = after["methods"]
        copy = dict(after, known_at=10, methods=[dict(first, known_at=10),
                                                dict(delayed, known_at=13), *rest])
        for history in ([before, after, copy], [before, copy, after]):
            with self.subTest(copy_first=history[1] is copy):
                early = compare_observation_upgrade(**dict(args, analyses=history))
                self.assertEqual(early["status"], "compared")
                header, = early["runs"]["after"]["records"]
                self.assertEqual(header["known_at"], 10)
                methods = {method["observed_method_id"]: method
                           for method in early["requests"][0]["after"]["methods"]}
                for mapping, tick in ((first, 10), (delayed, 12)):
                    evidence, = mapping_checks(early, "after", methods[mapping["observed_method_id"]])
                    self.assertEqual((evidence["record"]["source"], evidence["record"]["known_at"]),
                                     (mapping["source"], tick))
                later = compare_observation_upgrade(**dict(args, analyses=history, known_at=13))
                self.assertEqual(later, dict(early, known_at=13))

    def test_ambiguous_subset_keeps_its_own_publication_provenance(self):
        args = fixture()
        before, after = args["analyses"]
        first, delayed, *rest = after["methods"]
        subset = dict(after, known_at=10, methods=[dict(first, known_at=10),
                                                  dict(delayed, known_at=13), *rest])
        alternate = dict(after, methods=[first, dict(delayed, module="relocated/lookup"), *rest])
        reply = compare_observation_upgrade(**dict(args, analyses=[before, after, alternate, subset]))
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "conflicting-publications")
        headers = {row["publication_index"]: row["known_at"]
                   for row in reply["runs"]["after"]["records"]}
        method = next(row for row in reply["requests"][0]["after"]["methods"]
                      if row["observed_method_id"] == first["observed_method_id"])
        checks = mapping_checks(reply, "after", method)
        self.assertCountEqual([(headers[row["publication_index"]], row["record"]["known_at"])
                               for row in checks], [(12, 12), (12, 12), (10, 10)])

    def test_mapping_identity_is_checked_only_after_cutoff(self):
        for change in ({"artifact_digest": None}, {"module": "shelf/reader/v2"},
                       {"observed_method_id": None}, {"build": "another-build"}):
            with self.subTest(change=change):
                args = fixture()
                baseline = compare_observation_upgrade(**args)
                before, after = args["analyses"]
                delayed, *rest = after["methods"]
                copy = dict(after, methods=[dict(delayed, **change, known_at=13), *rest])
                for history in ([before, copy, after], [before, after, copy]):
                    self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history)),
                                     baseline)
                    visible = compare_observation_upgrade(**dict(args, analyses=history, known_at=13))
                    self.assert_unconfirmed(visible)
                    self.assertEqual(visible["runs"]["after"]["reason"], "conflicting-publications")

    def test_request_copy_identity_excludes_knowledge_tick(self):
        args = fixture()
        original, *rest = args["requests"]
        baseline = compare_observation_upgrade(**args)
        ids = original["observed_method_ids"]
        replay = dict(original, known_at=5, observed_method_ids=[ids[1], *ids])
        for sample in ([original, replay, *rest], [replay, original, *rest]):
            self.assertEqual(compare_observation_upgrade(**dict(args, requests=sample)), baseline)

        changed = dict(replay, known_at=13, collected_at="later-collection")
        args["requests"] = [original, changed, *rest]
        self.assertEqual(compare_observation_upgrade(**args), baseline)
        visible = compare_observation_upgrade(**dict(args, known_at=13))
        request = visible["requests"][0]
        self.assertEqual(request["reason"], "conflicting-requests")
        self.assertEqual([row["known_at"] for row in request["observations"]], [4, 13])
        self.assertEqual(visible["counts"], {
            "retained": 0, "newly-explained": 1, "explanation-gap": 1, "unknown": 1,
        })

    def test_shared_method_does_not_repeat_conflicting_provenance_in_json(self):
        args = fixture()
        before, after = args["analyses"]
        original = before["methods"][0]
        method_id = original["observed_method_id"]
        sources = {f"regional/index/line-{index:03d}" for index in range(512)}
        before.update(mapping_count=1, methods=[dict(original, source=source)
                                                for source in sorted(sources)])
        after.update(mapping_count=0, methods=[])
        sample = [dict(args["requests"][0], request_id=f"shared-{index}",
                       source=f"runtime/partition-{index % 2}", target_at=str(index),
                       observed_method_ids=[method_id]) for index in range(16)]
        args.update(requests=sample, **grants(args["scope"], sample, args["before"], args["after"]))
        single = json.dumps(compare_observation_upgrade(**dict(args, requests=sample[:1])))
        encoded = json.dumps(compare_observation_upgrade(**args))
        self.assertLess(len(encoded), len(single) + 20_000)
        reply = json.loads(encoded)
        self.assertEqual(reply["counts"], {
            "retained": 0, "newly-explained": 0, "explanation-gap": 0, "unknown": 16,
        })
        evidence = reply["runs"]["before"]["method_evidence"][method_id]["evidence"]
        self.assertEqual(len(evidence), 512)
        self.assertEqual({item["record"]["source"] for item in evidence}, sources)
        self.assertEqual(reply["runs"]["after"]["method_evidence"], {})
        for row, original_request in zip(reply["requests"], sample):
            observation, = row["observations"]
            self.assertEqual(observation["source"], original_request["source"])
            self.assertEqual(observation["target_at"], original_request["target_at"])
            self.assertEqual(row["before"]["methods"], [
                {"observed_method_id": method_id, "status": "conflict"},
            ])
            self.assertEqual(row["after"]["methods"], [
                {"observed_method_id": method_id, "status": "absent"},
            ])

    def test_conflicting_publications_link_both_original_mapping_sources_to_request(self):
        args = fixture()
        after = args["analyses"][1]
        first, original, *rest = after["methods"]
        alternate = dict(original, module="regional/index/lookup", method="geo::read",
                         source="secondary-catalog/position-31")
        alternate_publication = dict(after, methods=[alternate, *rest, first])
        args["analyses"].append(alternate_publication)
        reply = compare_observation_upgrade(**args)
        self.assert_unconfirmed(reply)
        run = reply["runs"]["after"]
        self.assertEqual((run["status"], run["reason"]), ("conflict", "conflicting-publications"))
        self.assertEqual([row["publication_index"] for row in run["records"]], [0, 1])
        request = reply["requests"][0]
        self.assertEqual(request["observations"][0]["source"], "telemetry/west")
        self.assertEqual(request["after"]["status"], "unknown")
        methods = {row["observed_method_id"]: row for row in request["after"]["methods"]}
        lookup = methods[original["observed_method_id"]]
        self.assertEqual(lookup["status"], "conflict")
        self.assertEqual({(e["publication_index"], e["record"]["module"], e["record"]["method"],
                           e["record"]["source"]) for e in mapping_checks(reply, "after", lookup)},
                         {(index, row["module"], row["method"], row["source"])
                          for index, row in enumerate([original, alternate])})
        self.assertNotIn("catalog-b/row-8", repr(reply))
        alternate_publication["methods"].append(
            dict(original, artifact_digest="other-artifact", source="hidden-mapping"))
        withheld = compare_observation_upgrade(**args)
        self.assert_unconfirmed(withheld)
        self.assertNotIn("hidden-mapping", repr(withheld))

    def test_incomplete_header_preserves_visible_conflicting_publication_evidence(self):
        args = fixture()
        before, after = args["analyses"]
        first, original, *rest = after["methods"]
        alternate = dict(original, module="catalog/secondary/lookup", method="locate",
                         source="secondary/lookup-3")
        alternate_publication = dict(after, source="releases/secondary", methods=[*rest, alternate, first])
        history = [before, after, alternate_publication]
        expected = compare_observation_upgrade(**dict(args, analyses=history))
        self.assert_unconfirmed(expected)
        lookup = expected["requests"][0]["after"]["methods"][0]
        self.assertEqual(lookup["status"], "conflict")
        self.assertCountEqual(
            [(check["publication_index"], check["record"]["source"])
             for check in mapping_checks(expected, "after", lookup)],
            [(0, original["source"]), (1, alternate["source"])],
        )

        for missing in ("run", "build", "artifact_digest", "known_at"):
            with self.subTest(missing=missing):
                incomplete = dict(after, source="concealed-header", methods=[
                    dict(original, source="concealed-mapping"),
                ])
                del incomplete[missing]
                reply = compare_observation_upgrade(**dict(args, analyses=iter([*history, incomplete])))
                self.assert_unconfirmed(reply)
                self.assertEqual(reply["runs"]["after"], expected["runs"]["after"])
                self.assertEqual(reply["requests"][0]["after"], expected["requests"][0]["after"])
                self.assertNotIn("concealed-", json.dumps(reply))

    def test_incomplete_header_preserves_conflicting_mappings_in_one_publication(self):
        for changes in (dict(module="moved/lookup", method="geo::locate"), dict(config="alternate")):
            for missing in ("build-identity", "artifact_digest", "known_at"):
                with self.subTest(changes=changes, missing=missing):
                    args = fixture()
                    args["analyses"].reverse()
                    after = args["analyses"][0]
                    original = after["methods"][1]
                    alternate = dict(original, source="alternate/position-37", **changes)
                    after["methods"].insert(0, alternate)
                    if missing == "build-identity":
                        incomplete = {"run": after["run"], "known_at": after["known_at"]}
                    else:
                        incomplete = dict(after, source="concealed-header", methods=[
                            dict(original, source="concealed-mapping"),
                        ])
                        del incomplete[missing]

                    reply = compare_observation_upgrade(**dict(args, analyses=iter([
                        *args["analyses"], incomplete,
                    ])))
                    self.assert_unconfirmed(reply)
                    self.assertEqual(reply["runs"]["after"]["status"], "unknown")
                    self.assertEqual(reply["requests"][0]["after"], {
                        "status": "unknown", "methods": [
                            {"observed_method_id": original["observed_method_id"], "status": "conflict"},
                            {"observed_method_id": args["requests"][0]["observed_method_ids"][1],
                             "status": "unknown"},
                        ],
                    })
                    method = reply["requests"][0]["after"]["methods"][0]
                    self.assertCountEqual(
                        [(check["record"]["source"], check["record"]["module"], check["record"]["config"])
                         for check in mapping_checks(reply, "after", method)],
                        [(row["source"], row["module"], row["config"]) for row in (original, alternate)],
                    )
                    self.assertNotIn("concealed-", json.dumps(reply))

    def test_recheck_grants_when_history_exceeds_its_limit_or_fails(self):
        for failure in ("limit", "unavailable"):
            with self.subTest(failure=failure):
                args = fixture()
                before, after = args["analyses"]
                key = next(key for key in args["run_grants"] if key[-1] == after["run"])

                def read_history():
                    yield before
                    yield after
                    args["run_grants"].remove(key)
                    if failure == "unavailable":
                        raise OSError("History unavailable")
                    yield from [before] * 1023

                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=read_history())),
                                 {"status": "restricted"})

    def test_removing_any_conflicting_publication_header_field_preserves_unknowns(self):
        args = fixture()
        before, after = args["analyses"]
        methods = [row for row in after["methods"] if row["observed_method_id"] != "runtime:project"]
        conflict = dict(after, methods=methods, mapping_count=len(methods))
        self.assertEqual(compare_observation_upgrade(**args)["counts"], {
            "retained": 1, "newly-explained": 1, "explanation-gap": 1, "unknown": 0,
        })
        reply = compare_observation_upgrade(**dict(args, analyses=[before, after, conflict]))
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "conflicting-publications")

        for key in (*SCOPE_KEYS, *args["after"], "source", "target_at", "collected_at",
                    "known_at", "coverage", "mapping_count", "methods"):
            with self.subTest(missing=key):
                incomplete = dict(conflict)
                del incomplete[key]
                reply = compare_observation_upgrade(**dict(args, analyses=[before, after, incomplete]))
                self.assert_unconfirmed(reply)
                self.assertEqual([row["status"] for row in reply["requests"]], ["unknown"] * 3)

    def test_ambiguous_headers_are_excluded_only_by_explicit_scope_run_or_time(self):
        args = fixture()
        baseline = compare_observation_upgrade(**args)
        before, after = args["analyses"]
        incomplete = dict(after, source="concealed-header", artifact_digest="ungranted-artifact",
                          methods=[dict(after["methods"][0], source="concealed-mapping")])
        del incomplete["build"]
        for fields in ({"service": "another-service"}, {"run": "another-run"}, {"known_at": 13}):
            with self.subTest(excluded_by=fields):
                history = [before, dict(incomplete, **fields), after]
                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history)), baseline)

        for missing_run in (False, True):
            with self.subTest(missing_run=missing_run):
                ambiguous = dict(incomplete)
                if missing_run:
                    del ambiguous["run"]
                reply = compare_observation_upgrade(**dict(args, analyses=[before, ambiguous, after]))
                self.assert_unconfirmed(reply)
                self.assertEqual(reply["runs"]["after"]["status"], "unknown")
                self.assertEqual(reply["runs"]["before"]["status"],
                                 "unknown" if missing_run else "candidate")
                for secret in ("concealed-header", "concealed-mapping", "ungranted-artifact"):
                    self.assertNotIn(secret, repr(reply))
                self.assertEqual(reply["runs"]["after"]["records"], baseline["runs"]["after"]["records"])
                self.assertEqual(reply["runs"]["after"]["reason"], "incomplete-analysis-identity")

    def test_history_budget_caps_iteration_and_returns_no_confirmed_outcomes(self):
        args = fixture()
        before, after = args["analyses"]
        self.assertEqual(compare_observation_upgrade(**dict(args, analyses=[before] * 1023 + [after])),
                         compare_observation_upgrade(**args))
        seen = []

        def oversized_history():
            for row in [before, after] + [after] * 1023:
                seen.append(row["run"])
                yield row
            self.fail("Comparison consumed history beyond the limit probe")

        reply = compare_observation_upgrade(**dict(args, analyses=oversized_history()))
        self.assertEqual(reply, {"status": "partial", "reason": "analysis-history-limit"})
        self.assertEqual(len(seen), 1025)

    def test_mapping_budget_covers_both_runs_and_repeated_rows(self):
        class UnreadableMappings(list):
            def __iter__(self):
                raise AssertionError("Over-budget mappings were inspected")

        args = fixture()
        baseline = compare_observation_upgrade(**args)
        before, after = args["analyses"]
        padded = dict(after, methods=after["methods"] + [after["methods"][0]] * (16384 - 7))
        history = [before, padded]
        self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history)), baseline)
        class GrowingMappings(list):
            def __iter__(self):
                yield from super().__iter__()
                yield self[0]
                raise AssertionError("Read beyond the first excess row")

        growing = dict(padded, methods=GrowingMappings(padded["methods"]))
        self.assertEqual(compare_observation_upgrade(**dict(args, analyses=[before, growing])),
                         {"status": "partial", "reason": "analysis-mapping-limit"})
        padded["methods"].append(after["methods"][0])
        padded["methods"] = UnreadableMappings(padded["methods"])
        reply = compare_observation_upgrade(**dict(args, analyses=history))
        self.assertEqual(reply, {"status": "partial", "reason": "analysis-mapping-limit"})
        later = dict(padded, known_at=args["known_at"] + 1)
        self.assertEqual(compare_observation_upgrade(**dict(args, analyses=[*args["analyses"], later])),
                         baseline)
        for tick in (after["known_at"], None):
            with self.subTest(tick=tick):
                unauthorized = dict(after, artifact_digest="ungranted-artifact", known_at=tick)
                self.assertEqual(compare_observation_upgrade(**dict(args, analyses=[*history, unauthorized])),
                                 {"status": "restricted"})

    def test_undated_publication_checks_its_own_artifact_grant(self):
        args = fixture()
        after = args["analyses"][1]
        alternate = dict(after, artifact_digest="alternate-artifact", source="alternate-release",
                         known_at=None)
        args["analyses"].append(alternate)
        self.assertEqual(compare_observation_upgrade(**args), {"status": "restricted"})

        scope = dict(args["scope"], artifact_digest=alternate["artifact_digest"])
        args["run_grants"].update(grants(scope, [], args["before"], args["after"])["run_grants"])
        reply = compare_observation_upgrade(**args)
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "missing-analysis-time")
        self.assertNotIn("alternate-release", repr(reply))

    def test_unreadable_or_invalid_second_publication_returns_a_structured_reply(self):
        args = fixture()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            before, after = root / "available.json", root / "missing.json"
            before.write_text(json.dumps(args["analyses"][0]), encoding="utf-8")
            for reason in ("analysis-history-unavailable", "invalid-analysis-history"):
                with self.subTest(reason=reason):
                    history = (json.loads(path.read_text(encoding="utf-8")) for path in (before, after))
                    self.assertEqual(compare_observation_upgrade(**dict(args, analyses=history)),
                                     {"status": "unknown", "reason": reason})
                after.write_text("{broken json", encoding="utf-8")

    def test_run_fingerprints_and_artifact_are_verified_against_originals(self):
        for key in ("index_digest", "analyzer_version", "schema_version", "config", "artifact_digest"):
            with self.subTest(key=key):
                args = fixture()
                args["analyses"][1][key] = "different"
                if key == "artifact_digest":
                    self.assertEqual(compare_observation_upgrade(**args), {"status": "restricted"})
                    scope = dict(args["scope"], artifact_digest="different")
                    args["run_grants"].update(grants(scope, [], args["before"],
                                                      args["after"])["run_grants"])
                result = compare_observation_upgrade(**args)
                self.assert_unconfirmed(result)
                self.assertEqual(result["runs"]["after"]["differences"], [key])
        args = fixture()
        args["requests"][0]["artifact_digest"] = "b" * 64
        self.assertEqual(compare_observation_upgrade(**args), {"status": "restricted"})
        scope = dict(args["scope"], artifact_digest="b" * 64)
        args["request_grants"].update(grants(scope, args["requests"][:1], args["before"],
                                              args["after"])["request_grants"])
        result = compare_observation_upgrade(**args)
        self.assertEqual(result["counts"]["retained"], 0)
        self.assertEqual(result["requests"][0]["reason"], "artifact-mismatch")
        args["requests"][0].pop("artifact_digest")
        result = compare_observation_upgrade(**args)
        self.assertEqual(result["requests"][0]["reason"], "missing-artifact")
        self.assertEqual(result["requests"][0]["observations"], [])

    def test_unbound_publication_withholds_provenance_and_blocks_confirmation(self):
        args = fixture()
        after = args["analyses"][1]
        unbound = dict(after, source="concealed-publication")
        unbound.pop("artifact_digest")
        for history, visible in (([args["analyses"][0], unbound], []),
                                 ([*args["analyses"], unbound], [after["source"]])):
            with self.subTest(visible=visible):
                reply = compare_observation_upgrade(**dict(args, analyses=history))
                self.assert_unconfirmed(reply)
                run = reply["runs"]["after"]
                self.assertEqual((run["status"], run["missing"]), ("unknown", ["artifact_digest"]))
                self.assertEqual([record["source"] for record in run["records"]], visible)
                self.assertNotIn("concealed-publication", repr(reply))

    def test_conflicting_method_positions_preserve_original_evidence(self):
        args = fixture()
        after = args["analyses"][1]
        original = after["methods"][1]
        after["methods"].append(dict(original, module="registry/fallback", method="resolve",
                                     source="catalog-b/ambiguity"))
        reply = compare_observation_upgrade(**args)
        self.assertEqual(reply["counts"], {
            "retained": 0, "newly-explained": 1, "explanation-gap": 1, "unknown": 1,
        })
        request = reply["requests"][0]
        self.assertEqual(request["observations"][0]["source"], "telemetry/west")
        method = request["after"]["methods"][0]
        self.assertEqual(method["status"], "conflict")
        self.assertEqual({e["record"]["source"] for e in mapping_checks(reply, "after", method)},
                         {"catalog-b/row-4", "catalog-b/ambiguity"})
        after["methods"][-1] = dict(original, config="unexpected", source="catalog-b/other-config")
        reply = compare_observation_upgrade(**args)
        self.assert_unconfirmed(reply)
        method = reply["requests"][0]["after"]["methods"][0]
        self.assertEqual(method["status"], "conflict")
        self.assertEqual({e["record"]["config"] for e in mapping_checks(reply, "after", method)},
                         {"batched", "unexpected"})

    def test_replicas_and_reused_run_names_do_not_substitute_for_a_second_run(self):
        args = fixture()
        before, after = args["analyses"]
        args["analyses"] = [before, dict(before), dict(after, environment="foreign", source="secret"),
                            dict(after, org="foreign", source="hidden"),
                            dict(after, build="different-build", source="wrong-build")]
        reply = compare_observation_upgrade(**args)
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "no-analysis-snapshot")
        for text in ("secret", "hidden", "wrong-build"):
            self.assertNotIn(text, repr(reply))
        args["analyses"] = [before, dict(after, methods=before["methods"])]
        reply = compare_observation_upgrade(**args)
        self.assert_unconfirmed(reply)
        self.assertEqual(reply["runs"]["after"]["reason"], "incomplete-method-map")
        method = reply["requests"][0]["after"]["methods"][0]
        self.assertEqual(mapping_checks(reply, "after", method), [])
        args["after"] = dict(args["before"], config="alternate")
        self.assertEqual(compare_observation_upgrade(**args)["reason"], "incomplete-comparison-identity")

    def test_missing_methods_and_conflicting_request_copies_are_request_local(self):
        args = fixture()
        args["requests"].append(dict(args["requests"][0]))
        self.assertEqual(compare_observation_upgrade(**args)["counts"]["retained"], 1)
        args["requests"][-1] = dict(args["requests"][0], observed_method_ids=["runtime:project"])
        reply = compare_observation_upgrade(**args)
        self.assertEqual(reply["requests"][0]["reason"], "conflicting-requests")
        self.assertEqual(len(reply["requests"][0]["observations"]), 2)
        self.assertEqual(reply["counts"]["newly-explained"], 1)
        args["requests"].pop()
        args["requests"][0]["observed_method_ids"] = ["runtime:unindexed"]
        result = compare_observation_upgrade(**args)
        self.assertEqual(result["requests"][0]["reason"], "no-explanation")
        self.assertEqual(result["counts"]["retained"], 0)
