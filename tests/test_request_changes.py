"""#7 Compare observations, without treating missing methods as deleted."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import compare_request_changes


def request_fixture(environment="east"):
    common = dict(org="studio", service="preview", repository="audio",
                  route="POST /clips/{id}", method="Clip.load()", analyzer_version="2",
                  schema_version="1", config="default", target_at="5", collected_at="6")
    old = dict(common, environment="east", commit="c1", build="one", run="r1",
               index_digest="i1", source="span1", module="codec")
    new = dict(common, environment=environment, commit="c2", build="two", run="r2",
               index_digest="i2", source="span2", module="player")
    before = [old, dict(old, module="core", source="span3")]
    after = [new, dict(new, module="core", source="span4"), dict(new, source="span5")]
    grants = {(r["org"], r["environment"], r["service"], r["repository"], r["commit"],
               r["build"], r["module"], r["method"], r["run"]) for r in before + after}
    return dict(before=before, after=after, organization="studio", run_grants=grants)


class RequestChangesTest(unittest.TestCase):
    def test_module_move_and_repeated_observations(self):
        args = request_fixture()
        args["after"].append(args["after"][0])
        result = compare_request_changes(**args)
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["before"]["build"], "one")
        self.assertEqual(result["after"]["build"], "two")
        self.assertEqual(result["newlyObserved"], [
            dict(module="player", method="Clip.load()", sources=["span2", "span5"])])
        self.assertEqual(result["noLongerObserved"], [
            dict(module="codec", method="Clip.load()", sources=["span1"])])

    def test_no_cross_environment_route_or_run_merge(self):
        self.assertEqual(compare_request_changes(**request_fixture("west"))["status"], "mismatch")
        for field in ("route", "config", "index_digest"):
            args = request_fixture()
            args["after"][0][field] = "other"
            self.assertEqual(compare_request_changes(**args)["status"], "mismatch")
        args = request_fixture()
        for row in args["after"]:
            row["route"] = "GET /clips/{id}"
        self.assertEqual(compare_request_changes(**args)["status"], "mismatch")

    def test_partial_authority_and_incomplete_input_hide_deltas(self):
        args = request_fixture()
        args["run_grants"].pop()
        self.assertEqual(compare_request_changes(**args), {"status": "restricted"})
        args = request_fixture()
        args["before"][0].pop("source")
        self.assertEqual(compare_request_changes(**args)["status"], "unknown")
        args["before"] = []
        self.assertEqual(compare_request_changes(**args)["reason"], "missing-observations")
