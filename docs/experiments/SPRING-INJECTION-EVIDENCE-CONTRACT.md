# Spring 주입 근거 입력 계약 초안

연결한 이슈: [#136](https://github.com/DDINGJOO/JJAM-TONG/issues/136), 상위
[#134](https://github.com/DDINGJOO/JJAM-TONG/issues/134), 선행 비교
[#133](https://github.com/DDINGJOO/JJAM-TONG/issues/133).

## 목적과 범위

이 문서는 Java 소스와 명시적으로 제공된 설정만 읽는 어댑터가 **주입 관계의
후보 근거**를 분석기에 전달할 때의 입력 계약을 제안한다. 여기서 *프로필(profile)*은
활성화한 설정 묶음이고, *provenance(출처)*는 각 주장의 입력 파일·설정·도구를
추적할 수 있는 식별 정보다. 이 계약은 Spring 컨테이너를 기동하거나 대상 저장소의
빌드를 실행하지 않는다.

계약의 `resolved`는 제공된 소스·설정 안에서 선언 규칙과 활성 프로필로 하나의
**선언 후보**를 결정했다는 뜻이다. 실행 중 Spring이 실제로 등록·선택·프록시화한
빈(bean)을 증명하거나 일반적인 Spring 지원을 주장하지 않는다. 신뢰한 실행 근거는
별도 `runtime_evidence` 배열에만 넣으며, 선언 근거만으로 그 배열을 만들 수 없다.

## 공통 입력과 결과 규칙

- `input_identity`는 `build`, `module`, `api_root`, `configuration`, `profiles`를
  모두 보존한다. `build`는 분석한 산출물·소스 버전의 식별자이고, `module.layout`은
  소스 루트·포함 관계를, `configuration.mappings`는 설정이 적용되는 소스 루트를
  보존한다. 경로나 저장소·서비스·클래스 이름은 계약의 판정 조건이 아니다. 다만
  설정 매핑이 그 사례의 소스 루트를 가리키지 않으면 다른 이름으로 바꾼 같은 입력이
  아니라 잘못된 입력이다.
- `declaration_evidence`에는 생성자 매개변수와 `@Bean` 팩터리 매개변수처럼 정적으로
  읽은 선언만 기록한다. 각 항목은 원본 위치를 대신할 공개 가능한 합성 `ref`와
  `provenance`를 가진다.
- `resolution.status`는 `resolved`, `ambiguous`, `unsupported`, `missing` 중 하나다.
  `resolved`에만 `selected_declaration_ref`가 있고, 나머지 상태에는 선택한 선언이
  없다. 따라서 누락·모호함·미지원 입력을 편의상 기본 빈으로 바꾸지 않는다.
- `certainty`는 이 계약에서 `source_configuration` 또는 `runtime_trusted`다.
  `runtime_trusted`는 독립적으로 수집·검증한 실행 기록에만 허용한다. 선언 결과는
  실행 결과나 실제 호출 관측과 결합하지 않는다.
- `unsupported`는 프록시 방식, CGLIB(클래스 기반 프록시), 조건부 등록처럼 이
  계약이 해석하지 않은 구조를 `reason.code`로 드러낸다. `missing`은 필요한
  프로필·설정·선언이 제공되지 않은 상태이고, `ambiguous`는 여러 적격 선언이 남은
  상태다.

## 기계 확인 가능한 합성 사례

아래 JSON은 공개 가능한 합성 식별자만 사용한다. `alternate_factory_shape`는 평면
`bean_factory_parameter` 대신 팩터리 메서드와 그 매개변수 배열을 분리한 선언 형태다.
`moved_module`은 단일 소스 루트에서 상위 모듈 아래의 소스 루트로 옮기고, 설정이 그
루트에 적용된다는 매핑을 명시한 경우다. 둘은 원래의 생성자·팩터리 사례와 같은
상태·확실성을 유지해야 한다. 반대로
`missing_profile`과 `multiple_candidates`는 비성공 상태여야 한다.

```json
{
  "schema_version": "spring-injection-evidence-input/v1-draft",
  "contract_boundary": "source-and-explicit-configuration-only",
  "status_cases": [
    {
      "id": "constructor-qualified",
      "input_identity": {
        "build": {"source_revision": "synthetic-a", "artifact": "synthetic-api"},
        "module": {"id": "edge-module", "layout": {"kind": "single-source-root", "source_roots": ["src-root:edge"]}},
        "api_root": {"declaration_ref": "root:alpha", "source_root_ref": "src-root:edge"},
        "configuration": {"provided_refs": ["cfg:alpha"], "mappings": [{"configuration_ref": "cfg:alpha", "source_root_ref": "src-root:edge"}]},
        "profiles": {"active": ["steady"], "provided": true}
      },
      "declaration_evidence": [{
        "kind": "constructor_parameter",
        "consumer_ref": "root:alpha",
        "requested_type": "contract:Port",
        "qualifier": "primary-port",
        "provenance": {"kind": "source", "ref": "src:alpha-constructor"}
      }],
      "candidate_declarations": [{
        "ref": "decl:primary-port",
        "provided_type": "contract:Port",
        "qualifier": "primary-port",
        "profiles": ["steady"],
        "provenance": {"kind": "configuration", "ref": "cfg:alpha"}
      }],
      "resolution": {
        "status": "resolved",
        "certainty": "source_configuration",
        "selected_declaration_ref": "decl:primary-port"
      },
      "runtime_evidence": []
    },
    {
      "id": "factory-parameter",
      "input_identity": {
        "build": {"source_revision": "synthetic-b", "artifact": "synthetic-api"},
        "module": {"id": "factory-module", "layout": {"kind": "single-source-root", "source_roots": ["src-root:factory"]}},
        "api_root": {"declaration_ref": "root:beta", "source_root_ref": "src-root:factory"},
        "configuration": {"provided_refs": ["cfg:beta"], "mappings": [{"configuration_ref": "cfg:beta", "source_root_ref": "src-root:factory"}]},
        "profiles": {"active": ["steady"], "provided": true}
      },
      "declaration_evidence": [{
        "kind": "bean_factory_parameter",
        "consumer_ref": "factory:beta-client",
        "requested_type": "contract:Port",
        "qualifier": "beta-port",
        "provenance": {"kind": "source", "ref": "src:beta-factory"}
      }],
      "candidate_declarations": [{
        "ref": "decl:beta-port",
        "provided_type": "contract:Port",
        "qualifier": "beta-port",
        "profiles": ["steady"],
        "provenance": {"kind": "configuration", "ref": "cfg:beta"}
      }],
      "resolution": {
        "status": "resolved",
        "certainty": "source_configuration",
        "selected_declaration_ref": "decl:beta-port"
      },
      "runtime_evidence": []
    },
    {
      "id": "moved-module",
      "semantic_equivalent_to": "constructor-qualified",
      "input_identity": {
        "build": {"source_revision": "synthetic-c", "artifact": "synthetic-api"},
        "module": {"id": "relocated-edge", "layout": {"kind": "nested-module", "parent_module_ref": "module:platform", "source_roots": ["src-root:platform-edge"]}},
        "api_root": {"declaration_ref": "root:gamma", "source_root_ref": "src-root:platform-edge"},
        "configuration": {"provided_refs": ["cfg:gamma"], "mappings": [{"configuration_ref": "cfg:gamma", "source_root_ref": "src-root:platform-edge"}]},
        "profiles": {"active": ["steady"], "provided": true}
      },
      "declaration_evidence": [{
        "kind": "constructor_parameter",
        "consumer_ref": "root:gamma",
        "requested_type": "contract:Port",
        "qualifier": "primary-port",
        "provenance": {"kind": "source", "ref": "src:gamma-constructor"}
      }],
      "candidate_declarations": [{
        "ref": "decl:gamma-port",
        "provided_type": "contract:Port",
        "qualifier": "primary-port",
        "profiles": ["steady"],
        "provenance": {"kind": "configuration", "ref": "cfg:gamma"}
      }],
      "resolution": {
        "status": "resolved",
        "certainty": "source_configuration",
        "selected_declaration_ref": "decl:gamma-port"
      },
      "runtime_evidence": []
    },
    {
      "id": "alternate-factory-shape",
      "semantic_equivalent_to": "factory-parameter",
      "input_identity": {
        "build": {"source_revision": "synthetic-d", "artifact": "synthetic-api"},
        "module": {"id": "alternate-factory", "layout": {"kind": "single-source-root", "source_roots": ["src-root:alternate-factory"]}},
        "api_root": {"declaration_ref": "root:delta", "source_root_ref": "src-root:alternate-factory"},
        "configuration": {"provided_refs": ["cfg:delta"], "mappings": [{"configuration_ref": "cfg:delta", "source_root_ref": "src-root:alternate-factory"}]},
        "profiles": {"active": ["steady"], "provided": true}
      },
      "declaration_evidence": [{
        "kind": "bean_factory_method_parameters",
        "factory_method": {
          "ref": "factory:delta-client",
          "parameters": [{"index": 0, "requested_type": "contract:Port", "qualifier": "beta-port"}]
        },
        "provenance": {"kind": "source", "ref": "src:delta-factory-method"}
      }],
      "candidate_declarations": [{
        "ref": "decl:delta-port",
        "provided_type": "contract:Port",
        "qualifier": "beta-port",
        "profiles": ["steady"],
        "provenance": {"kind": "configuration", "ref": "cfg:delta"}
      }],
      "resolution": {
        "status": "resolved",
        "certainty": "source_configuration",
        "selected_declaration_ref": "decl:delta-port"
      },
      "runtime_evidence": []
    },
    {
      "id": "missing-profile",
      "input_identity": {
        "build": {"source_revision": "synthetic-e", "artifact": "synthetic-api"},
        "module": {"id": "profile-module", "layout": {"kind": "single-source-root", "source_roots": ["src-root:profile"]}},
        "api_root": {"declaration_ref": "root:epsilon", "source_root_ref": "src-root:profile"},
        "configuration": {"provided_refs": ["cfg:epsilon"], "mappings": [{"configuration_ref": "cfg:epsilon", "source_root_ref": "src-root:profile"}]},
        "profiles": {"active": [], "provided": false}
      },
      "declaration_evidence": [{
        "kind": "constructor_parameter",
        "consumer_ref": "root:epsilon",
        "requested_type": "contract:Port",
        "qualifier": null,
        "provenance": {"kind": "source", "ref": "src:epsilon-constructor"}
      }],
      "candidate_declarations": [],
      "resolution": {
        "status": "missing",
        "certainty": "source_configuration",
        "reason": {"code": "profiles-not-provided"}
      },
      "runtime_evidence": []
    },
    {
      "id": "multiple-candidates",
      "input_identity": {
        "build": {"source_revision": "synthetic-f", "artifact": "synthetic-api"},
        "module": {"id": "choice-module", "layout": {"kind": "single-source-root", "source_roots": ["src-root:choice"]}},
        "api_root": {"declaration_ref": "root:zeta", "source_root_ref": "src-root:choice"},
        "configuration": {"provided_refs": ["cfg:zeta"], "mappings": [{"configuration_ref": "cfg:zeta", "source_root_ref": "src-root:choice"}]},
        "profiles": {"active": ["steady"], "provided": true}
      },
      "declaration_evidence": [{
        "kind": "constructor_parameter",
        "consumer_ref": "root:zeta",
        "requested_type": "contract:Port",
        "qualifier": null,
        "provenance": {"kind": "source", "ref": "src:zeta-constructor"}
      }],
      "candidate_declarations": [
        {"ref": "decl:zeta-one", "provided_type": "contract:Port", "profiles": ["steady"], "provenance": {"kind": "configuration", "ref": "cfg:zeta"}},
        {"ref": "decl:zeta-two", "provided_type": "contract:Port", "profiles": ["steady"], "provenance": {"kind": "configuration", "ref": "cfg:zeta"}}
      ],
      "resolution": {
        "status": "ambiguous",
        "certainty": "source_configuration",
        "reason": {"code": "multiple-eligible-declarations"}
      },
      "runtime_evidence": []
    },
    {
      "id": "unsupported-proxy-boundary",
      "input_identity": {
        "build": {"source_revision": "synthetic-g", "artifact": "synthetic-api"},
        "module": {"id": "proxy-module", "layout": {"kind": "single-source-root", "source_roots": ["src-root:proxy"]}},
        "api_root": {"declaration_ref": "root:eta", "source_root_ref": "src-root:proxy"},
        "configuration": {"provided_refs": ["cfg:eta"], "mappings": [{"configuration_ref": "cfg:eta", "source_root_ref": "src-root:proxy"}]},
        "profiles": {"active": ["steady"], "provided": true}
      },
      "declaration_evidence": [{
        "kind": "proxy_or_conditional_registration",
        "consumer_ref": "root:eta",
        "provenance": {"kind": "source", "ref": "src:eta-proxy"}
      }],
      "candidate_declarations": [],
      "resolution": {
        "status": "unsupported",
        "certainty": "source_configuration",
        "reason": {"code": "cglib-proxy-or-conditional-registration-not-modeled"}
      },
      "runtime_evidence": []
    }
  ]
}
```

## 판별 검증과 소비자 경계

다음은 이 문서의 JSON 블록을 다시 읽는 Python 3 표준 라이브러리 검사기다. 성공
사례의 상태만 확인하지 않는다. 필수 식별자 누락, 누락 프로필·복수 후보를 `resolved`로
꾸민 입력, 대체 팩터리의 잘못된 중첩 매개변수 형태를 각각 의도적으로 만들고 반드시
거부하는지 검사한다. 따라서 이전처럼 두 팩터리 사례가 같은 평면
`bean_factory_parameter` 구조이거나 이동 모듈이 이름만 바꾼 구조라면 이 검사를 통과할
수 없다.

```sh
python3 - docs/experiments/SPRING-INJECTION-EVIDENCE-CONTRACT.md <<'PY'
import copy
import json
import re
import sys
from pathlib import Path

document = Path(sys.argv[1])
text = document.read_text(encoding="utf-8")
match = re.search(r"## 기계 확인 가능한 합성 사례.*?```json\n(.*?)\n```", text, re.S)
assert match, "contract JSON block not found"
contract = json.loads(match.group(1))


def nonempty_string(value):
    return isinstance(value, str) and bool(value)


def require_mapping(value, label):
    assert isinstance(value, dict), f"{label} must be an object"
    return value


def require_fields(value, label, *fields):
    value = require_mapping(value, label)
    for field in fields:
        assert nonempty_string(value.get(field)), f"{label}.{field} is required"
    return value


def validate_case(case):
    require_fields(case, "case", "id")
    identity = require_mapping(case.get("input_identity"), "input_identity")
    require_fields(identity.get("build"), "input_identity.build", "source_revision", "artifact")
    module = require_fields(identity.get("module"), "input_identity.module", "id")
    layout = require_fields(module.get("layout"), "input_identity.module.layout", "kind")
    roots = layout.get("source_roots")
    assert isinstance(roots, list) and all(nonempty_string(root) for root in roots) and roots, "module source roots required"
    if layout["kind"] == "nested-module":
        require_fields(layout, "input_identity.module.layout", "parent_module_ref")
    else:
        assert layout["kind"] == "single-source-root", "unknown module layout"
        assert "parent_module_ref" not in layout, "single source root cannot claim a parent module"
    api_root = require_fields(identity.get("api_root"), "input_identity.api_root", "declaration_ref", "source_root_ref")
    assert api_root["source_root_ref"] in roots, "API root must belong to module source roots"
    configuration = require_mapping(identity.get("configuration"), "input_identity.configuration")
    provided_refs = configuration.get("provided_refs")
    mappings = configuration.get("mappings")
    assert isinstance(provided_refs, list) and all(nonempty_string(ref) for ref in provided_refs), "provided configuration refs required"
    assert isinstance(mappings, list) and mappings, "configuration mappings required"
    for mapping in mappings:
        require_fields(mapping, "configuration.mapping", "configuration_ref", "source_root_ref")
        assert mapping["configuration_ref"] in provided_refs, "mapping must use a provided configuration ref"
        assert mapping["source_root_ref"] in roots, "mapping must target a module source root"
    assert any(mapping["source_root_ref"] == api_root["source_root_ref"] for mapping in mappings), "API source root requires configuration mapping"
    profiles = require_mapping(identity.get("profiles"), "input_identity.profiles")
    assert isinstance(profiles.get("provided"), bool), "profiles.provided must be boolean"
    assert isinstance(profiles.get("active"), list) and all(nonempty_string(profile) for profile in profiles["active"]), "profiles.active must be a string list"

    declarations = case.get("declaration_evidence")
    assert isinstance(declarations, list) and declarations, "declaration evidence required"
    for declaration in declarations:
        kind = declaration.get("kind")
        require_fields(declaration.get("provenance"), "declaration.provenance", "kind", "ref")
        assert declaration["provenance"]["kind"] == "source", "declaration provenance must be source"
        if kind in {"constructor_parameter", "bean_factory_parameter"}:
            require_fields(declaration, "declaration", "consumer_ref", "requested_type")
        elif kind == "bean_factory_method_parameters":
            assert "consumer_ref" not in declaration and "requested_type" not in declaration, "alternate factory must use its nested syntax"
            factory = require_fields(declaration.get("factory_method"), "declaration.factory_method", "ref")
            parameters = factory.get("parameters")
            assert isinstance(parameters, list) and parameters, "factory method parameters required"
            for parameter in parameters:
                assert isinstance(parameter.get("index"), int) and parameter["index"] >= 0, "factory parameter index required"
                require_fields(parameter, "factory parameter", "requested_type")
        else:
            assert kind == "proxy_or_conditional_registration", "unknown declaration evidence kind"

    candidates = case.get("candidate_declarations")
    assert isinstance(candidates, list), "candidate declarations must be a list"
    for candidate in candidates:
        require_fields(candidate, "candidate", "ref", "provided_type")
        require_fields(candidate.get("provenance"), "candidate.provenance", "kind", "ref")
        assert candidate["provenance"]["kind"] == "configuration", "candidate provenance must be configuration"
    resolution = require_mapping(case.get("resolution"), "resolution")
    status = resolution.get("status")
    assert status in {"resolved", "ambiguous", "unsupported", "missing"}, "unknown resolution status"
    assert resolution.get("certainty") == "source_configuration", "source examples cannot claim runtime trust"
    selected = resolution.get("selected_declaration_ref")
    if status == "resolved":
        assert nonempty_string(selected), "resolved requires a selected declaration"
        assert selected in {candidate["ref"] for candidate in candidates}, "selected declaration must be a candidate"
    else:
        assert selected is None, "non-resolved input cannot select a declaration"
        require_fields(resolution.get("reason"), "resolution.reason", "code")
    assert case.get("runtime_evidence") == [], "source-only cases cannot fabricate runtime evidence"

    if case["id"] == "missing-profile":
        assert not profiles["provided"] and status == "missing", "missing profiles must remain missing"
    if case["id"] == "multiple-candidates":
        assert len(candidates) >= 2 and status == "ambiguous", "multiple candidates must remain ambiguous"


def rejected(label, mutation):
    try:
        validate_case(mutation)
    except AssertionError:
        print(f"negative probe rejected: {label}")
        return
    raise AssertionError(f"negative probe accepted: {label}")


def validate_contract(value):
    assert value["schema_version"] == "spring-injection-evidence-input/v1-draft"
    assert value["contract_boundary"] == "source-and-explicit-configuration-only"
    cases = {case["id"]: case for case in value["status_cases"]}
    assert set(cases) == {
        "constructor-qualified", "factory-parameter", "moved-module",
        "alternate-factory-shape", "missing-profile", "multiple-candidates",
        "unsupported-proxy-boundary",
    }
    for case in cases.values():
        validate_case(case)
    for equivalent, original in (("moved-module", "constructor-qualified"), ("alternate-factory-shape", "factory-parameter")):
        assert cases[equivalent]["semantic_equivalent_to"] == original
        assert cases[equivalent]["resolution"]["status"] == cases[original]["resolution"]["status"]
        assert cases[equivalent]["resolution"]["certainty"] == cases[original]["resolution"]["certainty"]
    assert cases["moved-module"]["input_identity"]["module"]["layout"]["kind"] == "nested-module"
    assert cases["constructor-qualified"]["input_identity"]["module"]["layout"]["kind"] == "single-source-root"
    assert cases["moved-module"]["input_identity"]["module"]["layout"].get("parent_module_ref")
    assert cases["alternate-factory-shape"]["declaration_evidence"][0]["kind"] == "bean_factory_method_parameters"
    assert cases["factory-parameter"]["declaration_evidence"][0]["kind"] == "bean_factory_parameter"
    return cases


def rejected_contract(label, mutation):
    try:
        validate_contract(mutation)
    except AssertionError:
        print(f"negative probe rejected: {label}")
        return
    raise AssertionError(f"negative probe accepted: {label}")


cases = validate_contract(contract)

missing_identity = copy.deepcopy(cases["constructor-qualified"])
del missing_identity["input_identity"]["build"]
rejected("missing build identity", missing_identity)

fabricated_missing = copy.deepcopy(cases["missing-profile"])
fabricated_missing["resolution"] = {"status": "resolved", "certainty": "source_configuration", "selected_declaration_ref": "decl:invented"}
rejected("fabricated success for missing profiles", fabricated_missing)

fabricated_ambiguous = copy.deepcopy(cases["multiple-candidates"])
fabricated_ambiguous["resolution"] = {"status": "resolved", "certainty": "source_configuration", "selected_declaration_ref": "decl:zeta-one"}
rejected("fabricated success for ambiguous candidates", fabricated_ambiguous)

invalid_factory_shape = copy.deepcopy(cases["alternate-factory-shape"])
invalid_factory_shape["declaration_evidence"][0]["factory_method"]["parameters"] = []
rejected("invalid alternate factory evidence shape", invalid_factory_shape)

prior_flat_factory_shape = copy.deepcopy(contract)
prior_cases = {case["id"]: case for case in prior_flat_factory_shape["status_cases"]}
prior_cases["alternate-factory-shape"]["declaration_evidence"] = copy.deepcopy(prior_cases["factory-parameter"]["declaration_evidence"])
rejected_contract("previous flat alternate factory shape", prior_flat_factory_shape)

prior_label_only_move = copy.deepcopy(contract)
prior_cases = {case["id"]: case for case in prior_label_only_move["status_cases"]}
prior_cases["moved-module"]["input_identity"]["module"]["layout"]["kind"] = "single-source-root"
prior_cases["moved-module"]["input_identity"]["module"]["layout"].pop("parent_module_ref")
rejected_contract("previous label-only moved module shape", prior_label_only_move)

print(f"contract cases accepted: {len(cases)}")
PY
```

검사기는 각 사례의 필수 식별자·출처·확실성·상태를 확인하고, `resolved` 이외의
사례에 `selected_declaration_ref`가 생기면 실패한다. 이동한 모듈은 실제 포함 관계와
소스 루트·설정 매핑을, 대체 팩터리는 중첩한 팩터리 메서드 매개변수 구조를 원 사례와
별도로 확인한다. 이는 이름만 바꾼 통과가 아니라 모듈 배치와 선언 형태가 달라도 계약
의미가 보존되는지를 확인하는 최소 반례다.

에이전트 소비자는 `input_identity`, 선언 근거, 상태·사유와 빈 `runtime_evidence`를
함께 받아 “실행 근거 없음”을 확인할 수 있다. 사람 화면은 이번 문서 범위에 없으므로
브라우저 탐색·가독성 평가는 수행하지 않았다. SRE·DevOps 관점에서도 빌드·모듈·프로필
출처를 보존하지만, 배포·Trace·보안·인프라 근거가 없음을 성공으로 바꾸지 않는다.

## 남은 범위

이 초안은 WALA 또는 Spring 모델을 구현하지 않고, 실제 빌드·앱 실행이나 원격 저장소를
사용하지 않는다. JDK 동적 프록시의 반대 방향, CGLIB, 조건부 등록, 다른 프로필 조합,
실제 빈 선택과 런타임 신뢰 근거의 수집·대조는 #134와 #82에서 별도 입력·정답표·비용
측정으로 계속 검증해야 한다.
