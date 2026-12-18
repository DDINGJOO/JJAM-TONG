"""#12. Synthetic delivery order in a single graph-refresh analysis scope."""
import json
from pathlib import Path
import unittest


def identity(row):
    return tuple(row.get(key) for key in ("build", "revision", "artifact"))


def replay(events):
    deployed, published, failures = {}, {}, set()
    for action, name, row in events:
        key = identity(row)
        if action == "deploy":
            deployed[name] = key
        elif action == "complete":
            if not all(key):
                raise ValueError("incomplete map identity")
            source = (row["ci"], row["run"], row["collected"])
            published.setdefault(key, set()).add(source)
        elif action == "fail":
            failures.add((name, key))
        else:
            raise ValueError(action)
        yield {env: (target, frozenset(published.get(target, ())))
               for env, target in deployed.items()}, frozenset(failures)


class EnvironmentTest(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "specs/examples/graph-refresh-v1.json"
        graph = json.loads(path.read_text(encoding="utf-8"))
        self.runs = {r["run"]: r for r in graph["runs"]}
        self.targets = {d["deployment"]: d for d in graph["deployments"]}

    def test_rollback_and_redeploy_in_one_environment(self):
        blue, green = self.targets["blue"], self.targets["green"]
        first, second = self.runs["n-18"], self.runs["s-17"]
        history = list(replay([
            ("deploy", "west", blue),
            ("deploy", "east", green),
            ("complete", None, first),
            ("deploy", "west", green),
            ("complete", None, first),
            ("deploy", "west", blue),
            ("fail", "older-B", green),
            ("complete", None, self.runs["n-17"]),
            ("complete", None, second),
            ("deploy", "west", self.targets["rebuilt"]),
            ("deploy", "west", green),
        ]))
        a = ("A", "rev1", "jar-1")
        b = ("B", "rev2", "jar-2")
        c = ("C", "rev2", "jar-3")
        north_a = ("north", "n-17", "2026-01-01T10:00:00Z")
        north_b = ("north", "n-18", "2026-01-01T10:04:00Z")
        south_b = ("south", "s-17", "2026-01-01T10:05:00Z")
        ready_a = (a, {north_a})
        ready_b = (b, {north_b})
        both_b = (b, {north_b, south_b})
        self.assertEqual([state for state, _ in history], [
            {"west": (a, set())},
            {"west": (a, set()), "east": (b, set())},
            {"west": (a, set()), "east": ready_b},
            {"west": ready_b, "east": ready_b},
            {"west": ready_b, "east": ready_b},
            {"west": (a, set()), "east": ready_b},
            {"west": (a, set()), "east": ready_b},
            {"west": ready_a, "east": ready_b},
            {"west": ready_a, "east": both_b},
            {"west": (c, set()), "east": both_b},
            {"west": both_b, "east": both_b},
        ])
        self.assertEqual([failed for _, failed in history],
                         [set()] * 6 + [{("older-B", b)}] * 5)

    def test_each_identity_component_is_required(self):
        run = self.runs["n-18"]
        for key in ("build", "revision", "artifact"):
            for value in (None, "different"):
                with self.subTest(key=key, value=value):
                    target = dict(self.targets["green"], **{key: value})
                    state, _ = list(replay([
                        ("complete", None, run), ("deploy", "test", target),
                    ]))[-1]
                    self.assertEqual(state["test"][1], set())
            with self.assertRaises(ValueError):
                list(replay([("complete", None, dict(run, **{key: None}))]))
