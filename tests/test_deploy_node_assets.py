import copy
import io
import os
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from experiments.deployment_node_assets.cases import example, packet, write


class AssetsTest(unittest.TestCase):
    def setUp(self):
        self.data = example()

    def grant(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name) / "snapshots"
        self.directory.mkdir()
        grant, self.frames = write(self.directory, self.data)
        return grant

    def run_cli(self, grant=None, **options):
        args = dict(org="demo", environment="test", service="ledger", revision="rev-17",
                    at=7, known=19)
        args.update(options)
        command = [sys.executable, "-B", "-m", "jjamtong.tools.deployment_assets"]
        for key, value in args.items():
            command.extend(["--" + key, str(value)])
        data = packet(self.grant() if grant is None else grant, self.frames)
        with tempfile.TemporaryFile() as stream:
            stream.write(data)
            stream.seek(0)
            options = {"input": data} if os.name == "posix" else {"stdin": stream}
            result = subprocess.run(command, capture_output=True, timeout=10, **options)
        self.assertEqual(result.stderr, b"")
        self.assertNotIn(tempfile.gettempdir().encode(), result.stdout)
        body = json.loads(result.stdout)
        self.assertEqual(result.returncode, 0 if body["status"] == "complete" else 1)
        return body

    def test_shared(self):
        result = self.run_cli()
        self.assertEqual(result["status"], "complete")
        asset, = result["assets"]
        self.assertEqual(asset["asset"], "asset-0")
        self.assertEqual(asset["node"], dict(cluster="lab-east", nativeId="worker", incarnation="0"))
        self.assertEqual([p["source"] for p in asset["observations"]], ["watch-0", "watch-1"])
        self.assertEqual(asset["declarations"], self.data["catalog"]["records"])
        self.assertEqual(len(self.run_cli(known=14)["assets"][0]["observations"]), 1)

    def test_rollout(self):
        self.data = example(True)
        for when, uid, asset in [(9, "id-0", "asset-0"), (10, "id-1", "asset-1")]:
            row, = self.run_cli(at=when)["assets"]
            self.assertEqual((row["asset"], row["observations"][0]["podUid"]), (asset, uid))
        self.assertEqual(self.run_cli(at=10, known=14)["status"], "unknown")
        self.assertEqual(self.run_cli(at=20)["status"], "unknown")

    def test_missing_or_dependent_evidence(self):
        for update, reason in [({"source": "inventory"}, "unknown-independent-source"),
                               ({"source": None}, "unknown-source"),
                               ({"build": ""}, "unknown-build"),
                               ({"kind": "declared"}, "unobserved")]:
            with self.subTest(reason=reason):
                self.data = example()
                for row in self.data["placements"]["records"]:
                    row.update(update)
                self.assertEqual(self.run_cli(), dict(status="unknown", reasons=[reason], assets=[]))
        self.data["placements"]["records"] = []
        self.assertEqual(self.run_cli()["status"], "unknown")

    def test_incomplete_or_wrong_node(self):
        for change in ({"cluster": "elsewhere"}, {"incarnation": "17"}, {"nativeId": "other"}):
            self.data = example()
            self.data["catalog"]["records"][0]["node"].update(change)
            result = self.run_cli()
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["reasons"], ["missing-mapping"])
            self.assertEqual(result["assets"], [])
            self.assertEqual(result["unmapped"][0]["reason"], "missing-mapping")
        self.data = example()
        self.data["placements"]["records"][0].pop("workload")
        result = self.run_cli()
        self.assertEqual(result["reasons"], ["incomplete-chain"])
        self.assertEqual(len(result["assets"][0]["observations"]), 1)

    def test_conflicts_and_limits(self):
        mappings = self.data["catalog"]["records"]
        other = dict(mappings[0]["node"], cluster="another")
        mappings.append(dict(mappings[0], node=other, asset="other-ref"))
        rows = self.data["placements"]["records"]
        rows.append(dict(rows[0], node=other, workload="another", podName="new"))
        result = self.run_cli(limit=1)
        self.assertEqual(result["reasons"], ["query-limit"])
        self.assertEqual([a["asset"] for a in result["assets"]], ["other-ref"])
        mappings.append(dict(mappings[1], asset="conflicting"))
        limited = self.run_cli(limit=1)
        self.assertEqual(limited["reasons"], ["conflicting-mapping", "query-limit"])
        self.assertEqual(len(limited["assets"]), 1)
        self.assertNotIn("unmapped", limited)
        rows.append(dict(rows[0], build="unrelated"))
        result = self.run_cli()
        self.assertIn("conflicting-placement", result["reasons"])
        self.assertEqual([p["podUid"] for p in result["assets"][0]["observations"]], ["id-1"])

    def test_not_opened(self):
        from jjamtong.tools import deployment_assets as cli
        grant = self.grant()
        for role in ("placements", "catalog"):
            revoked = copy.deepcopy(grant)
            revoked[role]["read"] = False
            for item in (revoked, dict(grant, expires=1), {}, dict(grant, scope={})):
                with patch.object(cli, "snapshot", side_effect=AssertionError):
                    self.assertEqual(cli.query(item, grant["scope"], 7, 19, 10, io.BytesIO()), {"status": "restricted"})
                self.assertEqual(self.run_cli(item), {"status": "restricted"})
        for key in grant["scope"]:
            self.assertEqual(self.run_cli(grant, **{key: "another"}), {"status": "restricted"})

    def test_pins_and_formats(self):
        grant = self.grant()
        self.frames["placements"] += b" "
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})
        grant = self.grant()
        self.frames["placements"] = self.frames["catalog"]
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})
        self.data["catalog"]["scope"] = dict(self.data["catalog"]["scope"], org="other")
        self.assertEqual(self.run_cli(), {"status": "restricted"})
        self.data = example()
        self.data["placements"]["schema"] = "unsupported/v2"
        self.assertEqual(self.run_cli(), {"status": "unsupported"})

    def test_invalid_times_and_caps(self):
        for invalid in (False, -1, 22):
            self.data = example()
            self.data["catalog"]["records"][0]["validFrom"] = invalid
            self.assertIn("invalid-time", self.run_cli()["reasons"])
        self.data["catalog"]["records"][0]["asset"] = "a" * (1024 * 1024)
        self.assertEqual(self.run_cli(), dict(status="partial", reasons=["byte-limit"]))

    def test_display_boundaries(self):
        self.data["placements"]["records"][0]["podName"] = "/private/hidden"
        self.data["placements"]["records"][1]["source"] = "invalid\nbody"
        result = self.run_cli()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["assets"], [])
        self.assertNotIn("hidden", json.dumps(result))
        self.assertEqual(self.run_cli(revision="/private/hidden"), {"status": "restricted"})

    def test_incomplete_observation_still_disputes_node(self):
        for field in ("build", "source", "workload", "podName"):
            with self.subTest(field=field):
                self.data = example()
                rows = self.data["placements"]["records"]
                other = copy.deepcopy(rows[0])
                other.pop(field)
                other["node"]["incarnation"] = "9"
                rows.append(other)
                result = self.run_cli()
                self.assertIn("conflicting-placement", result["reasons"])
                self.assertEqual([r["podUid"] for r in result["assets"][0]["observations"]], ["id-1"])

    def test_unapproved_large_replacement(self):
        grant = self.grant()
        self.frames["catalog"] = b"x" * (1024 * 1024 + 1)
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})

    def test_approved_non_utf8(self):
        import hashlib
        grant = self.grant()
        pin = grant["catalog"]
        self.frames["catalog"] = b"\xff"
        pin.update(sha256=hashlib.sha256(b"\xff").hexdigest(), size=1)
        self.assertEqual(self.run_cli(grant), {"status": "unsupported"})

    def test_conflicting_asset_without_source(self):
        rows = self.data["catalog"]["records"]
        rows.append(dict(rows[0], asset="other", source=None))
        result = self.run_cli()
        self.assertIn("conflicting-mapping", result["reasons"])
        self.assertEqual(result["assets"], [])

    def test_missing_node_generation_cannot_hide_conflict(self):
        rows = self.data["placements"]["records"]
        other = copy.deepcopy(rows[0])
        other["node"].pop("incarnation")
        other["build"] = "different"
        rows.append(other)
        result = self.run_cli()
        self.assertIn("conflicting-placement", result["reasons"])
        self.assertEqual([r["podUid"] for r in result["assets"][0]["observations"]], ["id-1"])

    def test_expiry_during_read_and_before_output(self):
        from jjamtong.tools import deployment_assets as cli
        import contextlib
        grant = self.grant()
        args = ["assets", "--at", "7", "--known", "19"]
        for key, value in grant["scope"].items():
            args.extend(["--" + key, value])
        original = cli.snapshot
        for cutoff in (1, 2):
            opened = []

            def read(*args):
                record = original(*args)
                opened.append(record["schema"])
                if len(opened) == cutoff:
                    clock.return_value = grant["expires"]
                return record

            stdin = io.TextIOWrapper(io.BytesIO(packet(grant, self.frames)))
            output = io.StringIO()
            with patch.object(cli.time, "time", return_value=1) as clock, patch.object(
                    cli, "snapshot", side_effect=read), patch.object(sys, "argv", args), patch.object(
                    sys, "stdin", stdin), contextlib.redirect_stdout(output):
                self.assertEqual(cli.main(), 1)
            self.assertEqual(len(opened), cutoff)
            self.assertEqual(json.loads(output.getvalue()), {"status": "restricted"})

    def test_missing_chain_and_unknown_reasons(self):
        for placement in self.data["placements"]["records"]:
            for field in ("workload", "build", "source"):
                del placement[field]
        result = self.run_cli()
        self.assertEqual(result["status"], "partial")
        self.assertEqual(set(result["reasons"]), {"incomplete-chain", "unknown-source", "unknown-build"})

    def test_restriction_before_unsupported(self):
        from jjamtong.tools import deployment_assets as cli
        grant = self.grant()
        grant["catalog"]["path"] = "\x00"
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})
        with patch.object(cli, "snapshot", side_effect=AssertionError):
            self.assertEqual(cli.query(grant, grant["scope"], 7, 19, 10, io.BytesIO()), {"status": "restricted"})
        self.data["catalog"].update(scope={}, schema="v2")
        self.assertEqual(self.run_cli(), {"status": "restricted"})

    def test_known_node_mapping_is_checked_without_build_or_source(self):
        for field in ("build", "source"):
            for conflict in (True, False):
                self.data = example()
                for row in self.data["placements"]["records"]:
                    del row[field]
                mappings = self.data["catalog"]["records"]
                if conflict:
                    mappings.append(dict(mappings[0], asset="disputed"))
                else:
                    mappings.clear()
                result = self.run_cli()
                self.assertEqual(result["status"], "partial")
                self.assertEqual(result["assets"], [])
                self.assertIn("unknown-" + field, result["reasons"])
                self.assertIn("conflicting-mapping" if conflict else "missing-mapping", result["reasons"])

    def test_same_size_replacement(self):
        grant = self.grant()
        self.frames["placements"] = self.frames["placements"].replace(b"watch-0", b"watch-9")
        self.assertEqual(len(self.frames["placements"]), grant["placements"]["size"])
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})

    def test_irrelevant_rows_do_not_change_historical_answer(self):
        baseline = self.run_cli()
        for doc in self.data.values():
            rows = doc["records"]
            rows.append(dict(rows[0], collectedAt=20, futureField=True))
            rows.append({"validFrom": 8, "validUntil": 12})
            rows.append({"validFrom": 4, "validUntil": 7, "collectedAt": None})
        self.assertEqual(self.run_cli(), baseline)
        self.assertEqual(self.run_cli(known=20)["status"], "unsupported")

    def test_overlapping_name_is_scoped_to_namespace(self):
        self.data = example(True)
        for doc in self.data.values():
            doc["records"][0]["validUntil"] = 11
        result = self.run_cli(at=10)
        self.assertEqual(result["assets"], [])
        self.assertIn("conflicting-pod-name", result["reasons"])
        self.assertEqual(self.run_cli(at=11)["status"], "complete")
        self.data["placements"]["records"][0]["namespace"] = "separate"
        result = self.run_cli(at=10)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(len(result["assets"]), 2)

    def test_unsupported_kind_with_missing_times(self):
        rows = self.data["placements"]["records"]
        rows.append({"kind": "inferred", "collectedAt": 25})
        self.assertEqual(self.run_cli()["status"], "complete")
        self.assertEqual(self.run_cli(known=25), {"status": "unsupported"})

    def test_nonstandard_json_is_rejected_before_use(self):
        for constant in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(constant=constant):
                self.data = example()
                grant = self.grant()
                grant["extra"] = constant
                self.assertEqual(self.run_cli(grant), {"status": "restricted"})
                self.data["placements"]["records"].append({"collectedAt": 100, "value": constant})
                self.assertEqual(self.run_cli(), {"status": "unsupported"})


    def test_no_path_reopening_or_trailing_bytes(self):
        grant = self.grant()
        moved = self.directory.with_name("moved")
        self.directory.rename(moved)
        self.directory.mkdir()
        (self.directory / "catalog.json").write_bytes(b"unrelated")
        self.assertEqual(self.run_cli(grant)["status"], "complete")
        grant["catalog"]["path"] = str(self.directory / "catalog.json")
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})
        del grant["catalog"]["path"]
        self.frames["catalog"] += b"x"
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})

    def test_denial_does_not_consume_snapshots(self):
        from jjamtong.tools import deployment_assets as cli
        import contextlib
        grant = self.grant()
        grant["catalog"]["read"] = False
        data = packet(grant, self.frames)
        raw = io.BytesIO(data)
        stdin = io.TextIOWrapper(io.BufferedReader(raw))
        args = ["assets", "--at", "7", "--known", "19"]
        for key, value in grant["scope"].items():
            args.extend(["--" + key, value])
        with patch.object(sys, "argv", args), patch.object(sys, "stdin", stdin), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(), 1)
        self.assertEqual(raw.tell(), data.index(b"\n") + 1)

    def test_unmapped_observations_and_irrelevant_declarations(self):
        baseline = self.run_cli()
        claims = self.data["catalog"]["records"]
        extra = copy.deepcopy(claims[0])
        extra["node"]["cluster"] = "unrelated"
        del extra["asset"]
        claims.append(extra)
        self.assertEqual(self.run_cli(), baseline)
        claims.append(dict(claims[0], asset="disputed"))
        for reason in ("conflicting-mapping", "missing-mapping"):
            answer = self.run_cli()
            self.assertEqual(answer["assets"], [])
            entry, = answer["unmapped"]
            self.assertNotIn("asset", entry)
            self.assertEqual(entry["reason"], reason)
            self.assertEqual(entry["observations"], self.data["placements"]["records"])
            claims.clear()

    @unittest.skipUnless(os.name == "posix", "requires POSIX pipe readiness")
    def test_waiting_for_input_or_eof_stops_at_expiry(self):
        import time
        grant = self.grant()
        args = [sys.executable, "-B", "-m", "jjamtong.tools.deployment_assets",
                "--at", "7", "--known", "19"]
        for key, value in grant["scope"].items():
            args.extend(["--" + key, value])
        for eof in (False, True):
            grant["expires"] = int(time.time()) + 2
            data = packet(grant, self.frames)
            with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as process:
                try:
                    process.stdin.write(data if eof else data[:data.index(b"\n") + 1])
                    process.stdin.flush()
                    self.assertEqual(process.wait(timeout=4), 1)
                    self.assertEqual(json.loads(process.stdout.read()), {"status": "restricted"})
                    self.assertEqual(process.stderr.read(), b"")
                finally:
                    if process.poll() is None:
                        process.kill()

    @unittest.skipUnless(sys.platform in ("linux", "darwin"), "requires POSIX shell")
    def test_no_standard_input(self):
        result = subprocess.run(["/bin/sh", "-c", 'exec "$@" 0<&-', "sh", sys.executable, "-B",
                                 "-m", "jjamtong.tools.deployment_assets", "--org", "demo",
                                 "--environment", "test", "--service", "ledger", "--revision",
                                 "rev-17", "--at", "7", "--known", "19"],
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout), {"status": "restricted"})

    def test_expiry_out_of_range_on_file_and_pipe(self):
        grant = self.grant()
        grant["expires"] = 10 ** 400
        args = [sys.executable, "-B", "-m", "jjamtong.tools.deployment_assets",
                "--at", "7", "--known", "19"]
        for key, value in grant["scope"].items():
            args.extend(["--" + key, value])
        data = packet(grant, self.frames)
        with tempfile.TemporaryFile() as stream:
            stream.write(data)
            stream.seek(0)
            for options in ({"stdin": stream}, {"input": data}):
                result = subprocess.run(args, capture_output=True, timeout=5, **options)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stderr, b"")
                self.assertEqual(json.loads(result.stdout), {"status": "restricted"})
            self.assertEqual(stream.tell(), data.index(b"\n") + 1)

    def test_unsupported_version_does_not_mask_restriction(self):
        self.data["placements"]["schema"] = "placements/v2"
        grant = self.grant()
        self.frames["catalog"] += b"extra"
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})
        grant = self.grant()
        grant["catalog"]["sha256"] = "0" * 64
        self.assertEqual(self.run_cli(grant), {"status": "restricted"})
        self.data["catalog"]["scope"]["org"] = "other"
        self.assertEqual(self.run_cli(), {"status": "restricted"})

    def test_regular_file_transport(self):
        grant = self.grant()
        args = [sys.executable, "-B", "-m", "jjamtong.tools.deployment_assets",
                "--at", "7", "--known", "19"]
        for key, value in grant["scope"].items():
            args.extend(["--" + key, value])
        with tempfile.TemporaryFile() as stream:
            stream.write(packet(grant, self.frames))
            stream.seek(0)
            result = subprocess.run(args, stdin=stream, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout), self.run_cli(grant))
