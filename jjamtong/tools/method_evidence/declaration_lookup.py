"""이미 선택한 분석본에서 Java 메서드의 선언 위치를 찾는다."""

from jjamtong.platform.evidence.validation import (
    location as _validate_index_location,
    text as _validate_index_text,
    validate_config as _validate_index_config,
)

from .evidence import (
    BUILD_FIELDS, HEX64, IDENTIFIER, _record_key, _valid_key, build_identity, validate_index,
)


def _valid_index_key(key):
    if not _valid_key(key):
        return False
    try:
        for value in key:
            _validate_index_text(value)
    except ValueError:
        return False
    return True


def _valid_relative_java_path(path):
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
        elif _valid_relative_java_path(path):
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


def _exact_build_identity(value):
    if not isinstance(value, dict) or value.keys() != set(BUILD_FIELDS):
        raise ValueError("Expected the five build identity fields")
    for item in value.values():
        _validate_index_text(item)
    return build_identity(value)


def _in_package(class_name, package):
    # Match the Java adapters' Config.inPackage, including exact class names.
    return class_name == package or class_name.startswith(package + ".")


def lookup_declaration_from_source(index, key, *, approved_build_identity=None,
                                   approved_analysis_run_id=None, approved_index_sha256=None):
    """승인한 빌드의 Java 소스에서 메서드 선언 위치를 찾는다.

    호출자는 오류 구간의 조회 권한을 확인하고 원본을 먼저 선택한다. 그 구간에서
    확인한 빌드 식별자(저장소, 리비전, 빌드, 모듈, 산출물의 SHA-256 지문)와 메서드
    키(모듈, 클래스, 이름, Java 가상 머신의 메서드 서술자)를 전달한다. 분석 실행
    ID와 색인 지문은 별도로 승인한 값을 전달한다. 빌드 식별자는 ``create_index``의
    다섯 필드 형식을 따른다. 산출물 지문의 영문은 소문자로 정규화하며, 색인
    지문은 생산자가 발행한 소문자 형식을 사용한다.

    ``index``는 ``create_index``가 생산한 ``jjamtong.method-index.v1`` 스냅샷이다.
    호출 중에는 이 스냅샷을 수정하지 않아야 한다. 일치하면 JavaParser가
    기록한 경로와 1부터 세는 선언 행을 반환한다. 분석 출처에는 분석기와 어댑터
    버전, 실행 ID, 색인·설정·소스 트리 지문이 들어 있다.
    ``pathBasis="source-root"``는 분석기의 ``--source-root``를,
    ``lineKind="declaration"``은 메서드 선언 행을 뜻한다. 빌드나 승인 값이
    다르면 ``MISMATCH``를 반환한다. JavaParser 근거가 없는 경우에도 분석
    스키마가 ``jjamtong.methods.v1``인지 확인한다. 소스 트리 지문의 형식을
    검사하고 산출물 지문과 어댑터 버전은 빌드 식별자와 색인 설정에 각각 대조한다.
    JavaParser와 WALA의 설정은 v1 형식을 따라야 하며, 각 분석기에 근거가 있으면
    그 설정이 색인에 저장한 값과 일치해야 한다.
    분석기 목록이나 통합 목록에서 키를 찾으면 클래스 이름이 포함·제외 범위를
    충족해야 한다. 분석기 목록에 있는 키는 통합 목록에 한 번 있어야 한다.
    두 분석기 목록을 모두 확인할 수 있으면 어느 쪽에도 없는 키가 통합 목록에
    남았는지 검사한다. 분석 출처나 통합 목록에 모순이 확인되면 JavaParser
    목록이 없어도 ``UNKNOWN``을 반환한다.
    이 검사를 통과하면 JavaParser 근거 누락은 ``MISSING``으로, 선언 목록의 형식과
    위치는 ``lookup_declaration``의 판정에 따라 처리한다. ``NOT_INDEXED``는
    JavaParser 목록에 해당 선언이 없다는 뜻이다.
    이 함수는 전달받은 메모리 데이터만 읽는다. 오류 원본 수집, 권한 검사,
    모듈 기준 경로 변환과 파일 열기는 호출자가 맡는다.

    호출 예에서 ``approval``은 호출자가 별도로 확인한 값이다.

    .. code-block:: python

        location = lookup_declaration_from_source(
            source_index, ("orders", "example.Stock", "load", "(I)V"),
            approved_build_identity=approval["buildIdentity"],
            approved_analysis_run_id=approval["analysisRunId"],
            approved_index_sha256=approval["indexSha256"],
        )
        if location["status"] == "MATCHED":
            source_root_location = (location["source"], location["line"])
    """
    if index is None:
        return {"status": "MISSING", "reason": "INDEX_NOT_PROVIDED"}
    if not isinstance(index, dict) or index.get("schema") != "jjamtong.method-index.v1":
        return {"status": "UNSUPPORTED", "reason": "EXPECTED_METHOD_INDEX_V1"}
    if not _valid_index_key(key):
        return {"status": "UNSUPPORTED", "reason": "INVALID_METHOD_KEY"}
    key = tuple(key)
    if any(value is None for value in (approved_build_identity, approved_analysis_run_id,
                                       approved_index_sha256)):
        return {"status": "MISSING", "reason": "INDEX_APPROVAL_NOT_PROVIDED"}
    try:
        approved_build = _exact_build_identity(approved_build_identity)
    except ValueError:
        return {"status": "UNSUPPORTED", "reason": "INVALID_INDEX_APPROVAL"}
    if (not isinstance(approved_analysis_run_id, str) or not IDENTIFIER.fullmatch(approved_analysis_run_id)
            or not isinstance(approved_index_sha256, str) or not HEX64.fullmatch(approved_index_sha256)):
        return {"status": "UNSUPPORTED", "reason": "INVALID_INDEX_APPROVAL"}

    try:
        indexed_build = _exact_build_identity(index.get("buildIdentity"))
        validate_index(index)
    except (KeyError, RecursionError, TypeError, ValueError):
        return {"status": "UNKNOWN", "reason": "INVALID_METHOD_INDEX"}
    methods, config = index.get("methods"), index.get("config")
    if (indexed_build != index["buildIdentity"] or not isinstance(methods, list)
            or not isinstance(config, dict)):
        return {"status": "UNKNOWN", "reason": "INVALID_METHOD_INDEX"}
    if indexed_build != approved_build:
        return {"status": "MISMATCH", "reason": "BUILD_IDENTITY_MISMATCH"}
    if key[0] != approved_build["module"]:
        return {"status": "MISMATCH", "reason": "METHOD_MODULE_MISMATCH"}
    if index.get("analysisRunId") != approved_analysis_run_id:
        return {"status": "MISMATCH", "reason": "ANALYSIS_RUN_MISMATCH"}
    if index.get("indexSha256") != approved_index_sha256:
        return {"status": "MISMATCH", "reason": "INDEX_DIGEST_MISMATCH"}

    inputs, provenance = index.get("input"), index.get("provenance")
    if (config.get("schema") != "jjamtong.methods.v1" or "scope" not in config
            or not isinstance(inputs, dict) or not isinstance(provenance, dict)):
        return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}
    source_digest = inputs.get("sourceTreeSha256")
    adapter_version = provenance.get("adapterVersion")
    if (not isinstance(source_digest, str) or not HEX64.fullmatch(source_digest)
            or inputs.get("artifactSha256") != indexed_build["artifactSha256"]
            or adapter_version != config.get("adapter")):
        return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}

    tools = index.get("staticEvidence")
    static_tools = tools if isinstance(tools, dict) else {}
    config_fields = {"version", "algorithm", "entrypoints", "reflectionPolicy"}
    try:
        _validate_index_config(config)
        for analyzer in ("javaparser", "wala"):
            settings = config["tools"][analyzer]
            if settings.keys() != config_fields:
                return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}
            _validate_index_text(settings["version"])
            evidence = static_tools.get(analyzer)
            # Compare the projection create_index records, preserving list and scalar types.
            if isinstance(evidence, dict) and {field: evidence.get(field) for field in config_fields} != settings:
                return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}
    except (KeyError, ValueError):
        return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}

    parser, wala = static_tools.get("javaparser"), static_tools.get("wala")
    parser_methods = parser.get("methods") if isinstance(parser, dict) else None
    wala_methods = wala.get("methods") if isinstance(wala, dict) else None
    inventories = [rows for rows in (parser_methods, wala_methods) if isinstance(rows, list)]
    in_analyzers = any(_record_key(method) == key for rows in inventories for method in rows)
    combined_count = sum(_record_key(method) == key for method in methods)
    scope = config["scope"]
    include, excluded = scope["includePackage"], scope.get("excludedPackages", [])
    if (in_analyzers or combined_count) and (
        not _in_package(key[1], include) or any(_in_package(key[1], package) for package in excluded)
    ):
        return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}

    # A missing adapter list cannot establish absence from the union.
    if combined_count > 1 or (in_analyzers and combined_count == 0) or (
        combined_count == 1 and not in_analyzers and len(inventories) == 2
    ):
        return {"status": "UNKNOWN", "reason": "INCONSISTENT_METHOD_INVENTORY"}

    if ((tools is not None and not isinstance(tools, dict))
            or (parser is not None and not isinstance(parser, dict))):
        return {"status": "UNKNOWN", "reason": "INVALID_JAVAPARSER_EVIDENCE"}
    if parser is None:
        return {"status": "MISSING", "reason": "JAVAPARSER_NOT_PROVIDED"}
    location = lookup_declaration(parser_methods, key)
    if location["status"] != "MATCHED":
        return location
    return dict(location, pathBasis="source-root", lineKind="declaration",
                analyzer="javaparser", analyzerVersion=config["tools"]["javaparser"]["version"],
                adapterVersion=adapter_version,
                analysisRunId=approved_analysis_run_id, indexSha256=approved_index_sha256,
                configSha256=index["configSha256"], sourceTreeSha256=source_digest)
