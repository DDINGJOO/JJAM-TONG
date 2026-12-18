"""#8 · BDD-VER-001..003. Recheck a synthetic index and named source files."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if __package__:
    from .test_version_identity_counterexamples import EXAMPLE, check_snapshot
else:
    from test_version_identity_counterexamples import EXAMPLE, check_snapshot


def fingerprints(index, root, sources):
    """The fixture supplies a nonempty manifest of relative source paths."""
    entries = [(name, sha256((root / name).read_bytes()).hexdigest())
               for name in sorted(sources)]
    return dict(indexDigest=sha256(index.read_bytes()).hexdigest(),
                tree=sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest())


def lookup(request, snapshot, files, between_reads=None):
    result = check_snapshot(request, snapshot)
    if result["status"] != "matched":
        return result
    _, root, sources = files
    if not sources:
        return dict(result, status="unknown", linkedRun=None, missing=["files.tree"])
    try:
        before = fingerprints(*files)
        if between_reads:
            between_reads()
        after = fingerprints(*files)
    except FileNotFoundError as error:
        return dict(result, status="unknown", linkedRun=None,
                    missing=[Path(error.filename).relative_to(root).as_posix()])
    except OSError as error:
        return dict(result, status="unknown", linkedRun=None, readError=type(error).__name__)
    result.update(before=before, after=after)
    if before != after:
        return dict(result, status="changed", linkedRun=None,
                    differences=[key for key in before if before[key] != after[key]])
    return dict(check_snapshot(request, {**snapshot, **after}), before=before, after=after)


class FileEvidenceTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.index = self.root / "calls.idx"
        self.index.write_bytes(b"\x00A\xff")
        self.sources = ["fares/rules.txt", "common/rules.txt"]
        for name, data in zip(self.sources, (b"zone A\n", b"unit 1\n")):
            path = self.root / name
            path.parent.mkdir()
            path.write_bytes(data)
        self.files = self.index, self.root, self.sources
        data = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        self.request = {**data["deployment"], **data["builds"]["stable"],
                        **data["pins"], **fingerprints(*self.files)}
        self.snapshot = {**self.request, **data["origin"]}

    def test_stale_labels_do_not_mask_same_size_edits(self):
        for path, replacement, field in (
            (self.index, b"\x00B\xff", "indexDigest"),
            (self.root / self.sources[1], b"unit 2\n", "tree"),
        ):
            with self.subTest(field=field):
                original = path.read_bytes()
                path.write_bytes(replacement)
                self.assertEqual(check_snapshot(self.request, self.snapshot)["status"], "matched")
                result = lookup(self.request, self.snapshot, self.files)
                self.assertEqual(result["status"], "mismatch")
                self.assertEqual(result["differences"], [field])
                self.assertIsNone(result["linkedRun"])
                path.write_bytes(original)

    def test_paths_matter_but_input_order_does_not(self):
        self.sources.reverse()
        self.assertEqual(lookup(self.request, self.snapshot, self.files)["linkedRun"], "scan41")
        (self.root / self.sources[0]).rename(self.root / "moved.txt")
        self.sources[0] = "moved.txt"
        result = lookup(self.request, self.snapshot, self.files)
        self.assertEqual(result["differences"], ["tree"])
        self.assertIsNone(result["linkedRun"])

    def test_missing_files_and_empty_manifest_are_unknown(self):
        for path in (self.index, self.root / self.sources[0]):
            original = path.read_bytes()
            path.unlink()
            result = lookup(self.request, self.snapshot, self.files)
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["missing"], [path.relative_to(self.root).as_posix()])
            self.assertIsNone(result["linkedRun"])
            path.write_bytes(original)
        self.sources.clear()
        result = lookup(self.request, self.snapshot, self.files)
        self.assertEqual(result["status"], "unknown")
        self.assertIsNone(result["linkedRun"])

    def test_identical_files_do_not_override_metadata(self):
        for key in ("module", "artifact", "indexDigest", "tree"):
            result = lookup(self.request, {**self.snapshot, key: "other"}, self.files)
            self.assertEqual(result["differences"], [key])
            self.assertIsNone(result["linkedRun"])

    def test_change_between_reads_is_distinct_from_stable_mismatch(self):
        result = lookup(self.request, self.snapshot, self.files,
                        lambda: self.index.write_bytes(b"revision 2"))
        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["differences"], ["indexDigest"])
        self.assertIsNone(result["linkedRun"])
        stale = lookup(self.request, self.snapshot, self.files)
        self.assertEqual(stale["status"], "mismatch")
        self.assertIsNone(stale["linkedRun"])

    def test_reanalysis_requires_its_own_pins(self):
        self.index.write_bytes(b"revision 2")
        pins = dict(run="scan42", config="public", **fingerprints(*self.files))
        repeat = {**self.snapshot, **pins, "collectedAt": "2026-03-02T00:01:00Z"}
        old = lookup(self.request, repeat, self.files)
        self.assertCountEqual(old["differences"], ["run", "config", "indexDigest"])
        self.assertIsNone(old["linkedRun"])
        fresh = lookup({**self.request, **pins}, repeat, self.files)
        self.assertEqual(fresh["status"], "matched")
        self.assertEqual(fresh["linkedRun"], "scan42")
        self.assertEqual(fresh["candidate"]["source"], "archive/east")
        self.assertEqual(self.snapshot["run"], "scan41")
