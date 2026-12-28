"""Consumer regressions for selected Java call sites and renewed read authority."""
import argparse
from copy import deepcopy
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from jjamtong.tools.analysis_reuse import call_sites as sites
from tests import test_static_call_paths as base


class CallSites(unittest.TestCase):
    def setUp(self):
        self.case = c = base.StaticCallPaths()
        c.setUp()
        self.addCleanup(c.doCleanups)
        self.name = "generated code-1.0/실험/Stage.java"
        self.rows = c.body["tools"]["javaparser"]["calls"]
        self.rows[-1].update(source=self.name, line=8)
        self.rows.extend([dict(self.rows[-1], line=13), dict(self.rows[-1], line=8),
                          dict(self.rows[-1], target=c.overload, line=19),
                          dict(self.rows[-1], caller=c.bridge, target=c.start, line=20)])
        self.prepare()

    def prepare(self):
        c = self.case
        tree = base.sha((self.name + "\0" + "a"*64 + "\n").encode())
        c.body["input"]["sourceTreeSha256"] = tree
        approval = dict(c.publish(), sourceTreeSha256=tree)
        self.report: dict = sites.paths.call_paths(c.path, approval, list(c.start.values()), list(c.end.values()))
        self.selection = c.path.with_name("report.json")
        self.selection.write_text(json.dumps(self.report))
        self.approval = dict(approval, sourceFiles=[dict(path=self.name, sha256="a"*64)])

    def query(self, **kwargs):
        options = dict(analysis=self.case.path, report=self.selection, approval=json.dumps(self.approval),
                       path_index=0, edge_index=0, analyzer="javaparser")
        options.update(kwargs)
        return sites.query(argparse.Namespace(**options), [])

    def test_directed_calls_and_distinct_lines(self):
        for analyzer in ("javaparser", "wala"):
            result = self.query(analyzer=analyzer)
            self.assertEqual(result["status"], "FOUND")
            self.assertEqual(result["locations"], [dict(source=self.name, line=n) for n in (8, 13)])
            self.assertEqual(result["locationVersion"], "1")
            self.assertEqual(result["observation"], "NOT_COLLECTED")
            self.assertNotIn("sample.launch", json.dumps(result))
        self.assertEqual(self.query(analyzer="wala", path_index=1)["status"], "UNKNOWN")

    def test_unresolved_calls_preserve_locations_and_report_gaps(self):
        java = self.case.body["tools"]["javaparser"]
        for owner, status in ((self.case.bridge, "FOUND"), (self.case.start, "PARTIAL"), (None, "PARTIAL")):
            java["unresolved"] = [dict(caller=owner, reason="call-resolution-failed")]
            self.prepare()
            for analyzer in ("javaparser", "wala"):
                result = self.query(analyzer=analyzer)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["locations"], [dict(source=self.name, line=n) for n in (8, 13)])
                if status == "PARTIAL":
                    self.assertEqual(result["reason"], "INCOMPLETE_SOURCE_EVIDENCE")

    def test_approval_and_tree_before_any_read(self):
        with patch.object(sites, "Snapshot", side_effect=AssertionError("unexpected read")):
            self.assertEqual(self.query(approval=None)["status"], "UNKNOWN")
            for key in self.approval:
                copy = dict(self.approval)
                del copy[key]
                self.assertEqual(self.query(approval=json.dumps(copy))["status"], "UNKNOWN")
            self.approval["sourceFiles"][0]["sha256"] = "e"*64
            self.assertEqual(self.query()["status"], "MISMATCH")

    def test_path_report_is_only_a_selection(self):
        for change in (lambda r: r["provenance"].update(configSha256="a"*64),
                       lambda r: r["analyzers"]["wala"].update(paths=[]),
                       lambda r: r["analyzers"]["javaparser"]["paths"][0]["methods"].reverse(),
                       lambda r: r.update(observation="OBSERVED")):
            report = deepcopy(self.report)
            change(report)
            self.selection.write_text(json.dumps(report))
            self.assertNotIn("locations", self.query())

    def test_tree_name_collision_and_empty_unsupported_report(self):
        files = [dict(path=p, sha256="a"*64) for p in ("x/y.java", "x\\y.java")]
        with self.assertRaises(sites.SourceMismatch):
            sites._sources(files, "a"*64)
        for malformed in (False, None, 0, {}, ""):
            self.report["analyzers"]["javaparser"]["paths"] = malformed
            self.selection.write_text(json.dumps(self.report))
            self.assertEqual(self.query()["status"], "UNSUPPORTED")
        self.case.body["schema"] = "jjamtong.methods.v2"
        self.case.path.write_bytes(base.canonical(self.case.body))
        self.approval["analysisSha256"] = base.sha(self.case.path.read_bytes())
        self.report["analyzers"]["javaparser"]["paths"] = []
        self.selection.write_text(json.dumps(self.report))
        self.assertEqual(self.query()["status"], "UNSUPPORTED")

    def test_partial_and_output_cap(self):
        self.rows.append(dict(self.rows[-2], line=True, target=self.case.bridge))
        self.prepare()
        self.assertEqual(self.query()["reason"], "INCOMPLETE_SOURCE_EVIDENCE")
        self.rows.extend(dict(self.rows[-1], line=i+1) for i in range(sites.MAX_LOCATIONS+1))
        self.prepare()
        result = self.query()
        self.assertEqual((result["reason"], len(result["locations"])), ("LOCATION_LIMIT", sites.MAX_LOCATIONS))

    def test_source_text_and_out_of_scope_names(self):
        for name in ("../A.java", "/etc/A.java", "D:/A.java", "not approved.java",
                     "@Mark class Leak/A.java", "open module app.secret/X.java",
                     "package org.private/A.java", "class A.java", "assert customerBalance/Worker.java",
                     "yield value/Stage.java", "org.example.Account secret/Stage.java", "AA\\B.java"):
            for row in self.rows:
                row["source"] = name
            if name != "not approved.java":
                self.name = name
            self.prepare()
            result = self.query()
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(set(result), {"status", "reason", "observation"})
            with self.selection.open("wb+") as output:
                self.assertEqual(sites._emit(result, [], output.fileno()), 2)
            self.assertNotIn(name, json.dumps(result))

    def test_replacement_before_first_write(self):
        for analyzer in ("javaparser", "wala"):
            self.prepare()
            snapshot = sites.Snapshot(self.case.path, sites.paths.MAX_BYTES)
            result = self.query(analyzer=analyzer)
            other = self.case.path.with_suffix(".new")
            other.write_bytes(snapshot.data)
            other.replace(self.case.path)
            with self.selection.open("wb+") as output:
                self.assertEqual(sites._emit(result, [snapshot], output.fileno()), 2)
                output.seek(0)
                self.assertEqual(set(json.load(output)), {"status", "reason", "observation"})

    def test_short_write_then_revoke(self):
        for pipe in (True, False):
            self.prepare()
            snapshot = sites.Snapshot(self.case.path, sites.paths.MAX_BYTES)
            result = self.query()
            write = os.write
            sent = []

            def partial(fd, data):
                sent.append(write(fd, data[:70]))
                self.case.path.unlink()
                return sent[-1]

            with self.selection.open("wb") as output:
                read_fd, fd = os.pipe() if pipe else (None, output.fileno())
                try:
                    with patch.object(os, "write", partial):
                        self.assertEqual(sites._emit(result, [snapshot], fd), 2)
                    self.assertEqual(sent, [70])
                finally:
                    if read_fd is not None:
                        os.close(fd)
                        os.close(read_fd)

    def test_shared_blocking_mode_change_stops_output(self):
        read_fd, fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        self.addCleanup(os.close, fd)
        snapshot = sites.Snapshot(self.case.path, sites.paths.MAX_BYTES)
        with patch.object(snapshot, "check", lambda: os.set_blocking(fd, True)), \
                patch.object(os, "write", side_effect=AssertionError("blocking write")):
            self.assertEqual(sites._emit(self.query(), [snapshot], fd), 2)

    def test_cli_removed_publication(self):
        self.case.path.unlink()
        run = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.analysis_reuse", "call-sites",
                              "--analysis", self.case.path, "--report", self.selection, "--analyzer", "wala",
                              "--path-index", "0", "--edge-index", "0", "--approval", json.dumps(self.approval)],
                             capture_output=True, timeout=10)
        self.assertEqual(run.returncode, 2)
        self.assertEqual(run.stderr, b"")
        self.assertEqual(set(json.loads(run.stdout)), {"status", "observation", "reason"})
