"""이미 선택한 분석본에서 Java 메서드의 선언 위치를 찾는다."""

from jjamtong.platform.evidence.validation import location as _validate_index_location
from jjamtong.platform.evidence.validation import text as _validate_index_text

from .evidence import _record_key, _valid_key


def _valid_index_key(key):
    if not _valid_key(key):
        return False
    try:
        for value in key:
            _validate_index_text(value)
    except ValueError:
        return False
    return True


def _module_relative_path(path):
    if not isinstance(path, str):
        return False
    try:
        _validate_index_location({"source": path})
    except ValueError:
        return False
    return all(part not in {"", ".", ".."} for part in path.split("/"))


def lookup_declaration(declarations, key):
    """네 필드가 정확히 일치하는 Java 메서드의 선언 위치를 반환한다.

    호출자는 한 분석본의 출처, 버전, 조회 권한을 확인한 뒤 정규화된 선언을
    리스트로 전달한다. 각 딕셔너리의 ``module``, ``class``, ``name``, ``descriptor``는
    메서드 색인의 문자열 규칙을 따른다. 공백만으로 이루어진 값과 4096자를
    넘는 값, 널 문자나 줄바꿈이 들어간 값은 허용하지 않는다. ``key``는 같은
    순서의 튜플이나 리스트다. ``descriptor``는 JVM(Java 가상 머신)의 메서드
    서술자다. 비교할 때는 문자열을 바꾸지 않는다.
    ``source``는 메서드 색인의 Java 소스 경로 형식을 따르는 모듈 상대
    경로다. 슬래시로 구분하며 빈 경로 요소와 ``.``, ``..``를 허용하지
    않는다. ``line``은 1부터 세는 정수다. 위치 필드가 없거나 값이
    ``None``이면 누락으로 처리하며, 행이 0이나 -1인 경우도 이에 해당한다.

    일치한 선언이 하나 이상 있고 모두 같은 경로와 행을 제공하면 ``MATCHED``와
    ``source``, ``line``을 반환한다. 그 밖의 결과에는 ``status``와 ``reason``을 담는다.
    목록 누락은 ``MISSING``, 일치하는 키가 없으면 ``NOT_INDEXED``다.
    키가 일치하는 선언에서 유효한 경로끼리, 유효한 행 번호끼리 비교한다.
    어느 쪽이든 값이 서로 다르면 다른 필드에 누락이나 오류가 있어도 ``AMBIGUOUS``다.
    충돌이 없으면 잘못된 선언은 ``UNKNOWN``, 위치가 덜 수집된 선언은 ``PARTIAL``이다.
    잘못된 조회 키나 호환되지 않는 목록 형식은 ``UNSUPPORTED``다.
    이 함수는 메모리의 선언만 확인한다. 파일 조회와 실행 구간 연결은
    호출자가 맡는다. 반환하는 행은 메서드의 선언 위치를 뜻한다.

    >>> declarations = [{"module": "orders", "class": "example.Stock",
    ...                  "name": "load", "descriptor": "(I)V",
    ...                  "source": "source/java/example/Stock.java", "line": 14}]
    >>> lookup_declaration(declarations, ("orders", "example.Stock", "load", "(I)V"))
    {'status': 'MATCHED', 'source': 'source/java/example/Stock.java', 'line': 14}
    """
    if not _valid_index_key(key):
        return {"status": "UNSUPPORTED", "reason": "INVALID_METHOD_KEY"}
    if declarations is None:
        return {"status": "MISSING", "reason": "DECLARATIONS_NOT_PROVIDED"}
    if not isinstance(declarations, list):
        return {"status": "UNSUPPORTED", "reason": "EXPECTED_DECLARATION_LIST"}

    key = tuple(key)
    paths = set()
    lines = set()
    incomplete = invalid_location = invalid_identity = False
    for declaration in declarations:
        candidate = _record_key(declaration)
        if not _valid_index_key(candidate):
            invalid_identity = True
            continue
        if candidate != key:
            continue

        path, line = declaration.get("source"), declaration.get("line")
        if path is None:
            incomplete = True
        elif _module_relative_path(path):
            paths.add(path)
        else:
            invalid_location = True

        if line is None:
            incomplete = True
        elif type(line) is not int or line < -1:
            invalid_location = True
        elif line <= 0:
            incomplete = True
        else:
            lines.add(line)

    if len(paths) > 1 or len(lines) > 1:
        return {"status": "AMBIGUOUS", "reason": "CONFLICTING_DECLARATION_LOCATIONS"}
    if invalid_identity:
        return {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_IDENTITY"}
    if invalid_location:
        return {"status": "UNKNOWN", "reason": "INVALID_DECLARATION_LOCATION"}
    if incomplete:
        return {"status": "PARTIAL", "reason": "MISSING_DECLARATION_LOCATION"}
    if not paths:
        return {"status": "NOT_INDEXED", "reason": "DECLARATION_NOT_INDEXED"}
    return {"status": "MATCHED", "source": paths.pop(), "line": lines.pop()}
