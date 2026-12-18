"""Small local files exercise source binding, streaming and capture isolation."""
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from jjamtong.tools.evidence_web.captures import load_workspace
from jjamtong.tools.evidence_web.live_feed import LiveFeed
from experiments.web_preview.data import build_sample
from jjamtong.tools.evidence_web.source_link import SourceLink
from jjamtong.tools.evidence_web.unified import UnifiedWorkspace
from jjamtong.tools.method_evidence.evidence import RESOURCE_KEYS, digest


class LiveSource(unittest.TestCase):
    def save(self, name, obj):
        path = self.root / name
        path.write_text(json.dumps(obj))
        return path

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.log = self.root / "tail"
        self.log.touch()
        indices, _, self.config = build_sample()
        self.index = i = indices[1]
        self.build = b = i["buildIdentity"]
        self.symbol = m = i["methods"][0]
        folder = "apps/pay/generated"
        self.file = self.root / folder / "x/Entry.java"
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"class Entry {}")
        sibling = self.root / "shared/Lib.java"
        sibling.parent.mkdir()
        sibling.write_bytes(b"class Lib {}")
        frame = sha256()
        for path in (self.file, sibling):
            for part in (path.relative_to(self.root).as_posix().encode(), path.read_bytes()):
                frame.update(len(part).to_bytes(8, "big"))
                frame.update(part)
        entry = "x/Entry.java\0" + sha256(self.file.read_bytes()).hexdigest() + "\n"
        i["input"].update(sourceTreeSha256=sha256(entry.encode()).hexdigest(), artifactSha256=b["artifactSha256"])
        del i["indexSha256"]
        i["indexSha256"] = digest(i)
        self.index_file = self.save("index", i)
        self.w = load_workspace(UnifiedWorkspace, [self.index_file], [], self.config)
        self.w.feed = LiveFeed(self.log, self.w)
        method = dict(id="m", module=b["module"], className=m["class"], name=m["name"], signature="()V",
                      path=folder + "/x/Entry.java", kind="method", visibility="public")
        self.data = dict(schema="jjamtong.service-source.v1", limitations=[], metrics=dict(failedFiles=0),
                         service=dict(name="payments", revision=b["revision"], dirty=False, sourceSha256=frame.hexdigest()),
                         provenance=dict(repositoryFingerprintSha256=sha256(b["repository"].encode()).hexdigest()),
                         modules=[dict(id=b["module"]), dict(id="shared")], edges=[],
                         methods=[method, dict(method, module="shared", id="other", path="shared/Lib.java")],
                         endpoints=[dict(id="entry", module=b["module"], handlerId="m", path="/pay", httpMethod="PUT")])
        self.binding = dict(run=i["analysisRunId"], indexSha256=i["indexSha256"], buildIdentity=b,
                            root=str(self.root), moduleRoot=folder, sourceRoots=["shared", folder])
        self.bind()

    def bind(self):
        snapshot = self.save("source", self.data)
        self.binding.update(snapshot=str(snapshot), snapshotSha256=sha256(snapshot.read_bytes()).hexdigest())
        self.w.link = SourceLink(self.save("link", self.binding), self.w)
        self.pin = dict(generation=self.w.local_summary({})["generation"], version="current")

    def line(self, span="1", **resource):
        def attrs(values):
            return [dict(key=k, value=dict(stringValue=v)) for k, v in values.items()]
        res = dict(self.build, configSha256=self.config)
        res.update(resource)
        tags = attrs({"code.namespace": self.symbol["class"], "code.function": self.symbol["name"]})
        record = dict(traceId="e"*32, spanId=span*16, attributes=tags, name="private", startTimeUnixNano="1")
        return json.dumps(dict(resource=dict(attributes=attrs({RESOURCE_KEYS[k]: v for k, v in res.items()})),
                               scopeSpans=[dict(spans=[record])])).encode() + b"\n"

    def append(self, data):
        with self.log.open("ab") as stream:
            stream.write(data)
        return self.w.context({})["live"]

    def lookup(self, **params):
        return self.w.local_runtime(dict(self.pin, **(params or dict(endpoint_id="entry"))))

    def test_append_and_late_span_without_restarting(self):
        self.assertEqual("EMPTY", self.lookup()["availability"])
        line = self.line()
        self.assertEqual("INCOMPLETE_LINE", self.append(line[:-1])["status"])
        self.assertEqual(0, self.w.build_info["traces"])
        self.assertEqual(1, self.append(b"\n")["revision"])
        self.assertEqual(1, self.append(line)["revision"])
        self.assertEqual(2, self.append(self.line("2"))["revision"])
        hit = self.lookup()
        self.assertEqual("AVAILABLE", hit["availability"])
        self.assertEqual([dict(traceId="e"*32, spanCount=2)], hit["traces"])
        self.assertEqual(hit["traces"], self.lookup(method_id="m")["traces"])
        self.assertEqual(1, self.w.snapshots({})["snapshots"][0]["recordedRequests"])
        detail = self.w.trace(dict(hit["ref"], trace_id="e"*32))
        self.assertEqual(2, len(detail["spans"]))
        self.assertNotIn("private", json.dumps(detail))

    def test_ambiguous_method_wrong_module_and_stale_generation(self):
        self.append(self.line())
        old = self.pin
        self.data["methods"].append(dict(self.data["methods"][0], id="duplicate", signature="(I)V"))
        self.bind()
        self.assertEqual("changed", self.w.local_runtime(dict(old, endpoint_id="entry"))["problem"])
        for selection in ({}, {"method_id": "other"}, {"method_id": "not-found"}):
            self.assertEqual("UNRESOLVED", self.lookup(**selection)["availability"])
        rows = self.w.local_catalog(dict(self.pin, kind="methods"))["items"]
        self.assertEqual({"m", "duplicate"}, {r["id"] for r in rows})

    def test_mismatch_and_file_change(self):
        live = self.append(self.line(configSha256="9"*64) + self.line(build="foreign") +
                           self.line(artifactSha256="a"*64) + b"{broken}\n")
        self.assertEqual((0, 4), (live["revision"], live["rejected"]))
        self.assertEqual([], self.lookup()["traces"])
        self.log.rename(self.root / "old")
        self.assertEqual("UNAVAILABLE", self.w.context({})["live"]["status"])
        self.assertEqual("FILE_CHANGED", self.append(self.line())["status"])
        self.assertEqual(0, self.w.build_info["traces"])

    def test_detected_truncation_requires_reconnect_even_after_regrowth(self):
        self.append(self.line())
        self.log.write_bytes(b"")
        self.assertEqual("FILE_CHANGED", self.w.context({})["live"]["status"])
        status = self.append(self.line("2") + self.line("3"))
        self.assertEqual(("FILE_CHANGED", 1), (status["status"], status["revision"]))
        self.assertEqual(1, self.lookup()["traces"][0]["spanCount"])

    def test_conflicting_live_records_withdraw_the_trace(self):
        self.append(self.line())
        result = self.append(self.line().replace(b'"startTimeUnixNano": "1"', b'"startTimeUnixNano": "3"'))
        self.assertEqual((2, 1), (result["revision"], result["rejected"]))
        self.append(self.line("3"))
        self.assertFalse(self.lookup()["traces"])

    def test_pinned_input_drift_and_missing_config(self):
        with self.assertRaises(ValueError):
            load_workspace(UnifiedWorkspace, [self.index_file], [], "invalid")
        with self.assertRaises(ValueError):
            LiveFeed(self.log, load_workspace(UnifiedWorkspace, [self.index_file], []))
        for field, value in (("dirty", True), ("revision", "changed")):
            old = self.data["service"][field]
            self.data["service"][field] = value
            with self.assertRaises(ValueError):
                self.bind()
            self.data["service"][field] = old
        self.file.write_bytes(b"class Drift {}")
        with self.assertRaises(ValueError):
            self.bind()
