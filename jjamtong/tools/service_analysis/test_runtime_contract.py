"""Service runtime negotiation must precede parsing of route selectors."""
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from . import test_runtime


class RuntimeContractTest(unittest.TestCase):
    def test_assets_and_agents_distinguish_skew_bad_match_and_empty_results(self):
        from jjamtong.tools.evidence_web.server import WorkspaceServer, QUERY_CONTRACT_HEADER
        from jjamtong.tools.evidence_web import unified
        from .__main__ import QUERY_CONTRACT, SERVICE_ROUTES

        fixture = test_runtime.RuntimeWorkspaceTest()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.assertEqual(unified.SOURCE_CONTRACT, QUERY_CONTRACT)
        with WorkspaceServer(fixture.workspace, 0, assets={}, routes=SERVICE_ROUTES,
                             query_contract=QUERY_CONTRACT) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def get(path, contract):
                    headers = {"Sec-Fetch-Dest": "empty"}
                    if contract:
                        headers[QUERY_CONTRACT_HEADER] = contract
                    request = Request(f"http://127.0.0.1:{server.server_port}/api/service/{path}", headers=headers)
                    try:
                        with urlopen(request, timeout=5) as response:
                            return response.status, json.load(response)
                    except HTTPError as error:
                        with error:
                            return error.code, json.load(error)

                runtime = "runtime?endpoint_id=route&match="
                trace = "runtime-trace?method_id=handler&trace_id=" + "a"*32
                previous = "jjamtong.service-query.v1"
                for path in ("runtime-context", runtime+"route", trace):
                    for contract in (None, previous, "unknown"):
                        code, data = get(path, contract)
                        self.assertEqual((code, data["error"]), (409, "QUERY_CONTRACT_MISMATCH"))
                        self.assertNotIn("trace", data)
                self.assertEqual(fixture.store.requested, [])
                code, data = get(runtime+"unknown", QUERY_CONTRACT)
                self.assertEqual((code, data["error"]), (400, "INVALID_QUERY"))
                code, data = get(runtime+"route", QUERY_CONTRACT)
                self.assertEqual((code, data["availability"], data["traces"]), (200, "LINKED", []))
                code, data = get(trace, QUERY_CONTRACT)
                self.assertEqual((code, data["trace"]["status"]), (200, "OBSERVED"))
                for legacy in (previous, None):
                    with patch.object(server, "query_contract", legacy):
                        self.assertEqual(unified.read_local(server.server_port, "runtime-context", {}),
                                         {"problem":"contract"})
            finally:
                server.shutdown()
                thread.join(timeout=5)
