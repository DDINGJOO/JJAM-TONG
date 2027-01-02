"""Run python3 -B -m unittest tests.test_runtime_scope_cutover -v from the checkout.

Set JJAMTONG_TEST_RUNTIME_HTTPS=1 to require actual loopback HTTPS (openssl).
Also set JJAMTONG_TEST_RUNTIME_BROWSER=1 and JJAMTONG_TEST_CHROME=/path/to/chrome
to require the Chromium keyboard replay, including a real saturated listener and
late responses. All data is synthetic and all writes go to temporary directories.
"""
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import fcntl
from hashlib import sha256
import http.client
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import select
import shutil
import ssl
import subprocess
from textwrap import dedent
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode

from jjamtong.tools.evidence_web.accounts import Accounts, set_password
from jjamtong.tools.evidence_web.server import ACCESS_REVISION_HEADER, ACCESS_SCOPE_HEADER, Handler, WorkspaceServer
from jjamtong.tools.method_evidence.evidence import digest
from jjamtong.tools.module_sources import module_digest, project_frame, records
from jjamtong.tools.sbom_evidence import import_bytes
from jjamtong.tools.service_analysis.__main__ import QUERY_CONTRACT, SERVICE_ASSETS, SERVICE_ROUTES
from jjamtong.tools.service_analysis.trace_integrity import TraceIntegrityWorkspace
from jjamtong.tools.service_analysis.access import ServiceAccess
from jjamtong.tools.service_analysis.evidence_inputs import EvidenceInputsWorkspace
from jjamtong.tools.service_analysis.federation import FederationWorkspace
from jjamtong.tools.service_analysis.runtime import MAX_CONFIG_BYTES
from jjamtong.tools.service_analysis.workspace import SourceWorkspace


TENANT, TRACE = "cutover-lab", "d9" * 16
ORIGIN, PEER, RETAINED = "entry", "ledger", "indexer"
BROWSER = os.environ.get("JJAMTONG_TEST_RUNTIME_BROWSER") == "1"
HTTPS = os.environ.get("JJAMTONG_TEST_RUNTIME_HTTPS") == "1" or BROWSER
CONTRACT = "X-JJAM-TONG-Query-Contract"


def write_json(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def capture(root, member, module, roots, symbol):
    project = root / "project"
    for number, source_root in enumerate(roots):
        directory = project / source_root
        directory.mkdir(parents=True)
        (directory / f"Sample{number}.java").write_text(f"class {symbol} {{ void inspect() {{}} }}\n")
    artifact = root / "app.jar"
    artifact.write_bytes(("synthetic artifact " + member).encode())
    remote = f"https://example.invalid/org/{member}.git"
    revision = sha256(member.encode()).hexdigest()[:40]
    identity = dict(module=module, repository=remote.removesuffix(".git"), revision=revision,
                    build="build-" + member, artifactSha256=sha256(artifact.read_bytes()).hexdigest())
    manifest = write_json(root / "manifest.json", dict(
        identity, sourceState="clean", sourceRoots=roots, sourceFiles=records(project, roots)))
    config = {"scope": {}, "schema": "fixture", "adapter": "fixture", "tools": {}}
    method = dict(module=module, **{"class": symbol}, name="inspect", descriptor="()V")
    run = "run-" + member
    index = dict(schema="jjamtong.method-index.v1", analysisRunId=run, buildIdentity=identity,
                 config=config, configSha256=digest(config), methods=[method],
                 input=dict(sourceTreeSha256=module_digest(project, roots), artifactSha256=identity["artifactSha256"]),
                 staticEvidence={}, limitations=[], identityAssurance="test")
    index["indexSha256"] = digest(index)
    source_file = f"{roots[-1]}/Sample{len(roots) - 1}.java"
    locator = member + "-method"
    snapshot = write_json(root / "snapshot.json", {
        "schema": "jjamtong.service-source.v1",
        "service": dict(name="Fixture " + member, revision=revision, dirty=False,
                        sourceSha256=project_frame(project, roots), capturedAt="2026-01-01T00:00:00Z",
                        scope="SOURCE_DECLARATIONS", runtime="not-collected", artifact="not-linked"),
        "metrics": dict(sourceFiles=len(roots), parsedFiles=len(roots), failedFiles=0, methodCount=1,
                        routeCount=1, edgeCount=0, unresolvedCallCount=0, abstractDeclarations=0),
        "modules": [dict(id=module, name=module, sourceFiles=len(roots), methods=1, routes=1)],
        "methods": [dict(id=locator, module=module, className=symbol, name="inspect", signature="()",
                         path=source_file, line=1, kind="method", visibility="public", abstract=False, static=False)],
        "endpoints": [dict(id=member + "-route", module=module, httpMethod="GET", path="/" + member,
                           controller=symbol, handlerId=locator, resolution="literal", notes=[],
                           source=dict(path=source_file, line=1))],
        "edges": [], "calls": [], "diagnostics": {}, "limitations": [],
        "provenance": dict(repositoryFingerprintSha256=sha256(remote.encode()).hexdigest(),
                           sourceLayout=dict(schema="jjamtong.source-layout.v1",
                                             modules=[dict(id=module, sourceRoots=roots)])),
    })
    binding = dict(sourceRoot=str(project), sourceRoots=roots, repository=identity["repository"],
                   revision=revision, module=module, index=str(write_json(root / "index.json", index)),
                   manifest=str(manifest), artifact=str(artifact), tenant=TENANT, sourceId=member + "-otel",
                   ref=dict(runId=run, indexSha256=index["indexSha256"]))
    return dict(id=member, sourceSnapshot=str(snapshot), runtimeBinding=binding), identity, method, remote


def evidence_inputs(root, identity, binding):
    attributes = [{"key": "jjamtong." + ("artifact.sha256" if key == "artifactSha256" else key),
                   "value": {"stringValue": val}} for key, val in identity.items()]
    attributes.append({"key": "jjamtong.config.sha256", "value": {"stringValue": "c" * 64}})
    record = dict(timeUnixNano="10", severityNumber=17, traceId=TRACE, spanId="b2" * 8,
                  body=dict(stringValue="body-must-not-appear"))
    logs = write_json(root / "logs.json", {"resourceLogs": [
        dict(resource=dict(attributes=attributes), scopeLogs=[dict(logRecords=[record])]),
    ]})
    raw = json.dumps(dict(bomFormat="CycloneDX", specVersion="1.6", dependencies=[], components=[
        {"type": "library", "name": "synthetic-component-marker", "bom-ref": "synth-c1"},
    ])).encode()
    imported = import_bytes(raw, declared_binding={"subjects": ["app.jar"], "artifactSha256": identity["artifactSha256"]},
                            artifact_path=Path(binding["artifact"]))
    bom = write_json(root / "sbom.json", imported)
    entry = dict(version="current", ref=binding["ref"],
                 logs=dict(input=str(logs), tenant=TENANT, source="lab-logs", telemetryConfigSha256="c" * 64),
                 sbom=dict(input=str(bom), documentSha256=imported["provenance"]["inputSha256"],
                           artifactSha256=identity["artifactSha256"]))
    return write_json(root / "inputs.json", dict(schema="jjamtong.service-evidence-inputs.v1", bindings=[entry]))


class SyntheticStore:
    def __init__(self, fixtures):
        self.streams = {member["runtimeBinding"]["sourceId"]: (member, method) for member, _, method, _ in fixtures}
        self.reads = []
        self.gate = None
        self.oversize = False

    def stream(self, tenant, source, ref):
        member, method = self.streams[source]
        binding = member["runtimeBinding"]
        if (tenant, ref.run_id, ref.index_sha256) != (TENANT, binding["ref"]["runId"], binding["ref"]["indexSha256"]):
            raise AssertionError("Unexpected cross-stream read")
        return member["id"], method

    def trace_matches_route(self, tenant, source, ref, method, route, trace_id):
        member, _ = self.stream(tenant, source, ref)
        return (method, route, trace_id) == ("GET", "/" + member, TRACE)

    def trace_matches_symbol(self, tenant, source, ref, symbol, trace_id):
        _, expected = self.stream(tenant, source, ref)
        return symbol == expected and trace_id == TRACE

    def query_traces_for_route(self, tenant, source, ref, method, route, limit, offset):
        matching = self.trace_matches_route(tenant, source, ref, method, route, TRACE)
        return dict(traces=[dict(traceId=TRACE, spanRecords=1)] if matching and not offset else [],
                    offset=offset, hasMore=False, source=dict(sourceId=source, freshness="CURRENT"))

    def query_trace(self, tenant, source, ref, trace_id, max_spans=None):
        member, method = self.stream(tenant, source, ref)
        if trace_id != TRACE or (max_spans is not None and not 1 <= max_spans <= 100):
            raise AssertionError("Expected a selected trace and a valid optional bound")
        self.reads.append(member)
        if member == PEER and self.gate is not None:
            entered, release = self.gate
            self.gate = None
            entered.set()
            if not release.wait(8):
                raise AssertionError("In-flight read was not released")
        reason = "PARENT_EXTERNAL_OR_NOT_COLLECTED"
        span = {"class": method["class"], "method": method["name"], "signature": "()",
                "spanId": {ORIGIN: "a1", PEER: "f4", RETAINED: "be"}[member] * 8,
                "httpMethod": "GET", "httpRoute": "/" + member, "spanKind": "SERVER"}
        result = dict(traceId=trace_id, status="PARTIAL", reasons=[reason], spans=[span], observedParents=[],
                      observedSpanLinks=[], source=dict(sourceId=source, freshness="CURRENT", reasons=[reason]))
        if self.oversize and member == ORIGIN:
            result["source"]["padding"] = "x" * (4 * 1024 * 1024)
        return result


class BufferedHandler(Handler):
    """Drive the real HTTP handler without opening a socket."""
    def setup(self):
        self.rfile, self.wfile = BytesIO(self.request), BytesIO()

    def finish(self):
        self.reply = self.wfile.getvalue()


# Pause an actual fetched response before its headers or decoded body reach the UI.
# The wire log verifies which request the first keyboard action initiated.
HOLD_RESPONSE = """
window.cutoverWire = [];
const originalFetch = window.fetch;
window.fetch = async (...args) => {
  const route = new URL(args[0], location.href).pathname;
  if (route.startsWith('/api/service/')) window.cutoverWire.push(route);
  const gate = (window.cutoverGates || []).find(gate => gate.route === route && !gate.claimed);
  if (gate) gate.claimed = true;
  const response = await originalFetch(...args);
  if (!gate) return response;
  async function delayed(data) {
    gate.ready = true;
    gate.status = response.status;
    gate.error = data.error;
    gate.scope = response.headers.get('X-JJAM-TONG-Access-Scope');
    gate.revisionHeader = response.headers.get('X-JJAM-TONG-Access-Revision');
    gate.revision = Number(response.headers.get('X-JJAM-TONG-Access-Revision'));
    gate.hasPeer = JSON.stringify(data).includes('JournalHandler');
    gate.hasGraph = !!data.graph;
    gate.targetNotObserved = data.reasons?.includes('FEDERATION_TARGET_NOT_OBSERVED') || false;
    gate.hasInputs = data.sbom?.detail?.component?.name === 'synthetic-component-marker';
    await new Promise(resolve => { gate.release = resolve; });
    gate.delivered = true;
    return data;
  }
  if (gate.mode === 'headers') {
    const data = await response.clone().json();
    await delayed(data);
  } else {
    const read = response.json.bind(response);
    response.json = async () => delayed(await read());
  }
  return response;
};
"""


class ChromePipe:
    """Minimal Chrome DevTools Protocol client using the existing browser pipe."""
    def __init__(self, chrome, profile, cert):
        profile = str(profile)
        defaults = Path(profile) / "Default"
        defaults.mkdir(parents=True)
        write_json(defaults / "Preferences", {"webkit": {"webprefs": {"tabs_to_links": True}}})
        read, write = os.pipe()
        child_read, child_write = os.pipe()
        # Make the source descriptors distinct from Chrome's reserved 3 and 4.
        inherited = [fcntl.fcntl(fd, fcntl.F_DUPFD, 10) for fd in (read, child_write)]
        log = Path(profile) / "chrome.log"
        try:
            with log.open("wb") as stderr:
                key = subprocess.check_output(["openssl", "x509", "-in", cert, "-pubkey", "-noout"], timeout=5)
                der = subprocess.check_output(["openssl", "pkey", "-pubin", "-outform", "DER"], input=key, timeout=5)
                pin = b64encode(sha256(der).digest()).decode("ascii")
                flags = ["--headless", "--use-mock-keychain", "--password-store=basic", "--ignore-certificate-errors-spki-list=" + pin, "--disable-background-networking", "--disable-component-update",
                         "--disable-breakpad", "--disable-crash-reporter", "--disable-sync", "--disable-quic",
                         "--no-first-run", "--no-default-browser-check", "--disable-extensions",
                         "--disable-features=MediaRouter,OptimizationHints,AutofillServerCommunication",
                         "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                         "--proxy-server=http://127.0.0.1:1", "--proxy-bypass-list=127.0.0.1",
                         "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]
                if os.geteuid() == 0:
                    flags.append("--no-sandbox")
                self.process = subprocess.Popen(
                    ["/bin/bash", "-c", 'exec 3<&"$1" 4>&"$2"; shift 2; exec "$@"', "chrome-pipe",
                     *map(str, inherited), chrome, *flags, "--user-data-dir=" + profile,
                     "--remote-debugging-pipe", "about:blank"],
                    pass_fds=inherited, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr)
        except BaseException:
            os.close(write)
            os.close(child_read)
            raise
        finally:
            for fd in (read, child_write, *inherited):
                os.close(fd)
        self.write, self.read, self.log = write, child_read, log
        self.buffer, self.sequence, self.session = b"", 0, None

    def close(self):
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(5)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(5)
        finally:
            os.close(self.write)
            os.close(self.read)

    def send(self, command, **params):
        self.sequence += 1
        request = {"id": self.sequence, "method": command, "params": params}
        if self.session is not None:
            request["sessionId"] = self.session
        with os.fdopen(os.dup(self.write), "wb") as pipe:
            pipe.write(json.dumps(request).encode() + b"\0")
        deadline = time.monotonic() + (30 if command == "Page.navigate" else 8)
        while time.monotonic() < deadline:
            message, separator, remainder = self.buffer.partition(b"\0")
            if not separator:
                readable, _, _ = select.select([self.read], [], [], max(0, deadline - time.monotonic()))
                if not readable:
                    break
                chunk = os.read(self.read, 65536)
                if not chunk:
                    raise AssertionError("Chrome pipe closed.\n" + self.log.read_text(errors="replace")[-2000:])
                self.buffer += chunk
                continue
            self.buffer = remainder
            reply = json.loads(message)
            if reply.get("id") == self.sequence:
                if "error" in reply:
                    raise AssertionError(f"{command}: {reply['error']}")
                return reply["result"]
        raise AssertionError(f"Chrome timed out on {command}")

    def evaluate(self, expression):
        result = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if "exceptionDetails" in result:
            raise AssertionError(result["exceptionDetails"])
        return result["result"].get("value")

    def wait(self, expression):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = self.evaluate(expression)
            if result:
                return result
            time.sleep(0.03)
        raise AssertionError(f"Page did not satisfy {expression}")

    def key(self, key):
        code = {"Tab": 9, "Enter": 13}[key]
        fields = dict(key=key, code=key, windowsVirtualKeyCode=code, nativeVirtualKeyCode=code)
        self.send("Input.dispatchKeyEvent", type="keyDown", text="\r" if key == "Enter" else "", **fields)
        self.send("Input.dispatchKeyEvent", type="keyUp", **fields)

    def tab_to(self, selector):
        target = f"document.activeElement.matches({json.dumps(selector)})"
        for _ in range(100):
            if self.evaluate(target):
                return
            self.key("Tab")
        raise AssertionError(f"Keyboard focus could not reach {selector}")

    def open_with_keyboard(self, selector):
        self.tab_to(selector)
        self.key("Enter")

    def navigate(self, url, auth, width):
        target = self.send("Target.createTarget", url="about:blank")["targetId"]
        self.session = self.send("Target.attachToTarget", targetId=target, flatten=True)["sessionId"]
        self.send("Page.enable")
        self.send("Network.enable")
        self.send("Network.setExtraHTTPHeaders", headers={"Authorization": auth})
        self.send("Emulation.setDeviceMetricsOverride", width=width, height=900, deviceScaleFactor=1, mobile=False)
        self.send("Page.addScriptToEvaluateOnNewDocument", source=HOLD_RESPONSE)
        response = self.send("Page.navigate", url=url)
        if response.get("errorText"):
            raise AssertionError(response["errorText"])


class RuntimeScopeCutoverTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fixtures = {
            ORIGIN: capture(self.root / "origin", ORIGIN, "gateway-http", ["src/java"], "Gateway"),
            PEER: capture(self.root / "upstream", PEER, "journal-consumer",
                          ["assembly/extra", "services/incoming/java"], "JournalHandler"),
            RETAINED: capture(self.root / "downstream", RETAINED, "search-worker", ["nested/plugins/index/src"], "Indexer"),
        }
        member, identity, _, _ = self.fixtures[ORIGIN]
        binding = member["runtimeBinding"]
        config = write_json(self.root / "runtime.json", dict(schema="jjamtong.service-runtime-binding.v1",
                                                            bindings=[dict(binding, version="current")]))
        config_federation = write_json(self.root / "federation.json", dict(schema="jjamtong.runtime-federation.v1",
                                       environment="loopback", members=[row[0] for row in self.fixtures.values()]))
        self.store = SyntheticStore(self.fixtures.values())
        source = SourceWorkspace(Path(member["sourceSnapshot"]))
        runtime = EvidenceInputsWorkspace(source, config, self.store, evidence_inputs(self.root, identity, binding))
        federation = FederationWorkspace(runtime, config_federation)
        # Supply captured Git provenance without a Git write. The runtime still
        # verifies all source, artifact, manifest, index and layout identities.
        metadata = {row[0]["runtimeBinding"]["sourceRoot"]: (row[1]["revision"], row[3])
                    for row in self.fixtures.values()}

        def captured_git(root, *args):
            revision, remote = metadata[str(root)]
            return {("rev-parse", "HEAD"): revision, ("config", "--get", "remote.origin.url"): remote,
                    ("status", "--porcelain", "--untracked-files=all"): ""}[args]

        runtime._git = captured_git
        for item in federation.members:
            item["workspace"]._git = captured_git
        full = dict(runtime=True, evidenceInputs=True, peers=[PEER, RETAINED])
        self.initial = dict(schema="jjamtong.service-access.v1", tenant=TENANT,
                            users=dict(investigator=full, colleague=deepcopy(full)))
        self.policy = self.root / "policy.json"
        self.publish(self.initial)
        self.access = ServiceAccess(TraceIntegrityWorkspace(federation, None), self.policy, federation)
        self.password = secrets.token_hex(16)
        accounts = self.root / "accounts.json"
        for user in self.initial["users"]:
            set_password(accounts, TENANT, user, self.password)
        self.options = dict(assets=SERVICE_ASSETS, routes=SERVICE_ROUTES, query_contract=QUERY_CONTRACT,
                            accounts=Accounts(accounts, TENANT), scoped_query=self.access.authorize,
                            inline_styles=("/", "/service-analysis"))
        self.server = self.cert = self.key = None

    def publish(self, data):
        replacement = self.policy.with_suffix(".next")
        if isinstance(data, bytes):
            replacement.write_bytes(data)
        else:
            write_json(replacement, data)
        os.replace(replacement, self.policy)

    def revoke(self, everything=False):
        data = deepcopy(self.initial)
        data["users"]["investigator"] = (dict(runtime=False, evidenceInputs=False, peers=[])
                                         if everything else dict(runtime=True, evidenceInputs=True, peers=[RETAINED]))
        self.publish(data)

    def auth(self, user):
        return "Basic " + b64encode(f"{user}:{self.password}".encode()).decode()

    @contextmanager
    def saturated(self, server):
        acquired = 0
        try:
            for _ in range(server.max_concurrent_requests):
                self.assertTrue(server.slots.acquire(timeout=3))
                acquired += 1
            yield
        finally:
            for _ in range(acquired):
                server.slots.release()

    def busy_reply(self):
        if self.server:
            with self.saturated(self.server):
                reply = self.trace()
        else:
            wire = BytesIO()
            transport = SimpleNamespace(settimeout=lambda _: None, sendall=wire.write)
            server = SimpleNamespace(slots=threading.BoundedSemaphore(1), max_concurrent_requests=1,
                                     workspace=self.access, query_contract=QUERY_CONTRACT,
                                     shutdown_request=lambda _: None)
            with self.saturated(server):
                WorkspaceServer.process_request(server, transport, ("127.0.0.1", 0))
                self.assertFalse(server.slots.acquire(blocking=False))
            response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda *a, **k: wire))
            wire.seek(0)
            response.begin()
            reply = response.status, response.headers, json.load(response)
        status, headers, body = reply
        self.assertEqual((503, "WORKSPACE_BUSY"), (status, body["error"]))
        self.assertEqual("no-store", headers["Cache-Control"])
        self.assertIsNone(headers[ACCESS_SCOPE_HEADER])
        self.assertIsNone(headers[ACCESS_REVISION_HEADER])
        return reply

    @contextmanager
    def listener(self):
        if not self.cert:
            openssl = shutil.which("openssl")
            self.assertIsNotNone(openssl, "HTTPS replay requires local openssl")
            self.cert, self.key = self.root / "server.pem", self.root / "server-key.pem"
            subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                            "-subj", "/CN=localhost", "-keyout", self.key, "-out", self.cert],
                           check=True, capture_output=True, timeout=15)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(self.cert, self.key)
        with WorkspaceServer(self.access, 0, tls_context=tls, **self.options) as server:
            self.server = server
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                yield f"https://127.0.0.1:{server.server_port}"
            finally:
                server.shutdown()
                worker.join(5)
                self.server = None

    def request(self, operation, user="investigator", verb="GET", **params):
        target = "/api/service/" + operation + (("?" + urlencode(params)) if params else "")
        headers = {CONTRACT: QUERY_CONTRACT, "Authorization": self.auth(user)}
        if self.server:
            context = ssl.create_default_context(cafile=str(self.cert))
            connection = http.client.HTTPSConnection("localhost", self.server.server_port, context=context, timeout=8)
            try:
                connection.request(verb, target, headers=headers)
                response = connection.getresponse()
                return response.status, response.headers, json.load(response)
            finally:
                connection.close()
        authority = "localhost:28742"
        server = SimpleNamespace(workspace=self.access, scheme="https", history_hook=None, query_for=None,
                                 authorities={authority}, **self.options)
        headers["Host"] = authority
        wire = f"{verb} {target} HTTP/1.0\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n"
        handler = BufferedHandler(wire.encode(), ("127.0.0.1", 0), server)
        response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda *a, **k: BytesIO(handler.reply)))
        response.begin()
        return response.status, response.headers, json.load(response)

    def trace(self, user="investigator"):
        return self.request("runtime-trace", user, endpoint_id=ORIGIN + "-route", trace_id=TRACE, match="route")

    def navigate(self, member, operation="federated-graph", user="investigator"):
        return self.request(operation, user, endpoint_id=ORIGIN + "-route", trace_id=TRACE, match="route",
                            target_member_id=member, target_method_id=member + "-method")

    def read_inputs(self):
        return self.request("evidence-inputs", endpoint_id=ORIGIN + "-route", trace_id=TRACE, match="route")

    def assert_members(self, body, expected):
        result = body["federation"]
        self.assertEqual("PARTIAL", result["status"])
        self.assertEqual(expected, [entry["id"] for entry in result["members"]])
        for entry in result["members"]:
            member, identity, _, _ = self.fixtures[entry["id"]]
            self.assertEqual(identity, entry["buildIdentity"])
            self.assertEqual(member["runtimeBinding"]["ref"], entry["ref"])
            self.assertEqual(member["runtimeBinding"]["sourceId"], entry["trace"]["source"]["sourceId"])
            self.assertIn("PARENT_EXTERNAL_OR_NOT_COLLECTED", entry["reasons"])
            self.assertTrue(entry["trace"]["spans"])

    def test_public_read_boundary(self):
        status, original_scope, before = self.trace()
        self.assertEqual(200, status)
        self.assert_members(before, [ORIGIN, PEER, RETAINED])
        self.assertEqual("no-store", original_scope["Cache-Control"])
        self.assertEqual("STATIC_CANDIDATES_ONLY", self.navigate(PEER)[2]["graph"]["executionCoverage"])
        colleague_scope = self.trace("colleague")[1][ACCESS_SCOPE_HEADER]
        self.revoke()
        self.store.reads.clear()
        for operation in ("federated-graph", "federated-method"):
            status, scope, restricted = self.navigate(PEER, operation)
            missing_status, missing_scope, missing = self.navigate("unregistered", operation)
            self.assertEqual((200, restricted), (missing_status, missing))
            self.assertEqual(200, status)
            self.assertEqual(scope[ACCESS_SCOPE_HEADER], missing_scope[ACCESS_SCOPE_HEADER])
            self.assertNotEqual(original_scope[ACCESS_SCOPE_HEADER], scope[ACCESS_SCOPE_HEADER])
            self.assertEqual(["FEDERATION_TARGET_NOT_OBSERVED"], restricted["reasons"])
            self.assert_members(restricted, [ORIGIN, RETAINED])
            self.assertIn("PEER_ACCESS_DENIED", restricted["federation"]["reasons"])
            private_values = (PEER, "JournalHandler", "f4" * 8,
                              self.fixtures[PEER][0]["runtimeBinding"]["ref"]["indexSha256"])
            for private in private_values:
                self.assertNotIn(private, json.dumps(restricted))
        self.assertNotIn(PEER, self.store.reads)
        self.assertEqual(200, self.request("method", id=ORIGIN + "-method")[0])
        self.assertEqual(200, self.request("runtime", endpoint_id=ORIGIN + "-route", match="route")[0])
        status, _, inputs = self.request("evidence-inputs", endpoint_id=ORIGIN + "-route", trace_id=TRACE, match="route")
        self.assertEqual(200, status)
        self.assertEqual("MATCHED", inputs["logs"]["status"])
        self.assertEqual("synthetic-component-marker", inputs["sbom"]["components"][0]["name"])
        self.assertNotIn("body-must-not-appear", json.dumps(inputs))
        status, scope, full = self.trace("colleague")
        self.assertEqual((200, colleague_scope), (status, scope[ACCESS_SCOPE_HEADER]))
        self.assert_members(full, [ORIGIN, PEER, RETAINED])
        self.assertIn("graph", self.navigate(RETAINED)[2])
        self.revoke(everything=True)
        for route in ("runtime", "runtime-trace", "federated-trace", "federated-graph", "federated-method",
                      "runtime-context", "trace-integrity", "evidence-inputs"):
            status, _, body = self.request(route)
            self.assertEqual((403, {"error", "message"}, "ACCESS_DENIED"), (status, set(body), body["error"]))
        self.assertEqual(200, self.request("method", id=ORIGIN + "-method")[0])
        self.assertIn("graph", self.navigate(PEER, user="colleague")[2])
        policy = self.policy.read_bytes()
        self.assertEqual(405, self.request("summary", verb="POST")[0])
        self.assertEqual(policy, self.policy.read_bytes())

    def test_invalid_replacements_have_no_last_known_grant(self):
        self.assertEqual(200, self.trace()[0])
        bad_inputs = (None, b"{", b"\xff", b"[" * 2000, b" " * (MAX_CONFIG_BYTES + 1),
                      dict(schema="jjamtong.service-access.v2", tenant=TENANT, users={}),
                      dict(self.initial, tenant="wrong-org"),
                      b'{"schema":"jjamtong.service-access.v1","tenant":"cutover-lab","users":{},"users":{}}')
        for invalid in bad_inputs:
            with self.subTest(kind=type(invalid), size=len(invalid) if type(invalid) is bytes else None):
                if invalid is None:
                    self.policy.unlink()
                else:
                    self.publish(invalid)
                self.store.reads.clear()
                for operation in ("summary", "runtime-trace", "evidence-inputs", "federated-graph"):
                    status, headers, body = self.request(operation)
                    self.assertEqual((403, "unconfirmed", "ACCESS_SCOPE_UNCONFIRMED"),
                                     (status, headers[ACCESS_SCOPE_HEADER], body["error"]))
                    self.assertEqual({"error", "message"}, set(body))
                self.assertEqual([], self.store.reads)
                self.publish(self.initial)
                self.assertEqual(200, self.trace()[0])

    def scope_replies(self):
        initial = self.trace()
        colleague = self.trace("colleague")
        reordered = deepcopy(self.initial)
        reordered["users"]["investigator"]["peers"].reverse()
        self.publish(reordered)
        self.assertEqual(initial[1][ACCESS_REVISION_HEADER], self.trace()[1][ACCESS_REVISION_HEADER])
        self.revoke()
        intermediate = self.navigate(PEER)
        self.revoke(everything=True)
        revoked = self.read_inputs()
        self.assertEqual([200, 200, 403], [reply[0] for reply in (initial, intermediate, revoked)])
        self.assert_members(intermediate[2], [ORIGIN, RETAINED])
        self.assertEqual("ACCESS_DENIED", revoked[2]["error"])
        self.assertEqual(colleague[1][ACCESS_REVISION_HEADER], self.trace("colleague")[1][ACCESS_REVISION_HEADER])
        self.publish(b"{")
        invalid = self.request("summary")
        self.assertEqual((403, "unconfirmed"), (invalid[0], invalid[1][ACCESS_SCOPE_HEADER]))
        self.publish(self.initial)
        restored = self.trace()
        self.assertEqual(initial[1][ACCESS_SCOPE_HEADER], restored[1][ACCESS_SCOPE_HEADER])
        revisions = [int(reply[1][ACCESS_REVISION_HEADER])
                     for reply in (initial, intermediate, revoked, invalid, restored)]
        self.assertEqual(revisions, sorted(set(revisions)))
        return initial, intermediate, revoked

    def test_scope_revision_follows_effective_grants(self):
        self.scope_replies()

    @unittest.skipUnless(shutil.which("node"), "Node is needed to replay HTTP replies through the page script")
    def test_page_applies_latest_scope_in_either_response_order(self):
        replies = [dict(status=status, headers=dict(headers), body=body)
                   for status, headers, body in self.scope_replies()]
        script = dedent("""
            const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
            const [initial, intermediate, revoked] = JSON.parse(fs.readFileSync(0, 'utf8'));
            const source = fs.readFileSync(process.argv[1], 'utf8');
            const bootstrap = source.lastIndexOf('\\n  bind();');
            assert(bootstrap > 0, 'page initialization not found');
            const page = source.slice(0, bootstrap) + '\\n  Object.assign(globalThis,{api,state,bindAdditionalEvidence});\\n})();';
            const tick = () => new Promise(resolve => setImmediate(resolve));

            async function replay(graphFirst) {
              const nodes = new Map(), requested = [];
              const document = {
                createElement: () => node(),
                getElementById(id) {
                  if (!nodes.has(id)) nodes.set(id, node());
                  return nodes.get(id);
                },
              };
              const $ = id => document.getElementById(id);
              function node() {
                return {dataset:{}, textContent:'', append(){}, after(){}, setAttribute(){},
                  replaceChildren(){this.textContent='';}, focus(){document.activeElement=this;},
                  contains(){return document.activeElement===summary;}, querySelectorAll(){return [];},
                  addEventListener(type, callback){this[type]=callback;}};
              }
              const details = {tagName:'DETAILS', isConnected:true, open:false};
              const summary = {closest:()=>summary, parentElement:details};
              const makeResponse = ({status, headers, body}, readBody) => ({status, headers:new Headers(headers),
                ok:status===200, json:readBody|| (async()=>body)});
              let first = true;
              const fetch = (url, options) => {
                if(first){first=false; return Promise.resolve(makeResponse(initial));}
                return new Promise(resolve=>requested.push({url, signal:options.signal,
                  deliver:(reply, readBody)=>resolve(makeResponse(reply, readBody))}));
              };
              const context = {document, fetch, DOMException, AbortController, URLSearchParams,
                JjamPresentation:{integrityRequestState:()=>({clear(){}})}};
              vm.runInNewContext(page, context);
              await context.api('/api/service/runtime-trace', {}, 'runtimeTrace');
              Object.assign(context.state,{runtimeSelection:{endpoint_id:'entry-route',version:'current'},
                selectedTrace:{traceId:'sample'},evidenceSelectionKey:'selected'});
              $('traceSpans').textContent='stored span';
              $('sbomEvidenceReasonList').textContent='document provenance';
              document.activeElement=summary;
              context.bindAdditionalEvidence();
              const lateBody=context.api('/api/service/runtime-trace', {}, 'runtimeTrace').catch(error=>error.name);
              let releaseBody;
              requested.shift().deliver(initial, ()=>new Promise(resolve=>{releaseBody=()=>resolve(initial.body);}));
              await tick();
              const graph = context.api('/api/service/federated-graph', {}, 'federatedGraph')
                .catch(error=>error.name);
              let prevented = false;
              const nested = $('additionalEvidence').click({target:summary, preventDefault(){prevented=true;}});
              assert(prevented && !details.open, 'protected disclosure opened before its check');
              assert.deepEqual(requested.map(({url})=>url.split('?')[0]),
                ['/api/service/federated-graph','/api/service/evidence-inputs']);
              const [prior, latest] = requested;
              if (graphFirst) {
                prior.deliver(intermediate);
                assert.equal((await graph).federation.members.length, 2);
                assert.equal($('traceSpans').textContent, 'stored span');
              }
              latest.deliver(revoked);
              await nested;
              assert.equal($('traceSpans').textContent, '');
              assert.equal($('sbomEvidenceReasonList').textContent, '');
              assert.equal(document.activeElement, $('navigateMethod'));
              assert(!details.open && !latest.signal.aborted);
              if (!graphFirst) {
                prior.deliver(intermediate);
                assert.equal(await graph, 'AbortError');
              }
              releaseBody();
              assert.equal(await lateBody, 'AbortError');
              assert.equal(context.state.accessRevision, Number(revoked.headers['X-JJAM-TONG-Access-Revision']));
            }
            (async()=>{await replay(true); await replay(false); console.log('Both response orders passed');})().catch(error=>{
              console.error(error); process.exitCode=1;
            });
            """)
        service_script = Path(__file__).resolve().parents[1] / "jjamtong/tools/evidence_web/static/service.js"
        run = subprocess.run([shutil.which("node"), "-e", script, str(service_script)], input=json.dumps(replies),
                             text=True, capture_output=True, timeout=10)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Both response orders passed", run.stdout)

    @unittest.skipUnless(shutil.which("node"), "Node is needed to replay HTTP replies through the page scripts")
    def test_graph_activation_across_scope_cutover(self):
        initial = self.trace()
        old_graph = self.navigate(PEER)
        old_inputs = self.read_inputs()
        self.revoke()
        revoked_graph = self.navigate(PEER)
        retained_graph = self.navigate(RETAINED)
        busy = self.busy_reply()
        self.revoke(everything=True)
        full_denial = self.read_inputs()
        valid = (initial, old_graph, revoked_graph, retained_graph, old_inputs)
        self.assertEqual([200] * len(valid), [reply[0] for reply in valid])
        self.assertEqual(["FEDERATION_TARGET_NOT_OBSERVED"], revoked_graph[2]["reasons"])
        self.assertNotIn("graph", revoked_graph[2])
        self.assertIn("graph", retained_graph[2])
        replies = [dict(status=status, headers=dict(headers), body=body)
                   for status, headers, body in (*valid, busy, full_denial)]
        script = dedent(r"""
            const assert = require('node:assert/strict'), fs = require('node:fs'), vm = require('node:vm');
            const [initial, oldGraph, revokedGraph, retainedGraph, oldInputs, busy, fullDenial] =
              JSON.parse(fs.readFileSync(0, 'utf8'));
            const [service, federation] = process.argv.slice(1).map(path => fs.readFileSync(path, 'utf8'));
            const bootstrap = service.lastIndexOf('\n  bind();');
            assert(bootstrap > 0, 'page initialization not found');
            const page = service.slice(0, bootstrap) +
              '\n  Object.assign(globalThis,{api,state,renderFederation,bindAdditionalEvidence});\n})();';
            const scope = 'X-JJAM-TONG-Access-Scope', revision = 'X-JJAM-TONG-Access-Revision';
            const tick = () => new Promise(resolve => setImmediate(resolve));

            async function replay(scenario, failure = busy) {
              const roots = new Map(), requests = [];
              class Element {
                constructor(tag) {
                  Object.assign(this, {tag, dataset:{}, className:'', children:[], parentNode:null, attributes:new Map()});
                }
                get parentElement() { return this.parentNode; }
                get tagName() { return this.tag.toUpperCase(); }
                get isConnected() { return !!this.root || !!this.parentNode?.isConnected; }
                get textContent() { return (this.text || '') + this.children.map(child => child.textContent).join(''); }
                set textContent(text) { this.replaceChildren(); this.text = text; }
                contains(child) { return child === this || this.children.some(node => node.contains(child)); }
                focus() { assert(this.isConnected); document.activeElement = this; }
                after() {}
                append(...children) {
                  for (const child of children) {
                    child.remove(); child.parentNode = this; this.children.push(child);
                  }
                }
                remove() {
                  if (!this.parentNode) return;
                  if (this.contains(document.activeElement)) document.activeElement = null;
                  this.parentNode.children = this.parentNode.children.filter(child => child !== this);
                  this.parentNode = null;
                }
                replaceChildren(...children) {
                  for (const child of this.children) child.remove();
                  this.text = ''; this.append(...children);
                }
                querySelectorAll(selector) {
                  const matches = node => selector.startsWith('.') ?
                    node.className.split(' ').includes(selector.slice(1)) : node.tag === selector;
                  return this.children.flatMap(node => [...(matches(node) ? [node] : []), ...node.querySelectorAll(selector)]);
                }
                querySelector(selector) { return this.querySelectorAll(selector)[0]; }
                closest(selector) { return this.tag === selector ? this : this.parentElement?.closest(selector); }
                addEventListener(type, callback) { this[type] = callback; }
                getAttribute(name) { return this.attributes.get(name); }
                setAttribute(name, value) { this.attributes.set(name, value); }
                removeAttribute(name) { this.attributes.delete(name); }
              }
              const document = {createElement: tag => new Element(tag), getElementById(id) {
                const tag = id === 'sbomEvidenceReasons' ? 'details' : 'div';
                if (!roots.has(id)) roots.set(id, Object.assign(new Element(tag), {root:true}));
                return roots.get(id);
              }};
              const fetch = url => new Promise((resolve, reject) => requests.push({url,
                deliver: ({status, headers, body}, readBody = async () => body) =>
                  resolve({status, headers:new Headers(headers), ok:status === 200, json:readBody}),
                disconnect: () => reject(new TypeError('Failed to fetch'))}));
              const context = {document, fetch, DOMException, AbortController, URLSearchParams,
                JjamPresentation:{integrityRequestState:()=>({clear(){}})}};
              vm.runInNewContext(federation, context);
              vm.runInNewContext(page, context);
              const first = context.api('/api/service/runtime-trace', {}, 'runtimeTrace');
              const local = scenario === 'local-busy';
              const localHeaders = {...initial.headers};
              delete localHeaders[scope]; delete localHeaders[revision];
              requests.shift().deliver(local ? {...initial, headers:localHeaders} : initial);
              const selection = {endpoint_id:'entry-route', version:'current'};
              Object.assign(context.state, {runtimeSelection:selection, selectedTrace:{traceId:'sample'}});
              context.renderFederation(await first, selection);
              const panel = document.getElementById('federationPanel');
              const $ = id => document.getElementById(id);
              const fold = member => panel.querySelectorAll('.federated-member')
                .find(item => item.dataset.memberKey.startsWith(member + ':'));
              const retained = scenario.startsWith('retained');
              const selected = fold(retained ? 'indexer' : 'ledger');
              selected.open = true;
              const button = selected.querySelector('button');
              button.focus();
              if (scenario.includes('busy')) {
                const firstGraph = button.click();
                requests.shift().deliver(local ? {...oldGraph, headers:localHeaders} : oldGraph);
                await firstGraph;
                assert.equal(panel.querySelector('.root')?.textContent, 'JournalHandler.inspect');
                const inputs = $('additionalEvidence');
                $('runtimePanel').append(panel, inputs, $('traceSpans'));
                const disclosure = $('sbomEvidenceReasons'), summary = new Element('summary');
                inputs.append(disclosure, $('sbomEvidenceList'), $('sbomEvidenceReasonList'));
                disclosure.append(summary);
                $('traceSpans').textContent = initial.body.trace.spans[0].httpRoute;
                $('sbomEvidenceList').textContent = oldInputs.body.sbom.components[0].name;
                $('sbomEvidenceReasonList').textContent = 'documentSha256';
                Object.assign(context.state, {runtimeTraces:[initial.body.trace], runtimeResponse:initial.body,
                  evidenceSelectionKey:'selected', sbomItems:oldInputs.body.sbom.components, sbomData:oldInputs.body.sbom});
                $('graphNodes').textContent = 'Gateway.inspect';
                context.bindAdditionalEvidence();
                const lateGraph = context.api('/api/service/federated-graph', {}, 'lateGraph').catch(error => error.name);
                const lateGraphRequest = requests.shift();
                const lateInputs = context.api('/api/service/evidence-inputs', {}, 'evidenceInputs').catch(error => error.name);
                let releaseBody;
                requests.shift().deliver(local ? {...oldInputs, headers:localHeaders} : oldInputs,
                  () => new Promise(resolve => { releaseBody = () => resolve(oldInputs.body); }));
                await tick();
                const nested = scenario === 'runtime-busy';
                let activation;
                if (nested) {
                  summary.focus();
                  activation = inputs.click({target:summary, preventDefault(){}});
                } else {
                  button.focus();
                  activation = button.click();
                }
                const request = requests.shift();
                assert.equal(request.url.split('?')[0], '/api/service/' + (nested ? 'evidence-inputs' : 'federated-graph'));
                if (failure) request.deliver(failure); else request.disconnect();
                await activation;
                if (local) {
                  assert(fold('ledger'));
                  assert.equal(context.state.sbomItems.length, 1);
                  assert.equal(document.activeElement, button);
                  lateGraphRequest.deliver({...oldGraph, headers:localHeaders});
                  releaseBody();
                  assert.equal((await lateGraph).graph.rootId, 'ledger-method');
                  assert.equal((await lateInputs).sbom.components.length, 1);
                  return;
                }
                const assertCleared = () => {
                  assert(panel.hidden && !panel.children.length && !disclosure.open);
                  assert.equal(context.renderFederation.lastKey, null);
                  for (const id of ['traceSpans', 'sbomEvidenceList', 'sbomEvidenceReasonList'])
                    assert.equal($(id).textContent, '');
                  assert.equal(context.state.runtimeTraces.length, 0);
                  assert.equal(context.state.runtimeResponse, null);
                  assert.equal(context.state.selectedTrace, null);
                  assert.equal(context.state.sbomItems.length, 0);
                  assert.equal(context.state.sbomData, null);
                  assert.equal($('graphNodes').textContent, 'Gateway.inspect');
                  assert.equal(document.activeElement, $('navigateMethod'));
                  assert.match($('runtimeState').textContent, /조회 권한을 확인할 수 없습니다/);
                };
                assertCleared();
                assert.equal(context.state.accessRevision, Number(initial.headers[revision]));
                lateGraphRequest.deliver(oldGraph);
                releaseBody();
                assert.equal(await lateGraph, 'AbortError');
                assert.equal(await lateInputs, 'AbortError');
                assertCleared();
                const fresh = context.api('/api/service/' + (nested ? 'evidence-inputs' : 'federated-graph'),
                  {}, 'fresh').catch(error => error.name);
                requests.shift().deliver(nested ? fullDenial : revokedGraph);
                const result = await fresh;
                assert.equal(nested ? result : result.federation.members.length, nested ? 'Error' : 2);
                return;
              }
              if (retained) {
                const activation = button.click();
                const otherControl = document.getElementById('refreshRuntime');
                if (scenario === 'retained-moved-focus') otherControl.focus();
                requests.shift().deliver(retainedGraph);
                await activation;
                assert.equal(fold('indexer').querySelector('.root')?.textContent, 'Indexer.inspect');
                assert.equal(document.activeElement, scenario === 'retained' ?
                  fold('indexer').querySelector('button') : otherControl);
                assert(fold('indexer').open);
              } else {
                const first = button.click(), second = button.click();
                assert.equal(requests.length, 2, 'a pending activation must not suppress a fresh read');
                assert(requests.every(request => request.url.includes('target_member_id=ledger')));
                const [older, newer] = requests;
                if (scenario === 'old-first') {
                  older.deliver(oldGraph);
                  await first;
                  assert(!panel.querySelector('.federated-code-node'), 'superseded activation painted an old graph');
                }
                newer.deliver(revokedGraph);
                await second;
                if (scenario === 'new-first') {
                  older.deliver(oldGraph);
                  await first;
                }
                assert.equal(document.activeElement, document.getElementById('navigateMethod'));
              }
              assert(!fold('ledger'));
              assert(!panel.textContent.includes('JournalHandler'));
            }

            const scenarios = ['old-first', 'new-first', 'retained', 'retained-moved-focus',
              'peer-busy', 'runtime-busy', 'local-busy'];
            const variants = {
              'missing revision': {...busy, headers:{...busy.headers, [scope]:initial.headers[scope]}},
              'missing scope': {...busy, headers:{...busy.headers, [revision]:initial.headers[revision]}},
              'malformed revision': {...busy, headers:{...initial.headers, [revision]:'invalid'}},
              'malformed scope': {...busy, headers:{...initial.headers, [scope]:'invalid'}},
              'incompatible contract': {...busy, headers:{...initial.headers, 'X-JJAM-TONG-Query-Contract':'invalid'}},
              'unverified success': {...oldGraph, headers:busy.headers},
              'connection failure': null
            };
            const trials = scenarios.map(scenario => replay(scenario));
            for (const [scenario, failure] of Object.entries(variants)) {
              scenarios.push(scenario);
              trials.push(replay('runtime-busy', failure));
            }
            Promise.allSettled(trials).then(results => {
              results.forEach((result, i) => {
                if (result.status === 'rejected') {
                  console.error(scenarios[i], result.reason);
                  process.exitCode = 1;
                }
              });
              if (!process.exitCode) console.log('Graph cutover scenarios passed');
            });
            """)
        static = Path(__file__).resolve().parents[1] / "jjamtong/tools/evidence_web/static"
        run = subprocess.run([shutil.which("node"), "-e", script, str(static / "service.js"),
                              str(static / "federation-view.js")], input=json.dumps(replies),
                             text=True, capture_output=True, timeout=10)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("Graph cutover scenarios passed", run.stdout)

    def test_inflight_projection_cannot_publish_old_grant_even_at_response_budget(self):
        for oversize, cutover, expected in (
                (False, "peer", (409, "ACCESS_SCOPE_CHANGED")),
                (True, "peer", (409, "ACCESS_SCOPE_CHANGED")),
                (False, "runtime", (403, "ACCESS_DENIED")),
                (False, "invalid", (403, "ACCESS_SCOPE_UNCONFIRMED"))):
            with self.subTest(oversize=oversize, cutover=cutover):
                self.publish(self.initial)
                entered, release = threading.Event(), threading.Event()
                self.store.gate = entered, release
                self.store.oversize = oversize
                with ThreadPoolExecutor(max_workers=1) as pool:
                    old = pool.submit(self.navigate, PEER)
                    try:
                        self.assertTrue(entered.wait(5))
                        if cutover == "invalid":
                            self.publish(b"{")
                        else:
                            self.revoke(everything=cutover == "runtime")
                    finally:
                        release.set()
                    status, headers, body = old.result(timeout=8)
                self.assertEqual(expected, (status, body["error"]))
                self.assertEqual({"error", "message"}, set(body))
                self.assertEqual(headers[ACCESS_SCOPE_HEADER], self.request("summary")[1][ACCESS_SCOPE_HEADER])
                self.store.oversize = False
                if cutover == "peer":
                    self.assert_members(self.trace()[2], [ORIGIN, RETAINED])

    @unittest.skipUnless(HTTPS, "set JJAMTONG_TEST_RUNTIME_HTTPS=1 for real HTTPS")
    def test_real_https(self):
        with self.listener():
            self.busy_reply()
            self.test_public_read_boundary()
            self.publish(self.initial)
            self.test_invalid_replacements_have_no_last_known_grant()
            self.test_inflight_projection_cannot_publish_old_grant_even_at_response_budget()
            self.publish(self.initial)
            self.test_scope_revision_follows_effective_grants()

    @unittest.skipUnless(BROWSER, "set JJAMTONG_TEST_RUNTIME_BROWSER=1 for real Chromium")
    def test_browser_keyboard_cutover(self):
        chrome = os.environ.get("JJAMTONG_TEST_CHROME") or shutil.which("chromium") or shutil.which("google-chrome")
        self.assertTrue(chrome and os.access(chrome, os.X_OK), "Set JJAMTONG_TEST_CHROME to an installed browser")
        peer_selector = ".federated-member[data-member-key^='ledger:']"
        for width in (390, 1280):
            for scenario in ("peer", "runtime", "peer-budget", "graph-first", "denial-first",
                             "repeat-graph", "retain-graph", "peer-busy", "runtime-busy"):
                with self.subTest(width=width, scenario=scenario), self.listener() as address:
                    self.publish(self.initial)
                    profile = self.root / f"chromium-{width}-{scenario}"
                    browser = ChromePipe(chrome, profile, self.cert)
                    try:
                        browser.navigate(address + "/service-analysis", self.auth("investigator"), width)
                        browser.wait("!!document.querySelector('.runtime-row')")
                        self.assertEqual(width, browser.evaluate("innerWidth"))
                        browser.open_with_keyboard("#runtimeInvestigation > summary")
                        browser.open_with_keyboard(".runtime-row")
                        browser.wait(f"!!document.querySelector({json.dumps(peer_selector)})")
                        browser.wait("document.querySelector('#sbomEvidenceList').textContent.includes('synthetic-component-marker')")
                        browser.open_with_keyboard(peer_selector + " > summary")
                        browser.open_with_keyboard(peer_selector + " .federated-methods button")
                        browser.wait("document.querySelector('.federated-code-node.root')?.textContent === 'JournalHandler.inspect'")
                        if scenario in ("repeat-graph", "retain-graph"):
                            self.assert_graph_activation_cutover(browser, width, scenario, peer_selector)
                            continue
                        browser.open_with_keyboard("#sbomEvidenceSummary")
                        browser.wait("document.querySelector('#sbomEvidenceDetails').open")
                        reasons = "#sbomEvidenceReasons > summary"
                        browser.open_with_keyboard(reasons)
                        browser.wait("document.querySelector('#sbomEvidenceReasons').open")
                        browser.wait("document.querySelector('#sbomEvidenceReasonList').textContent.includes('documentSha256')")
                        self.assertTrue(browser.evaluate("document.activeElement.matches('#sbomEvidenceReasons > summary')"))
                        if scenario in ("graph-first", "denial-first"):
                            self.assert_consecutive_cutovers(browser, peer_selector, scenario)
                            continue
                        browser.key("Enter")
                        browser.wait("!document.querySelector('#sbomEvidenceReasons').open")

                        busy = scenario.endswith("-busy")
                        full = scenario in ("runtime", "runtime-busy")
                        delayed_inputs = full and width == 1280
                        mode = "headers" if width == 390 else "body"
                        delayed_route = "evidence-inputs" if delayed_inputs else "runtime-trace"
                        browser.evaluate(f"window.cutoverGates = [{{route:'/api/service/{delayed_route}', mode:{json.dumps(mode)}}}]")
                        browser.open_with_keyboard("#sbomEvidenceList button" if delayed_inputs else ".runtime-row")
                        browser.wait("cutoverGates[0].ready")
                        marker = "hasInputs" if delayed_inputs else "hasPeer"
                        self.assertEqual([200, True], browser.evaluate(f"[cutoverGates[0].status, cutoverGates[0].{marker}]"))
                        browser.tab_to(reasons if full else peer_selector + " .federated-methods button")
                        wire_start = browser.evaluate("cutoverWire.length")
                        first_route = "/api/service/" + ("evidence-inputs" if full else "federated-graph")
                        self.revoke(everything=full)
                        self.store.oversize = scenario == "peer-budget"
                        if busy:
                            browser.evaluate(f"cutoverGates.push({{route:'{first_route}',mode:'headers'}})")
                            with self.saturated(self.server):
                                browser.key("Enter")
                                browser.wait("cutoverGates[1].ready")
                                self.assertEqual([503, "WORKSPACE_BUSY", None, None], browser.evaluate(
                                    "[cutoverGates[1].status, cutoverGates[1].error, "
                                    "cutoverGates[1].scope, cutoverGates[1].revisionHeader]"))
                            self.release_response(browser, 1)
                        else:
                            browser.key("Enter")
                        browser.wait("document.activeElement.id === 'navigateMethod'")
                        self.assertEqual(first_route, browser.evaluate(f"cutoverWire[{wire_start}]"))
                        self.store.oversize = False
                        if busy:
                            self.assert_runtime_cleared(browser)
                            self.assertIn("조회 권한을 확인할 수 없습니다", browser.evaluate(
                                "document.querySelector('#runtimeState').textContent"))
                        if scenario == "peer":
                            browser.wait("document.querySelectorAll('.federated-member').length === 2")
                        elif scenario == "peer-budget":
                            browser.wait("document.querySelector('#federationPanel').textContent.includes('조회 범위가 바뀌었습니다')")
                        self.release_response(browser, 0)
                        dom = browser.evaluate("document.querySelector('#runtimePanel').innerHTML")
                        for private in ("JournalHandler", "journal-consumer", "f4" * 8,
                                        self.fixtures[PEER][0]["runtimeBinding"]["ref"]["indexSha256"]):
                            self.assertNotIn(private, dom)
                        if full or busy:
                            self.assert_runtime_cleared(browser)
                        else:
                            span_text = browser.evaluate("document.querySelector('#traceSpans').textContent")
                            self.assertIn("GET /entry", span_text)
                            self.assertIn('"class": "Gateway"', span_text)
                            self.assertIn('"method": "inspect"', span_text)
                            self.assertIn("synthetic-component-marker", dom)
                            if scenario == "peer":
                                self.assertIn("build-indexer", dom)
                        browser.key("Enter")
                        browser.wait("document.activeElement.id === 'graphViewport'")
                        self.assertTrue(browser.evaluate("document.querySelector('#graphNodes').textContent.includes('inspect')"))
                        if scenario == "peer-busy":
                            browser.open_with_keyboard("#refreshRuntime")
                            browser.wait("!!document.querySelector('.runtime-row')")
                            browser.open_with_keyboard(".runtime-row")
                            browser.wait("document.querySelectorAll('.federated-member').length === 2")
                            self.assertFalse(browser.evaluate(f"!!document.querySelector({json.dumps(peer_selector)})"))
                            self.assertIn("GET /entry", browser.evaluate("document.querySelector('#traceSpans').textContent"))
                        self.assert_members(self.trace("colleague")[2], [ORIGIN, PEER, RETAINED])
                    finally:
                        self.store.oversize = False
                        browser.close()

    def release_response(self, browser, index):
        browser.evaluate(f"cutoverGates[{index}].release()")
        browser.wait(f"cutoverGates[{index}].delivered")
        browser.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")

    def assert_graph_activation_cutover(self, browser, width, scenario, peer_selector):
        route = "/api/service/federated-graph"
        wire_start = browser.evaluate("cutoverWire.length")
        if scenario == "repeat-graph":
            mode = "headers" if width == 390 else "body"
            browser.evaluate(f"window.cutoverGates = [{{route:'{route}', mode:'{mode}'}}, "
                             f"{{route:'{route}', mode:'headers'}}]")
            browser.key("Enter")
            browser.wait("cutoverGates[0].ready")
            self.assertEqual([200, True, True],
                             browser.evaluate("[cutoverGates[0].status, cutoverGates[0].hasPeer, cutoverGates[0].hasGraph]"))
            self.revoke()
            browser.key("Enter")
            browser.wait("cutoverGates[1].ready")
            self.assertEqual([200, False, True], browser.evaluate(
                "[cutoverGates[1].status, cutoverGates[1].hasGraph, cutoverGates[1].targetNotObserved]"))
            self.assertEqual([route, route], browser.evaluate(f"cutoverWire.slice({wire_start})"))
            if width == 390:
                self.release_response(browser, 0)
                self.assertFalse(browser.evaluate("!!document.querySelector('.federated-code-node')"))
            self.release_response(browser, 1)
            browser.wait("document.activeElement.id === 'navigateMethod'")
            if width == 1280:
                self.release_response(browser, 0)
            self.assertEqual("navigateMethod", browser.evaluate("document.activeElement.id"))
        else:
            retained = ".federated-member[data-member-key^='indexer:']"
            button = retained + " .federated-methods button"
            browser.open_with_keyboard(retained + " > summary")
            browser.tab_to(button)
            self.revoke()
            browser.key("Enter")
            browser.wait(f"document.querySelector({json.dumps(retained + ' .federated-code-node.root')})"
                         "?.textContent === 'Indexer.inspect'")
            self.assertEqual([route], browser.evaluate(f"cutoverWire.slice({wire_start})"))
            self.assertTrue(browser.evaluate(f"document.activeElement.matches({json.dumps(button)})"))
        self.assertEqual(2, browser.evaluate("document.querySelectorAll('.federated-member').length"))
        self.assertFalse(browser.evaluate(f"!!document.querySelector({json.dumps(peer_selector)})"))
        dom = browser.evaluate("document.querySelector('#runtimePanel').innerHTML")
        for private in ("JournalHandler", "journal-consumer", "f4" * 8,
                        self.fixtures[PEER][0]["runtimeBinding"]["ref"]["indexSha256"]):
            self.assertNotIn(private, dom)
        self.assertIn("GET /entry", browser.evaluate("document.querySelector('#traceSpans').textContent"))
        if scenario == "repeat-graph":
            browser.key("Enter")
            browser.wait("document.activeElement.id === 'graphViewport'")
        self.assert_members(self.trace("colleague")[2], [ORIGIN, PEER, RETAINED])

    def assert_runtime_cleared(self, browser):
        dom = browser.evaluate("document.querySelector('#runtimePanel').innerHTML")
        for private in (TRACE, "build-entry", "synthetic-component-marker", "documentSha256", "JournalHandler",
                        self.fixtures[ORIGIN][1]["artifactSha256"]):
            self.assertNotIn(private, dom)
        self.assertTrue(browser.evaluate("document.querySelector('#traceDetail').hidden"))
        self.assertTrue(browser.evaluate("document.querySelector('#federationPanel').hidden"))
        self.assertEqual(0, browser.evaluate("document.querySelector('#runtimeList').childElementCount"))
        self.assertEqual(0, browser.evaluate("document.querySelectorAll('#additionalEvidence details[open]').length"))
        self.assertEqual("navigateMethod", browser.evaluate("document.activeElement.id"))

    def assert_consecutive_cutovers(self, browser, peer_selector, scenario):
        browser.evaluate("window.cutoverGates = ['federated-graph', 'evidence-inputs']"
                         ".map(route => ({route:'/api/service/'+route, mode:'headers'}))")
        browser.tab_to(peer_selector + " .federated-methods button")
        wire_start = browser.evaluate("cutoverWire.length")
        self.revoke()
        browser.key("Enter")
        browser.wait("cutoverGates[0].ready")
        provenance = "#sbomEvidenceReasonList details > summary"
        browser.tab_to(provenance)
        self.revoke(everything=True)
        browser.key("Enter")
        browser.wait("cutoverGates[1].ready")
        self.assertEqual([200, 403], browser.evaluate("cutoverGates.map(gate => gate.status)"))
        self.assertFalse(browser.evaluate("cutoverGates[0].hasPeer"))
        self.assertTrue(browser.evaluate("cutoverGates[0].revision < cutoverGates[1].revision"))
        self.assertEqual(["/api/service/federated-graph", "/api/service/evidence-inputs"],
                         browser.evaluate(f"cutoverWire.slice({wire_start})"))
        self.assertFalse(browser.evaluate("document.querySelector('#sbomEvidenceReasonList details').open"))
        if scenario == "graph-first":
            self.release_response(browser, 0)
            browser.wait("document.querySelectorAll('.federated-member').length === 2")
            self.assertIn("GET /entry", browser.evaluate("document.querySelector('#traceSpans').textContent"))
        self.release_response(browser, 1)
        browser.wait("document.activeElement.id === 'navigateMethod'")
        self.assert_runtime_cleared(browser)
        if scenario == "denial-first":
            self.release_response(browser, 0)
            self.assert_runtime_cleared(browser)
        browser.key("Enter")
        browser.wait("document.activeElement.id === 'graphViewport'")
        self.assert_members(self.trace("colleague")[2], [ORIGIN, PEER, RETAINED])
