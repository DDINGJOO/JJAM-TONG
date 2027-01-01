# OpenTelemetry API context adapter (experimental)

This small Java 17 library reads a caller-supplied [OpenTelemetry Java API](https://opentelemetry.io/docs/languages/java/api/) `Span` (for example, `Span.current()`) and combines only its valid propagation identifiers with explicit JJAM-TONG identities. The adapter does not implicitly capture the current thread's context. It was tested against the cached `opentelemetry-api` and `opentelemetry-context` **1.66.0** artifacts; this is a reproducible baseline, not a claim about the latest OpenTelemetry release.

It is the API-only baseline for [issue #93](https://github.com/DDINGJOO/JJAM-TONG/issues/93). It depends on the existing `evidence-contract` JAR for `AnalysisIdentity`, `BuildIdentity`, and `EvidenceLinker`.

## Contract

`OtelContextAdapter.capture` accepts an explicit `Span`, selected `AnalysisIdentity`, runtime `BuildIdentity`, and separate expected/runtime telemetry configuration SHA-256 values. The analyzer configuration in `AnalysisIdentity` is independent of the telemetry configuration; one is never used as a fallback for the other. Its immutable `ContextCapture` copies only valid `traceId`, `spanId`, `remote`, `sampled`, and `recording` flags plus those explicit identities.

`CONTEXT_AVAILABLE` means a valid supplied propagation context and matching selected/runtime build and configuration identities. It does **not** mean a method ran, that a span was recorded or exported, or that a trace is complete. A valid non-recording or `sampled=false` context remains context evidence. Invalid/no-op context and missing identities are `UNRESOLVED`; mismatched build or configuration identities are `MISMATCH` and do not cross-link to the selected analysis.

The adapter never creates spans, initializes an SDK, exports data, reads baggage or `TraceState`, infers method names from span names, or fabricates parents or links. The API does not expose a span's recorded parent or links, so those are not represented here. See the [OpenTelemetry trace API specification](https://opentelemetry.io/docs/specs/otel/trace/api/) for the distinction between span context, recording, and propagation.

## Build and test

No Maven, Gradle, network fetch, SDK, or exporter is needed. Build the reused contract first, then supply the API/context JAR paths explicitly, plus their cached API runtime dependency:

```sh
python3 jjamtong/sdk/java/evidence-contract/build.py --java-home "$JDK17_HOME"
python3 jjamtong/sdk/java/otel-context/build.py \
  --java-home "$JDK17_HOME" --java21-home "$JDK21_HOME" \
  --evidence-contract jjamtong/sdk/java/evidence-contract/build/evidence-contract.jar \
  --otel-api /path/to/opentelemetry-api-1.66.0.jar \
  --otel-context /path/to/opentelemetry-context-1.66.0.jar \
  --otel-common /path/to/opentelemetry-common-1.66.0.jar
```

The main library and standard tests compile with `--release 17 -Xlint:all -Werror`. The separate virtual-thread test compiles and runs on JDK 21 with `--release 21`; it proves explicit `Context.taskWrapping` propagation and that an unwrapped virtual worker does not inherit the context. `build/verification.json` records the commands' JDK details and JAR hashes.

## 오프라인 클래스 경로 설치

기존 OpenTelemetry 앱에 어댑터를 도입할 때 별도로 승인받은 릴리스와 SHA-256 지문을 사용한다. [버전 근거 계약](../evidence-contract/README.md)과 어댑터를 로컬 JDK 21로 위와 같이 빌드하려면 두 명령의 `--java-home`에도 `$JDK21_HOME`을 지정한다. 어댑터 빌드의 `--release-id`로 승인에 사용할 릴리스 ID를 JAR의 `Implementation-Version`에 기록한다. `--output-dir`로 어댑터 빌드 출력 위치를 선택할 수 있다.

읽기를 허용한 폴더에 설치할 JAR과 `selected.json`을 둔다. 아래 역할 이름과 JSON 필드는 고정이고, `path`는 그 폴더를 기준으로 실제 파일 위치를 지정한다. 첫 역할은 JJAM-TONG 어댑터이며 `otel-context-api`는 OpenTelemetry의 `opentelemetry-context` JAR이다.

```json
{
  "otel-context": {"releaseId": "adapter/local-21", "path": "sdk/adapter.jar"},
  "evidence-contract": {"releaseId": "contract/v2", "path": "sdk/contract.jar"},
  "otel-api": {"releaseId": "1.66.0", "path": "opentelemetry/api.jar"},
  "otel-context-api": {"releaseId": "1.66.0", "path": "opentelemetry/context.jar"},
  "otel-common": {"releaseId": "1.66.0", "path": "opentelemetry/common.jar"}
}
```

같은 읽기 범위에 별도로 받은 `approved.json`을 둔다. 다섯 역할에 각각 `releaseId`와 `sha256`만 둔다. 예를 들어 `otel-context`에는 `{"releaseId": "adapter/local-21", "sha256": "<별도로 승인받은 64자리 16진수>"}` 형식으로 값을 넣는다. 승인 이후의 설치 입력에서 지문을 새로 계산해 승인값을 대신하면 대조의 근거가 사라진다. 대문자 16진수도 읽고 결과 지문은 소문자로 표시한다. [승인 지문 대조 계약 #345](https://github.com/DDINGJOO/JJAM-TONG/issues/345)

`JJAMTONG`은 이 저장소의 절대 경로이고, `INBOX`는 읽기를 허용한 폴더의 절대 경로다. `PROJECT`는 쓰기를 허용한 앱 프로젝트 또는 독립 모듈의 루트다. `--destination-parent .`으로 그 루트에 쓰기를 승인한다. `--install-name`에는 루트 바로 아래에 만들 새 이름 하나를 지정한다. 아래 명령은 `jjamtong-otel`을 만들고 설치 경로를 `PROJECT` 기준으로 표시한다.

설치 명령은 Linux와 macOS에서 실행한다. Linux에서 한글 경로를 사용하려면 C.UTF-8 로캘이 필요하다. 도구는 자바 도구를 실행하는 자식 프로세스에만 이 로캘을 지정한다. 실행 계정에는 프로젝트 루트의 쓰기와 탐색 권한이 필요하다. Linux에서는 `renameat2`의 `RENAME_NOREPLACE`를, macOS에서는 `renameatx_np`의 `RENAME_EXCL`을 사용한다. 이 연산을 지원하는 운영체제와 파일 시스템에서만 설치를 공개한다.

```sh
SDK="$JJAMTONG/jjamtong/sdk/java/otel-context"
python3 -B "$SDK/install_classpath.py" \
  --java-home "$JDK21_HOME" --input-root "$INBOX" \
  --selection selected.json --approval approved.json \
  --project-root "$PROJECT" --destination-parent . --install-name jjamtong-otel
```

`INSTALLED`에는 프로젝트 기준 클래스 경로와 각 역할의 설치 경로 및 승인 지문이 표시된다. 설치 디렉터리의 `classpath.txt`에도 JAR 다섯 개의 명시적 클래스 경로를 기록한다. 경로가 `@`로 시작하면 `javac`가 인수 파일로 해석하지 않도록 클래스 경로 앞에 `./`를 붙인다. 실패하면 종료 상태 `1`과 사유를 반환한다. 승인이나 입력이 누락되면 `UNKNOWN`, 릴리스나 지문이 다르면 `MISMATCH`, JDK나 JAR이 지원 범위를 벗어나면 `UNSUPPORTED`, 권한 거절이나 범위 이탈이면 `RESTRICTED`, 쓰기가 중단되면 `PARTIAL`이다. 입력 형식 오류는 `INVALID`다. 실패 결과에는 입력의 절대 경로나 불일치한 파일의 지문을 표시하지 않는다.

### 앱에서 확인

설치가 끝나면 프로젝트 루트에서 아래 명령을 실행한다. 예제 실행기는 별도 승인 목록을 읽고 설치된 클래스 경로와 JAR 지문을 대조한다. 승인 목록이 없으면 `UNKNOWN`, 읽기 권한이 없으면 `RESTRICTED`를 표시하고 종료 상태 `1`을 반환한다. 설치와 예제 실행에서 승인된 어댑터 릴리스와 JAR에 기록된 릴리스가 다르면 `MISMATCH`와 `adapter-release-mismatch`를 반환한다. 대조에 성공하면 검증한 바이트를 비공개 임시 폴더에 복사한다. [소비 코드](../../../../experiments/otel_classpath_install/Consumer.java)를 컴파일하고 실행할 때 모두 이 사본을 사용한다.

```sh
(
  cd "$PROJECT" || exit
  python3 -B "$JJAMTONG/jjamtong/sdk/java/otel-context/install_classpath.py" run-example \
    --java-home "$JDK21_HOME" --input-root "$INBOX" \
    --approval approved.json --install-dir jjamtong-otel
)
```

결과의 `contextStatus=CONTEXT_AVAILABLE`은 합성 전파 문맥을 앱 안에서 읽었다는 뜻이다. `adapterRelease`는 실제 클래스를 정의한 어댑터 JAR의 릴리스다. 역할별 `path`는 사본의 바이트를 읽은 설치 파일의 프로젝트 기준 상대 경로이고, `sha256`은 클래스 로더가 대조한 사본의 지문이다. 예제 실행기는 검증한 결과를 UTF-8로 출력한다. 컴파일과 실행 모두 명시한 JAR 다섯 개만 클래스 경로에 포함한다. 예제의 격리된 클래스 로더는 사본의 지문을 다시 확인한 뒤 클래스를 정의한다. 일반 앱의 전체 로딩, 요청 수집 또는 자바 가상 머신(JVM) 세션 결속은 별도 검증 범위다.

앱을 직접 컴파일할 때는 프로젝트 루트에서 `CP=$(cat jjamtong-otel/classpath.txt)`로 클래스 경로를 읽어 `javac -cp "$CP"`에 전달한다. 컴파일한 앱 클래스를 `classes`에 두었다면 실행할 때는 `java -cp "classes:$CP"` 뒤에 앱의 메인 클래스를 지정한다. 소비 소스가 하위 모듈에 있어도 명령을 실행하는 기준은 설치 때 지정한 프로젝트 루트다.

설치기는 승인한 바이트로 JAR 구조와 JDK 21의 클래스 정의 및 선언에 필요한 타입을 확인한다. 이 과정에서 어댑터나 OpenTelemetry의 코드를 초기화하거나 실행하지 않는다. 기존 Gradle 설정과 플러그인은 평가하지 않는다. 지원 범위는 Java의 일반 클래스 경로와 OpenTelemetry API·Context·Common 1.66.0이다. JAR 하나의 파일 크기가 16 MiB를 넘거나 압축을 푼 전체 크기가 64 MiB를 넘으면 `UNSUPPORTED`를 반환한다. 읽다가 파일이 바뀌거나 입출력이 중단되면 `PARTIAL`을 반환한다. 외부 클래스 경로를 선언하는 매니페스트, 다중 릴리스 JAR, 서명 JAR 및 중첩 라이브러리를 가진 실행 JAR은 거절한다. 설치 때 동적 호출 대상의 실행이나 임의 앱의 호환성까지 검증하지 않는다.

입력과 설치 경로는 심볼릭 링크 없이 지정한다. 상대 경로에는 줄바꿈 문자와 유니코드 줄·문단 구분자를 사용할 수 없다. 경로를 따라갈 때 디렉터리 목록 읽기 없이 탐색 권한을 사용한다. `java`와 `javac`의 버전은 지정한 JDK 디렉터리에서 확인한다. 승인 목록과 선택한 JAR 파일에는 읽기 권한이 필요하다. 실행 계정이 소유하고 그 계정에서 실행하는 프로그램을 신뢰할 수 있는 프로젝트 루트를 사용한다. 그룹이나 다른 계정에 쓰기 권한을 주면 설치를 거절한다. macOS에서는 확장 접근 제어 목록(ACL)이 있는 출력 폴더도 거절한다.

쓰기 승인은 처음 연 프로젝트 루트 디렉터리에 적용된다. 설치기는 그 안에 만든 비공개 임시 폴더를 검증하고, 루트 바로 아래의 새 이름에 한꺼번에 공개한다. 기존 하위 폴더는 경로 확인과 이름 변경 사이에 프로젝트 밖으로 이동할 수 있다. 이 폴더를 설치 상위 경로로 지정하면 어떤 파일도 쓰기 전에 `UNSUPPORTED`와 `output-scope-unprotected`를 반환한다. 게시 직전 경로 확인에서 루트의 이동이나 교체를 발견하면 `RESTRICTED`와 `output-directory-changed`를 반환한다. 운영체제나 파일 시스템이 덮어쓰기를 방지하는 이름 변경을 제공하지 않으면 `UNSUPPORTED`와 `output-filesystem`을 반환한다.

게시 후 원래 경로에서 설치를 다시 확인할 수 없으면 `PARTIAL`과 `output-unconfirmed`를 반환하며, 처음 연 프로젝트 루트에 설치가 남을 수 있다. 설치가 중단되거나 실패하면 루트에 `.otel-install-`로 시작하는 비공개 임시 폴더가 남을 수 있다. `INSTALLED`를 받은 경우에만 출력된 클래스 경로를 사용한다.

통합 시험은 쓰기 가능한 임시 위치에 입력과 앱을 만든다. 로컬 `JDK21_HOME`, `JDK17_HOME`, `OTEL_API`, `OTEL_CONTEXT`, `OTEL_COMMON`을 지정한 뒤 저장소 루트에서 `python3 -B -m unittest discover -s tests -p test_otel_classpath_install.py`를 실행한다.

## 배치 작업 한 곳의 결과 읽기

배치 작업이 끝났는지, 얼마나 걸렸는지 앱 안에서 확인하려면 작업 호출 한 곳을 `observeOperation`으로 감싼다. 결과는 앱이 넘긴 `LocalScope` 인스턴스의 메모리에서 읽을 수 있다. 작업은 호출한 스레드에서 한 번 실행되며, 반환값이나 작업에서 던진 예외 객체는 그대로 호출자에게 돌아간다. [이슈 #340](https://github.com/DDINGJOO/JJAM-TONG/issues/340)

### 작업을 감싸고 첫 결과 확인하기

계약 JAR과 어댑터 JAR, OpenTelemetry API·Context·Common 1.66.0 JAR을 클래스 경로 `CP`에 넣는다. 위 절차로 설치했다면 앱 프로젝트 루트에서 `CP=$(cat jjamtong-otel/classpath.txt)`를 실행하면 된다. 아래 코드를 `FirstJob.java`로 저장한다.

```java
import io.jjamtong.otelcontext.OperationObservation.LocalScope;
import io.jjamtong.otelcontext.OperationObservation.TelemetryConfiguration;
import io.jjamtong.otelcontext.OtelContextAdapter;
import io.jjamtong.otelcontext.OtelContextAdapter.Completion;
import io.jjamtong.otelcontext.OtelContextAdapter.OperationInput;
import java.util.Optional;
import java.util.Set;

public class FirstJob {
    public static void main(String[] args) {
        var scope = new LocalScope(Set.of("nightly-report"), 8);
        var input = new OperationInput("nightly-report", Optional.empty(), Optional.empty(),
                new TelemetryConfiguration(Optional.empty(), Optional.empty()),
                Optional.empty(), Completion.SYNCHRONOUS);
        OtelContextAdapter.observeOperation(input, Optional.of(scope), FirstJob::runBatch);
        var result = scope.observations().get(0);
        System.out.printf("%s %s %d ns analysis=%s%n", result.operationId(),
                result.outcome(), result.elapsedNanos().orElseThrow(), result.analysisLink().status());
    }

    private static int runBatch() {
        return 12;
    }
}
```

```sh
"$JDK17_HOME/bin/javac" -cp "$CP" FirstJob.java
"$JDK17_HOME/bin/java" -cp ".:$CP" FirstJob
```

JDK 17.0.19에서 예제를 실행해 아래 한 줄을 얻었다. `20834 ns`는 그 실행에서 잰 경과 시간이다. 빌드와 계측 설정을 넘기지 않아 분석본 연결은 `UNKNOWN`(미확인)으로 남았다. JDK 21.0.11에서도 `COMPLETED`와 `analysis=UNKNOWN`을 확인했다.

```text
nightly-report COMPLETED 20834 ns analysis=UNKNOWN
```

### 선택한 분석본과 실행 근거 대조하기

분석본을 확인하려면 `OperationInput`에 선택한 분석본의 식별 정보(`AnalysisIdentity`)와 작업 클래스를 로드한 JAR의 `EvidenceLinker.startup` 결과를 넣는다. 계측 설정에는 선택한 설정과 앱이 실제로 적용한 설정의 SHA-256 지문을 각각 넘긴다. 빌드 확인에 성공하면 `APPROVED_MANIFEST`는 빌드 식별 정보의 출처, `ENTRY_CLASS_JAR`는 확인한 JAR 지문의 출처다. 설정 출처인 `SELECTED_CONFIGURATION`과 `APPLICATION_CONFIGURATION`은 앱이 넘긴 두 지문의 역할을 가리킨다. 설정 확인 상태는 두 지문을 대조한 결과다. [시작 시 JAR 확인 절차](../../../../docs/contracts/LOCAL-JAVA-STARTUP-BUILD.md)

| 앱에서 읽는 값 | 의미 |
| --- | --- |
| `COMPLETED`, `FAILED` | 호출이 반환했거나 예외를 던졌다. `elapsedNanos`는 작업 호출 전후로 잰 나노초다. |
| `PARTIAL` | 호출이 시작되었고 종료는 아직 확인되지 않았다. 종료를 확인하면 같은 항목을 갱신한다. 그전에는 경과 시간이 비어 있다. |
| `UNSUPPORTED` | 비동기 완료는 이 범위에서 추적하지 않는다. `Future`, `CompletionStage`, `Flow.Publisher`는 그대로 반환한다. 그 밖의 비동기 형식은 앱이 `ASYNCHRONOUS`를 지정한다. |
| 분석본 연결 `MATCH`, `MISMATCH`, `UNKNOWN` | 확인한 빌드와 계측 설정이 모두 일치하면 `MATCH`와 선택한 분석 색인의 지문을 읽을 수 있다. 차이가 확인되면 `MISMATCH`와 차이 항목이 남는다. 차이가 확인되지 않았고 필수 정보가 빠졌거나 읽을 수 없으면 `UNKNOWN`이다. |
| 문맥 `PROPAGATION_ONLY` | 앱이 전달한 기록 기능 없는 OpenTelemetry 문맥에서 전파 식별자와 플래그를 읽었다. 작업 결과는 감싼 호출에서 별도로 확인한다. |

필요하면 문맥에 `Optional.of(Span::current)`를 전달한다. OpenTelemetry의 문맥 저장소 초기화나 문맥 읽기에서 오류가 나면 문맥 상태에 `READ_FAILED`를 남기고 작업을 한 번 실행한다. 가상 머신 오류(`VirtualMachineError`)와 스레드 종료 신호(`ThreadDeath`)는 호출자에게 그대로 전파한다. 작업을 시작한 뒤 이런 오류가 발생하면 관측은 `PARTIAL`로 남는다.

결과를 받으려면 작업 이름이 허용 목록에 있고 여유가 있는 `LocalScope`를 넘긴다. 범위를 넘기지 않았거나 새 관측이 거절되면 작업 호출만 이루어진다. 예제의 콘솔 출력은 앱의 `printf`에서 나온다. 어댑터가 관측을 전달하는 곳은 `LocalScope`의 메모리뿐이다. 관측 결과에 작업의 인수, 반환값, 예외 본문, 원본 경로는 담기지 않는다. 작업 ID에는 앱이 정한 짧은 고정 이름을 쓴다.

### 실제 실행에서 완료·실패와 불일치 재현하기

`JDK17_HOME`, `JDK21_HOME`에 로컬 JDK 경로를 지정하고 `OTEL_API`, `OTEL_CONTEXT`, `OTEL_COMMON`에 OpenTelemetry 1.66.0 JAR의 경로를 넣는다. 저장소 루트에서 아래 명령을 실행하면 임시 디렉터리에 단일 JAR 앱(`weekly-export`)과 작업 코드가 별도 JAR인 앱(`reorder-stock`)을 만든다. 두 JDK에서 같은 제품 JAR을 사용하며, 소비자 앱은 빌드 캐시 없이 컴파일하고 실행한다. [재현 시험](../../../../tests/test_sdk_local_operation.py)

```sh
JJAMTONG_REQUIRE_LOCAL_OPERATION=1 python3 -B -m unittest -v tests.test_sdk_local_operation
```

아래는 JDK 17.0.19에서 `weekly-export`를 실행해 얻은 출력이다. 시나리오마다 한 번 반환하는 작업과 한 번 예외를 던지는 작업을 호출했다. 경과 시간은 실행마다 달라진다.

```text
JDK 17 weekly-export matched
  COMPLETED 2626708 ns
  FAILED 3791 ns
  build=MATCH identity=APPROVED_MANIFEST digest=ENTRY_CLASS_JAR
  config=MATCH selected=SELECTED_CONFIGURATION runtime=APPLICATION_CONFIGURATION
  analysis=MATCH context=PROPAGATION_ONLY
JDK 17 weekly-export wrong-build
  COMPLETED 2596666 ns
  FAILED 4209 ns
  build=MATCH identity=APPROVED_MANIFEST digest=ENTRY_CLASS_JAR
  config=MATCH selected=SELECTED_CONFIGURATION runtime=APPLICATION_CONFIGURATION
  analysis=MISMATCH context=PROPAGATION_ONLY
JDK 17 weekly-export wrong-config
  COMPLETED 2592625 ns
  FAILED 4083 ns
  build=MATCH identity=APPROVED_MANIFEST digest=ENTRY_CLASS_JAR
  config=MISMATCH selected=SELECTED_CONFIGURATION runtime=APPLICATION_CONFIGURATION
  analysis=MISMATCH context=NOT_SUPPLIED
```

`wrong-build`에서는 버전명이 같은 교체 JAR의 지문을 시작 시 확인했으므로 `build=MATCH`가 나왔다. 선택한 분석본은 원래 JAR에 해당해 `analysis=MISMATCH`였다. `wrong-config`에서는 같은 JAR에서 앱이 전파 문맥을 끄는 설정을 적용해 `config=MISMATCH`와 `context=NOT_SUPPLIED`가 함께 나왔다. 두 실행 모두 앱에서 `COMPLETED`와 `FAILED`를 읽을 수 있었다.

`context-init-return`과 `context-init-throw`는 각각 새 JVM에서 `Span::current`를 처음 호출할 때 문맥 저장소 초기화가 실패하는 경우를 시험한다. 두 경우 모두 `context=READ_FAILED`를 읽고 각각 `COMPLETED`와 `FAILED`를 확인한다.

## Not implemented

This module does not implement a Reactor bridge, Kafka propagation, recorded parent/link retrieval, automatic method instrumentation, OTLP ingestion, persistent storage, or a UI.
