"""Real Chrome keyboard coverage for the authenticated #377 HTTPS viewer."""
from contextlib import contextmanager
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

from jjamtong.tools.evidence_web import accounts
from tests.test_static_call_paths import (
    OfflineJava, ROOT, canonical, dependencies, java_home, method,
)

DRIVER = Path(__file__).with_name("call_path_browser.cjs")
TENANT, READER = "browser-test", "reader"
MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def chrome_binary():
    configured = os.environ.get("JJAMTONG_TEST_CHROME")
    if configured:
        found = shutil.which(configured)
        if not found:
            raise AssertionError("JJAMTONG_TEST_CHROME must name an executable Chrome binary")
        return found
    if MAC_CHROME.is_file():
        return str(MAC_CHROME)
    return shutil.which("google-chrome") or shutil.which("chromium")


def make_tls(root, openssl):
    cert, key = root / "cert.pem", root / "key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", key, "-out", cert],
        check=True, capture_output=True, timeout=10,
    )
    pubkey = subprocess.check_output([openssl, "x509", "-in", cert, "-pubkey", "-noout"], timeout=5)
    der = subprocess.run([openssl, "pkey", "-pubin", "-outform", "DER"], input=pubkey,
                         check=True, capture_output=True, timeout=5).stdout
    return cert, key, base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")


@contextmanager
def serve(registry, cert, key, approval, analysis):
    command = [sys.executable, "-B", "-m", "jjamtong.apps.call_path_view",
               "--accounts", registry, "--tenant", TENANT, "--reader", READER,
               "--tls-cert", cert, "--tls-key", key, "--approval", approval,
               "--analysis", analysis, "--port", "0"]
    with tempfile.TemporaryFile() as errors, subprocess.Popen(
        command, cwd=ROOT, stdout=subprocess.PIPE, stderr=errors,
    ) as process:
        try:
            assert process.stdout is not None
            ready, _, _ = select.select([process.stdout], [], [], 8)
            origin = os.read(process.stdout.fileno(), 512).decode().strip() if ready else ""
            if not re.fullmatch(r"https://127\.0\.0\.1:[0-9]{1,5}", origin):
                errors.seek(0)
                raise AssertionError(f"call-path CLI did not start on loopback: {errors.read(2000).decode()}")
            yield origin
        finally:
            process.terminate()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)


def run_chrome(node, config):
    with subprocess.Popen([node, DRIVER], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, start_new_session=True) as browser:
        try:
            output, error = browser.communicate(canonical(config), timeout=55)
        except subprocess.TimeoutExpired:
            os.killpg(browser.pid, signal.SIGKILL)
            output, error = browser.communicate(timeout=5)
            raise AssertionError(f"Chrome test timed out\n{error.decode(errors='replace')}") from None
        if browser.returncode:
            raise AssertionError(error.decode(errors="replace"))
        return json.loads(output)


class TestOfflineCallPathChrome(unittest.TestCase):
    def browser_case(self, case, chrome, node, tls, width, approved, payload, **options):
        case.mkdir(mode=0o700)
        registry, disabled = case / "accounts.json", case / "disabled.json"
        password = secrets.token_urlsafe(24)
        accounts.set_password(registry, TENANT, READER, password)
        disabled.touch(mode=0o600)
        disabled.write_bytes(registry.read_bytes())
        accounts.disable(disabled, TENANT, READER)
        approval, analysis = case / "approval.json", case / "publication.json"
        approval.write_bytes(canonical(approved))
        analysis.write_bytes(payload)
        cert, key, spki = tls
        authorization = base64.b64encode(f"{READER}:{password}".encode()).decode("ascii")
        with serve(registry, cert, key, approval, analysis) as origin:
            return run_chrome(node, {
                "chrome": chrome, "profile": str(case / "chrome"), "origin": origin,
                "spki": spki, "authorization": "Basic " + authorization,
                "width": width, "registry": str(registry), "disabled": str(disabled),
                "publicationSha": approved["analysisSha256"],
                "approval": str(approval), "analysis": str(analysis), **options,
            })

    def test_two_real_publications_at_both_widths(self):
        chrome, node, openssl = chrome_binary(), shutil.which("node"), shutil.which("openssl")
        home, runtime = java_home(), dependencies()
        if not (chrome and node and openssl and home and runtime):
            self.skipTest("requires Chrome, Node, OpenSSL, JDK 21 and approved offline analyzer JARs")

        with tempfile.TemporaryDirectory(prefix="call-path-browser-") as directory:
            root = Path(directory)
            jars, versions = runtime
            compiler = OfflineJava(home, root, jars)
            single = compiler.publish(root / "single", "src/main/java", "sample.inventory", False, versions)
            split = compiler.publish(root / "split", "applications/ledger/sources", "example.settlement", True, versions)
            self.assertNotIn("Bootstrap", single[2])
            self.assertIn("Bootstrap", split[2])
            self.assertNotEqual(single[1]["buildIdentity"]["artifactSha256"], split[1]["buildIdentity"]["artifactSha256"])
            tls = make_tls(root, openssl)
            for layout, current, other in (("single", single, split), ("split", split, single)):
                publication, approved, owners = current
                start_descriptor = "(" + "".join(f"L{owners[name].replace('.', '/')};" for name in ("Worker", "Gate")) + "I)I"
                methods = {
                    "start": method(owners["Launch"], "start", start_descriptor),
                    "bridge": method(owners["Stage"], "bridge"),
                    "worker": method(owners["WorkerImpl"], "run", f"(L{owners['Gate'].replace('.', '/')};I)I"),
                    "end": method(owners["Finish"], "save"),
                    "overload": method(owners["Finish"], "save", "(Ljava/lang/String;)I"),
                    "gate": method(owners["Gate"], "close"),
                }
                for width in (390, 1280):
                    with self.subTest(layout=layout, width=width):
                        result = self.browser_case(
                            root / f"{layout}-{width}", chrome, node, tls, width, approved,
                            publication.read_bytes(), methods=methods, publication=str(publication),
                            otherPublication=str(other[0]),
                        )
                        self.assertEqual(result, {"width": width, "declaredPaths": 1, "possiblePaths": 2,
                                                  "denials": ["AUTHENTICATION_REQUIRED", "ACCESS_DENIED"]})

            source = json.loads(single[0].read_bytes())
            paged = json.loads(single[0].read_bytes())
            keys = [method("sample.inventory.Page", "same" + "가" * 257 + str(i).zfill(2)) for i in range(61)]
            for name, tool in paged["tools"].items():
                kind = "possible-call" if name == "wala" else "declared-call"
                tool.update(methods=[dict(key, reachable=True) for key in keys],
                            calls=[dict(caller=keys[-1], target=keys[0], kind=kind)])
            payload = canonical(paged)
            approved = dict(single[1], analysisSha256=hashlib.sha256(payload).hexdigest())
            for width in (390, 1280):
                with self.subTest(page=width):
                    result = self.browser_case(root / f"page-{width}", chrome, node, tls, width,
                                               approved, payload, pageCase=keys[-1])
                    self.assertEqual(result, {"width": width, "page": True})

            missing_provenance = dict(source)
            del missing_provenance["metadata"]
            for code, label, reason, body in (
                ("UNKNOWN", "미확인", "BUILD_PROVENANCE_UNAVAILABLE", missing_provenance),
                ("UNSUPPORTED", "미지원", "EXPECTED_METHODS_V1_PUBLICATION", dict(source, schema="other")),
            ):
                payload = canonical(body)
                approved = dict(single[1], analysisSha256=hashlib.sha256(payload).hexdigest())
                for width in (390, 1280):
                    with self.subTest(status=code, width=width):
                        result = self.browser_case(
                            root / f"{code}-{width}", chrome, node, tls, width, approved, payload,
                            startupStatus={"code": code, "label": label, "reason": reason},
                        )
                        self.assertEqual(result, {"width": width, "status": code})


if __name__ == "__main__":
    unittest.main()
