"""Replay the public upgrade API with independently captured synthetic inputs."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from jjamtong.tools.evidence_web.flow_collect import collect
from jjamtong.tools.evidence_web.observation_evidence import compare_observation_upgrade


SCOPE_KEYS = ("org", "environment", "service", "repository", "commit", "build", "artifact_digest")


_SCAN_ARTIFACT = """
import ast
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import symtable
import sys
import time
from zipfile import ZipFile

artifact, run = sys.argv[1:]
legacy = run == 'ast-scan'
methods = []
content = Path(artifact).read_bytes()
with ZipFile(BytesIO(content)) as bundle:
    for member in bundle.namelist():
        code = bundle.read(member).decode('utf-8')
        path = PurePosixPath(member).with_suffix('')
        if legacy:
            declarations = [(node.name, node.lineno) for node in ast.parse(code).body
                            if isinstance(node, ast.FunctionDef)]
            module = path.parts[0]
        else:
            declarations = [(scope.get_name(), scope.get_lineno())
                            for scope in symtable.symtable(code, member, 'exec').get_children()
                            if scope.get_type() == 'function' and not scope.get_name().startswith('_')]
            module = '.'.join(path.parts)
        for method, line in declarations:
            methods.append(dict(observed_method_id=f'{member}:{method}', module=module,
                                method=method, source=f'{member}:{line}'))
policy = b'synchronous functions' if legacy else b'public function scopes'
print(json.dumps(dict(run=run, artifact_digest=sha256(content).hexdigest(), methods=methods,
                      known_at=time.time_ns(), analyzer_version=run + '/' + sys.version.split()[0],
                      schema_version='1' if legacy else '2', config=sha256(policy).hexdigest())))
"""


_CAPTURE_REQUESTS = """
from hashlib import sha256
import inspect
from io import BytesIO
import json
from pathlib import Path
import sys
import time
from zipfile import ZipFile

requests = []
content = Path(sys.argv[1]).read_bytes()
artifact_digest = sha256(content).hexdigest()
with ZipFile(BytesIO(content)) as bundle:
    modules = {}
    for member in bundle.namelist():
        namespace = {}
        exec(compile(bundle.read(member), member, 'exec'), namespace)
        modules[member] = namespace

    for index, (module, method) in enumerate(zip(sys.argv[2::2], sys.argv[3::2])):
        observed = []

        def record(frame, event, arg):
            code = frame.f_code
            if event == 'call' and code.co_filename in modules:
                observed.append(f'{code.co_filename}:{code.co_name}')

        start = time.time_ns()
        sys.setprofile(record)
        try:
            value = modules[module][method]()
            if inspect.iscoroutine(value):
                next(value.__await__(), None)
        finally:
            sys.setprofile(None)
        end = time.time_ns()
        requests.append(dict(request_id=f'call-{index}', source='profile.json',
                             artifact_digest=artifact_digest,
                             target_at=str(start), collected_at=str(end), known_at=end,
                             coverage='complete', observed_method_ids=observed))
print(json.dumps(requests))
"""


def grants(scope, requests, before, after):
    identity = tuple(scope[key] for key in SCOPE_KEYS)
    return dict(request_grants={identity + (row["source"], row["request_id"]) for row in requests},
                run_grants={identity + (pin["run"],) for pin in (before, after)})


def mapping_checks(reply, side, method):
    evidence = reply["runs"][side]["method_evidence"].get(method["observed_method_id"], {})
    return evidence.get("evidence", [])


def fixture(scope=None):
    if scope is None:
        scope = dict(org="survey", environment="island", service="geocoder",
                     repository="coordinates", commit="rev-8", build="object-13",
                     artifact_digest="a" * 64)
    requests = [
        dict(scope, source=source, request_id=ref, observed_method_ids=ids, known_at=4,
             target_at=str(tick), collected_at="4", coverage="complete", payload="private")
        for source, ref, ids, tick in (
            ("telemetry/west", "r-18", ["runtime:lookup", "runtime:parse"], 1),
            ("telemetry/east", "r-18", ["runtime:project"], 2),
            ("telemetry/west", "r-54", ["runtime:reduce"], 3),
        )
    ]
    before = dict(run="scan-7", analyzer_version="7.2", schema_version="3",
                  index_digest="catalog-a", config="strict")
    after = dict(run="scan-11", analyzer_version="11.0", schema_version="5",
                 index_digest="catalog-b", config="batched")

    def publication(pin, source, known_at, methods):
        row = dict(scope, **pin, source=source, target_at="build-13", collected_at=str(known_at),
                   known_at=known_at)
        return dict(row, coverage="complete", mapping_count=len(methods), methods=[
            dict(row, source=location, observed_method_id=observed, module=module, method=method)
            for observed, module, method, location in methods
        ])

    analyses = [
        publication(before, "releases/scan-7", 8, [
            ("runtime:lookup", "service/lookup", "Locator.find", "catalog-a/row-1"),
            ("runtime:parse", "service/common", "Wire.parse", "catalog-a/row-3"),
            ("runtime:reduce", "service/common", "Tile.reduce", "catalog-a/row-5"),
        ]),
        publication(after, "releases/scan-11", 12, [
            ("runtime:parse", "flat-index", "decoder::parse", "catalog-b/row-2"),
            ("runtime:lookup", "flat-index", "point::resolve", "catalog-b/row-4"),
            ("runtime:project", "extensions/projection", "project", "catalog-b/row-6"),
            ("runtime:unrelated", "service/common", "Tile.reduce", "catalog-b/row-8"),
        ]),
    ]
    return dict(scope=scope, requests=requests, analyses=analyses, before=before, after=after,
                known_at=12, **grants(scope, requests, before, after))


class ObservationUpgradeReadinessTest(unittest.TestCase):
    def test_replay_two_stdlib_analyzers_against_profiled_requests(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "dispatch.zip"
            metrics, jobs = "ports/west/metrics.py", "islands/tide/jobs.py"
            with ZipFile(artifact, "w") as bundle:
                bundle.writestr(metrics, "def distance():\n    return 31\n")
                bundle.writestr(jobs, "def _forecast():\n    return 17\n\n"
                                "async def heights():\n    return 23\n")

            def record(name, program, *args):
                output = root / name
                with output.open("x", encoding="utf-8") as stream:
                    subprocess.run([sys.executable, "-B", "-c", program, str(artifact), *args],
                                   stdout=stream, check=True, timeout=15, cwd=root)
                return output

            profile = record("profile.json", _CAPTURE_REQUESTS, metrics, "distance",
                             jobs, "heights", jobs, "_forecast")
            scans = [record(run + ".json", _SCAN_ARTIFACT, run) for run in ("ast-scan", "scope-scan")]
            digest = sha256(artifact.read_bytes()).hexdigest()
            scope = dict(org="harbor", environment="desk", service="chart", repository="soundings",
                         commit="edition-21", build="dispatch-zip", artifact_digest=digest)
            requests = [{**scope, **row} for row in json.loads(profile.read_bytes())]
            self.assertEqual([row["observed_method_ids"] for row in requests],
                             [[metrics + ":distance"], [jobs + ":heights"], [jobs + ":_forecast"]])

            def publication(path):
                content = path.read_bytes()
                row = json.loads(content)
                methods = row.pop("methods")
                header = {**scope, **row, "index_digest": sha256(content).hexdigest(),
                          "source": path.name, "target_at": digest, "collected_at": str(row["known_at"])}
                return dict(header, coverage="complete", mapping_count=len(methods), methods=[
                    {**header, **method} for method in methods
                ])

            rows = [publication(path) for path in scans]
            before, after = ({key: row[key] for key in (
                "run", "index_digest", "analyzer_version", "schema_version", "config")}
                for row in rows)
            cutoff = max(row["known_at"] for row in [*rows, *requests])
            options = dict(scope=scope, before=before, after=after, known_at=cutoff,
                           **grants(scope, requests, before, after))

            def compare(**overrides):
                return compare_observation_upgrade(requests, (publication(path) for path in reversed(scans)),
                                                   **dict(options, **overrides))

            result = json.loads(json.dumps(compare()))
            revoked = compare(run_grants={key for key in options["run_grants"] if key[-1] != after["run"]})
            early = compare(known_at=rows[1]["known_at"] - 1)
            candidate = rows[1]
            first, second = candidate["methods"]
            earliest = candidate["known_at"] - 1
            delayed = dict(second, known_at=cutoff + 1, artifact_digest=None)
            copy = dict(candidate, known_at=earliest, methods=[dict(first, known_at=earliest), delayed])
            history = [*rows, copy]
            replay = dict(requests[0], known_at=cutoff)
            at_cutoff = compare_observation_upgrade([replay, *requests], iter(history), **options)
            later = compare_observation_upgrade(requests, iter(history),
                                                **dict(options, known_at=cutoff + 1))
            undated = dict(copy, artifact_digest="ungranted-artifact", known_at=None)
            restricted = compare_observation_upgrade(requests, iter([*history, undated]), **options)
            reduced = dict(candidate, mapping_count=1, methods=[first])
            conflict = compare_observation_upgrade(requests, iter([*rows, reduced]), **options)
            incomplete_replies = {}
            for missing in ("build", "run"):
                incomplete = dict(reduced)
                del incomplete[missing]
                incomplete_replies[missing] = compare_observation_upgrade(
                    requests, iter([*rows, incomplete]), **options)

        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["counts"], {
            "retained": 1, "newly-explained": 1, "explanation-gap": 1, "unknown": 0,
        })
        self.assertEqual([row["status"] for row in result["requests"]],
                         ["retained", "newly-explained", "explanation-gap"])
        retained = result["requests"][0]
        original_sources = [mapping_checks(result, side, retained[side]["methods"][0])[0]["record"]
                            for side in ("before", "after")]
        self.assertEqual([(row["module"], row["source"]) for row in original_sources],
                         [("ports", metrics + ":1"), ("ports.west.metrics", metrics + ":1")])
        self.assertEqual(revoked, {"status": "restricted"})
        self.assertEqual(early["runs"]["after"]["reason"], "no-analysis-snapshot")
        self.assertEqual(early["counts"], {
            "retained": 0, "newly-explained": 0, "explanation-gap": 0, "unknown": 3,
        })
        self.assertEqual(at_cutoff["status"], "compared")
        self.assertEqual(at_cutoff["counts"], result["counts"])
        self.assertEqual(at_cutoff["requests"], result["requests"])
        header, = at_cutoff["runs"]["after"]["records"]
        self.assertEqual(header["known_at"], earliest)
        checked, = mapping_checks(at_cutoff, "after", retained["after"]["methods"][0])
        self.assertEqual(checked["record"], dict(original_sources[1], known_at=earliest))
        self.assertEqual(later["runs"]["after"]["reason"], "conflicting-publications")
        self.assertEqual(later["counts"], early["counts"])
        self.assertEqual(restricted, {"status": "restricted"})
        self.assertEqual(conflict["runs"]["after"]["reason"], "conflicting-publications")
        self.assertEqual(conflict["counts"], early["counts"])
        for missing, reply in incomplete_replies.items():
            with self.subTest(missing=missing):
                self.assertEqual(reply["status"], "partial")
                self.assertEqual(reply["counts"], early["counts"])
                self.assertEqual(reply["runs"]["after"]["reason"], "incomplete-analysis-identity")
                self.assertEqual([row["observations"] for row in reply["requests"]],
                                 [row["observations"] for row in result["requests"]])

    def test_public_consumer_reads_two_independent_publications_and_one_sample(self):
        args = fixture()
        with TemporaryDirectory() as directory:
            root = Path(directory)
            old, new = root / "legacy.json", root / "candidate.json"
            runtime = root / "runtime.json"
            old.write_text(json.dumps(args["analyses"][0]), encoding="utf-8")
            new.write_text(json.dumps(args["analyses"][1]), encoding="utf-8")
            runtime.write_text(json.dumps(args["requests"]), encoding="utf-8")
            args["analyses"] = (json.loads(path.read_text(encoding="utf-8")) for path in (new, old))
            args["requests"] = json.loads(runtime.read_text(encoding="utf-8"))
            result = json.loads(json.dumps(compare_observation_upgrade(**args)))
        self.assertEqual(result["status"], "compared")
        self.assertEqual(result["counts"], {
            "retained": 1, "newly-explained": 1, "explanation-gap": 1, "unknown": 0,
        })
        retained, new, gap = result["requests"]
        self.assertEqual([row["status"] for row in (retained, new, gap)],
                         ["retained", "newly-explained", "explanation-gap"])
        self.assertEqual([(r["observations"][0]["source"], r["observations"][0]["request_id"])
                          for r in (retained, new, gap)],
                         [("telemetry/west", "r-18"), ("telemetry/east", "r-18"),
                          ("telemetry/west", "r-54")])
        self.assertEqual(result["runs"]["before"]["records"][0]["source"], "releases/scan-7")
        self.assertEqual(result["runs"]["after"]["records"][0]["source"], "releases/scan-11")
        self.assertEqual(result["runs"]["after"]["records"][0]["schema_version"], "5")
        before_check, = mapping_checks(result, "before", retained["before"]["methods"][0])
        self.assertEqual(before_check["record"]["module"], "service/lookup")
        after_check, = mapping_checks(result, "after", retained["after"]["methods"][0])
        matched = after_check["record"]
        self.assertEqual((matched["module"], matched["method"], matched["source"]),
                         ("flat-index", "point::resolve", "catalog-b/row-4"))
        self.assertEqual(new["before"]["methods"][0]["status"], "absent")
        self.assertEqual(gap["after"]["methods"][0]["status"], "absent")
        self.assertNotIn("payload", retained["observations"][0])

    def test_reversing_the_explicit_runs_reverses_directional_outcomes(self):
        args = fixture()
        args["before"], args["after"] = args["after"], args["before"]
        args["analyses"][0]["methods"].reverse()
        args["requests"].reverse()
        result = compare_observation_upgrade(**args)
        self.assertEqual([row["status"] for row in result["requests"]],
                         ["newly-explained", "explanation-gap", "retained"])
        self.assertEqual(result["runs"]["before"]["records"][0]["analyzer_version"], "11.0")

    def test_actual_collector_summary_cannot_supply_observed_method_ids(self):
        with TemporaryDirectory() as directory:
            source, log = (Path(directory) / name for name in ("manifest", "trace"))
            artifact = "e" * 64
            attrs = dict(repository="score", revision="rev-5", build="local-6",
                         module="music/runtime", **{"artifact.sha256": artifact})
            identity = dict(repository=attrs["repository"], revision=attrs["revision"],
                            build=attrs["build"], module=attrs["module"], artifactSha256=artifact)
            source.write_text(json.dumps(dict(buildIdentity=identity)), encoding="utf-8")
            span = dict(traceId="f" * 32, spanId="d" * 16, name="runtime:lookup",
                        startTimeUnixNano="15", endTimeUnixNano="21")
            attributes = [dict(key="jjamtong." + key, value=dict(stringValue=value))
                          for key, value in attrs.items()]
            message = dict(resource=dict(attributes=attributes), scopeSpans=[dict(spans=[span])])
            log.write_text(json.dumps(message) + "\n", encoding="utf-8")
            summary = collect(source, log)

        self.assertEqual(summary["status"], "matched")
        self.assertEqual(summary["matchedSpans"], 1)
        trace, = summary["traces"]
        scope = dict(org="orchestra", environment="rehearsal", service="score",
                     repository=identity["repository"], commit=identity["revision"],
                     build=summary["buildSha256"], artifact_digest=artifact)
        args = fixture(scope)
        requests = [dict(scope, source=summary["logSha256"], request_id=trace["traceSha256"],
                         known_at=4, target_at=trace["startUnixNano"], collected_at="4")]
        args.update(requests=requests, **grants(scope, requests, args["before"], args["after"]))
        reply = compare_observation_upgrade(**args)
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["counts"], {
            "retained": 0, "newly-explained": 0, "explanation-gap": 0, "unknown": 1,
        })
        row, = reply["requests"]
        self.assertEqual(row["reason"], "missing-observed-methods")
        self.assertEqual(row["observations"][0]["request_id"], trace["traceSha256"])
        self.assertEqual(reply["runs"]["after"]["status"], "candidate")
