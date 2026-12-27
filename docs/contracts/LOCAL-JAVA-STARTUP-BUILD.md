# Java 앱을 시작할 때 승인 빌드 확인하기

[#385](https://github.com/DDINGJOO/JJAM-TONG/issues/385)의 대상은 Java 개발 도구 모음(SDK)을 연결한 앱이다. 앱 소유자가 진입 클래스를 담은 로컬 JAR 파일 한 개를 고정하고 기동 코드에서 직접 확인을 요청한다.

## 입력 준비

1. 앱을 빌드하고 `python3 -B -m jjamtong.tools.project_analysis record-build`로 최종 JAR의 빌드 명세를 만든다. 명세는 JAR 밖에 둔다.
2. 별도로 승인한 명세의 저장소, 리비전, 빌드, 모듈, 산출물 SHA-256 지문을 순서대로 `BuildIdentity`에 넣는다. 앱 소유자는 허용한 절대 경로와 바이트 상한을 정하고 현재 읽기 결정을 전달한다. 앱을 로드하기 전부터 검사가 끝날 때까지 파일과 상위 디렉터리를 변경하지 않는다.
3. 앱이 사용하는 표준 시스템 클래스 로더로 불러온 진입 클래스를 넘긴다. 아래 예의 `approved`는 승인 명세의 `Optional<BuildIdentity>`다. 명세가 없으면 `Optional.empty()`를 쓴다.

```java
RuntimeBuildEvidence check = EvidenceLinker.startup(
    Main.class, approvedJar, approved, readAllowed, maxBytes);
System.out.println(check.status() + " " + check.reason());
if (check.status() == RuntimeBuildEvidence.Status.MATCH) {
    var input = new OtelContextAdapter.CaptureInput(
        span, selectedAnalysis, check.runtime(), selectedConfig, runtimeConfig);
    System.out.println(OtelContextAdapter.capture(input).status());
}
```

## 기동 화면에서 확인할 내용

| 상태 | 의미와 조치 |
| --- | --- |
| `MATCH` | 진입 클래스의 코드 출처와 승인 경로가 같고 읽은 파일의 지문도 명세와 일치한다. 이때만 실행 빌드 정보가 있다. |
| `MISMATCH` | 로드한 위치가 다르거나 승인 위치의 파일 지문이 다르다. 명세와 실행 경로를 다시 대조한다. |
| `UNKNOWN` | 승인 명세나 지정 경로 또는 코드 출처가 없다. |
| `RESTRICTED` | 현재 읽기가 허용되지 않거나 경로에 심볼릭 링크가 있다. |
| `UNSUPPORTED` | 디렉터리에서 읽은 클래스, 사용자 정의 로더, 중첩 JAR 출처 등 지원 범위 밖이다. |
| `PARTIAL` | 지정한 바이트 상한을 넘겼거나 파일을 열 수 없거나 읽기가 중단되거나 파일 변경이 감지됐다. |

`identitySource()`가 가리키는 저장소·리비전·빌드·모듈은 승인 명세에서 받았다. `digestSource()`가 가리키는 지문은 진입 클래스의 코드 출처와 대조한 파일에서 기동 시 계산했다. 애플리케이션은 상태와 사유만 기록하고 명세 본문과 경로는 로그에 넣지 않는다.

OpenTelemetry 어댑터가 `CONTEXT_AVAILABLE`을 반환하려면 유효한 추적 구간, 선택한 분석의 대상 빌드와 같은 실행 빌드, 일치하는 계측 설정이 필요하다. [실행 시험](../../tests/test_sdk_startup_build.py)은 JDK 21에서 두 배치의 앱을 빌드하고 기동 결과를 확인한다.

이 검사는 기동 당시 파일에 한정된다. JVM이 이미 읽은 클래스 바이트, 변환된 코드, 원격 빌드의 진위와 개별 요청의 실행을 증명하지 않는다. 실행 세션 연결은 [#338](https://github.com/DDINGJOO/JJAM-TONG/issues/338)에서 다룬다.

## 로컬 재현

저장소 루트에서 `JDK21_HOME`은 JDK 21 설치 디렉터리로, `OTEL_API`, `OTEL_CONTEXT`, `OTEL_COMMON`은 각각 기존 OpenTelemetry 1.66.0의 해당 JAR 경로로 지정한다. Git과 위 입력을 준비한 뒤 `python3 -B -m unittest -v tests.test_sdk_startup_build`를 실행한다. 입력이 없으면 시험을 건너뛴다. 생성한 앱과 Git 저장소는 실험 디렉터리에서 시험이 끝날 때 정리한다.
