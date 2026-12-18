import json
from pathlib import Path
import tempfile
import unittest

from .presentation_workspace import APIPresentationWorkspace


class Inventory:
    def endpoints(self, params):
        if params.get("workspace_generation") == "stale":
            raise ValueError("stale generation")
        return {"items": [{"id": "unknown", "httpMethod": "POST", "path": "/maintenance"},
                          {"id": "business", "httpMethod": "GET", "path": "/reports"}],
                "total": 112, "hasMore": True, "offset": 5, "limit": 2}


class PresentationWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / "metadata.json"
        self.config.write_text(json.dumps({"schema": "jjamtong.api-presentation.v1", "endpoints": [
            {"endpointId": "business", "role": "business", "provenance": {"source": "operator-declaration"}}]}))

    def test_raw_paging_order_unknown_and_explicit_role_survive(self):
        result = APIPresentationWorkspace(Inventory(), self.config).endpoints({})
        self.assertEqual(["unknown", "business"], [item["id"] for item in result["items"]])
        self.assertEqual(["unknown", "business"], [item["apiPresentation"]["role"] for item in result["items"]])
        self.assertEqual((112, True, 5, 2), tuple(result[key] for key in ("total", "hasMore", "offset", "limit")))
        self.assertEqual("RETURNED_PAGE", result["presentationCountsScope"])

    def test_absent_declaration_does_not_guess_from_route(self):
        result = APIPresentationWorkspace(Inventory()).endpoints({})
        self.assertTrue(all(item["apiPresentation"]["role"] == "unknown" for item in result["items"]))

    def test_generation_guard_cannot_be_bypassed(self):
        with self.assertRaisesRegex(ValueError, "stale generation"):
            APIPresentationWorkspace(Inventory(), self.config).endpoints({"workspace_generation": "stale"})

    def test_symlink_and_invalid_config_reject_before_serving(self):
        link = self.config.with_name("link.json")
        link.symlink_to(self.config)
        with self.assertRaises(ValueError):
            APIPresentationWorkspace(Inventory(), link)
        self.config.write_text('{"schema": "unexpected", "endpoints": []}')
        with self.assertRaises(ValueError):
            APIPresentationWorkspace(Inventory(), self.config)


if __name__ == "__main__":
    unittest.main()
