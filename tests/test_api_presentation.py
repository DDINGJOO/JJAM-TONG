import unittest

from jjamtong.tools.service_analysis.api_presentation import SCHEMA, parse_config, present_endpoints


class ApiPresentationTest(unittest.TestCase):
    def test_metadata_is_explicit_and_does_not_infer_from_route_or_module(self):
        inventory = [
            {"id": "edge-a", "httpMethod": "GET", "path": "/v1/orders", "module": "unrelated.alpha"},
            {"id": "edge-b", "httpMethod": "POST", "path": "/system/health", "module": "different.beta"},
        ]
        config = {"schema": SCHEMA, "endpoints": [{"httpMethod": "GET", "path": "/v1/orders",
                  "role": "business", "provenance": {"source": "operator-declaration", "reference": "change-42"}}]}
        result = present_endpoints(inventory, config)
        self.assertEqual("business", result["items"][0]["apiPresentation"]["role"])
        self.assertEqual("unknown", result["items"][1]["apiPresentation"]["role"])
        self.assertEqual("NOT_CONFIGURED", result["items"][1]["apiPresentation"]["provenance"]["state"])
        self.assertEqual({"business": 1, "management": 0, "internal": 0, "unknown": 1}, result["presentationCounts"])

    def test_exact_endpoint_id_can_override_route_and_input_stays_unchanged(self):
        inventory = [{"id": "route-9", "httpMethod": "GET", "path": "/same", "module": "first"},
                     {"id": "route-10", "httpMethod": "GET", "path": "/same", "module": "second"}]
        config = {"schema": SCHEMA, "endpoints": [{"endpointId": "route-10", "role": "internal",
                  "provenance": {"source": "caller"}}]}
        result = present_endpoints(inventory, config)
        self.assertEqual(["unknown", "internal"], [item["apiPresentation"]["role"] for item in result["items"]])
        self.assertNotIn("apiPresentation", inventory[0])

    def test_explicit_unknown_retains_its_provenance(self):
        result = present_endpoints([{"id": "known-unknown", "httpMethod": "GET", "path": "/x"}], {
            "schema": SCHEMA, "endpoints": [{"endpointId": "known-unknown", "role": "unknown",
            "provenance": {"source": "review", "reference": "pending-classification"}}]})
        self.assertEqual({"source": "review", "reference": "pending-classification"},
                         result["items"][0]["apiPresentation"]["provenance"])

    def test_ambiguous_or_incomplete_config_is_rejected(self):
        with self.assertRaises(ValueError):
            parse_config({"schema": SCHEMA, "endpoints": [{"endpointId": "x", "provenance": {"source": "x"}}]})
        with self.assertRaises(ValueError):
            parse_config({"schema": SCHEMA, "endpoints": [{"endpointId": "x", "httpMethod": "GET", "path": "/x", "role": "business", "provenance": {"source": "x"}}]})


if __name__ == "__main__":
    unittest.main()
