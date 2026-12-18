"""Command line entry point for one explicit GitHub Actions source."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .collector import Collector, GitHubTransport, ImportError, SourceConfig
from .contract import CONTRACT


def _write_receipts(directory, receipts):
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    for receipt in receipts:
        destination = target / ("run-" + receipt.run_id + "-attempt-" + receipt.attempt + ".json")
        data = json.dumps(receipt.json(), sort_keys=True, separators=(",", ":")) + "\n"
        descriptor, temporary = tempfile.mkstemp(prefix=".receipt-", dir=target)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, destination)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)


def _single(args, continue_on_error=False):
    token, dsn = os.environ.get("JJAMTONG_GITHUB_TOKEN"), os.environ.get("JJAMTONG_EVIDENCE_DSN")
    if not token or not dsn:
        raise ValueError("JJAMTONG_GITHUB_TOKEN and JJAMTONG_EVIDENCE_DSN are required")
    # Keep --help and injected/offline collection usable without the optional
    # PostgreSQL driver's environment; a real pull still uses the existing store.
    from jjamtong.platform.evidence.postgres import PostgresEvidenceStore
    source = SourceConfig(args.repository, args.workflow, args.branch, args.tenant, args.pages)
    collector = Collector(source, GitHubTransport(token), PostgresEvidenceStore(dsn), CONTRACT)
    receipts = collector.collect(args.run_id, continue_on_error, lambda exc: print(
        "github evidence sync failed: " + str(exc), file=sys.stderr))
    if args.receipts:
        try:
            _write_receipts(args.receipts, receipts)
        except OSError:
            raise ValueError("RECEIPT_WRITE_FAILED") from None
    for receipt in receipts:
        print(json.dumps(receipt.json(), sort_keys=True))


def _pull_gradle(args):
    from .gradle_artifact import collect_verified_gradle, fetch_gradle_source

    token = os.environ.get("JJAMTONG_GITHUB_TOKEN")
    if not token:
        raise ValueError("JJAMTONG_GITHUB_TOKEN is required")
    source = SourceConfig(args.repository, args.workflow, args.branch, args.tenant)
    artifact = fetch_gradle_source(source, GitHubTransport(token), args.run_id, args.run_attempt)
    result = collect_verified_gradle(source, artifact, args.checkout, args.java_home, args.output, args.baseline)
    print(json.dumps(result, sort_keys=True))


def _watch_gradle(args):
    from .gradle_watch import GradleWatcher

    token = os.environ.get("JJAMTONG_GITHUB_TOKEN")
    if not token:
        raise ValueError("JJAMTONG_GITHUB_TOKEN is required")
    source = SourceConfig(args.repository, args.workflow, args.branch, args.tenant)
    last = None
    delay = args.interval
    previous_handler = signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        with GradleWatcher(source, GitHubTransport(token), args.java_home, args.state_dir) as watcher:
            while True:
                try:
                    outcome = watcher.poll()
                except (ValueError, OSError, subprocess.SubprocessError) as exc:
                    outcome = {"status": "error", "reason": str(exc)}
                if outcome != last:
                    print(json.dumps(outcome, sort_keys=True), flush=True)
                    last = outcome
                failed = outcome["status"] == "error"
                if args.once:
                    return int(failed)
                if not failed:
                    delay = args.interval
                time.sleep(delay)
                if failed:
                    delay = min(delay * 2, 300)
    finally:
        signal.signal(signal.SIGTERM, previous_handler)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m jjamtong.collectors.github_evidence_sync")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("pull", "watch"):
        command = commands.add_parser(name)
        command.add_argument("--repository", required=True)
        command.add_argument("--workflow", required=True, help="workflow filename (for example ci.yml)")
        command.add_argument("--branch", default="main")
        command.add_argument("--tenant", required=True)
        command.add_argument("--run-id")
        command.add_argument("--pages", type=int, default=3)
        command.add_argument("--receipts")
        if name == "watch":
            command.add_argument("--interval", type=int, default=30)
    gradle = commands.add_parser("pull-gradle", help="Verify an Actions Gradle export and collect its checkout")
    gradle.add_argument("--repository", required=True)
    gradle.add_argument("--workflow", required=True)
    gradle.add_argument("--branch", required=True)
    gradle.add_argument("--tenant", required=True)
    gradle.add_argument("--run-id", required=True)
    gradle.add_argument("--run-attempt", required=True)
    gradle.add_argument("--checkout", required=True, type=Path)
    gradle.add_argument("--java-home", required=True, type=Path)
    gradle.add_argument("--output", required=True, type=Path)
    gradle.add_argument("--baseline", type=Path)
    watch_gradle = commands.add_parser("watch-gradle", help="Follow one GitHub branch's Gradle source evidence")
    watch_gradle.add_argument("--repository", required=True)
    watch_gradle.add_argument("--workflow", required=True, help="workflow filename (for example ci.yml)")
    watch_gradle.add_argument("--branch", required=True)
    watch_gradle.add_argument("--tenant", required=True)
    watch_gradle.add_argument("--java-home", required=True, type=Path)
    watch_gradle.add_argument("--state-dir", required=True, type=Path)
    watch_gradle.add_argument("--interval", type=int, default=30, help="seconds between polls (10–300)")
    watch_gradle.add_argument("--once", action="store_true", help="poll once and exit")
    args = parser.parse_args(argv)
    if args.command == "pull-gradle":
        try:
            _pull_gradle(args)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print("github Gradle source sync failed: " + str(exc), file=sys.stderr)
            return 1
        return 0
    if args.command == "watch-gradle":
        if not 10 <= args.interval <= 300:
            parser.error("--interval must be between 10 and 300 seconds")
        try:
            return _watch_gradle(args)
        except KeyboardInterrupt:
            return 0
        except (ImportError, ValueError, OSError) as exc:
            print("github Gradle source watch failed: " + str(exc), file=sys.stderr)
            return 1
    if args.command == "watch" and args.interval < 10:
        parser.error("--interval must be at least 10 seconds")
    if args.command == "pull":
        try:
            _single(args)
        except (ImportError, ValueError) as exc:
            print("github evidence sync failed: " + str(exc), file=sys.stderr)
            return 1
        return 0
    while True:
        try:
            _single(args, continue_on_error=True)
        except (ImportError, ValueError) as exc:
            # Per-run and transient failures remain sanitized; the next poll retries.
            print("github evidence sync failed: " + str(exc), file=sys.stderr)
        time.sleep(args.interval)


if __name__ == "__main__":
    raise SystemExit(main())
