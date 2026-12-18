import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from . import __main__ as cli


class GradleWatchCliTests(unittest.TestCase):
    args = ["watch-gradle", "--repository", "example-owner/inventory",
            "--workflow", "warehouse.yaml", "--branch", "release/retail",
            "--tenant", "inventory", "--java-home", "/example/jdk-21",
            "--state-dir", "/example/gradle-watch", "--interval", "10"]

    def test_once_exits_with_the_poll_result_and_releases_lock(self):
        for status, expected_code in (("published", 0), ("pending", 0), ("error", 1)):
            with self.subTest(status=status), \
                    patch.dict(os.environ, {"JJAMTONG_GITHUB_TOKEN": "example"}), \
                    patch("jjamtong.collectors.github_evidence_sync.gradle_watch.GradleWatcher") as watcher, \
                    redirect_stdout(io.StringIO()) as output:
                watcher.return_value.__enter__.return_value.poll.return_value = {"status": status}
                self.assertEqual(cli.main([*self.args, "--once"]), expected_code)
                self.assertEqual(json.loads(output.getvalue()), {"status": status})
                watcher.return_value.__exit__.assert_called_once()
                source, _, java_home, state_dir = watcher.call_args.args
                self.assertEqual((source.branch, source.workflow, java_home, state_dir),
                                 ("release/retail", ".github/workflows/warehouse.yaml",
                                  Path("/example/jdk-21"), Path("/example/gradle-watch")))

    def test_watch_backs_off_recovers_and_prints_changed_status_only(self):
        with patch.dict(os.environ, {"JJAMTONG_GITHUB_TOKEN": "example"}), \
                patch("jjamtong.collectors.github_evidence_sync.gradle_watch.GradleWatcher") as watcher, \
                patch.object(cli.time, "sleep") as sleep, redirect_stdout(io.StringIO()) as output:
            watcher.return_value.__enter__.return_value.poll.side_effect = [
                {"status": "error", "reason": "GITHUB_REQUEST_FAILED"},
                {"status": "error", "reason": "GITHUB_REQUEST_FAILED"},
                {"status": "published"}, KeyboardInterrupt,
            ]
            self.assertEqual(cli.main(self.args), 0)
            self.assertEqual([item.args[0] for item in sleep.call_args_list], [10, 20, 10])
            self.assertEqual([json.loads(line)["status"] for line in output.getvalue().splitlines()],
                             ["error", "published"])
