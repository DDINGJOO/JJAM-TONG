"""이미 선택한 분석본에서 Java 메서드의 선언 위치를 찾는다."""

from jjamtong.platform.evidence.validation import (
    location as _validate_index_location,
    text as _validate_index_text,
    validate_config as _validate_index_config,
)

from .call_target_delta import _PACKAGE_RULE_LIMIT, _package_name
from .evidence import (
    BUILD_FIELDS, HEX64, IDENTIFIER, _SOURCE_PATH_POLICY, _record_key, _source_display_metadata,
    _source_display_metadata_issue, _source_display_path_shape, _source_path_shape, _tree_digest, _valid_key,
    _validate_index_digests, build_identity, digest,
)


_METHOD_INDEX_SCHEMA = "jjamtong.method-index.v1"
_ANALYSIS_SCHEMA = "jjamtong.methods.v1"
_TOOL_SETTINGS = {"version": str, "algorithm": (str, type(None)),
                  "entrypoints": (list, type(None)), "reflectionPolicy": (str, type(None))}
_METHOD_FIELDS = dict.fromkeys(("module", "class", "name", "descriptor"), str)


class _UnsupportedSourceFormat(ValueError):
    """A present field uses a representation the source reader cannot interpret."""


def _require_source_fields(record, reason, **fields):
    for field, expected_type in fields.items():
        if field not in record:
            raise ValueError("Missing source index field")
        value = record[field]
        if not isinstance(value, expected_type) or (expected_type is int and type(value) is bool):
            raise _UnsupportedSourceFormat(reason)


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


def _verified_source_paths(index):
    """Verify the index's file inventory against the analyzed source tree."""
    inputs = index["input"]
    if "sourceFiles" not in inputs:
        return None
    _require_source_fields(inputs, "INVALID_SOURCE_FILE_INVENTORY", sourceFiles=list)
    source_files = inputs["sourceFiles"]
    if not source_files:
        return None
    files = {}
    for entry in source_files:
        if not isinstance(entry, dict):
            return None
        path, sha256 = entry.get("path"), entry.get("sha256")
        if (not _source_path_shape(path) or path in files
                or not isinstance(sha256, str) or not HEX64.fullmatch(sha256)):
            return None
        files[path] = sha256
    try:
        if _tree_digest(files) != inputs["sourceTreeSha256"]:
            return None
    except UnicodeError:
        return None
    return frozenset(files)


def _source_display_path_set(paths):
    if not isinstance(paths, list):
        return None
    approved = set()
    for path in paths:
        if not _source_display_path_shape(path) or path in approved:
            return None
        approved.add(path)
    return frozenset(approved)


def _source_path_policy(record, field):
    if field not in record:
        return False
    _require_source_fields(record, "INVALID_SOURCE_PATH_POLICY", **{field: str})
    if record[field] in {"verified-source-labels-v1", "verified-source-labels-v2"}:
        return False
    if record[field] != _SOURCE_PATH_POLICY:
        raise _UnsupportedSourceFormat("UNSUPPORTED_SOURCE_PATH_POLICY")
    return True


def _source_display_records(index, approved_display):
    records = []
    if "sourceDisplay" in index:
        _require_source_fields(index, "INVALID_SOURCE_PATH_DISPLAY_APPROVAL", sourceDisplay=dict)
        published = index["sourceDisplay"]
        records.append(published if _source_path_policy(published, "policy") else None)
    if approved_display is not None:
        if not isinstance(approved_display, dict):
            raise _UnsupportedSourceFormat("INVALID_INDEX_APPROVAL")
        bound = (_source_path_policy(approved_display, "policy")
                 and approved_display.get("indexSha256") == index["indexSha256"])
        records.append(approved_display if bound else None)
    return records


def _source_display_paths(index, displays, approved_source_paths=None):
    """Apply a separate display approval within any publisher restriction."""
    scopes = []
    if approved_source_paths is not None:
        separate = _source_display_path_set(approved_source_paths)
        if separate is None:
            raise _UnsupportedSourceFormat("INVALID_INDEX_APPROVAL")
        scopes.append(separate)
    for display in displays:
        if display is not None and "paths" in display:
            _require_source_fields(display, "INVALID_SOURCE_PATH_DISPLAY_APPROVAL", paths=list)
        scopes.append(_source_display_path_set(display.get("paths")) if display is not None else None)
    inputs = index["input"]
    policy = _source_path_policy(inputs, "sourcePathPolicy")
    if "displaySourcePaths" in inputs:
        _require_source_fields(inputs, "INVALID_SOURCE_PATH_DISPLAY_APPROVAL", displaySourcePaths=list)
        scopes.append(_source_display_path_set(inputs["displaySourcePaths"]) if policy else None)
    elif policy:
        scopes.append(None)
    if not displays or None in scopes:
        return None
    return frozenset.intersection(*scopes)


def _usable_source_path(path, verified_paths):
    # None denotes records without an inventory. An empty set denotes an
    # unavailable inventory when file-level verification is required.
    return _source_path_shape(path) and (verified_paths is None or path in verified_paths)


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
    return _lookup_declaration(declarations, key, _valid_relative_java_path)


def _lookup_declaration(declarations, key, valid_path):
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
        elif valid_path(path):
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


def _validate_source_approval(build, run_id, index_sha256):
    identity = _exact_build_identity(build)
    if (not isinstance(run_id, str) or not IDENTIFIER.fullmatch(run_id)
            or not isinstance(index_sha256, str) or not HEX64.fullmatch(index_sha256)):
        raise ValueError("Invalid approved analysis run or index digest")
    return identity


def _source_provenance(index):
    # Select the JavaParser provenance fields used by source consumers.
    return {"analyzer": "javaparser", "analyzerVersion": index["config"]["tools"]["javaparser"]["version"],
            "adapterVersion": index["provenance"]["adapterVersion"],
            "analysisRunId": index["analysisRunId"], "indexSha256": index["indexSha256"],
            "configSha256": index["configSha256"], "sourceTreeSha256": index["input"]["sourceTreeSha256"]}


def _validate_source_index(index):
    reason = "INVALID_METHOD_INDEX"
    _require_source_fields(index, reason, indexSha256=str, configSha256=str)
    _validate_index_digests(index)
    _require_source_fields(index, reason, buildIdentity=dict, methods=list, config=dict)
    _require_source_fields(index["buildIdentity"], reason, **dict.fromkeys(BUILD_FIELDS, str))
    indexed_build = _exact_build_identity(index["buildIdentity"])
    if indexed_build != index["buildIdentity"] or not index["methods"]:
        raise ValueError("Invalid source index structure")
    return indexed_build


def _validate_source_scope(scope, *, require_exclusions=False):
    reason = "INVALID_INDEX_PROVENANCE"
    if not isinstance(scope, dict):
        raise _UnsupportedSourceFormat(reason)
    _require_source_fields(scope, reason, includePackage=str)
    if require_exclusions or "excludedPackages" in scope:
        _require_source_fields(scope, reason, excludedPackages=list)
    excluded = scope.get("excludedPackages", [])
    if len(excluded) > _PACKAGE_RULE_LIMIT:
        raise ValueError("Too many excluded packages")
    if any(not isinstance(package, str) for package in excluded):
        raise _UnsupportedSourceFormat(reason)
    if not _package_name(scope["includePackage"]) or not all(map(_package_name, excluded)):
        raise ValueError("Invalid package scope")


def _validate_tool_settings(settings, reason, *, projection):
    # create_index projects every setting into config and uses null for an
    # omitted setting. The adapter evidence can omit those settings directly.
    fields = _TOOL_SETTINGS if projection else {
        field: expected for field, expected in _TOOL_SETTINGS.items() if field in settings
    }
    _require_source_fields(settings, reason, **fields)
    for entrypoint in settings.get("entrypoints") or ():
        if not isinstance(entrypoint, dict):
            raise _UnsupportedSourceFormat(reason)
        _require_source_fields(entrypoint, reason, **_METHOD_FIELDS)


def _validate_source_provenance(index, *, require_exclusions=False):
    reason = "INVALID_INDEX_PROVENANCE"
    _require_source_fields(index, reason, input=dict, provenance=dict, analysisRunId=str)
    config, inputs, provenance = index["config"], index["input"], index["provenance"]
    _require_source_fields(config, "UNSUPPORTED_ANALYSIS_SCHEMA", schema=str)
    if config["schema"] != _ANALYSIS_SCHEMA:
        raise _UnsupportedSourceFormat("UNSUPPORTED_ANALYSIS_SCHEMA")
    _require_source_fields(config, reason, scope=dict, adapter=str, tools=dict)
    _validate_source_scope(config["scope"], require_exclusions=require_exclusions)
    _require_source_fields(inputs, reason, sourceTreeSha256=str, artifactSha256=str)
    _require_source_fields(provenance, reason, adapterVersion=str)
    if (not IDENTIFIER.fullmatch(index["analysisRunId"]) or not HEX64.fullmatch(inputs["sourceTreeSha256"])
            or inputs["artifactSha256"] != index["buildIdentity"]["artifactSha256"]
            or provenance["adapterVersion"] != config["adapter"]):
        raise ValueError("Invalid source index provenance")

    tools = index.get("staticEvidence")
    _require_source_fields(config["tools"], reason, javaparser=dict, wala=dict)
    for analyzer in ("javaparser", "wala"):
        settings = config["tools"][analyzer]
        _validate_tool_settings(settings, reason, projection=True)
        _validate_index_text(settings["version"])
        evidence = tools.get(analyzer) if isinstance(tools, dict) else None
        # Compare the projection create_index records, preserving list and scalar types.
        if isinstance(evidence, dict):
            _validate_tool_settings(evidence, reason, projection=False)
            if {field: evidence.get(field) for field in _TOOL_SETTINGS} != settings:
                raise ValueError("Analyzer evidence disagrees with settings")
    _validate_index_config(config)


def lookup_declaration_from_source(index, key, *, approved_build_identity=None,
                                   approved_analysis_run_id=None, approved_index_sha256=None,
                                   require_source_paths=False, require_display_approval=False,
                                   approved_source_paths=None, approved_source_display=None):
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
    그 설정이 색인에 저장한 값과 일치해야 한다. 포함 범위와 색인에 있는 제외
    범위는 분석기의 패키지 이름 문법과 길이·항목 상한을 따른다.
    분석기 목록이나 통합 목록에서 키를 찾으면 클래스 이름이 포함·제외 범위를
    충족해야 한다. 분석기 목록에 있는 키는 통합 목록에 한 번 있어야 한다.
    두 분석기 목록을 모두 확인할 수 있으면 어느 쪽에도 없는 키가 통합 목록에
    남았는지 검사한다. 분석 출처나 통합 목록에 모순이 확인되면 JavaParser
    목록이 없어도 ``UNKNOWN``을 반환한다.
    이 검사를 통과하면 JavaParser 근거 누락은 ``MISSING``으로, 선언 목록의 형식과
    위치는 ``lookup_declaration``의 판정에 따라 처리한다. ``NOT_INDEXED``는
    JavaParser 목록에 해당 선언이 없다는 뜻이다.
    발행자가 소스 본문과 대조한 뒤 ``input.displaySourcePaths``에 기록한
    공개 승인 범위를 적용한다.
    공개 화면에 위치를 표시하는 호출자는 ``require_display_approval=True``를 전달한다.
    이 모드에서는 빌드·모듈과 분석 출처의 표시용 문자열도 발행 검사와 대조한다.
    ``approve_source_display``가 만든 별도 승인 근거는 ``approved_source_display``로 전달한다.
    호출자가 별도로 공개 승인한 경로 목록은 ``approved_source_paths``에 전달한다.
    발행자와 호출자가 제출한 범위 모두에서 승인된 경로만 표시한다. 발행 정책이 없으면
    경로의 공개 근거가 없는 것으로 처리한다. 정책의 자료형이나 버전이 지원 범위를
    벗어나면 ``UNSUPPORTED``를 반환한다.
    공개 승인을 확인할 수 없으면 위치를 생략하고 ``PARTIAL``을 반환한다.
    기존 내부 호출자는 공개 승인 필드가 없는 색인에서 종전의 경로 규칙을 적용한다.
    ``input.sourceFiles``가 있으면 목록을 소스 트리 지문과 대조하고 경로의 포함 여부를 확인한다.
    파일 목록 필드가 배열 이외의 자료형이면 ``UNSUPPORTED``를 반환한다.
    파일별 대조가 필수인 호출자는 ``require_source_paths=True``를 전달한다.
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
    if not isinstance(index, dict) or index.get("schema") != _METHOD_INDEX_SCHEMA:
        return {"status": "UNSUPPORTED", "reason": "EXPECTED_METHOD_INDEX_V1"}
    if not _valid_index_key(key):
        return {"status": "UNSUPPORTED", "reason": "INVALID_METHOD_KEY"}
    key = tuple(key)
    if any(value is None for value in (approved_build_identity, approved_analysis_run_id,
                                       approved_index_sha256)):
        return {"status": "MISSING", "reason": "INDEX_APPROVAL_NOT_PROVIDED"}
    try:
        approved_build = _validate_source_approval(approved_build_identity, approved_analysis_run_id,
                                                   approved_index_sha256)
    except ValueError:
        return {"status": "UNSUPPORTED", "reason": "INVALID_INDEX_APPROVAL"}

    try:
        indexed_build = _validate_source_index(index)
    except (KeyError, RecursionError, TypeError, ValueError):
        return {"status": "UNKNOWN", "reason": "INVALID_METHOD_INDEX"}
    if indexed_build != approved_build:
        return {"status": "MISMATCH", "reason": "BUILD_IDENTITY_MISMATCH"}
    if key[0] != approved_build["module"]:
        return {"status": "MISMATCH", "reason": "METHOD_MODULE_MISMATCH"}
    if index.get("analysisRunId") != approved_analysis_run_id:
        return {"status": "MISMATCH", "reason": "ANALYSIS_RUN_MISMATCH"}
    if index.get("indexSha256") != approved_index_sha256:
        return {"status": "MISMATCH", "reason": "INDEX_DIGEST_MISMATCH"}

    try:
        _validate_source_provenance(index)
    except (KeyError, ValueError):
        return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}
    inputs = index["input"]
    check_display = (require_display_approval or approved_source_paths is not None
                     or approved_source_display is not None or "sourceDisplay" in index
                     or "displaySourcePaths" in inputs or "sourcePathPolicy" in inputs)
    try:
        verified_paths = _verified_source_paths(index)
        displays = _source_display_records(index, approved_source_display)
        display_paths = _source_display_paths(index, displays, approved_source_paths)
    except _UnsupportedSourceFormat as failure:
        return {"status": "UNSUPPORTED", "reason": str(failure)}
    if check_display:
        labels = _source_display_metadata(index)
        if _source_display_metadata_issue(labels) is not None:
            return {"status": "UNKNOWN", "reason": "INVALID_INDEX_PROVENANCE"}
        labels_digest = digest(labels)
        if not displays or any(record is None or record.get("metadataSha256") != labels_digest for record in displays):
            return {"status": "UNKNOWN", "reason": "SOURCE_LABEL_DISPLAY_UNAVAILABLE"}

    methods, config = index["methods"], index["config"]
    tools = index.get("staticEvidence")
    static_tools = tools if isinstance(tools, dict) else {}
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

    if verified_paths is None and (require_source_paths or "sourceFiles" in inputs):
        verified_paths = frozenset()
    if check_display or verified_paths is not None:
        location = _lookup_declaration(parser_methods, key, lambda path: _usable_source_path(path, verified_paths))
    else:
        location = lookup_declaration(parser_methods, key)
    if location["status"] != "MATCHED":
        return location
    if check_display and (display_paths is None or location["source"] not in display_paths):
        return {"status": "PARTIAL", "reason": "SOURCE_PATH_DISPLAY_APPROVAL_UNAVAILABLE"}
    return dict(location, pathBasis="source-root", lineKind="declaration", **_source_provenance(index))
