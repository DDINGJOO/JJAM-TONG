"""설치 전에 SDK(소프트웨어 개발 도구 모음)의 자바 아카이브(JAR)를 대조한다."""

from hashlib import sha256
import re
from typing import Optional, TypedDict


__all__ = ["verify_sdk_artifact_receipt"]

_SHA256 = re.compile(r"[0-9a-fA-F]{64}")


class _ReceiptResult(TypedDict):
    status: str
    matched: bool
    sha256: Optional[str]


def verify_sdk_artifact_receipt(
    approved_release_id: Optional[str],
    approved_sha256: Optional[str],
    selected_release_id: str,
    jar_bytes: Optional[bytes],
) -> _ReceiptResult:
    """선택한 릴리스 ID와 메모리의 JAR 바이트를 별도로 승인한 쌍과 대조한다.

    호출자는 신뢰하는 출처에서 승인된 릴리스 ID와 SHA-256 지문을 얻어 전달한다.
    ID는 공백만으로 이루어지지 않은 ``str``이며 대소문자와 공백을 그대로 비교한다.
    승인 지문은 ASCII 16진수 64자리의 ``str``이며 영문 대소문자를 모두 허용한다.
    승인 쌍의 어느 한 값이 ``None``이면 ``approval-missing``이다.

    ``jar_bytes``는 호출자가 확보한 ``bytes``다. 대조에는 전달된 바이트만 사용한다.
    ``str``과 ``bytes``는 실제 하위 타입까지 허용하며 객체에 저장된 값을 대조한다.
    ``None``이면 ``artifact-missing``, 경로·파일 객체 등 다른 타입이면
    ``unsupported-artifact-input``이다. 두 경우 모두 지문은 ``None``이다.
    빈 바이트열도 그대로 해시하고, 다른 입력의 오류와 관계없이 계산한 소문자 지문을
    ``sha256``으로 반환한다.

    바이트 입력을 확인한 뒤 선택 ID, 승인 누락, 승인 ID, 승인 지문 순으로 확인한다.
    형식 오류는 ``invalid-selected-release-id``, ``invalid-approved-release-id``,
    ``invalid-approved-sha256``으로 구분한다. 입력 형식이 유효하면 ID 불일치
    (``release-id-mismatch``), 지문 불일치(``sha256-mismatch``) 순으로 판단한다.
    두 값이 모두 일치할 때만 ``status``가 ``matched``이고 ``matched``가 ``True``다.

        >>> verify_sdk_artifact_receipt(
        ...     "demo/v1",
        ...     "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        ...     "demo/v1",
        ...     b"abc",
        ... )["matched"]
        True
    """
    if jar_bytes is None:
        return {"status": "artifact-missing", "matched": False, "sha256": None}
    if not issubclass(type(jar_bytes), bytes):
        return {"status": "unsupported-artifact-input", "matched": False, "sha256": None}

    # The base slice reads the stored bytes before hashlib requests a buffer.
    stored_bytes = bytes.__getitem__(jar_bytes, slice(None))
    actual_sha256 = sha256(stored_bytes).hexdigest()
    # Use the string contents even when a subclass overrides these operations.
    if not issubclass(type(selected_release_id), str) or not str.strip(selected_release_id):
        status = "invalid-selected-release-id"
    elif approved_release_id is None or approved_sha256 is None:
        status = "approval-missing"
    elif not issubclass(type(approved_release_id), str) or not str.strip(approved_release_id):
        status = "invalid-approved-release-id"
    elif not issubclass(type(approved_sha256), str) or not _SHA256.fullmatch(approved_sha256):
        status = "invalid-approved-sha256"
    elif not str.__eq__(selected_release_id, approved_release_id):
        status = "release-id-mismatch"
    elif actual_sha256 != str.lower(approved_sha256):
        status = "sha256-mismatch"
    else:
        status = "matched"

    return {"status": status, "matched": status == "matched", "sha256": actual_sha256}
