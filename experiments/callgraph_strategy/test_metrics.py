import unittest

from experiments.callgraph_strategy.metrics import evaluate


def method(name): return {"class": "synthetic.demo.Main", "name": name, "descriptor": "()V"}
def pair(caller, target): return {"caller": method(caller), "target": method(target)}


ORACLE = {"scoredCallers": [method("main")], "requiredPairs": [pair("main", "required")],
          "forbiddenPairs": [pair("main", "forbidden")]}


class MetricsTest(unittest.TestCase):
    def test_missing_and_forbidden_are_separate(self):
        result = evaluate({"status": "complete", "calls": [pair("main", "forbidden")]}, ORACLE)
        self.assertEqual((result["tp"], result["fn"], result["explicitForbiddenFp"]), (0, 1, 1))
        self.assertEqual(result["knownUniversePrecision"], 0.0)

    def test_unknown_is_partial_not_false_precision(self):
        result = evaluate({"status": "complete", "calls": [pair("main", "required"), pair("main", "other")]}, ORACLE)
        self.assertEqual(result["evaluation"], "PARTIAL")
        self.assertEqual(result["knownUniversePrecision"], 1.0)
        self.assertEqual(len(result["unclassifiedPredictedPairs"]), 1)

    def test_duplicates_and_unscored_callers_do_not_change_projection(self):
        result = evaluate({"status": "complete", "calls": [pair("main", "required"), pair("main", "required"), pair("other", "forbidden")]}, ORACLE)
        self.assertEqual(result["filteredProjectedPairCount"], 1)
        self.assertEqual(result["unscoredProjectedPairCount"], 1)

    def test_empty_or_failed_never_becomes_perfect(self):
        empty = evaluate({"status": "complete", "calls": []}, {"scoredCallers": [], "requiredPairs": [], "forbiddenPairs": []})
        failed = evaluate(None, ORACLE)
        self.assertIsNone(empty["knownUniversePrecision"])
        self.assertEqual(failed["evaluation"], "FAILED_INPUT")
        self.assertIsNone(failed["tp"])

    def test_initializers_are_preserved_raw_but_excluded_from_scores(self):
        calls = [pair("main", "required"), pair("main", "<init>"), pair("<clinit>", "required")]
        result = evaluate({"status": "complete", "calls": calls}, ORACLE)
        self.assertEqual(result["evaluation"], "COMPLETE")
        self.assertEqual(result["filteredProjectedPairCount"], 1)
        self.assertEqual(result["excludedInitializerPairCount"], 2)
        self.assertEqual(result["rawCallEdgeCount"], 3)

    def test_missing_graph_records_are_failed_instead_of_zero_recall(self):
        for payload in ({"status": "complete"}, {"status": "complete", "calls": None}):
            result = evaluate(payload, ORACLE)
            self.assertEqual(result["evaluation"], "FAILED_INPUT")
            self.assertIsNone(result["recall"])

    def test_conflicting_oracle_cannot_count_a_pair_as_tp_and_fp(self):
        oracle = dict(ORACLE, forbiddenPairs=ORACLE["requiredPairs"])
        result = evaluate({"status": "complete", "calls": [pair("main", "required")]}, oracle)
        self.assertEqual(result["evaluation"], "FAILED_ORACLE")
        self.assertIsNone(result["knownUniversePrecision"])
