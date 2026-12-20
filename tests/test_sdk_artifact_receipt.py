"""Consumer tests for the in-memory SDK JAR receipt."""

from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from platform import python_implementation, python_version
from typing import NoReturn, Optional, cast
import unittest
from unittest.mock import Mock, patch

from jjamtong.tools.build_inventory.sdk_artifact_receipt import verify_sdk_artifact_receipt


_ABC_SHA256 = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


class _CallbackJarBytes(bytes):
    def __bytes__(self) -> bytes:
        raise AssertionError("custom bytes conversion was used")

    def __buffer__(self, flags: int, /) -> memoryview:
        raise BufferError("custom buffer callback was used")

    def __getitem__(self, key: object, /) -> NoReturn:
        raise AssertionError("custom byte indexing was used")


class SdkArtifactReceiptTest(unittest.TestCase):
    def assert_receipt(self, result, status, fingerprint):
        self.assertEqual(result, {
            "status": status,
            "matched": status == "matched",
            "sha256": fingerprint,
        })

    def test_match_uses_in_memory_bytes_only(self):
        with patch("builtins.open", side_effect=AssertionError("file access")), \
             patch("io.open", side_effect=AssertionError("file access")), \
             patch("os.open", side_effect=AssertionError("file access")), \
             patch("subprocess.Popen", side_effect=AssertionError("process execution")), \
             patch("os.system", side_effect=AssertionError("process execution")):
            for pin in (_ABC_SHA256, _ABC_SHA256.upper()):
                self.assert_receipt(
                    verify_sdk_artifact_receipt("demo/v1", pin, "demo/v1", b"abc"),
                    "matched", _ABC_SHA256,
                )

    def test_changed_bytes_for_the_same_release_id(self):
        approved = b"PK\x03\x04\x00\xff"
        selected = approved + b"\x00"
        release_id = "org.example:sdk:2026.1"
        pin = sha256(approved).hexdigest()
        self.assert_receipt(
            verify_sdk_artifact_receipt(release_id, pin, release_id, approved), "matched", pin,
        )
        self.assert_receipt(
            verify_sdk_artifact_receipt(release_id, pin, release_id, selected),
            "sha256-mismatch", sha256(selected).hexdigest(),
        )

    def test_same_bytes_require_an_exact_release_id(self):
        for selected_id in ("demo/v2", "Demo/v1", "demo/v1 "):
            with self.subTest(selected_id=selected_id):
                self.assert_receipt(
                    verify_sdk_artifact_receipt("demo/v1", _ABC_SHA256, selected_id, b"abc"),
                    "release-id-mismatch", _ABC_SHA256,
                )

    def test_string_subclasses_use_actual_release_id_and_fingerprint_contents(self):
        class PreservedCase(str):
            def lower(self) -> str:
                return self

        class CustomReleaseId(str):
            def strip(self, chars: Optional[str] = None, /) -> str:
                return self

            def __eq__(self, other: object, /) -> bool:
                raise AssertionError("custom release ID equality was used")

            def __ne__(self, other: object, /) -> bool:
                raise AssertionError("custom release ID inequality was used")

        release_id = "org.example:sdk:7"
        wrapped_id = CustomReleaseId(release_id)
        different_id = CustomReleaseId("org.example:SDK:7")
        blank_id = CustomReleaseId(" \t")
        cases = (
            ("plain IDs", release_id, release_id, "matched"),
            ("approved subclass", wrapped_id, release_id, "matched"),
            ("selected subclass", release_id, wrapped_id, "matched"),
            ("different approved ID", different_id, release_id, "release-id-mismatch"),
            ("different selected ID", release_id, different_id, "release-id-mismatch"),
            ("blank approved ID", blank_id, release_id, "invalid-approved-release-id"),
            ("blank selected ID", release_id, blank_id, "invalid-selected-release-id"),
        )
        upper_pin = _ABC_SHA256.upper()
        for pin in (upper_pin, PreservedCase(upper_pin)):
            for case, approved_id, selected_id, status in cases:
                with self.subTest(case=case, pin_type=type(pin).__name__):
                    self.assert_receipt(
                        verify_sdk_artifact_receipt(approved_id, pin, selected_id, b"abc"),
                        status, _ABC_SHA256,
                    )

    def test_missing_approval_is_distinct_from_malformed_approval(self):
        for approved_id, pin in ((None, None), (None, _ABC_SHA256), ("demo/v1", None)):
            with self.subTest(approved_id=approved_id, pin=pin):
                self.assert_receipt(
                    verify_sdk_artifact_receipt(approved_id, pin, "demo/v1", b"abc"),
                    "approval-missing", _ABC_SHA256,
                )
        for pin in ("", _ABC_SHA256[:-1], _ABC_SHA256 + "0", _ABC_SHA256 + "\n",
                    "g" + _ABC_SHA256[1:], "０" + _ABC_SHA256[1:], _ABC_SHA256.encode()):
            with self.subTest(pin=pin):
                self.assert_receipt(
                    verify_sdk_artifact_receipt("demo/v1", cast(str, pin), "demo/v1", b"abc"),
                    "invalid-approved-sha256", _ABC_SHA256,
                )

    def test_invalid_release_ids_do_not_match(self):
        for release_id in ("", " \t", 1):
            with self.subTest(release_id=release_id):
                self.assert_receipt(
                    verify_sdk_artifact_receipt(cast(str, release_id), _ABC_SHA256, "demo/v1", b"abc"),
                    "invalid-approved-release-id", _ABC_SHA256,
                )
                self.assert_receipt(
                    verify_sdk_artifact_receipt("demo/v1", _ABC_SHA256, cast(str, release_id), b"abc"),
                    "invalid-selected-release-id", _ABC_SHA256,
                )

    def test_missing_bytes_and_unsupported_objects_have_no_fingerprint(self):
        self.assert_receipt(
            verify_sdk_artifact_receipt("demo/v1", _ABC_SHA256, "demo/v1", None),
            "artifact-missing", None,
        )
        stream = BytesIO(b"abc")
        for value in ("sdk.jar", Path("sdk.jar"), stream, bytearray(b"abc"), memoryview(b"abc")):
            with self.subTest(input_type=type(value)):
                self.assert_receipt(
                    verify_sdk_artifact_receipt("demo/v1", _ABC_SHA256, "demo/v1", cast(bytes, value)),
                    "unsupported-artifact-input", None,
                )
        self.assertEqual(stream.tell(), 0)
        self.assert_receipt(
            verify_sdk_artifact_receipt("demo/v1", _ABC_SHA256, "demo/v1", b""),
            "sha256-mismatch", sha256(b"").hexdigest(),
        )

    def test_actual_input_types_and_validation_order(self):
        class JarBytes(bytes):
            pass

        release_id = "releases/2026.4/arm64"
        pin = _ABC_SHA256.upper()
        other_id = "releases/2026.5/arm64"
        other_pin = sha256(b"abd").hexdigest()
        pretends_to_be_str = cast(str, Mock(spec=str))
        pretends_to_be_bytes = cast(bytes, Mock(spec=bytes))
        artifact_cases = (
            ("bytes", b"abc", None, _ABC_SHA256),
            ("bytes subclass", JarBytes(b"abc"), None, _ABC_SHA256),
            ("bytes subclass with callbacks", _CallbackJarBytes(b"abc"), None, _ABC_SHA256),
            ("pretends to be bytes", pretends_to_be_bytes, "unsupported-artifact-input", None),
            ("absent artifact", None, "artifact-missing", None),
        )
        metadata_cases = (
            ("valid", release_id, pin, release_id, "matched"),
            ("different release", release_id, pin, other_id, "release-id-mismatch"),
            ("different bytes", release_id, other_pin, release_id, "sha256-mismatch"),
            ("different release and bytes", release_id, other_pin, other_id, "release-id-mismatch"),
            ("different release and invalid pin", release_id, pin[:-1], other_id,
             "invalid-approved-sha256"),
            ("selected ID", release_id, pin, pretends_to_be_str, "invalid-selected-release-id"),
            ("approved ID", pretends_to_be_str, pin, release_id, "invalid-approved-release-id"),
            ("approved pin", release_id, pretends_to_be_str, release_id, "invalid-approved-sha256"),
            ("missing pin", pretends_to_be_str, None, release_id, "approval-missing"),
            ("missing approval", None, None, pretends_to_be_str, "invalid-selected-release-id"),
        )
        for artifact_case, artifact, artifact_error, fingerprint in artifact_cases:
            for metadata_case, approved_id, approved_pin, selected_id, status in metadata_cases:
                with self.subTest(artifact=artifact_case, metadata=metadata_case):
                    self.assert_receipt(
                        verify_sdk_artifact_receipt(approved_id, approved_pin, selected_id, artifact),
                        artifact_error or status, fingerprint,
                    )

    def test_with_prior_flow_evidence(self):
        proof_path = os.environ.get("FLOW_PROOF_INPUT")
        if proof_path is None:
            self.skipTest("Prior flow evidence was not requested.")

        try:
            with Path(proof_path).open("rb") as source:
                raw = source.read(1024 * 1024 + 1)
            self.assertLessEqual(len(raw), 1024 * 1024)
            container = json.loads(raw)
            evidence = container["evidence"]
            join = evidence["join"]
            pin = evidence["review"]["joinSha256"]
            join_id = join["stage"]
            join_bytes = json.dumps(join, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode("utf-8")
        except (OSError, ValueError, TypeError, KeyError):
            raise self.failureException("Could not read the prior flow evidence.") from None

        self.assertTrue(container.get("schema") == join.get("schema") == "jjamtong.flow.v1")
        self.assertTrue(join_id == "join")
        self.assertTrue(isinstance(pin, str))
        unsupported = verify_sdk_artifact_receipt(None, None, join_id, container)
        self.assert_receipt(unsupported, "unsupported-artifact-input", None)
        missing = verify_sdk_artifact_receipt(None, None, join_id, raw)
        self.assertEqual(missing["status"], "approval-missing")
        self.assertFalse(missing["matched"])
        self.assertTrue(missing["sha256"] == sha256(raw).hexdigest())

        # The review's pin applies to the embedded JSON bytes.
        changed_bytes = join_bytes + b"\n"
        changed_pin = sha256(changed_bytes).hexdigest()
        report: dict[str, object] = {
            "container": unsupported["status"],
            "sdkApproval": missing["status"],
            "pythonImplementation": python_implementation(),
            "pythonVersion": python_version(),
        }
        subclass_statuses: dict[str, str] = {}
        cases = (
            ("embeddedJoinByteCheck", join_id, join_bytes, "matched", pin),
            ("changedJoinBytes", join_id, changed_bytes, "sha256-mismatch", changed_pin),
            ("changedJoinId", "other-stage", join_bytes, "release-id-mismatch", pin),
        )
        for case, selected_id, selected_bytes, status, fingerprint in cases:
            plain = verify_sdk_artifact_receipt(join_id, pin, selected_id, selected_bytes)
            self.assertEqual(plain["status"], status, case)
            self.assertIs(plain["matched"], status == "matched", case)
            self.assertTrue(plain["sha256"] == fingerprint, case)
            wrapped = verify_sdk_artifact_receipt(
                join_id, pin, selected_id, _CallbackJarBytes(selected_bytes),
            )
            self.assertTrue(wrapped == plain, case)
            report[case] = plain["status"]
            subclass_statuses[case] = wrapped["status"]

        report["bytesSubclass"] = subclass_statuses
        print("FLOW_PROOF " + json.dumps(report, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    unittest.main()
