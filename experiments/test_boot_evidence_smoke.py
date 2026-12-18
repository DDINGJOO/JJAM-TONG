"""Isolation checks for the two-service Playground smoke test."""
from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import boot_evidence_smoke as smoke


def fixture():
    return {"services": {name: {"image": f"shared/{name}:existing", "ports": [{"published": "28380"}],
                                "build": {"args": {}}}
                         for name in ("board-api", "activity-worker")},
            "volumes": {"data": {"name": "old_data"}},
            "networks": {"default": {"name": "old_default"}}}


class ParallelSmokeTests(unittest.TestCase):
    def test_runs_do_not_share_ports_names_or_build_tags(self):
        models = [fixture(), fixture()]
        for model in models:
            smoke.isolate(model, "same-build", cached=False)
            for service in model["services"].values():
                self.assertEqual(service["ports"], [{"host_ip": "127.0.0.1", "target": 8080, "protocol": "tcp"}])
                self.assertNotIn("image", service)
                self.assertEqual(service["build"]["args"]["BUILD_ID"], "same-build")
        a, b = models
        for key in ("name", "volumes", "networks"):
            self.assertNotEqual(a[key], b[key])

    def test_cached_images_are_read_only_inputs(self):
        model = fixture()
        smoke.isolate(model, "test-id", cached=True)
        for name, service in model["services"].items():
            self.assertNotIn("build", service)
            self.assertEqual(service["image"], f"jjamtong-boot-evidence/{name}:test-id")

    def test_temporary_store_uses_its_own_local_port_and_preserves_existing_services(self):
        first, second = fixture(), fixture()
        password = smoke.temporary_store(first)
        self.assertNotEqual(password, smoke.temporary_store(second))
        store = first["services"]["evidence-store"]
        self.assertEqual(store["pull_policy"], "never")
        self.assertEqual(store["ports"], [{"target": 5432, "host_ip": "127.0.0.1", "protocol": "tcp"}])
        self.assertEqual(store["environment"]["POSTGRES_PASSWORD"], password)
        with self.assertRaises(ValueError):
            smoke.temporary_store(first)
        self.assertIs(first["services"]["evidence-store"], store)

    def test_shared_resources_rejected(self):
        for section, key, change in (("volumes", "data", {"external": True}),
                                     ("networks", "default", {"external": True}),
                                     ("services", "board-api", {"container_name": "existing"}),
                                     ("services", "activity-worker", {"network_mode": "host"})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                model = fixture()
                model[section][key].update(change)
                smoke.isolate(model, "test-id", cached=True)

    def test_ports_must_be_single_ipv4_loopback_bindings(self):
        with patch.object(smoke, "command") as call:
            call.return_value = SimpleNamespace(stdout="127.0.0.1:41234\n")
            self.assertEqual(smoke.local_port(["compose"], "board-api"), 41234)
            for value in ("0.0.0.0:41234", "127.0.0.1:0", "127.0.0.1:99999", "127.0.0.1:1\n127.0.0.1:2"):
                call.return_value = SimpleNamespace(stdout=value)
                with self.assertRaises(ValueError):
                    smoke.local_port(["compose"], "board-api")

    def test_worker_runtime_must_verify_every_identity_component(self):
        identity = {key: "fixture-" + key for key in smoke.BUILD_KEYS}
        runtime = {"build": identity, "artifactDigestVerified": True}
        smoke.check_runtime(runtime, dict(identity, sourceState="clean"))
        for key in identity:
            wrong = deepcopy(runtime)
            wrong["build"][key] += "-other"
            with self.assertRaises(AssertionError):
                smoke.check_runtime(wrong, identity)
        with self.assertRaises(AssertionError):
            smoke.check_runtime(dict(runtime, artifactDigestVerified=False), identity)
