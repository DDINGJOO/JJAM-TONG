# 로컬 서비스 소스 탐색

외부 Java 프로젝트를 기동하지 않고 API 경로와 메서드별 정적 호출 후보를 읽는다. [#83](https://github.com/DDINGJOO/JJAM-TONG/issues/83)의 로컬 화면이며, 소스 선언을 실제 빌드·배포·요청 실행의 증거와 구분한다.

## 실행

루트·중첩·복수 소스 루트를 명시하고 선택한 빌드 근거까지 연결하려면 [공통 프로젝트 입력](../../../docs/requirements/PROJECT-ANALYSIS.md)을 사용한다. 아래 `collect` 명령은 소스 수집을 직접 실행하는 경로다.

기존 [Java 분석 도구](../../analyzers/java/README.md)의 캐시된 JavaParser 의존성과 JDK 21을 사용한다. 조회 서버는 기존 [근거 화면](../evidence_web/README.md)의 Python 환경을 재사용한다. 대상 앱이나 Gradle을 실행하지 않는다.

```sh
python3 -m jjamtong.tools.service_analysis.collect \
  --source /path/to/project \
  --output .local/service-page/private/snapshot.json \
  --java-home /path/to/jdk-21 \
  --label local-service

.local/storage-lab/venv/bin/python -m jjamtong.tools.service_analysis \
  --snapshot .local/service-page/private/snapshot.json \
  --port 28742
```

기본 입력은 소스 AST와 JDK reflection뿐이다. 합성 비교에서만 정확히 지정한 의존성 JAR을 추가할 수 있으며, 자동 탐색·빌드·다운로드는 하지 않는다.

```sh
python3 -m jjamtong.tools.service_analysis.collect \
  --source /path/to/synthetic-project \
  --output .local/service-page/private/with-dependency.json \
  --java-home /path/to/jdk-21 \
  --classpath-jar /exact/synthetic-dependency.jar
```

`--classpath-jar`는 최대 8개, JAR 하나당 32 MiB와 전체 64 MiB로 제한한다. 일반 파일이 아니거나 누락·중복·크기 초과인 입력은 거부한다. 수집 전후에 바이트 수와 SHA-256을 다시 확인하므로 변경된 JAR은 원자 발행 전에 거부한다. 결과에는 경로나 타입 이름 대신 `explicit-jar`·바이트 수·SHA-256만 provenance로 남긴다. 이는 해당 JAR이 대상 소스·빌드·배포와 일치한다는 증거가 아니다.

`http://127.0.0.1:28742/service-analysis`에서 읽는다. 기존 서버와 데이터를 바꾸지 않는다. `--snapshot`으로 실행한 서버는 시작할 때 분석본 하나를 메모리에 올린다. 이 모드에서 다른 분석본을 열려면 수집한 뒤 서버를 다시 실행한다. 재시작 없이 교체하는 `--workspace-pointer` 모드는 마지막 절을 따른다. 이 경로의 저장 형태는 로컬 JSON이며 기존 PostgreSQL의 빌드 근거를 대체하지 않는다.

실제 프로젝트의 입력·결과·캡처는 Git에서 제외한 `.local/`에 보존한다. 기본 모드는 `src/main/java`를 탐색하고 `--module-layout`은 명시한 소스 루트만 선택한다. 설정·비밀번호·요청 인수·반환 본문은 수집하지 않는다.

### 직접 수집의 자원 예산

[#128](https://github.com/DDINGJOO/JJAM-TONG/issues/128)은 직접 수집에도 아래 기본 상한을 적용한다. 값은 양의 정수이며, 바이트 수가 상한과 같으면 허용한다. 선택한 Java 파일만 세며 다른 소스 루트와 제외 디렉터리는 합산하지 않는다.

| 옵션 | 기본 상한 |
| --- | ---: |
| `--max-source-files` | 20,000개 |
| `--max-source-file-bytes` | 파일당 10 MiB |
| `--max-source-bytes` | 전체 128 MiB |
| `--max-output-bytes` | 직렬화한 결과 64 MiB |

입력 초과는 컴파일러와 분석 JVM을 실행하기 전에 거절한다. Java는 UTF-8 결과를 쓰는 중 바이트 상한을 적용하고, launcher도 JSON을 읽기 전과 메타데이터를 추가한 뒤에 검사한다. 실패·시간 초과·수집 중 입력 변경은 기존 결과를 교체하지 않으며 임시 파일을 정리한다. 예산 설정은 출처 정보와 비교 정책 해시에 포함하므로 다른 예산의 분석을 같은 정책으로 간주하지 않는다.

[#130](https://github.com/DDINGJOO/JJAM-TONG/issues/130)의 제한된 증분은 사전 검사 뒤 선택한 Java 바이트를 전용 staging 디렉터리에 복사하고, 분석기는 그 복사본만 읽게 한다. 발행한 `provenance.inputCapture`에는 상대 경로와 캡처한 바이트의 SHA-256을 묶은 manifest(입력 목록)의 해시, 항목 수와 전체 바이트가 남는다. 따라서 수집 도중 원본 파일이 바뀌어도 그 실행의 분석 입력은 바뀌지 않으며, 같은 크기의 다른 바이트는 다른 manifest로 구분한다. 이것은 원본 저장소의 Git revision·신뢰성이나 실행 환경의 격리를 증명하지 않는다.

이 캡처는 운영체제 격리나 전체 입력 동결이 아니다. 탐색·캡처 전에 생기는 경쟁, AST를 메모리에 보관하는 비용, 프로세스의 RSS·CPU·임시 디스크·동시 실행 예산, timeout/kill/restart 경합은 계속 #130의 미완료 검증 범위다. `-Xmx2g`는 JVM 힙 설정이며 프로세스 전체 메모리의 상한이 아니다. 공통 프로젝트 입력의 기존 모듈 수·소스 루트 제한과 이 직접 수집의 예산도 구분한다.

[#140](https://github.com/DDINGJOO/JJAM-TONG/issues/140)은 이 복사 과정에서 비어 있는 선택 소스 루트가 사라지는 회귀를 수정한다. 검증한 루트의 상대 디렉터리 구조를 보존하므로, 같은 모듈의 다른 루트에 Java 소스가 있으면 빈 선택 루트를 함께 둘 수 있다. 모듈 전체에 소스가 없으면 기존 `module-source-unavailable` 판정을 유지한다.

## 변경된 코드에서 관련 API 찾기

같은 저장소를 같은 수집 정책으로 분석한 두 스냅샷을 비교한다. `--baseline`에 이전 스냅샷을 지정하면 API의 추가·수정·삭제와 하위 메서드 변경의 정적 영향 후보를 함께 조회한다.

```sh
.local/storage-lab/venv/bin/python -m jjamtong.tools.service_analysis \
  --snapshot .local/service-page/current.json \
  --baseline .local/service-page/baseline.json \
  --port 28743
```

`/service-analysis`의 `변경 영향` 필터에서 `변경·영향 API`를 선택한다. API를 누르면 선택한 버전의 호출 후보와 변경 영향 근거를 확인한다. 삭제된 API는 이전 스냅샷에서 조회한다. 같은 Git revision이라도 작업 중인 소스가 다를 수 있으므로 소스 해시를 함께 확인한다.

에이전트는 `GET /api/service/comparison`으로 비교 상태를 확인하고, `GET /api/service/endpoints?impact=changed`로 후보 목록을 읽는다. 각 항목의 `snapshotVersion`과 근거의 `snapshotVersion`을 유지해 `/api/service/method`와 `/api/service/graph`의 `version`에 전달한다. `current`는 현재 스냅샷, `baseline`은 이전 스냅샷이다. `impactEvidence.methodIds`는 해당 버전에서 API 진입 메서드부터 변경 선언까지 이어지는 호출 후보 경로다.

메서드의 정규화된 선언을 해시로 비교하고, 이전·현재 그래프에서 호출자를 역으로 탐색한다. 화면의 private 표시와 그래프 깊이는 영향 계산을 바꾸지 않는다. 파싱 실패나 비교에 필요한 정보가 부족하면 부분 결과 또는 판정 불가로 남긴다. 기준선이 없으면 현재 스냅샷만 탐색한다. 필드·상수 변경의 사용 관계, 프록시·리플렉션 등 동적 호출과 서비스 간 전파는 이 비교로 확정하지 않는다. 소스 변경은 수집을 다시 실행해야 반영한다. 수집기 자체에는 Git 감시가 없으며, 마지막 절의 별도 로컬 파이프라인이 감지와 재수집을 연결한다.

시나리오와 재현 결과는 [코드 변경과 API 영향 검증](../../../docs/experiments/API-CHANGE-IMPACT.md)에 기록한다.

## 클래스와 같은 빌드의 Trace 찾기

`클래스` 탭은 수집된 메서드가 있는 클래스를 모듈별로 보여준다. 클래스를 선택하면 해당 모듈과 클래스의 메서드를 찾는다. 전체 Java 타입 목록이나 생성된 메서드의 완전한 목록은 아니다. `GET /api/service/classes`는 `version`, `module`, `q`, `limit`, `offset`을, 메서드 목록은 여기에 정확한 `class_name` 필터를 지원한다.

선택적으로 `--runtime-config /path/to/bindings.json`을 전달하면 기존 PostgreSQL의 실행 기록과 연결한다. 이 경우 기존 근거 저장 환경의 `JJAMTONG_EVIDENCE_DSN`도 필요하다. 설정·API 계약과 검증 결과는 [소스와 실행 기록 연결](../../../docs/experiments/API-TRACE-LINK.md)에 기록한다.

런타임 Trace를 조회할 때 서버는 소스·빌드 산출물·불변 분석 색인의 일치 여부를 먼저 확인한다. 연결된 API의 Trace 목록도 **핸들러 실행 후보**다. 이 절에서 재조회한 이전 저장 기록에는 HTTP 경로가 없으므로 해당 URL의 직접 관측으로 표현하지 않는다. 오버로드가 구분되지 않으면 후보를 유지하며, 빈 목록은 미실행의 증거가 아니다. 저장한 부분 수집 상태와 수집 신선도를 함께 읽어야 한다. 설정이 없거나 빌드가 다르면 연결하지 않는다. 이 기능은 지속 수집이나 모든 관측 신호의 저장소 채택을 뜻하지 않는다.

## 보관 Trace의 직계 하위 구간 시간 조회

한 요청의 실행 기록인 Trace에서 조사할 구간을 고른다. 자료 제공자가 승인한 [`method_evidence query` 결과](../method_evidence/README.md#색인-생성과-정확한-이력-조회) 한 건을 표준 입력으로 전달한다. `APPROVAL_JSON`에는 승인 JSON 객체 자체를, `SPAN_ID`에는 조사할 구간의 ID를 지정한다.

```sh
python3 -m jjamtong.tools.service_analysis.child_span_coverage \
  --approval "$APPROVAL_JSON" --span-id "$SPAN_ID" < "$TRACE_JSON"
```

| 승인 필드 | 자료 제공자가 별도로 확인할 값 |
| --- | --- |
| `read` | 읽기 승인 여부. JSON 불리언 `true`로 승인한다. |
| `traceSha256` | 표준 입력에 전달할 원본 바이트의 SHA-256 지문. 공백과 마지막 개행도 포함한다. |
| `analysisRunId`, `indexSha256`, `analysisConfigSha256` | 분석 실행 ID와 색인 및 분석 설정 지문 |
| `buildIdentity` | `repository`, `revision`, `build`, `module`, `artifactSha256` 다섯 필드 |
| `telemetryConfigSha256` | 각 구간의 `resource.configSha256`과 대조할 계측 설정 지문 |
| `traceId`, `spanId` | 승인한 Trace와 조사할 구간의 ID. `spanId`는 `--span-id`와 일치해야 한다. |

보고서와 별도로 전달받은 승인값으로 바이트 지문과 조회 범위를 확인한다. 이 로컬 대조에서 읽기 권한의 근거는 자료 제공자의 승인이다. 승인 JSON은 최대 64 KiB, 표준 입력은 최대 10 MiB다. 구간·부모 관계·제외 기록은 각각 100개까지 확인한다. 표준 입력의 끝을 확인한 뒤 전체 바이트의 지문을 비교한다. 논블로킹 파이프에서 입력의 끝을 확인하기 전에 읽기가 대기 상태에 이르면 `TRACE_READ_FAILED`를 반환한다.

바이트 지문과 조회 범위가 일치하면, 각 구간에 기록된 부모 ID를 보고서의 부모 관계와 대조한다. 선택 구간 안에서 시작하고 끝나는 직계 하위 구간만 집계한다. 출력 JSON의 `children`에서 집계에 사용한 구간의 ID와 경과 시간을 확인한다. 최상위 `elapsed_ns`는 선택 구간의 경과 시간이다. `observed_ns`는 하위 구간이 하나 이상 관측된 시간, `overlap_ns`는 둘 이상 겹친 시간, `unobserved_ns`는 관측한 구간이 덮지 않은 시간이다. 단위는 나노초다. CPU 사용 시간과 지연 원인은 별도 근거로 판단한다. `source`는 조회 출처, 승인 범위, 원본 상태를 담는다.

| 상태 | 판정 |
| --- | --- |
| `AVAILABLE` | 확인한 직계 하위 구간으로 시간 합계를 계산했다. |
| `PARTIAL` | 조회 범위 밖에 있거나 수집되지 않은 부모 구간과 선택 구간을 벗어난 하위 구간 등의 사유를 `reasons`에 표시한다. 채택 목록과 제외 목록에 모두 나타난 하위 구간 ID는 집계에서 제외하고 `DUPLICATE_SPAN_ID`를 표시한다. 입력이 상한을 넘거나 원본이 수집 상한을 보고하면 상태와 사유만 반환한다. |
| `UNKNOWN` | 승인, 입력, 상세 조회의 범위, 구간의 시각이나 부모 관계를 확인할 수 없다. 상세 조회에 필요한 범위 필드가 빠지면 `TRACE_SCOPE_MISSING_OR_INVALID`와 확인된 상한 사유를 반환한다. 선택한 구간의 ID가 채택 목록과 제외 목록에 모두 있거나 채택 목록에 같은 ID가 반복돼도 이 상태를 반환한다. 표준 입력이 닫혀 있거나 비어 있으면 `TRACE_INPUT_MISSING`을 반환한다. 조회 결과에서 이력 미수집이나 계측 설정 누락을 확인하면 각각 `HISTORY_NOT_COLLECTED`, `MISSING_TELEMETRY_CONFIG`를 표시한다. |
| `DENIED`, `MISMATCH` | 읽기 거절은 표준 입력에 접근하기 전에 반환한다. 바이트 지문·빌드·설정·조회 범위가 다르면 집계를 거절한다. 보고서의 조회 범위가 승인값과 다르면 `TRACE_SCOPE_MISMATCH`를, 처음 100개 구간에서 승인 범위와 다름을 확인하면 `SPAN_SCOPE_MISMATCH`를 표시한다. 조회 범위가 일치하고 원본의 제외 기록에서 빌드 불일치를 확인하면 `BUILD_IDENTITY_MISMATCH`를 표시한다. 이 세 경우에는 확인된 상한 사유도 함께 반환한다. |
| `UNSUPPORTED` | Flow 수집 결과 전체, 저장용 Flow 문서, 개별 요약 행은 `FLOW_SUMMARY`를 반환한다. JSON 배열이나 `trace` 또는 `traces` 필드가 있는 객체는 `EXPECTED_SINGLE_TRACE`를 반환한다. 상세 조회 필드가 함께 있어도 같은 판정을 적용한다. |

시각은 0부터 2⁶⁴−1까지의 정수 또는 같은 범위의 최대 20자리 10진수 문자열로 받는다. 승인 범위를 확인한 뒤 검사 범위 안의 모든 구간에서 시작·종료 시각과 확인 가능한 부모 관계를 검증한다. 시각 오류는 `TIMING_MISSING_OR_INVALID`, 부모 관계 오류는 `PARENT_RELATION_MISSING_OR_INVALID`로 표시한다. 오류가 있으면 `UNKNOWN`과 확인된 수집 사유를 함께 반환한다. 시간 합계가 있으면 종료 코드 `0`, 상태와 사유만 반환하면 `2`다. 제한된 응답에는 식별자·건수·입력 본문·경로를 싣지 않는다.

구간·부모 관계·제외 기록 중 하나라도 100개를 넘으면 `TRACE_LIMIT`을 표시하고 시간 집계를 생략한다. 이 세 목록 중 하나가 빠졌거나 배열이 아니면 `UNKNOWN`과 `TRACE_EVIDENCE_MISSING_OR_INVALID`를 반환한다. 이때 `OUTPUT_BYTE_LIMIT`처럼 이미 확인한 상한 사유도 함께 표시한다.

수집 사유 배열이 빠졌거나 알 수 없는 항목을 포함하면 `COLLECTION_REASONS_UNVERIFIED`를 표시한다. 원본이 `PARTIAL`인데 배열이 비어 있어도 같은 사유를 표시한다. 상세 조회의 여러 조건이 겹치면 아래 표에서 먼저 해당하는 판정을 적용한다. 구간과 사유의 나열 순서가 달라도 검사 범위 안에 같은 근거가 있으면 판정은 같다.

| 확인한 조건 | CLI 판정 |
| --- | --- |
| 조회 범위 또는 구간의 승인 범위가 다르거나, 원본의 빌드 불일치를 제외 기록으로 확인했다. | `MISMATCH`와 확인된 상한 사유를 반환한다. |
| 검사 범위의 시각·부모 관계·범위 등 필수 근거가 유효하지 않거나 원본 상태가 구간 기록과 모순된다. | `UNKNOWN`과 확인된 상한 사유를 반환한다. |
| 필수 검사를 통과했으며 원본이 `PER_TRACE_RECORD_LIMIT` 또는 `OUTPUT_BYTE_LIMIT`을 보고했거나, CLI가 `TRACE_LIMIT`을 확인했다. | `PARTIAL`과 확인된 상한 사유를 반환한다. 수집 사유를 검증할 수 없으면 `COLLECTION_REASONS_UNVERIFIED`도 표시한다. |
| 확인된 상한이 없고 수집 사유를 검증할 수 없다. | 원본이 `PARTIAL`이고 선택 구간의 근거가 유효하며 부모 관계 또는 제외 기록으로 누락을 확인하면 `PARTIAL`을 반환한다. 그 외에는 `UNKNOWN`을 반환한다. |
| 확인된 상한이 없고 수집 사유를 검증했다. | 선택 구간의 근거가 유효하면 시간 합계를 반환한다. 선택 구간을 확인할 수 없으면 `UNKNOWN`을 반환한다. |

구간이 정확히 100개여도 수집 사유를 확인했고 원본이 상한에 따른 누락을 보고하지 않았으며 검사 목록이 상한을 넘지 않으면 시간을 집계한다. 예를 들어 부모가 수집되지 않은 구간이 포함된 조회에서 99개와 100개는 해당 사유와 집계 결과를 함께 반환한다. 101개를 생산자 기본값으로 조회하면 `PER_TRACE_RECORD_LIMIT`과 확인된 사유만 반환한다. 원본 바이트의 지문 승인은 자료 제공자가 보관한 기록을 기준으로 한다.

조회 범위가 일치하면 선택할 구간이 없는 경우에도 처음 100개 제외 기록을 확인한다. 이 범위에 구간 ID가 빠지거나 잘못된 제외 기록이 있으면 `UNKNOWN`과 `TRACE_EVIDENCE_MISSING_OR_INVALID`를 반환하고 확인한 상한 사유를 남긴다. 구간 ID가 유효한 제외 기록에 빌드 식별 정보 누락, 빌드 불일치, 계측 설정 불일치가 기록되어 있으면 요약에 빠진 사유도 `reasons`에 표시한다. 해당 기록의 사유가 비어 있거나 이 세 가지로 확인되지 않으면 `REJECTION_REASON_UNVERIFIED`를 표시한다. 이때 확인한 다른 수집 사유는 함께 남긴다.

처음 100개 구간에서 유효한 Trace ID, 빌드 식별 정보, 계측 설정을 각각 승인값과 대조한다. 같은 구간에 다른 범위 필드나 구간 ID가 빠져 있거나 다른 구간을 확인할 수 없어도, 불일치를 확인하면 `MISMATCH`와 확인된 상한 사유를 반환한다. 확인한 불일치가 없고 구간의 Trace·빌드·계측 설정을 확인할 수 없으면 `UNKNOWN`과 `SPAN_SCOPE_MISSING_OR_INVALID`를 반환한다. 구간 ID가 없거나 유효하지 않으면 `SPAN_IDENTITY_MISSING_OR_INVALID`를 표시한다. `UNKNOWN`에는 확인된 수집 사유와 상한 사유를 함께 표시한다.

원본 조회의 `MISMATCH`는 일치하는 구간이 없고 처음 100개 제외 기록 안에서 빌드 불일치를 확인한 경우에 인정한다. 제외 기록이 100개를 넘어 검사 범위 안에서 불일치를 확인할 수 없으면 `PARTIAL`을 반환하고 원본 조회의 수집 사유를 남긴다. 상세 조회가 `MISMATCH`, `UNRESOLVED` 또는 `NO_MATCHING_SPANS`를 보고하면서 일치하는 구간을 포함하면 `UNKNOWN`을 반환한다. 검사 범위 안의 시각이나 부모 관계에 오류가 있으면 해당 사유를 표시하며, 시각과 부모 관계가 유효하면 `TRACE_EVIDENCE_MISSING_OR_INVALID`를 표시한다. 수집 범위 밖의 부모나 상한 도달 등 이미 확인한 수집 사유도 함께 반환한다. 상세 조회에 축약 응답의 `reason` 필드가 섞여 있어도 상세 조회의 범위와 상한을 확인한다.

회귀 시험은 [실제 Boot 보고서](../../../docs/experiments/boot-method-evidence-results.json)의 `trace`를 단일 JSON 객체로 직렬화하고, 별도로 고정한 승인값과 대조한다. 직계 하위 구간 4개의 관측 2,956,793 ns, 중첩 0 ns, 미관측 70,240,665 ns와 원본 `PARTIAL`을 확인한다. 같은 Trace에 보고서의 다른 실제 빌드를 승인값으로 지정하면 집계를 거절한다. [#366](https://github.com/DDINGJOO/JJAM-TONG/issues/366)

일부 반례는 합성 기록을 `method_evidence query`로 조회한 뒤 실제 명령줄에 전달한다. 손자 구간의 종료 시각 누락과 구간의 계측 설정 누락·불일치를 확인한다. 상한 사유를 지운 바이트는 원본 승인 지문과 대조하며, 수집 사유가 비어 있거나 `null`인 조회와 빈 결과의 제외 기록에서 구간 ID가 빠진 경우도 확인한다. 회귀 시험에는 Python 3.9 이상과 체크아웃 밖에 있는 쓰기 가능한 `TMPDIR`이 필요하다. 시험 파일은 그 경로의 임시 디렉터리에 만들고 종료 시 삭제한다.

```sh
TMPDIR=/path/to/writable/temp-outside-checkout \
  python3 -B -m unittest discover -s tests -p 'test_archived_span_timing.py' -v
```

## API 표시 범위와 수집 상태

`--api-presentation /path/to/api-presentation.json`으로 운영자가 선언한 API 역할을 표시한다.
`jjamtong.api-presentation.v1` 형식의 `endpoints` 배열에 `endpointId` 또는 정확한
`httpMethod`·`path`, `role`, `provenance.source`를 지정한다. 역할은 `business`,
`management`, `internal`, `unknown`이며, 설정이 없으면 `unknown`과 `NOT_CONFIGURED`로 남는다.
경로의 단어나 특정 서비스 이름으로 역할을 추정하지 않는다. 파일은 시작 시 고정하며 최대
1 MiB·4,096개 선언을 허용한다.

사람 화면은 불러온 범위에서 업무 API를 먼저 보여 주고, 역할 필터를 바꿔도 선택한 상세를
유지한다. 서버의 원본 목록·검색·페이지는 보존한다. `presentationCountsScope`는
`RETURNED_PAGE`이며 화면의 역할 건수도 현재 불러온 항목만 센다. 다음 페이지를 아직 읽지
않았다면 현재 필터가 비어 있어도 더 불러올 수 있다. 미설정 로그·SBOM은 수집 실패와 구분한다.

`--collection-status /path/to/capture-state.json`은 명시한 로컬 수집기의
heartbeat(수집기가 최근 응답했다는 신호)를
`GET /api/service/collection-status`와 화면에 제공한다. 빌드 `LINKED`와 별개이며, 최근
응답이어도 과거 수집 범위가 부분 상태일 수 있다. 지원 상태·입력 예산·재시작 검증은
[수집 복구 기록](../../../docs/experiments/TRACE-CAPTURE-RECOVERY.md)을 따른다.

모듈의 `failureReason`은 마지막 단계가 `FAILED`이고 현재 모듈의 정확한
`CONTAINER_ABSENT:<module>` 코드인 경우 `SOURCE_CONTAINER_UNAVAILABLE`를 반환한다.
확인된 보관 상한 실패는 `RAW_RETENTION_LIMIT`, 두 원인에 해당하지 않는 실패는
`UNCLASSIFIED_FAILURE`다. 실패 단계가 아니면 `null`이며 로컬 원시 오류는 반환하지 않는다.
heartbeat의 `health: STALE`과 `lastStatus: FAILED`는 함께 존재할 수 있으며, 과거
`PARTIAL`·`UNVERIFIED`를 현재 응답 신선도로 해제하지 않는다.
[실패 원인과 재기동 검증](../../../docs/experiments/LOCAL-RUNTIME-RECOVERY.md)에 소비자 경계를 기록한다.

`retention`은 모듈별 원시 로그 보관 상태다. 측정한 항목에 `usedBytes`, `limitBytes`,
`remainingBytes`, `warningRemainingBytes`, `observedAt`을 제공한다. `status`는 남은 용량이
`warningRemainingBytes`보다 크면 `AVAILABLE`, 그 이하의 양수이면 `NEAR_LIMIT`, 0이면
`AT_LIMIT`다. 현재 캡처기는 Docker 로그의 최대 읽기 예산을 경고 기준으로 기록한다. 측정하지
못했거나 이전 상태 파일에 필드가 없으면 `UNKNOWN`을 반환한다. 실제 쓰기 거부는
`lastStatus`와 `failureReason`에서 확인한다. 예를 들어 여유가 1바이트여도 그보다 큰 쓰기는
거부한다. [보관 한도 검증](../../../docs/experiments/LOCAL-CAPTURE-RETENTION-SUPERVISION.md)

`--trace-integrity-config /path/to/registry.json`은 명시한 입력 대조 보고서를 시작 시
고정한다. 레지스트리의 `schema`는 `jjamtong.trace-integrity-registry.v1`이며,
`reports`에는 `id`·`path`·`sha256`을 지정한다. 상대 경로는 레지스트리 파일의
디렉터리를 기준으로 한다. 보고서 변경을 반영하려면 서버를 다시 시작한다.

`GET /api/service/trace-integrity`에는 `runtime-trace`와 같은 `endpoint_id` 또는
`method_id`, `version`, `match`, `trace_id`를 전달한다. 지속 교체 모드의
`workspace_generation`도 유지한다. 기존 실행 연결 검증으로 확인한
테넌트·수집원·분석본·Trace ID에 정확히 맞는 v2 보고서만 조회한다. 호출자가 경로나
테넌트를 지정할 수 없고, v1의 일부 예시로 특정 Trace의 전체 차이를 추정하지 않는다.
사람 화면에서는 저장 Trace의 상세 안에서 같은 결과를 읽는다.

보고서 가용 상태와 입력 대조 결과는 구분한다. 보고서가 없다는 응답은 입력 일치를
뜻하지 않으며, 차이를 발견해도 원본과 DB를 수정하거나 후보 입력을 자동 채택하지
않는다. 조회 계약·자원 예산은 [ADR 0016](../../../docs/decisions/0016-trace-integrity-query.md),
검증 결과는 [Trace 무결성 보고서 조회](../../../docs/experiments/TRACE-INTEGRITY-QUERY.md)에 남긴다.

`--federation-config /path/to/federation.json`으로 등록한 여러 서비스의 정확한 버전을
한 Trace에서 조회할 수 있다. 기존 `runtime-trace`에 `federation`이 추가되고,
`federated-trace`, `federated-method`, `federated-graph` 경로를 제공한다. 서비스별 최대
100 spans·전체 400 spans를 조회하며, 호출자가 소스 경로나 tenant를 바꿀 수 없다.
등록 형식·원본 선택 재검증·오버로드와 미지원 경계는
[다중 서비스 Trace 계약](../../../docs/contracts/RUNTIME-FEDERATION.md)에 기록한다. 이 목록은
로컬 운영자의 명시적 설정이며 운영용 사용자 인증·인가를 대신하지 않는다.

### 화면과 조회 서버의 버전 호환성

[#165](https://github.com/DDINGJOO/JJAM-TONG/issues/165)의 소스·실행 조회 계약은 `jjamtong.service-query.v2`이다. 서버의 Python 코드는 시작할 때 로드되지만 화면 스크립트는 요청할 때 디스크에서 읽는다. 두 파일이 서로 다른 시점의 코드일 수 있으므로 화면은 요청마다 `X-JJAM-TONG-Query-Contract`를 보내고, 응답의 같은 헤더를 확인한 뒤 결과를 사용한다. 기존 요청이나 응답 형식과 호환되지 않는 변경에는 화면과 서버의 계약 번호를 함께 올린다. 소스 스냅샷의 스키마와 Git 리비전은 별도로 기록한다.

서버는 지원하지 않는 계약을 받은 경우와 브라우저의 `Sec-Fetch-Dest: empty` 요청에 계약 헤더가 없는 경우에 HTTP `409`를 반환한다. JSON의 `error`는 `QUERY_CONTRACT_MISMATCH`이며 `serverContract`와 `reason`으로 지원 버전과 거절 이유(`unsupported` 또는 `missing`)를 알 수 있다. 에이전트는 같은 헤더를 보내 호환성을 확인할 수 있다. 브라우저 요청 표시가 없는 기존 클라이언트의 헤더 없는 조회도 계속 지원하며, 이 경우 서버는 클라이언트의 버전을 판정할 수 없다.

현재 화면은 응답에서 계약을 확인할 수 없거나 버전이 다르면 호환성 오류를 표시하고 마지막으로 확인한 근거를 보존한다. 입력 오류는 `INVALID_QUERY`이며, 빈 검색 결과와 파싱 상태는 기존 `matchStatus`와 `snapshot.parseStatus`로 읽는다. 이전 서버와 이전 화면이 모두 이 계약을 지원하지 않으면 불일치를 판정할 수 없다. 적용 범위는 이 소스 조회 서버의 `/api/` 요청이다.

v2는 선택한 HTTP 경로와 핸들러 실행 후보를 구분하는 match와 저장 Trace의 목록·상세 응답까지 검사한다. 화면과 서버, 로컬 통합 조회기(unified.py)를 함께 갱신한다. 이전 계약이나 헤더가 없는 서버는 통합 조회기에서도 contract 오류로 구분한다. 실행 기록을 조회할 권한이 없으면 사용자 인증 필요(401)와 권한 제한(403)을 구분하고 이전 실행 기록을 지운다. 연결 정보가 없을 때의 미설정 상태, 일치하는 기록이 없는 빈 목록과도 구분한다.

### 첫 업무 API에서 같은 버전의 실행 기록으로 이동

[#187](https://github.com/DDINGJOO/JJAM-TONG/issues/187)은 사용자가 선택한 모듈·역할과 불러온 페이지 안에서 업무 API를 먼저 제시한다. runtime-context에서 LINKED로 검증한 모듈에 같은 스냅샷의 업무 API가 있을 때만 첫 선택을 우선한다. 다른 버전, 미설정, 불일치, 관리·내부·미분류 경로만 있는 모듈에는 기존 역할 순서를 적용한다. 이 선택은 해당 경로의 실행을 증명하지 않는다. 원본 조회 순서와 필터를 유지하며 늦게 도착한 연결 응답으로 이미 선택한 상세를 바꾸지 않는다.

2026-12-18에 Chrome에서 390 및 1440픽셀 너비로 합성 자료를 열었다. 같은 API 81개에 서로 다른 모듈 연결을 적용한 뒤 배송 조회 API에서 같은 빌드의 저장 요청과 소스 줄을 확인했다. 이전 계약 응답은 마지막 Trace를 유지하고, 권한 제한은 근거를 노출하지 않으며, 늦은 새로고침은 수동 선택을 덮어쓰지 않았다. jjamtong/tools/evidence_web/test_service_presentation.cjs와 test_method_search_view.cjs에서 모듈 위치·이름, 버전, 권한, 조회 계약의 반례를 검사한다. 실제 사용자 작업 시간과 오선택은 이번 검증에서 측정하지 않았다.

## 수집한 원본과 화면 표시

### 앱 실행 지점의 소스 후보

[#124](https://github.com/DDINGJOO/JJAM-TONG/issues/124)의 독립 정답표와 [#125](https://github.com/DDINGJOO/JJAM-TONG/issues/125)의 수집기는 `SpringApplication.run()`의 직접 정적 호출을 소스 후보로 보존한다. 명시한 모듈·소스 루트에서 AST를 재사용하며 대상 빌드를 실행하지 않는다. 완전한 타입 경로, 정확한 타입 import, 정확한 static import의 근거를 구분한다. 이름 충돌과 지원 범위를 벗어난 호출 형식은 확정 후보로 승격하지 않는다.

[#129](https://github.com/DDINGJOO/JJAM-TONG/issues/129)의 `spring-static-run.v2`는 두 정적 호출 형태를 구분한다. 클래스 리터럴(`App.class`) 뒤에는 인수를 생략하거나 `String` 가변 인수를 전달할 수 있다. `String[]`은 유일한 후속 인수로 전달할 때만 허용한다. 여러 시작 클래스를 담은 `Class<?>[]` 형태에는 정확히 하나의 `String[]` 인수가 필요하다. 배열과 인수의 타입 근거가 부족하면 미해결로 남긴다. 인라인 배열의 초기값은 선택한 소스에서 유일하게 해석되는 클래스 리터럴로 제한한다. 외부·JDK 타입만 담은 인라인 배열은 미해결로 남길 수 있다. 타입이 정해진 배열 인수의 수용은 실제 배열 내용이나 기동 앱을 확인했다는 뜻이 아니다. 이 구분은 [Spring 정적 API](https://docs.spring.io/spring-boot/docs/3.0.0/api/org/springframework/boot/SpringApplication.html)와 [Java 메서드 호출 규칙](https://docs.oracle.com/javase/specs/jls/se21/html/jls-15.html#jls-15.12)을 따른다. 대상 프로젝트의 의존성이나 실제 기동을 확인한 것은 아니다.

이전 `spring-static-run.v1` 분석본은 두 인수만 지원한 당시 정책으로 조회한다. 새로 수집한 결과와 묵시적으로 같은 정책으로 바꾸지 않는다. 초기화 코드와 람다 본문에는 호출 메서드를 만들어 붙이지 않으며, 현재 소유 모델 밖의 위치는 `UNSUPPORTED`와 `NO_CALLABLE_OWNER`로 보존한다. 이름 가림과 해석하지 못한 상속은 확정 근거로 쓰지 않는다.

화면의 **앱 실행 지점의 소스 후보**를 열면 선택한 스냅샷·모듈에서 조회한다. API 탭은 기본 탐색으로 유지하며 검색어는 이 후보 목록에 적용하지 않는다. 앱 후보를 API에 연결하거나 `main → Controller` 호출을 만들지 않는다.

에이전트는 `GET /api/service/applications?version=current&module=orders-http&limit=25&offset=0`을 사용한다. `version`은 `current` 또는 `baseline`, `limit`은 1~100이다. 모듈 필터를 생략하면 전체 모듈을 조회한다. 응답은 `snapshotVersion`·`sourceIdentity`·`availability`·`items`·`total`·`hasMore`·`statusCounts`·한계를 보존한다. 상태별 건수는 선택한 모듈의 전체 결과 기준이며 페이지를 바꾸어도 같은 분모를 유지한다. 지속 교체 모드에서는 기존 `workspace_generation` 계약도 적용한다.

| `availability` | 해석 |
| --- | --- |
| `CANDIDATES_ONLY` | 지원하는 소스 구문의 후보다. 실제 기동·API 등록·요청 실행은 확인하지 않았다. 0건도 앱 전체의 부재를 뜻하지 않는다. |
| `PARTIAL` | 분석본에 파싱 실패 또는 미해결·미지원 위치가 있다. 선택한 모듈의 결과만으로 전체를 확정하지 않는다. |
| `NOT_COLLECTED` | 예전 분석본에 선택 필드가 없다. `total`은 `null`이며 후보 0건과 구분한다. |
| `INVALID` | 수집 필드나 소유 메서드의 대응이 유효하지 않다. 성공 또는 앱 부재로 바꾸지 않는다. |

각 위치는 모듈·클래스·알려진 소유 메서드·상대 경로·행/열·결정적 ID와 사유를 가진다. 호출 인수·문자열·소스 본문을 이 기록에 넣지 않는다. 인스턴스 `run`, Builder, 서블릿 초기화, Kotlin, 래퍼·동적 평가는 추가 구현·검증 대상이다. 평가된 빌드 모델 연결 [#122](https://github.com/DDINGJOO/JJAM-TONG/issues/122)와 전체 혼합 전략 비교 [#123](https://github.com/DDINGJOO/JJAM-TONG/issues/123)는 계속 진행한다.

| 기능 | 의미 |
| --- | --- |
| API 탐색 | 지원하는 HTTP 매핑 선언과 진입 메서드를 연결한다. 경로·HTTP 메서드·컨트롤러·모듈로 검색한다. |
| 클래스 탐색 | 수집한 메서드가 있는 클래스만 모듈별로 조회한다. 전체 타입 목록으로 해석하지 않는다. |
| 메서드 탐색 | 소스 선언을 보존하고 기본 목록에서 생성자·단순 접근자·고립된 비 API 선언을 숨긴다. 전체 보기로 복원한다. 호출 후보가 없는 API는 유지한다. |
| private 선언 표시 | Java `private` 선언의 화면 표시만 전환하며 플랫폼의 조회 권한은 바꾸지 않는다. [#167](https://github.com/DDINGJOO/JJAM-TONG/issues/167)에서는 숨긴 선언을 경유하는 정적 후보 관계를 짧은 점선으로 표시한다. 호출 위치 목록에서 경유 경로 하나와 각 호출의 조건을 확인한다. private 메서드 보기를 켜면 조회 범위에 포함된 원래 후보를 다시 볼 수 있다. |
| 호출 후보 | 깊이·노드·연결 수를 제한해 조회한다. 표시 상한에 따른 생략을 알린다. |
| 호출 조건 | 호출 위치마다 소스에 명시된 분기 문맥과 위치를 읽는다. 실행 사실을 뜻하지 않는다. |

기본 화면의 노이즈를 줄이는 것과 분석 데이터를 버리는 것은 다르다. 수집했지만 숨긴 선언과 분석하지 못한 선언을 구분한다. Lombok이 생성한 접근자처럼 소스에 없는 메서드는 소스 선언 수집으로 확보했다고 표현하지 않는다.

`if (allowed())`의 본문에 있는 호출과 `allowed()` 자체를 평가하는 호출도 구분한다. 전자는 참 분기의 본문에 있지만 후자는 분기를 결정하기 전에 실행된다. 조건에 포함된 문자열·문자·텍스트 블록 리터럴 값은 가린다. 이 정보는 전체 경로의 실행 가능성, 메서드 사이의 논리 조건이나 실제 요청의 분기 결과를 증명하지 않는다.

### 소스 줄 위치

줄은 1부터 센다. 선언 위치는 메서드나 생성자 이름으로, API 경로의 위치는 해당 메서드의 매핑 애너테이션으로 기록한다. 호출 위치는 호출한 메서드 이름이나 객체 생성 구문의 시작이다. 호출 조건의 `line`은 조건식의 시작을 가리킨다. `switch`에서는 해당 `case`나 `default`의 시작을, 선행 조건식이 없는 반복 본문에서는 반복문 시작을 기록한다. 과거 분석본의 줄 값 `0`과 조건의 `line` 누락은 위치 미수집을 뜻한다.

한 타입이나 메서드에서 Spring 매핑 애너테이션을 여러 개 식별하면 경로 판정을 보류하고 `ROUTE_MULTIPLE_MAPPINGS_UNSUPPORTED`를 기록한다. 매핑 하나에 선언된 여러 경로와 HTTP 메서드는 지원한다. Spring MVC에서 여러 매핑을 발견했을 때의 동작은 [Spring Framework의 요청 매핑 문서](https://docs.spring.io/spring-framework/reference/web/webmvc/mvc-controller/ann-requestmapping.html)에 설명되어 있다.

메서드 식별자는 모듈, 선언 타입, 이름, 시그니처와 저장소 기준 상대 경로에 연결한다. 같은 선언을 줄만 옮겨도 식별자가 유지된다. 호출 위치 식별자에는 줄과 열이 포함된다. 소스 위치를 읽는 파서는 토큰 범위를 보존하고 주석 연결은 끈다. 타입 조회는 이미 읽은 구문 트리를 재사용한다. 이는 직접 소스 파싱과 타입 조회의 역할을 구분한 [ADR 0009](../../../docs/decisions/0009-java-parser-retention.md)의 방침을 따른다.

## 근거와 지원 경계

소스 해시, Git revision과 수정 여부, 수집 시각, 분석 정책과 비용을 기록한다. Java 수집기와 Python 실행 도구의 소스 해시도 남긴다. 이 해시는 실행에 사용한 의존성 바이너리나 대상 빌드의 출처를 인증하지 않는다. 이 식별은 소스 스냅샷이며, 기존 JAR이 이 소스와 일치하거나 배포됐다는 증거가 아니다. Spring의 빈 선택·프록시·리플렉션·동적 라우트와 실행 대상을 확정하지 않는다. 정상 추상 선언, 외부 호출 경계, 해석하지 못한 호출과 파싱 실패를 구분한다.

Repository 선언까지 해석한 관계와 실제 DB 접근은 별개다. Spring Data의 생성 구현이나 상속한 외부 메서드, Lombok 생성 코드를 소스 분석으로 완전히 확보했다고 주장하지 않는다. SDK를 필수로 도입하지 않으며 실제 등록 라우트·실행 증거·정확한 빌드와의 결합은 별도 검증 대상이다.

호출 위치에는 기존 `resolution`과 별도로 고정된 `resolutionReason`을 남기고, `metrics.resolutionReasonCounts`는 같은 호출 위치 단위로 합산한다. 가능한 값은 `SOURCE_DECLARATION`, `EXTERNAL_DECLARATION`, `DEFERRED_LAMBDA`, `AMBIGUOUS_SOURCE_DECLARATION`, `SOURCE_DECLARATION_NOT_INDEXED`, `UNRESOLVED_SYMBOL`, `UNSUPPORTED_RESOLUTION`, `ANALYZER_EXCEPTION`이다. 마지막 세 값은 해석 결과의 분류일 뿐, 누락 classpath·생성 코드·분석기 결함 등 근본 원인을 확정하지 않는다. 예외 메시지·스택·비공개 타입 이름은 저장하지 않는다. 이 필드가 없는 이전 스냅샷의 원인 집계는 `not-collected`이며, 0이나 해결됨으로 해석하지 않는다.

## 같은 빌드의 로그 메타데이터와 SBOM

[#153](https://github.com/DDINGJOO/JJAM-TONG/issues/153)은 선택한 API·메서드의 정확한 빌드에
명시한 파일 입력을 연결한다. `--evidence-inputs-config /path/to/inputs.json`을 기존 실행 옵션에
추가한다. [입력 설정과 조회 계약](../../../docs/requirements/SERVICE-EVIDENCE-INPUTS.md)에
스키마·선택자·상태를 정리했다. 새 입력 없이도 기존 소스·Trace 탐색을 사용할 수 있으며,
추가 근거는 `NOT_CONFIGURED`로 표시한다.

화면은 상태·건수를 먼저 표시하고 로그 메타데이터와 SBOM 구성요소를 펼쳐 본다.
Trace를 열면 로그만 해당 문맥으로 좁히고 SBOM은 빌드 범위로 유지한다. 에이전트는
`/api/service/evidence-inputs`에서 같은 선택과 범위·사유를 읽는다. 로그 본문·임의 속성은
제외하며, 부분 수집과 입력 불일치를 정상 또는 미실행으로 바꾸지 않는다.
설정·참조 파일은 서버 시작 시 읽어 고정한다. 새 분석의 ref와 다르면 연결하지 않으므로
자동 수집·자동 재발행의 완료로 해석하지 않는다.

## 검증

```sh
.local/storage-lab/venv/bin/python -m unittest \
  jjamtong.tools.service_analysis.test_workspace \
  jjamtong.tools.service_analysis.test_collector_contract \
  jjamtong.tools.service_analysis.test_resolution_causes \
  jjamtong.tools.service_analysis.test_runtime \
  jjamtong.tools.service_analysis.test_evidence_inputs \
  jjamtong.tools.service_analysis.test_evidence_inputs_edges \
  jjamtong.collectors.trace_ingest.test_ingest \
  jjamtong.tools.evidence_web.test_workspace -v
node jjamtong/tools/evidence_web/test_graph_view.cjs
node --test jjamtong/tools/evidence_web/test_method_search_view.cjs
node --check jjamtong/tools/evidence_web/static/service.js
node --check jjamtong/tools/evidence_web/static/prototype.js
```

합성 소스의 예상 API·오버로드·private·분기 조건을 수집 결과와 대조하고, 실제 브라우저에서 선택·검색·필터 복원과 데스크톱·모바일 화면을 확인한다. 분석 시간·메모리·수집량을 기록하되 정확도나 기업 환경 지원 규모의 보장으로 쓰지 않는다. 정답 집합을 정한 분석 전략 비교는 [#82](https://github.com/DDINGJOO/JJAM-TONG/issues/82)의 범위다.

[#108](https://github.com/DDINGJOO/JJAM-TONG/issues/108)에서는 Amazon Corretto 21.0.11과 JavaParser 3.28.2로 합성 Java 파일 80개, 15,200줄을 비교했다. 기준 커밋 `83d24d18`과 변경본을 각각 별도 JVM에서 `-Xmx2g`로 세 번 실행했다. JVM 실행 순서를 교차했고, 같은 입력의 메서드 ID 2,560개와 호출 연결 2,480개가 일치했다. 줄을 확보한 메서드는 0개에서 2,560개가 되었다.

| 세 번 실행의 중앙값 | 기존 설정 | 토큰 범위 보존 |
| --- | ---: | ---: |
| JVM 기동과 JSON 발행을 포함한 경과 시간 | 0.632초 | 0.625초 |
| 수집기 내부 경과 시간 | 0.506초 | 0.510초 |
| 프로세스 최대 상주 메모리 | 257.38 MiB | 266.83 MiB |
| 스냅샷 크기 | 2,695,138바이트 | 2,763,911바이트 |

이 표는 중복 매핑 처리를 포함한 변경본의 측정이다. 앞선 위치 보존 변경본에서도 같은 입력을 각각 세 번 실행했다. 당시 경과 시간 중앙값은 0.603초에서 0.605초로, 최대 상주 메모리 중앙값은 289.19 MiB에서 269.88 MiB로 변했다. 두 차례의 측정에서 메모리 변화 방향이 달랐다. 이 수치는 단일 합성 입력과 로컬 실행의 관측값이다. 보존한 토큰의 힙 사용량은 별도로 측정하지 않았다.

## 불변 분석의 지속 교체

`--workspace-pointer`는 소스·기준선·실행 연결을 함께 게시한 세대를 읽는다. v1은 시작 옵션의 추가 입력 설정을 고정하고, v2는 포인터가 추가 근거 설정과 원시 입력도 함께 소유한다. v2 발행 예와 경로·예산·실패 계약은 [서비스 작업공간 v2 발행](../../../docs/requirements/SERVICE-WORKSPACE-PUBLICATION.md)을 따른다. `/api/service/pipeline-status`로 현재 세대와 `CURRENT` 또는 `STALE`을 확인하고, 조회의 `workspace_generation`으로 선택한 세대를 고정한다. 이전 세대를 고정한 요청은 교체 뒤 HTTP 409으로 거부한다. API의 `match=route`는 직접 저장한 SERVER HTTP 메서드·경로로 조회하고 `match=handler`는 핸들러 실행 후보로 조회한다. [실행·수집·화면의 연결 예](../../../docs/experiments/CONTINUOUS-API-TRACE.md)를 따른다.

## 서비스·저장소 카탈로그의 로컬 읽기

`catalog.py`는 고정한 JSON 바이트·스냅샷 ID·SHA-256·테넌트 범위에서 명시 서비스/저장소 ID 관계만 읽는다. 스냅샷·내부 매핑은 불변이고 반환 결과는 분리된 복사본이다. `catalog_cli.py`는 같은 reader의 JSON·사람용 출력을 제공한다. [입력·출처·상태·예산·실행 예제](../../../docs/contracts/SERVICE-REPOSITORY-CATALOG.md)와 [합성 입력](../../../specs/examples/service-repository-catalog-v1.json)을 참고한다.

이 기능은 독립된 로컬 reader이며 현재 `/service-analysis` 화면의 데이터 경로를 바꾸지 않는다. 전체 서비스 목록·변경·빌드 이력 API/화면과 조직 인가·자동 온보딩은 후속 구현이다.

### 승인한 서비스의 Java 선언 열기

[#372](https://github.com/DDINGJOO/JJAM-TONG/issues/372)에서는 서비스 식별자로 카탈로그와 수집 결과를 대조해 Java 선언을 조회한다. 조회할 때마다 신뢰하는 호출자가 현재 읽기 승인을 JSON으로 표준 입력에 전달한다.

```sh
python3 -B -m jjamtong.tools.service_analysis.catalog_open \
  --catalog "$CATALOG" --source "$SOURCE" --service-id "$SERVICE_ID" \
  --limit 100 < "$APPROVAL"
```

승인값은 조회할 파일이나 작업 디렉터리에서 추출하지 않는다. 별도로 승인한 발행 기록에서 두 파일의 SHA-256 지문(`catalogSha256`, `sourceSha256`)과 `snapshotId`, `tenantId`, `serviceId`, `linkId`, `sourceRef`, `repositoryFingerprintSha256`, `revision`, `module`, `sourceRoots`를 확인한다. `revisionManifestSha256`은 승인한 Git 커밋에서 발행본에 포함된 모든 모듈의 모든 소스 루트에 있는 Java 파일을 대상으로 계산한다. 반면 `sourceRoots`에는 조회할 모듈의 소스 루트만 넣는다. 저장소 기준 상대 경로와 크기, 파일 내용의 지문을 경로순으로 정렬해 `collect.SourceManifest.fingerprint()`를 적용한다.

필수 목록 `privatePathSha256`에는 커밋에 포함된 파일과 그 밖의 보호 대상 경로의 지문을 빠짐없이 넣는다. 맨 앞의 슬래시를 뺀 POSIX 경로를 유니코드 NFKC 방식으로 정규화하고 `casefold()`를 적용한 뒤 UTF-8 바이트의 SHA-256 지문을 계산한다. 목록이 비면 조회가 거부된다. 호출자가 목록의 완전성을 책임진다.

공개를 허용한 API 경로는 원문 그대로 UTF-8로 인코딩해 SHA-256 지문을 `displayRouteSha256`에 넣는다. 표시 승인이 없는 경로나 보호 대상과 충돌하는 경로는 숨기고 결과를 `PARTIAL`로 표시한다. 두 목록을 포함한 승인 입력은 최대 65,536바이트다.

### 승인한 서비스 간 정적 호출 후보 조회

운영자는 한 모노레포 리비전에서 선택한 서비스로 들어오거나 나가는 직접 호출 후보를 터미널에서 확인할 수 있다. `collect --module-layout`이 발행한 `jjamtong.service-source.v1`과 조회 시점에 신뢰하는 호출자가 제공하는 승인 문서를 사용한다.

```sh
python3 -B -m jjamtong.tools.service_analysis.service_dependency_graph \
  --source "$SOURCE" --tenant-id "$TENANT_ID" --service-id "$SERVICE_ID" \
  --limit 100 < "$APPROVAL"
```

승인 문서의 형식은 다음과 같다. 꺾쇠 괄호로 표시한 값은 독립적으로 승인한 실제 값으로 바꾼다.

```json
{
  "schema": "jjamtong.service-dependency-approval.v1",
  "tenantId": "local-example",
  "sourceRef": "https://example.invalid/owner/project.git",
  "revision": "<Git 커밋 ID>",
  "snapshotSha256": "<발행 파일 전체 바이트의 SHA-256 지문>",
  "revisionManifestSha256": "<승인한 Git 커밋에서 계산한 Java 입력 명세의 SHA-256 지문>",
  "moduleServices": {"web-module": "shop", "shared-view": "shop", "stock-module": "inventory"},
  "readScope": {
    "sourceFile": "/absolute/approved/service-source.json",
    "modules": ["web-module", "shared-view", "stock-module"]
  }
}
```

- 소유자는 테넌트, 저장소 참조, Git 커밋, 발행 파일 지문과 모듈별 서비스 연결을 별도로 승인한다. `sourceRef`에는 수집 당시의 Git `remote.origin.url`을 그대로 넣는다. 조회 도구는 최대 2,048바이트의 UTF-8 참조를 받아 공백을 포함한 바이트 그대로 해시하고 발행본의 저장소 지문과 대조한다. `revisionManifestSha256`을 계산할 때는 `git --literal-pathspecs ls-tree`로 승인 커밋에 저장된 명시 소스 루트의 Java 파일을 찾는다. 파일의 상대 경로·크기·내용 지문을 경로순으로 정렬해 `collect.SourceManifest.fingerprint()`로 지문을 구한다. 조회 도구는 수집본에서 읽은 입력 명세 지문을 이렇게 별도로 산정한 승인값과 대조한다.
- 호출자는 매번 현재 읽기 범위를 확인한다. 발행본의 모든 명시 모듈을 읽을 수 있어야 한다. 해석이 전체 소스 배치를 사용하므로 모듈 하나의 승인을 회수해도 같은 바이트를 다시 조회할 때 전체 요청을 거절한다. `--source`에는 `readScope.sourceFile`과 같은 절대 경로를 전달한다. POSIX 로컬 일반 파일을 지원하며 파일명에 들어간 역슬래시는 문자 그대로 읽는다. 경로의 심볼릭 링크는 거부한다. macOS와 Linux에서 상위 디렉터리를 통과할 권한과 발행 파일을 읽을 권한이 있으면 조회할 수 있다. 이 로컬 명령은 승인 문서를 제공하는 호출자가 권한을 검증했음을 전제로 한다.
- JSON의 `edges`에서 `sourceServiceId`는 호출하는 서비스, `targetServiceId`는 호출 대상 서비스다. 각 항목은 `STATIC_CANDIDATE`이며 양쪽 모듈과 메서드 식별자를 포함한다. 같은 메서드 쌍의 반복 호출은 한 번 표시하고 같은 서비스 안의 호출은 생략한다. 리비전과 수집 시각, 발행 지문, 분석기·수집 정책의 출처를 `provenance`에 표시한다. 런타임 상태는 `observation: NOT_COLLECTED`다.
- `PARTIAL`의 사유에는 `SOURCE_COLLECTION` 또는 `QUERY_DISPLAY` 출처를 표시한다. 동명 타입, 미해결 호출, 람다 본문 호출 생략, 파싱 실패와 수집기 제한으로 공백이 남을 수 있다. 승인된 소스 범위 밖의 선언으로 해석된 호출은 서비스 간 후보에서 제외한다. 빈 `PARTIAL` 결과만으로는 호출의 부재를 확정할 수 없다. 표시 상한은 기본 100개, 최대 200개다. 조회 입력 상한은 발행 파일 64 MiB, 승인 문서 65,536바이트다.
- 조회는 별칭을 합치기 전에 HTTP 경로 레코드 수를 전체 `metrics.routeCount`와 각 모듈의 `routes`에 대조한다. 건수가 누락되거나 정수가 아니거나 원본과 다르면 `PARTIAL`에 `ROUTE_EVIDENCE_INVALID`를 표시한다. 경로 레코드의 형식이 잘못되었거나 `resolution`이 `literal` 또는 `unresolved`가 아니거나, `handlerId`가 해당 모듈의 메서드를 가리키지 않아도 같은 사유를 표시한다. 집계나 일부 레코드에 오류가 있어도 유효한 경로 레코드에서 확인한 사유와 기존 호출 후보를 함께 반환한다. 워크스페이스 요약은 건수가 유효한 경우 동일한 별칭 레코드를 한 번만 센다. 건수 검증에 실패하면 발행본의 건수를 그대로 반환하고 `routeCountEvidence`에 `INVALID` 판정과 사유를 담는다.
- 같은 모듈·컨트롤러·HTTP 메서드에서 하나의 리터럴 경로에 핸들러가 여럿이거나 같은 핸들러의 동일 경로에 서로 다른 근거가 있으면 `ROUTE_CONFLICT_UNRESOLVED`를 표시한다. 별칭을 합치기 전에 모든 경로 레코드를 확인하고, 표현식을 해석하지 못한 경로가 있으면 `UNRESOLVED_ROUTE`를 표시한다. 같은 경로로 정규화된 별칭에 리터럴과 해석되지 않은 표현식이 함께 있으면 레코드 순서와 관계없이 두 사유를 모두 표시한다. `ROUTE_CONDITIONS_UNSUPPORTED`는 발행본 전체에 적용되는 요청 조건 해석의 한계다. 이 경우에도 확인된 호출 후보를 `PARTIAL` 응답에서 볼 수 있다.
- 메서드, 호출 또는 간선 목록이 배열이 아니거나 전체·모듈별 메서드 수가 실제 목록과 다르면 `UNKNOWN`과 `INVALID_SOURCE_EVIDENCE`로 조회를 거절한다. 호출 목록에서 계산한 전체·해석 사유별·미해결·외부 호출 수와 간선 수가 발행 집계와 다를 때도 같은 응답을 반환한다. 전체 집계가 맞아도 메서드별 호출 진단 목록이 없거나 코드별 건수가 호출 기록과 다르면 조회를 거절한다. 미해결 수에는 동명 선언으로 대상을 확정하지 못한 호출을 포함한다. 람다 본문에서 생략한 호출은 별도 해석 사유로 기록한다.
- 각 호출의 식별자에서 호출 메서드와 줄·열을 확인하고 경로를 메서드의 선언 파일과 대조한다. v1에서는 객체 생성 호출 여러 건이 시작 위치와 표시용 표현식을 모두 공유할 수 있다. 이 경우에도 발행된 호출을 각각 세어 검증한다. 메서드 이름 토큰 위치가 중복된 메서드 호출이나 위치 근거가 빠진 호출은 `INVALID_SOURCE_EVIDENCE`로 거절한다. 해석된 호출마다 호출자·대상·줄 번호·분기 조건이 같은 간선 위치가 한 건씩 있어야 한다. 반복 호출도 각각 세어 메서드에 들어오고 나가는 발행 간선 수(`incoming`, `outgoing`)와 대조한다. 외부 호출, 미해결 호출과 람다 본문에서 생략한 호출은 메서드별 진단 건수와 대조한다. 누락이나 불일치가 있으면 같은 사유로 거절한다.
- 연결 선언이나 근거가 없으면 `UNKNOWN`, 집계 Flow·다른 스키마·명시 모듈 배치가 없는 발행본은 `UNSUPPORTED`, 지문이나 리비전이 다르면 `MISMATCH`다. 현재 읽기 범위가 부족하거나 표준 입력에서 승인 문서를 읽을 수 없으면 `AUTHORIZATION_RESTRICTED`와 고정 사유 `CURRENT_SCOPE_REQUIRED`를 JSON으로 반환하고 표준 오류는 비워 둔다. 모든 실패 응답은 항목이나 건수를 공개하지 않으며, 정상 응답도 소스 본문·절대 경로·원문 진단을 출력하지 않는다. `AVAILABLE`과 `PARTIAL`의 종료 코드는 0, 나머지는 2다.

같은 리비전의 Java 소스 직접 호출만 지원한다. 런타임 실행 대조, 서비스 선언 자동 탐색, 분석기 배포, 여러 저장소의 통합 조회는 별도 범위다. [상위 스토리 #6](https://github.com/DDINGJOO/JJAM-TONG/issues/6)

#### 수집이 예산을 초과했을 때

`collect`가 예산을 초과해 발행을 중단하면 호출자는 해당 시도의 종료 결과를 확인한다. 소유자가 확인한 실패를 조회하려면 승인 문서의 `snapshotSha256`을 빼고 `collectionFailure` 객체를 넣는다. `--source`와 `readScope.sourceFile`에는 해당 시도의 발행 예정 경로를 지정한다. 이 형태는 표준 입력의 승인된 실패 기록으로 응답하며 발행 예정 경로의 파일은 읽지 않는다. 실패 기록 없이 발행 파일을 열 수 없으면 `UNKNOWN`과 `SNAPSHOT_UNAVAILABLE`을 반환한다.

| `collectionFailure` 필드 | 값 |
| --- | --- |
| `schema` | `jjamtong.service-source-collection-failure.v1` |
| `code` | `SOURCE_FILE_COUNT_LIMIT`, `SOURCE_FILE_BYTES_LIMIT`, `SOURCE_TOTAL_BYTES_LIMIT`, `SERIALIZED_OUTPUT_BYTES_LIMIT` 중 실제 초과한 상한 |
| `revision`, `revisionManifestSha256` | 시도에 사용한 Git 커밋과 승인한 Java 입력 명세의 지문 |
| `repositoryFingerprintSha256` | 시도에 사용한 `remote.origin.url`의 UTF-8 바이트 지문 |
| `sourceLayout`, `sourceLayoutFingerprintSha256` | 수집기의 정규화된 `jjamtong.source-layout.v1`과 `collect.provenance_sha256()`으로 계산한 지문 |
| `launcherImplementationSha256` | 실행한 `collect.py` 파일의 전체 바이트 지문 |
| `collectionBudgets` | 시도에 적용한 `maxSelectedSourceFiles`, `maxSelectedSourceFileBytes`, `maxSelectedSourceBytes`, `maxSerializedOutputBytes`의 양의 정수 값 |

지문은 SHA-256을 사용한다. 실패 기록에도 같은 모듈별 연결과 현재 읽기 범위가 필요하다. 도구는 실패 기록의 저장소·리비전·입력 명세와 배치 지문을 검증한다. 기록이 유효하면 `PARTIAL`에 고정 사유, 수집 출처, 실패 기록 지문을 담고 후보 목록은 생략한다. 원문 진단은 입력이나 응답에 넣지 않는다. 합성 예제의 `record_budget_failure()`는 실제 수집 실패를 확인해 이 기록을 만드는 참고 구현이다.

로컬에서 재현하려면 저장소 루트에서 다음 명령을 실행한다. JDK 21과 지문이 기록된 분석기 JAR 디렉터리의 실제 경로를 지정한다. `/tmp`에 쓸 수 없는 환경에서는 `TMPDIR`을 쓰기 가능한 디렉터리로 설정한다. 재현과 시험 모두 `TMPDIR` 아래에 임시 Git 체크아웃을 만들고 실제 수집기와 조회 명령을 실행한다.

```sh
export TMPDIR="${TMPDIR:-/tmp}"
export JDK21_HOME=/path/to/jdk-21
export JJAMTONG_ANALYZER_DEPENDENCIES=/path/to/pinned-jars
python3 -B -m experiments.static_service_links.prepare
python3 -B -m unittest -v tests.test_static_service_links
```
