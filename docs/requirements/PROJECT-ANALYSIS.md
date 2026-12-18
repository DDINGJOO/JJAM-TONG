# 명시한 Java 프로젝트의 공통 분석 입력

서로 다른 Spring 프로젝트를 같은 분석 진입점으로 처리한다. 논리 모듈 이름과 실제 디렉터리 경로를 분리하고, 소스 분석과 빌드 근거 및 실행 기록의 연결을 각각 판정한다. [#118](https://github.com/DDINGJOO/JJAM-TONG/issues/118), [소스 배치 #119](https://github.com/DDINGJOO/JJAM-TONG/issues/119), [실행 검증 #121](https://github.com/DDINGJOO/JJAM-TONG/issues/121)에서 구현과 검증을 추적한다.

## 입력과 실행

`jjamtong.tools.project_analysis`는 호출자가 지정한 체크아웃과 소스 루트를 사용한다. 대상 저장소의 Gradle·Maven 스크립트는 실행하지 않는다. JDK 21과 기존 분석 의존성을 사용하며, 원격 저장소 접근이나 빌드 실행 권한을 이 입력에서 얻지 않는다.

```json
{
  "schema": "jjamtong.project-analysis.v1",
  "sourceRoot": "/absolute/path/to/checkout",
  "javaHome": "/absolute/path/to/jdk-21",
  "tenant": "local-team",
  "classpathJars": ["evidence/identity.jar", "shared/security-core.jar"],
  "modules": [{
    "id": "orders-http",
    "sourceRoots": ["services/order/app/src/main/java", "shared/generated/java"],
    "artifact": "output/orders.jar",
    "buildManifest": "evidence/orders-build.json",
    "includePackage": "example.orders"
  }]
}
```

`sourceRoots`는 체크아웃 기준 상대 경로다. `id`는 디렉터리 이름과 독립적인 논리 식별자이며, 여러 소스 루트를 한 모듈에 지정할 수 있다. `artifact`·`buildManifest`·`includePackage`를 모두 생략하면 소스만 수집한다. 일부만 입력하면 거부한다. 생성 소스를 지정하려면 해당 파일이 실제 입력에 있어야 한다.

선택한 `classpathJars`는 같은 체크아웃 기준의 명시적 일반 `.jar` 파일 목록이다. 비어 있거나 생략하면 기존처럼 의존성 classpath 없이 수집한다. 최대 8개, 각 32 MiB와 합계 64 MiB를 넘지 않아야 하며, 경로 이탈·심볼릭 링크·누락·중복은 수집 결과를 발행하기 전에 거부한다. 이 목록은 지정한 모든 `sourceRoots`에 공통으로 적용하는 제한된 입력일 뿐, 빌드의 전체 classpath를 추론하거나 자동 발견·다운로드·대상 빌드 실행을 하지 않는다. 모듈별로 호환되지 않는 의존성 집합은 별도 수집으로 나누며 지원 여부를 추측하지 않는다. 수집기는 각 JAR의 바이트와 SHA-256을 전후로 재확인하고, 결과에는 경로·타입 이름 대신 제한된 provenance만 기록한다.

```sh
python3 -m jjamtong.tools.project_analysis inspect --project /path/to/project.json

# 호출자가 별도로 빌드한 뒤 입력과 산출물의 대응을 기록한다.
python3 -m jjamtong.tools.project_analysis record-build \
  --project /path/to/project.json --module orders-http --build-id local-build-1

.local/storage-lab/venv/bin/python -m jjamtong.tools.project_analysis collect \
  --project /path/to/project.json --run-id local-analysis-1 \
  --output .local/project-analysis/local-analysis-1

.local/storage-lab/venv/bin/python -m jjamtong.tools.service_analysis \
  --workspace-pointer .local/project-analysis/local-analysis-1/workspace.json \
  --port 28749
```

빌드 기록의 상위 디렉터리는 호출자가 준비한다. 빌드 기록과 수집 출력은 기존 파일에 덮어쓰지 않는다. 여러 모듈에 산출물을 지정했다면 `collect`에 `--runtime-module`을 명시한다. 현재 실행 연결은 선택한 모듈 하나를 대상으로 하며, 나머지 모듈의 소스는 보존한다. 여러 서비스의 실행을 한 화면에서 동시에 결합하는 요구는 남아 있다.

`--publish-index`를 명시하면 기존 `JJAMTONG_EVIDENCE_DSN`으로 해당 분석 색인을 발행한다. 소스만 있는 입력으로는 색인을 발행할 수 없다. 빌드 기록은 호출자가 기록한 대응 정보이며, 신뢰할 수 있는 빌드 시스템의 서명이나 원격 빌드 증명은 아니다. 배포와 OpenTelemetry 계측·내보내기는 별도로 구성한다.

## 관측 가능한 판정

| 상태 | 호출자가 해석할 의미 |
| --- | --- |
| `INPUTS_VALIDATED` | 입력 형식을 확인했다. 분석·빌드·계측 실행을 뜻하지 않는다. |
| 수집 결과 `PUBLISHED` | 조회용 소스 분석 세대를 게시했다. 런타임 연결은 모듈 상태를 따로 읽는다. |
| 모듈 `BUILD_LINKED` | 소스·저장소·커밋·산출물·기존 빌드 기록과 분석 색인이 일치한다. 실제 요청이 관측됐다는 뜻은 아니다. |
| 모듈 `NOT_CONFIGURED` | 해당 모듈의 빌드·실행 연결 입력이 없다. |
| 모듈 `NOT_SELECTED` | 산출물을 지정했지만 이번 실행 연결 대상으로 선택하지 않았다. |
| 실패 기록 `FAILED` | 수집이나 근거 대조가 실패했다. 기존 성공한 세대를 새 입력의 성공으로 대체하지 않는다. |

실행 기록을 조회할 때는 API·클래스·메서드의 선택과 같은 빌드의 근거를 유지한다. 소스가 바뀌거나 다른 산출물·모듈·분석 참조가 섞이면 연결을 거부한다. HTTP 경로를 직접 관측한 Trace와 핸들러 실행 후보는 [실행 연결 계약](../experiments/API-TRACE-LINK.md)을 따른다.

## 범위와 검증

이 입력은 루트 모듈, 중첩 모듈, 논리 이름과 경로가 다른 모듈, 여러 소스 루트를 명시하는 경로를 제공한다. 빌드 도구의 동적 설정을 자동 평가하거나 임의 저장소를 자동 온보딩하는 기능은 계속 구현해야 한다. 원격 Git 변경 감지와 안전한 빌드 실행도 이 진입점 자체의 기능은 아니다. 기존 [지속 연결 실험](../experiments/CONTINUOUS-API-TRACE.md)의 대상별 실행 설정을 공통 지원의 증거로 확대하지 않는다.

Gradle 모듈 후보는 `settings.gradle(.kts)`의 `include`와 `projectDir`에서 발견한다. 실제 소스 루트는 각 빌드와 플러그인이 평가한 `sourceSets` 정보가 필요하다. 기존 [발견기](../../jjamtong/tools/build_inventory/README.md)는 정적 선언만 읽으며, 평가된 빌드 정보를 공통 입력으로 잇는 작업은 [#122](https://github.com/DDINGJOO/JJAM-TONG/issues/122)에 남긴다. [Gradle 프로젝트 구성](https://docs.gradle.org/current/userguide/multi_project_builds.html)과 [Java 플러그인의 소스 집합](https://docs.gradle.org/current/userguide/java_plugin.html)을 기준으로 후보와 실제 입력을 구분한다.

`SpringApplication.run()`의 직접 정적 호출은 [소스 후보 조회](../../jjamtong/tools/service_analysis/README.md#앱-실행-지점의-소스-후보)로 보존한다. [#129](https://github.com/DDINGJOO/JJAM-TONG/issues/129)의 v2 정책은 클래스 리터럴과 문자열 가변 인수, 또는 `Class<?>[]`와 `String[]`을 구분하며 타입·이름 결합이 불확실하면 성공으로 승격하지 않는다. 이것은 명시한 소스 범위의 J 전략이며 자동 모듈 발견이나 기동 확인을 뜻하지 않는다. 인스턴스·Builder·서블릿·Kotlin 등 남은 형태와 빌드 선언·평가된 입력·선택적 런타임 등록 정보의 [비교 계획](../experiments/CODE-ANALYSIS-COMPARISON.md#프로젝트-발견의-혼합-전략과-성과-비교)은 [#123](https://github.com/DDINGJOO/JJAM-TONG/issues/123)에서 계속 다룬다. 앱을 시작하는 지점과 API 요청 핸들러는 구분하며, 소스의 `run()` 호출만으로 기동·API 등록·실제 실행을 확정하지 않는다. 기존 Boot 산출물·Trace 연결 검증은 이 자동 발견 기능의 완료 근거가 아니다.

입력은 최대 128개 모듈, 모듈당 32개 및 전체 256개 소스 루트로 제한한다. 겹치는 루트와 경로 이탈·심볼릭 링크를 거부한다. 분석 시간·출력·소스 바이트의 상한도 적용하며, 상한 안의 입력이 모든 동적 호출을 해석한다는 뜻은 아니다.

직접 수집 launcher에도 [별도 예산](../../jjamtong/tools/service_analysis/README.md#직접-수집의-자원-예산)을 적용한다. 선택한 Java 파일 수·파일별/전체 바이트와 출력 크기를 제한하며, 실패할 때 기존 결과를 보존한다. 예산 설정이 바뀌면 비교 정책 해시도 달라진다. 파일을 검사하는 동안의 변경 경쟁과 운영체제 수준 격리는 별도 검증 범위다.

다음 검증은 실제 JVM 수집과 공통 소비 경로를 사용한다.

```sh
.local/storage-lab/venv/bin/python -m unittest \
  tests.test_project_analysis tests.test_boot_evidence_portability \
  jjamtong.tools.service_analysis.test_module_layout jjamtong.tools.service_analysis.test_runtime -v
```

이름 변경만으로 이식성을 통과시키지 않는다. 루트·중첩·복수 루트의 구조 차이, 여러 모듈의 같은 이름 선언, 소스·산출물 불일치, 입력 누락과 실패를 확인한다. 독립 검토자는 실제 변경과 테스트에서 공통 규칙을 확인한다. 한 대상의 성공이나 미지원 항목의 문서화만으로 요청한 지원을 완료 처리하지 않는다.
