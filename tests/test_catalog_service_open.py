"""Local approved catalog-to-source integration with independent Git and JAR identities."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unicodedata import normalize
from unittest.mock import patch

from jjamtong.tools.service_analysis import collect
from jjamtong.tools.service_analysis.test_catalog import facts
from tests.test_static_call_paths import dependencies, java_home

ROOT = Path(__file__).resolve().parents[1]
REMOTE = "https://example.invalid/synthetic/revision.git"
SERVICE = "svc-checkout"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class CatalogOpen(unittest.TestCase):
    body: dict

    @classmethod
    def setUpClass(cls):
        home = java_home()
        if not home or not collect.DEPS.is_dir():
            raise unittest.SkipTest("JDK21 and local approved analyzer installation required")
        checked = dependencies()
        if not checked:
            raise unittest.SkipTest("Pinned dependency manifest required")
        jars, versions = checked
        if versions["javaparser"] != "3.28.2":
            raise AssertionError("Unexpected JavaParser version")
        if {j.name: sha(j.read_bytes()) for j in jars} != {
            j.name: sha(j.read_bytes()) for j in collect.DEPS.glob("*.jar")}:
            raise AssertionError("Unverified collector dependencies")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        repo = root / "repo"
        repo.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()
        git("init", "-q")
        git("remote", "add", "origin", REMOTE)
        cls.roots = ["src/main/java", "teams/blue/generated/build/web\u200c", "tools/empty", "other/controllers", "fallback/app"]
        for i, folder in enumerate(cls.roots):
            src = repo / folder
            src.mkdir(parents=True)
            routes = "" if i == 2 else f'''
              @GetMapping("/items/{i}") public int list() {{ return 42; }}
              @GetMapping("/details/{i}") public void detail() {{ }}
            '''
            if i == 1:
                routes = routes.replace("detail()", "detail€\u200cX\u0085Z()")
            if i == 0:
                routes = routes.replace('"/items/0"', '{"items/0", "/items/0"}')
            if i == 4:
                launcher = src / "launcher"
                launcher.write_text("echo synthetic")
                routes += '@GetMapping("' + launcher.as_posix() + '") public void executable() {}'
                other = src / "Private.kt"
                other.write_text("package example\nclass Private")
                routes += '@GetMapping("' + other.as_posix() + '") public void mixed() {}'
                (src / "Constants.java").write_text("package example; class Constants {static final int X=1;}")
                routes += """
                  @GetMapping("/api/v1.0/orders") public void versioned() {}
                  @GetMapping("/api/openapi.json") public void document() {}
                  @GetMapping("/checkout/deploy/tools/launcher") public void normalPath() {}
                  @GetMapping("/checkout/deploy/\uff0ftools/launcher") public void normalizedPath() {}
                  @GetMapping("/preview?source=fallback/./app/Constants.java") public void dot() {}
                  @GetMapping("/preview#fallback/x/../app/Constants.java") public void parent() {}
                  @GetMapping("/preview?source=fallback%2F%2Fapp/Constants.java") public void repeated() {}
                  @GetMapping("/preview?source=fallback/app/Constants.java") public void query() {}
                  @GetMapping("/preview#fallback/app/Constants.java") public void fragment() {}
                  @GetMapping("/opt/synthetic/private/Internal.java") public void outside() {}
                  @GetMapping("/fallback/app/Constants.java/") public void trailing() {}
                  @GetMapping("/preview/fallback/app/Constants.java/content") public void preview() {}
                  @GetMapping("/fallback%2Fapp%2FConstants.java") public void escaped() {}
                  @GetMapping("/fallback/app/Constants.java") public void constant() {}
                  @GetMapping("/fallback/app/Hidden.java") public void hidden() {}
                  @GetMapping("/visible/\u200citem") public void visible() {}
                  static final String FIRST = "/first", SECOND = "/second";
                  @GetMapping({FIRST, SECOND}) public void aliases() {}
                """
            if i == 3:
                routes = """
                  @GetMapping(value="/download.java", params="first") public void first() {}
                  @GetMapping(value="/download.java", params="second") public void second() {}
                """
            (src / "Hidden.java").write_text("package example; import org.springframework.web.bind.annotation.*;"
                                           + "@RestController class Api {" + routes + "}")
        private_tool = repo / "deploy/tools/launcher"
        private_tool.parent.mkdir(parents=True)
        private_tool.write_text("echo synthetic")
        (repo / ".gitignore").write_text("Generated.java\n")
        git("add", ".")
        git("-c", "user.name=Example", "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture")
        cls.revision = git("rev-parse", "HEAD")
        cls.private = [sha(normalize("NFKC", name).casefold().encode()) for name in
                       git("ls-tree", "-rz", "--name-only", cls.revision).split("\0") if name]
        cls.sources = []
        cls.manifests = []
        for i, folder in enumerate(cls.roots + [cls.roots[1]]):
            # The approver reads only committed paths and blobs, independently of collect.
            paths = git("ls-tree", "-rz", "--name-only", cls.revision, "--", folder).split("\0")
            entries = []
            for path in sorted(name for name in paths if name.endswith(".java")):
                blob = subprocess.check_output(["git", "-C", repo, "show", f"{cls.revision}:{path}"])
                entries.append(collect.SourceInput(path, len(blob), sha(blob)))
            cls.manifests.append(collect.SourceManifest(tuple(entries), sum(e.bytes for e in entries)).fingerprint())
            if i == len(cls.roots):
                (repo / folder / "Generated.java").write_text(
                    'import org.springframework.web.bind.annotation.*; @RestController class Extra {'
                    '@GetMapping("/ignored") public void ignored() {}}')
                if git("status", "--porcelain"):
                    raise AssertionError("Expected ignored file and clean checkout")
            layout = root / "layout.json"
            layout.write_text(json.dumps({"schema":"jjamtong.source-layout.v1",
                                          "modules":[{"id":"logical", "sourceRoots":[folder]}]}))
            output = root / f"{i}.json"
            subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.service_analysis.collect",
                            "--java-home", home, "--module-layout", layout, "--source", repo,
                            "--output", output, "--deadline", "45"], cwd=ROOT, check=True,
                           capture_output=True, timeout=65)
            cls.sources.append(output.read_bytes())
        cls.catalog = root / "catalog.json"
        cls.source = root / "source.json"

    def setUp(self):
        self.data = facts()
        self.data["links"] = [self.data["links"][0]]
        self.data["links"][0]["pathScope"] = "."
        self.body = json.loads(self.sources[0])

    def approve(self, index=0):
        self.catalog.write_text(json.dumps(self.data))
        raw = self.sources[index]
        if index == 0 and self.body != json.loads(raw):
            raw = json.dumps(self.body).encode()
        self.source.write_bytes(raw)
        public = [f"/items/{index}", f"/details/{index}"] if index in (0, 1, 4) else []
        if index == 4:
            public.append("/visible/\u200citem")
        return dict(privatePathSha256=self.private, displayRouteSha256=[sha(path.encode()) for path in public],
                    catalogSha256=sha(self.catalog.read_bytes()), sourceSha256=sha(self.source.read_bytes()),
                    snapshotId=self.data["snapshotId"], tenantId=self.data["tenantId"],
                    serviceId=SERVICE, linkId="map-checkout-core", sourceRef="origin-core",
                    repositoryFingerprintSha256=sha(REMOTE.encode()), revision=self.revision,
                    module="logical", revisionManifestSha256=self.manifests[index],
                    sourceRoots=[self.roots[1 if index == len(self.roots) else index]])

    def invoke(self, approval, limit=100, padding=0):
        result = subprocess.run([sys.executable, "-B", "-m", "jjamtong.tools.service_analysis.catalog_open",
                                 "--catalog", self.catalog, "--source", self.source, "--service-id", SERVICE,
                                 "--limit", str(limit)], cwd=ROOT, input=json.dumps(approval) + " " * padding, text=True,
                                capture_output=True, timeout=5)
        self.assertFalse(result.stderr, result.stderr[:250])
        self.assertNotIn("Hidden.java", result.stdout)
        self.assertNotIn("Constants.java", result.stdout)
        self.assertNotIn("Internal.java", result.stdout)
        self.assertNotIn("Private.kt", result.stdout)
        self.assertNotIn("/launcher", result.stdout)
        self.assertNotIn("https://", result.stdout)
        self.assertNotIn("return 42", result.stdout)
        value = json.loads(result.stdout)
        if value["status"] not in ("AVAILABLE", "PARTIAL"):
            self.assertEqual(set(value), {"status", "reason"})
            self.assertEqual(result.returncode, 2)
        else:
            self.assertEqual(result.returncode, 0)
        return value

    def test_real_layouts_and_empty(self):
        for i in range(3):
            result = self.invoke(self.approve(i))
            self.assertEqual(result["status"], "AVAILABLE", result)
            self.assertEqual([row["route"] for row in result["items"]],
                             [] if i == 2 else [f"/details/{i}", f"/items/{i}"])
            if i != 2:
                self.assertEqual(result["items"][0]["method"], "detail€\u200cX\u0085Z" if i == 1 else "detail")
                self.assertGreater(result["items"][0]["line"], 0)
        self.assertEqual(self.invoke(self.approve(), 1)["status"], "PARTIAL")

    def test_moved_root_and_removed_approval(self):
        from jjamtong.tools.service_analysis import catalog_open
        grant = self.approve(1)
        self.assertEqual(self.invoke(dict(grant, sourceRoots=[self.roots[1][:-1]]))["status"], "MISMATCH")
        self.assertEqual(self.invoke(dict(grant, sourceRoots=[self.roots[0]]))["status"], "MISMATCH")
        for key in ("revision", "sourceRef", "repositoryFingerprintSha256", "sourceSha256", "catalogSha256"):
            self.assertEqual(self.invoke(dict(grant, **{key: "a"*len(grant[key])}))["status"], "MISMATCH")
        with patch.object(catalog_open.os, "open", side_effect=AssertionError("unauthorized read")):
            for current in (None, {}, dict(grant, serviceId="different")):
                self.assertEqual(catalog_open.open_service(self.catalog, self.source, SERVICE, current)["status"],
                                 "AUTHORIZATION_RESTRICTED")

    def test_missing_unsupported_and_partial(self):
        original = copy.deepcopy(self.body)
        del self.body["service"]["revision"]
        self.assertEqual(self.invoke(self.approve())["status"], "UNKNOWN")
        self.body = dict(original, schema="other")
        self.assertEqual(self.invoke(self.approve())["status"], "UNSUPPORTED")
        self.body = original
        self.body["metrics"]["failedFiles"] = 1
        self.assertEqual(self.invoke(self.approve())["status"], "PARTIAL")
        self.data["links"] = []
        self.assertEqual(self.invoke(self.approve())["status"], "UNKNOWN")

    def test_catalog_scope_and_denied_read(self):
        from jjamtong.tools.service_analysis import catalog_open
        self.data["links"][0]["pathScope"] = "src/**"
        self.assertEqual(self.invoke(self.approve(1))["status"], "MISMATCH")
        self.assertEqual(self.invoke(dict(self.approve(), tenantId="other"))["status"], "MISMATCH")
        self.data["links"] = []
        grant = self.approve()
        with patch.object(catalog_open, "_read", wraps=catalog_open._read) as read:
            result = catalog_open.open_service(self.catalog, self.source, SERVICE, grant)
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertEqual(read.call_count, 1)

    def test_inconsistent_evidence(self):
        for field in ("id", "path"):
            self.body = json.loads(self.sources[0])
            self.body["endpoints"][0][field] = "/secret/Hidden.java"
            self.assertEqual(self.invoke(self.approve())["status"], "UNKNOWN")
        self.body = json.loads(self.sources[0])
        self.body["metrics"]["routeCount"] = False
        self.assertEqual(self.invoke(self.approve())["status"], "UNKNOWN")
        grant = self.approve()
        raw = b'{"schema":"different",' + self.sources[0][1:]
        self.source.write_bytes(raw)
        self.assertEqual(self.invoke(dict(grant, sourceSha256=sha(raw)))["status"], "UNKNOWN")

    def test_partial_catalog_beyond_first_page(self):
        link = self.data["links"][0]
        self.data["status"] = {"state": "PARTIAL", "reasons": ["COLLECTION_GAP"]}
        for prefix in ("aaa", "zzz"):
            self.data["links"] = [link] + [dict(link, serviceRepositoryLinkId=f"{prefix}-{i}")
                                          for i in range(100)]
            result = self.invoke(self.approve())
            self.assertEqual(result["status"], "PARTIAL")
            self.assertIn("CATALOG_PARTIAL", result["reasons"])
            self.assertEqual(len(result["items"]), 2)
            self.assertEqual(self.invoke(dict(self.approve(), linkId="absent"))["status"], "UNKNOWN")

    def test_conditional_handlers_on_literal_route(self):
        grant = self.approve(3)
        withheld = self.invoke(grant)
        self.assertEqual(withheld["items"], [])
        self.assertIn("ROUTE_WITHHELD", withheld["reasons"])
        grant["displayRouteSha256"] = [sha(b"/download.java")]
        result = self.invoke(grant)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual({item["method"] for item in result["items"]}, {"first", "second"})
        self.assertEqual({item["route"] for item in result["items"]}, {"/download.java"})
        self.assertEqual(len({item["declarationId"] for item in result["items"]}), 2)

    def test_unresolved_aliases_keep_known_declarations(self):
        result = self.invoke(self.approve(4))
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIn("UNRESOLVED_ROUTE", result["reasons"])
        self.assertIn("ROUTE_WITHHELD", result["reasons"])
        self.assertEqual([item["route"] for item in result["items"]],
                         ["/details/4", "/items/4", "/visible/\u200citem"])

    def test_normalized_aliases_preserve_conflicts(self):
        first, second = [r for r in self.body["endpoints"] if r["path"] == "/items/0"]
        self.assertEqual(first, second)
        second["source"]["line"] += 1
        self.assertEqual(self.invoke(self.approve())["status"], "UNKNOWN")

    def test_ignored_file_absent_from_approved_revision(self):
        self.assertEqual(self.manifests[1], self.manifests[-1])
        publication = json.loads(self.sources[-1])
        self.assertFalse(publication["service"]["dirty"])
        self.assertIn("/ignored", [r["path"] for r in publication["endpoints"]])
        grant = self.approve(len(self.roots))
        self.assertEqual(self.invoke(grant)["status"], "MISMATCH")
        grant = self.approve(1)
        self.assertEqual(self.invoke(grant)["status"], "AVAILABLE")
        del self.body["provenance"]["inputCapture"]
        self.assertEqual(self.invoke(self.approve())["status"], "UNKNOWN")

    def test_limit_after_public_route_approval(self):
        grant = self.approve(4)
        result = self.invoke(grant, 2)
        self.assertEqual([item["route"] for item in result["items"]], ["/details/4", "/items/4"])
        self.assertIn("ROUTE_WITHHELD", result["reasons"])
        self.assertIn("DISPLAY_LIMIT", result["reasons"])
        del grant["displayRouteSha256"]
        result = self.invoke(grant)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIn("ROUTE_WITHHELD", result["reasons"])
        self.assertFalse(result["items"])

    def test_missing_service_with_partial_catalog_never_opens_source(self):
        from jjamtong.tools.service_analysis import catalog_open
        service = next(row for row in self.data["services"] if row["serviceId"] == SERVICE)
        for header, state in (("PARTIAL", "MISSING"), ("NOT_COLLECTED", "PARTIAL"),
                              ("PARTIAL", "UNRESOLVED"), ("MISSING", "PARTIAL")):
            self.data["status"] = {"state": header, "reasons": ["COLLECTION_GAP"]}
            service["status"] = {"state": state, "reasons": ["COLLECTION_GAP"]}
            grant = self.approve()
            with patch.object(catalog_open, "_read", wraps=catalog_open._read) as read:
                result = catalog_open.open_service(self.catalog, self.source, SERVICE, grant)
                self.assertEqual(result, catalog_open.UNKNOWN)
                read.assert_called_once_with(self.catalog, catalog_open.catalog._MAX_BYTES)
            self.assertEqual(self.invoke(grant)["status"], "UNKNOWN")

    def test_independent_link_status_and_approved_dotted_routes(self):
        selected = self.data["links"][0]
        missing = {"state": "MISSING", "reasons": ["COLLECTION_GAP"]}
        self.data["links"].append(dict(selected, serviceRepositoryLinkId="other", status=missing))
        grant = self.approve(4)
        grant["displayRouteSha256"] = [sha(b"/api/v1.0/orders"), sha(b"/api/openapi.json")]
        result = self.invoke(grant)
        self.assertEqual(result["status"], "PARTIAL")
        self.assertIn("CATALOG_PARTIAL", result["reasons"])
        self.assertEqual({item["route"] for item in result["items"]}, {"/api/v1.0/orders", "/api/openapi.json"})
        self.assertEqual(self.invoke(dict(grant, linkId="other"))["status"], "UNKNOWN")

    def test_private_locations_override_display_permission(self):
        grant = self.approve(4)
        routes = [r["path"] for r in json.loads(self.sources[4])["endpoints"]]
        for path in ("/checkout/deploy/tools/launcher", "/checkout/deploy/\uff0ftools/launcher"):
            self.assertIn(path, routes)
        self.assertIn(sha(b"deploy/tools/launcher"), grant["privatePathSha256"])
        grant["displayRouteSha256"] = [sha(path.encode()) for path in routes]
        result = self.invoke(grant)
        self.assertEqual({row["route"] for row in result["items"]},
                         {"/api/v1.0/orders", "/api/openapi.json", "/details/4", "/items/4", "/visible/\u200citem"})
        self.assertIn("ROUTE_WITHHELD", result["reasons"])
        grant["privatePathSha256"] = [*self.private, sha(b"items/4")]
        self.assertNotIn("/items/4", [row["route"] for row in self.invoke(grant)["items"]])
        del grant["privatePathSha256"]
        self.assertEqual(self.invoke(grant)["status"], "AUTHORIZATION_RESTRICTED")

    def test_approval_byte_boundary(self):
        grant = self.approve()
        padding = 65536 - len(json.dumps(grant).encode())
        self.assertEqual(self.invoke(grant, padding=padding)["status"], "AVAILABLE")
        oversized = {"status": "UNSUPPORTED", "reason": "APPROVAL_SIZE_LIMIT"}
        self.assertEqual(self.invoke(grant, padding=padding + 1), oversized)
        grant["privatePathSha256"] = [sha(str(i).encode()) for i in range(1000)]
        self.assertEqual(self.invoke(grant), oversized)
