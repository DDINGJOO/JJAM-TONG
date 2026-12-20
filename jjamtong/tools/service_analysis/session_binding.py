"""Compare a caller-approved selection with observed execution identifiers."""

from collections import ChainMap, defaultdict
from collections.abc import Mapping
from typing import Optional, TypedDict


_FIELDS = ("buildFingerprint", "sessionId", "requestId")


class _SessionBindingResult(TypedDict):
    status: str
    coverage: str
    mismatchedFields: list[str]
    sourceAuthentication: str


def _stored_fields(binding: object) -> tuple[dict[str, object], bool]:
    fields: dict[str, object] = {}
    if binding is None:
        return fields, False
    layers = getattr(binding, "maps", None) if type(binding) is ChainMap else [binding]
    if type(layers) is not list or not layers:
        return fields, True

    unsupported = False
    for layer in layers:
        if type(layer) is not dict and type(layer) is not defaultdict:
            return fields, True
        ambiguous_keys = False
        for key, value in layer.items():
            if type(key) is not str:
                ambiguous_keys = True
            elif key in _FIELDS:
                fields.setdefault(key, value)
            else:
                unsupported = True
        # An arbitrary key may compare equal to a field in a later layer.
        if ambiguous_keys:
            return fields, True
    return fields, unsupported


def compare_session_binding(
    *,
    approved: Optional[Mapping[str, object]],
    observed: Optional[Mapping[str, object]],
) -> _SessionBindingResult:
    """대조할 빌드 지문, 세션, 요청 ID를 호출자가 각각 전달한다.

    두 입력은 ``buildFingerprint``, ``sessionId``, ``requestId``만 담는 매핑이다.
    ``dict``와 ``defaultdict``, 그리고 이 자료형의 매핑을 묶은 ``ChainMap``을
    지원한다. ``ChainMap.maps``는 계층을 하나 이상 담은 내장 ``list``여야 한다.
    계층이 모두 빈 매핑이면 근거가 누락된 것으로 본다. 하위 클래스와 그 밖의
    매핑은 미지원으로 판정한다. 키는 파이썬 내장 ``str``이어야 한다.
    ``ChainMap``에서는 각 키가 처음 저장된 항목을 사용한다. 내장 ``str``이 아닌
    키는 다음 계층의 키를 가릴 수 있으므로 해당 계층까지 확인한 항목만 비교한다.
    읽을 수 없는 계층을 만나면 앞서 확인한 항목만 비교한다. 호출자는 비교 중에
    입력을 변경하지 않아야 한다.
    다른 매핑을 사용한다면 원본에 저장된 키와 값의 쌍을 직접 확인하여 일반
    ``dict``에 담아 전달한다. 기본값을 생성하는 조회는 피한다.

    입력 전체가 ``None``이거나 키가 없으면 해당 근거가 누락된 것으로 본다. 값이
    ``None``, 빈 문자열, 공백뿐인 문자열인 경우도 누락으로 본다. 비교할 값은 내장
    ``str``이어야 하며 대소문자와 공백을 포함해 그대로 비교한다. 호출자는 두 빌드
    지문에 같은 생성 방식을 사용한다.

    지원하는 입력에서 세 쌍이 모두 같으면 ``match``다. 확인한 차이가 하나라도
    있으면 ``mismatch``와 해당 항목명을 반환한다. 확인한 차이가 없고 누락이나
    지원하지 않는 입력이 있으면 ``insufficient_evidence``다. ``coverage``는
    비교한 쌍이 없으면 ``absent``, 한두 쌍이면 ``partial``, 세 쌍이면 ``complete``다.
    지원하지 않는 입력 형태, 항목명, 값의 자료형이 있으면 ``unsupported``다.

    예를 들어 합성 요청 두 건은 같은 빌드와 세션에서도 구분된다.

    >>> selected = dict(buildFingerprint="build-a", sessionId="process-1", requestId="request-1")
    >>> recorded = dict(selected, requestId="request-2")
    >>> result = compare_session_binding(approved=selected, observed=recorded)
    >>> result["status"], result["mismatchedFields"]
    ('mismatch', ['requestId'])

    호출자는 승인한 선택값을 ``approved``에, 수집 기록의 값을 ``observed``에 전달한다.
    모든 결과에서 ``sourceAuthentication``은 ``NOT_INDEPENDENTLY_AUTHENTICATED``다.
    식별값은 결과에 포함하지 않는다.
    """
    result: _SessionBindingResult = {
        "status": "insufficient_evidence",
        "coverage": "absent",
        "mismatchedFields": [],
        "sourceAuthentication": "NOT_INDEPENDENTLY_AUTHENTICATED",
    }
    selected_fields, selected_unsupported = _stored_fields(approved)
    recorded_fields, recorded_unsupported = _stored_fields(observed)
    unsupported = selected_unsupported or recorded_unsupported

    comparable = 0
    for field in _FIELDS:
        selected = selected_fields.get(field)
        recorded = recorded_fields.get(field)
        values = (selected, recorded)
        if any(value is not None and type(value) is not str for value in values):
            unsupported = True
        elif all(type(value) is str and value.strip() for value in values):
            comparable += 1
            if selected != recorded:
                result["mismatchedFields"].append(field)

    if unsupported:
        result["coverage"] = "unsupported"
    elif comparable == len(_FIELDS):
        result["status"] = "match"
        result["coverage"] = "complete"
    elif comparable:
        result["coverage"] = "partial"
    if result["mismatchedFields"]:
        result["status"] = "mismatch"
    return result
