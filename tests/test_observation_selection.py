"""#7 BDD-VER-002. A version label cannot select a build or a method."""
import unittest

from jjamtong.tools.evidence_web.observation_evidence import lookup_observations


class ObservationSelectionTest(unittest.TestCase):
    def setUp(self):
        self.a = dict(
            org="studio", environment="test", service="render", repository="canvas",
            commit="abc", build="cpu", module="src/image", method="Frame.draw(int)",
            run="1", index_digest="cpu-index", analyzer_version="3", schema_version="2",
            config="default", source="span/a", target_at="7", collected_at="8",
            version="4.1", branch="release",
        )
        self.b = dict(self.a, build="gpu", index_digest="gpu-index", source="span/b")
        self.cpu = dict(self.a, source="index/a")
        self.gpu = dict(self.b, source="index/b")

    def test_reused_run_selects_each_build_module_and_overload_in_trace_order(self):
        moved = dict(self.a, module="plugins/paint", source="span/c")
        overload = dict(self.a, method="Frame.draw()", source="span/d")
        history = [self.cpu, dict(overload, source="index/d"), self.gpu,
                   dict(moved, source="index/c")]
        results = lookup_observations([self.b, moved, self.a, overload], iter(history),
                                      organization="studio")
        self.assertEqual([r["status"] for r in results], ["candidate"] * 4)
        self.assertEqual([[c["source"] for c in r["candidates"]] for r in results],
                         [["index/b"], ["index/c"], ["index/a"], ["index/d"]])

    def test_conflict_does_not_spread_to_another_build(self):
        history = [self.cpu, self.gpu, dict(self.cpu, index_digest="changed")]
        a, b = lookup_observations([self.a, self.b], history, organization="studio")
        self.assertEqual((a["status"], a["conflicts"]), ("conflict", ["1"]))
        self.assertEqual((b["status"], b["conflicts"]), ("candidate", []))

    def test_missing_build_and_other_build_cannot_supply_a_candidate(self):
        history = [self.gpu, dict(self.cpu, build=None)]
        result, missing = lookup_observations([self.a, dict(self.b, build=" ")],
                                              history, organization="studio")
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["checks"][1]["missing"]["analysis"], ["build"])
        self.assertEqual(missing["missing_trace"], ["build"])
        self.assertEqual(missing["status"], "unknown")
        self.assertEqual(result["candidates"], [])
        self.assertEqual(missing["candidates"], [])

    def test_unscoped_and_foreign_records_are_never_disclosed(self):
        foreign = dict(self.a, org="other")
        history = [foreign, dict(self.cpu, org=None), self.cpu]
        local, denied = lookup_observations([self.a, foreign], history, organization="studio")
        self.assertEqual(local["status"], "candidate")
        self.assertEqual(len(local["checks"]), 1)
        self.assertEqual(denied, {"status": "restricted"})
        self.assertEqual(lookup_observations([dict(self.a, org=" ")], history, organization=" "),
                         [{"status": "restricted"}])
