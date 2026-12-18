"""Regression checks for the experiment boundary and interruption oracle."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from jjamtong.platform.evidence.test_contracts import sample
from . import lab, outage
from .__main__ import inputs


class LabTests(unittest.TestCase):
    def test_only_disposable_loopback_bindings(self):
        self.assertEqual(lab.bound_port(b"127.0.0.1:18522\n"), 18522)
        for value in (b"0.0.0.0:18522", b"127.0.0.1:0", b"127.0.0.1:65536",
                      b"127.0.0.1:1234\n127.0.0.1:2234"):
            with self.assertRaises(ValueError):
                lab.bound_port(value)

    def test_remote_engine_never_starts(self):
        with patch.dict(os.environ, {"DOCKER_HOST": "tcp://example.invalid"}, clear=True), \
                patch.object(lab, "docker") as commands, self.assertRaises(ValueError):
            with lab.Lab([]).open():
                self.fail("Unexpected remote database")
        commands.assert_not_called()

    def test_partial_startup_cleans_only_the_allocated_id(self):
        identifier = "1" * 64
        with patch.object(lab, "require_local_engine"), patch.object(lab, "docker") as commands:
            commands.side_effect = [identifier.encode(), TimeoutError(), b""]
            with self.assertRaises(TimeoutError), lab.Lab([]).open():
                self.fail("Unexpected successful startup")
            commands.assert_called_with("rm", "-f", "-v", identifier)

    def test_missing_archive_is_not_a_new_seeded_database(self):
        for archive in (None, b"", b"invalid"):
            with self.assertRaises(ValueError):
                lab.Lab([]).restored(archive)

    def test_inputs_require_different_builds(self):
        with TemporaryDirectory() as directory:
            paths = [Path(directory, name) for name in ("left", "right")]
            for path in paths:
                path.write_text(json.dumps(sample(path.name, "same-build")))
            with self.assertRaisesRegex(ValueError, "two builds"):
                inputs(paths)
            paths[1].write_text(json.dumps(sample("right", "different")))
            self.assertEqual(len(inputs(paths)), 2)


class OutageTests(unittest.TestCase):
    def fixture(self):
        case = MagicMock()
        case.indices = [{"analysisRunId": "one"}, {"analysisRunId": "two"}]
        case.store.publish.return_value = False
        case.connect.return_value.execute.return_value.fetchone.return_value = (2,)
        restored = case.connect.return_value.__enter__.return_value.execute.return_value
        restored.fetchall.return_value = [(1,)]
        restored.fetchone.side_effect = [(index,) for index in case.indices]
        self.responses = [(200, {"snapshots": [1, 2]}),
                          (503, {"error": "DATABASE_UNAVAILABLE"}), (200, {}),
                          (200, {"snapshots": [1, 2]})]
        return case, restored

    def test_uncommitted_row_and_changed_catalog_fail_recovery(self):
        for fault in ("extra-row", "changed-build", "busy", "empty", "duplicate", None):
            with self.subTest(fault=fault), ExitStack() as stack:
                case, restored = self.fixture()
                if fault == "extra-row":
                    restored.fetchall.return_value.append((2,))
                if fault == "changed-build":
                    self.responses[-1] = (200, {"snapshots": [1, 3]})
                if fault == "busy":
                    self.responses[1] = (503, {"error": "WORKSPACE_BUSY"})
                if fault == "empty":
                    self.responses[1] = (200, {"snapshots": []})
                if fault == "duplicate":
                    case.store.publish.return_value = True
                case.get.side_effect = self.responses
                if fault:
                    stack.enter_context(self.assertRaises(AssertionError))
                outage.run(case)
