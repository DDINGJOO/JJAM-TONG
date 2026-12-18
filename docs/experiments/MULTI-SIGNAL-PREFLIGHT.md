# 네 신호 비교 실행 사전 조건

상태: 합성 레퍼런스 계약 초안이다. 제품 선택·설치·수집 성공·성능 결과·엔터프라이즈 SLO를 뜻하지 않는다. 추적: [#103](https://github.com/DDINGJOO/JJAM-TONG/issues/103), [비교 계획](../OBSERVABILITY-ARCHITECTURE-REVIEW.md).

이 실험은 메트릭, 로그, 트레이스, 프로파일의 후보 비교를 위한 입력 경계만 검사한다. 실제 후보, 서비스, 계정, 보안 이벤트는 포함하지 않는다. 여덟 시나리오는 API 기대값과 UI 미실행 상태를 보존한다. `humanUi: NOT_RUN`은 API 시험으로 대체할 수 없다.

## 합성 manifest 계약

`manifest_gate(manifest, expected_fixture_sha256, expected_oracle_sha256)`는 파일을 읽지 않는 순수 함수다. 호출자가 fixture와 oracle의 기대 SHA-256 값을 제공해야 하며, 하나라도 빠지거나 소문자 64자리 SHA-256 형식이 아니거나 manifest 값과 다르면 실행을 막는다. 따라서 평가기가 임의의 fixture 파일 위치나 실제 후보를 가정하지 않는다.

테스트 전용 manifest는 다음을 모두 선언해야 한다.

- 후보·이미지·수집기·SDK·스키마·라이선스의 비어 있지 않은 합성 식별자와 Java, OS, 자원, 하드웨어/환경 문맥
- `metrics`, `logs`, `traces`와 프로파일 `cpu`, `allocation`, `heap`, `wallClock`, `lock` 각각의 정확한 `SUPPORTED` 상태. 누락, `UNCONFIRMED`, `UNSUPPORTED`, placeholder는 모두 차단된다.
- 수집 샘플링·보존·원본/캐시 소유자
- `load`, `duration`, `appImpact`, `ingestAndQueryLatency`, `storage`, `queue`, `dropRetry`, `stopRecover` 각각의 `{value, unit, selectionBasis}`. 값은 유한한 숫자(불리언·NaN·음수 제외), 단위와 선정 근거는 의미 있는 비어 있지 않은 문자열이어야 한다.

`fixture-v1.json`의 `validSyntheticManifest`는 이 타입 규칙을 증명하는 작은 양성 사례일 뿐이다. `a…a`/`b…b` hash는 해당 순수 함수의 호출자 제공 oracle을 검증하기 위한 합성 값이며 실제 후보·제품 버전·예산의 고정이나 채택이 아니다. 아래 12월 18일 계획은 이 합성 예제와 분리해서 고정했다.

## 조회 계약

요청은 `requiredSignals`를 명시한다. 각 근거 레코드는 `signal`, `sourceRef`, tenant, build, `observedAt`, `available`를 가진 합성 입력이며, 시간은 RFC 3339 UTC 중 다음 범위만 받는다. 날짜와 시각은 대문자 `T`로 구분하고 대문자 `Z`로 끝나야 하며, 초는 00~59, 소수 초는 생략하거나 1~6자리로 지정한다. 윤초와 6자리를 넘는 소수 초는 지원하지 않으며 반올림하지 않고 거부한다. 나이브 시간·다른 UTC offset·잘못된 시간·모호한 구조는 `UNRESOLVED`/`invalid-input`의 구조화된 비성공 응답이 된다. 만료 시각이 요청 시각과 같아도 만료다.

권한이 `DENIED`, `REVOKED`이거나 tenant가 맞지 않으면 근거를 검사하기 전에 종료한다. 응답에는 source ID, 관계, 개수, 존재 여부, 내용이 없다. 허용된 요청에서는 tenant/build가 맞는 레코드만 고려한다.

- `DIRECT`는 같은 상관 식별자가 있는 개별 레코드만 반환한다. 같은 범위의 연결되지 않은 레코드에 직접성을 전파하지 않는다.
- 직접 연결이 없으면 지정 시간 창 안의 개별 레코드만 `TIME_WINDOW_CANDIDATE`로 반환한다.
- 요청한 신호 중 하나가 없거나, 만료·미수집이거나, 같은 요청 범위에 사용 불가 레코드가 섞이면 `PARTIAL`과 `requested-signals-incomplete`를 반환한다. 이때 이미 알려진 직접/시간창 참조는 보존한다.
- 일치 build가 전혀 없거나 관계 후보가 없으면 `UNRESOLVED`다. 빈 근거는 성공이 아니다.

## 독립 fixture와 oracle

- fixture: [`fixture-v1.json`](../../experiments/multisignal_preflight/fixture-v1.json), SHA-256 `ab7310e798de038c66880d8f0e398216dd7d82dc8e3715b6bf8b66c9fa11d0e6`
- oracle: [`oracle-v1.json`](../../experiments/multisignal_preflight/oracle-v1.json), SHA-256 `b079a32b6d9c445a35e76e89a5bb045d72508801393aa90a9c8ca3af9bca356d`

oracle은 평가기 출력으로 생성하지 않은 독립 기대값이다. `provenance`는 `synthetic-reference-expectations; no human participation or candidate evaluation established`로 제한한다. 따라서 사람의 선행 작성·검토나 실제 후보 평가가 있었다고 주장하지 않는다.

| 시나리오 | 합성 입력의 판별점 | 기대 agentApi | humanUi |
| --- | --- | --- | --- |
| S01 | 같은 tenant/build의 직접 trace 연결 | `COMPLETE` + `DIRECT` | `NOT_RUN` |
| S02 | 같은 tenant/build의 시간 창 안 로그 | `COMPLETE` + `TIME_WINDOW_CANDIDATE` | `NOT_RUN` |
| S03 | 같은 span의 trace 연결 | `COMPLETE` + `DIRECT` | `NOT_RUN` |
| S04 | 요청 build와 다른 profile build | `UNRESOLVED` | `NOT_RUN` |
| S05 | 미수집 metrics | `PARTIAL` | `NOT_RUN` |
| S06 | 만료 logs와 overload 중단 | `PARTIAL`, `STOPPED` | `NOT_RUN` |
| S07 | 다른 tenant로 거부 | 공개 가능한 거부 사유만 | `NOT_RUN` |
| S08 | 회수된 권한 | 공개 가능한 거부 사유만 | `NOT_RUN` |

## 검증과 한계

`python3 experiments/multisignal_preflight/test_preflight.py`는 독립 oracle 대조와 함께, 누락된 지원 선언, 누락 profile 종류, hash 불일치, 문자열·불리언·NaN·음수 예산, 혼합 요청 신호, 연결되지 않은 동일 범위 레코드, 시간창 밖 레코드, UTC 경계, 다중 레코드 구조, malformed 입력, 권한 단락을 판별한다. `python3 -m py_compile experiments/multisignal_preflight/evaluator.py experiments/multisignal_preflight/test_preflight.py`는 문법을 확인한다.

실제 네 신호 수집, 제품별 호환성, 브라우저와 성능 측정은 이 사전 조건 시험에서 수행하지 않았다.

## 2026-12-18 비교 계획과 실행 차단 조건

[#103](https://github.com/DDINGJOO/JJAM-TONG/issues/103)의 [비교 계획 v1](../../experiments/multisignal_preflight/comparison-plan-v1.json)은 합성 예제의 허용 여부와 실제 제품 실험의 착수 여부를 분리한다. SHA-256은 `d89cbeb62721d3499fba02ddaab36b05bf2cb7f7f0ef417132e8ac0f9c40f86e`다. 입력과 기대값의 파일 해시, 제안 예산, 네 후보의 차단 상태를 회귀 시험에 고정했다. 입력·예산·후보가 바뀌면 이전 파일을 유지하고 새 버전을 검토한다. 결과를 본 다음 같은 버전의 임곗값을 바꿀 수 없다.

### 신호별 교환 계약

첫 비교의 공통 형식은 `jjamtong.multisignal-comparison-plan.v1`이다. 모든 레코드에는 신호 종류, 원본 참조, 테넌트와 빌드, 관측 시각, 사용 가능 여부를 기록한다. 원본 시각과 수집 시각을 구분하고 시각을 알 수 없으면 값은 null, 이유는 별도 코드로 둔다. 공통 비교기의 관측 시각은 앞서 정한 UTC 형식을 따른다. 원본의 나노초 값은 원래 단위와 함께 보존한다. 정밀도가 다른 값을 반올림해 동일한 원본으로 합치지 않는다.

| 신호 | 제품 비교 입력의 필수 항목 | 선택 항목과 연결 규칙 |
| --- | --- | --- |
| 메트릭 | 지표명·단위·집계 종류·시계열 속성·구간·값 | 표본 참조(exemplar)에 명시된 trace ID만 직접 연결한다. 시계열 속성에 요청 ID를 추가하지 않는다. |
| 로그 | 자원·발생 또는 수집 시각·심각도·수집 설정 해시 | 유효한 trace·span ID는 해당 문맥의 근거다. 본문·비밀값은 비교 입력에서 제외한다. |
| 트레이스 | trace·span ID, 서비스·인스턴스, 시작·종료 시각(ns), 상태 | 부모 ID와 비동기 링크를 구분한다. 중첩된 자식의 경과 시간을 단순 합산하지 않는다. |
| 프로파일 | 표본 종류, 기간, 스택 또는 미해결 사유, 값·단위, 심볼 및 수집기 버전 | CPU·경과·락 대기는 ns, 할당·힙은 바이트로 비교한다. 개수만 있는 표본에서 시간을 만들지 않는다. 실행 문맥이 없으면 시간대 후보로만 표시한다. |

이 표는 후보 어댑터가 지켜야 할 명세다. 합성 평가기는 공통 필드와 연결 규칙의 부분집합만 검사한다. 요청 권한과 테넌트를 매번 확인하고 회수·누락·불일치 시 캐시를 열지 않는다. 연결에는 서비스 인스턴스와 배포 유효 구간, 산출물 해시, 분석 실행과 색인 해시가 필요하다. 소스 탐색 형식 `jjamtong.service-source.v1`을 실행 메서드 색인 `jjamtong.method-index.v1`로 자동 변환하지 않는다. 필수 필드의 의미가 바뀌면 새 주 버전을 사용한다. 첫 비교에서는 v1만 받고 다른 주 버전과 미지원 필드는 원본 참조와 사유를 격리해 기록한다. 두 버전을 함께 지원하는 기간은 0일이며 알 수 없는 값은 성공으로 계산하지 않는다.

### Java 프로파일 확인 범위

macOS 26.6.2 arm64에서 [Amazon Corretto 21.0.11.10.1](https://github.com/corretto/corretto-21/releases/tag/21.0.11.10.1)의 `java -version`과 `jfr metadata`를 실행했다. [JDK 21의 JFR 명령](https://docs.oracle.com/en/java/javase/21/docs/specs/man/jfr.html)과 [OpenJDK 21.0.11의 이벤트 정의](https://raw.githubusercontent.com/openjdk/jdk21u/jdk-21.0.11-ga/src/hotspot/share/jfr/metadata/metadata.xml)를 대조했다. JFR(Java Flight Recorder)은 JVM 실행 중 발생한 이벤트를 기록한다. 다음 판정은 이벤트 정의의 존재를 확인한 수준이다. 제품별 전송·보존·질의는 모두 미확인이다.

| 종류 | 판정 | 확인한 항목과 한계 |
| --- | --- | --- |
| CPU | 부분 | ExecutionSample·ThreadCPULoad를 확인했다. 표본만으로 정확한 요청별 CPU 시간을 알 수 없다. |
| 할당 | 부분 | ObjectAllocationSample은 표본이며 모든 객체의 할당 이력이 아니다. |
| 힙 | 부분 | GCHeapSummary·OldObjectSample을 확인했다. 전체 객체의 보유 경로는 검증하지 않았다. |
| 경과 시간 | 미확인 | ThreadSleep이나 대기 이벤트만으로 모든 스레드의 경과 시간 표본을 대체할 수 없다. |
| 락 | 부분 | JavaMonitorEnter·JavaMonitorWait를 확인했다. 모든 동기화 수단의 대기를 포괄하지 않는다. |

### 후보와 책임

로컬 Docker의 이미지 메타데이터와 기존 Gradle 캐시를 조회해 버전과 해시를 기록했다. 공통 후보 수집기는 OpenTelemetry Collector Contrib 0.162.0이고 Java SDK는 1.51.0이다. 이미지는 Linux arm64용이다. 후보 제품을 실행하거나 새 의존성을 추가하지 않았다. 이미지의 라이선스 표지는 배포판 확인의 출발점이며 누락한 값은 null이다. 표지가 있다고 배포 승인으로 해석하지 않는다.

| 후보 | 비교 버전과 원본 책임 | 남은 실행 차단 사유 |
| --- | --- | --- |
| ClickHouse | 26.8.36.3 단독 저장 | 프로파일 변환과 심볼 보존, 배포판 조건 미검토 |
| Elastic | Elasticsearch 9.5.6 단독 저장 | 추가 프로파일 구성, 기능별 이용 조건 미확인 |
| 전문 저장소 | Prometheus 3.15.0, Loki 3.7.8, Tempo 2.10.8, Pyroscope 2.3.2가 각 원본을 보관한다. PostgreSQL 17.11은 참조만 저장한다. | 네 저장소의 버전 호환, 시간 정렬과 인가 전달 미검증 |
| 연합 조회 | 기존 공급자가 원본을 관리한다. PostgreSQL 17.11은 참조만 저장한다. | 공급자·버전·권한·만료 동작 미지정 |

전 후보에서 응답 캐시를 끄고 신호별 입력의 보유 목표는 1시간으로 맞춘다. 후보별 원본 보존과 복구 가능 여부가 다르면 해당 기능을 미지원으로 기록한다. 사람의 독립 기대값, 필수 프로파일 지원, 실제 어댑터와 배포판 검토를 확인하기 전까지 네 후보 모두 실행 금지 상태다.

### 첫 로컬 최소 실험의 수치 예산

- 후보 하나씩 CPU 4코어·메모리 8GiB·디스크 8GiB의 같은 총량 안에 앱·수집기·저장소를 둔다. 단일 개발 장비에서 시작하는 비교 상한이다. 제품의 최소 사양은 정하지 않았다.
- 서비스 두 개를 인스턴스 두 개씩 실행하고 전체 초당 요청 20개를 보낸다. 동시 질의 네 개로 60초 구간의 집계, 단일 트레이스, 로그 검색, 프로파일 비교를 나눠 수행한다. 서로 다른 배포 버전과 비동기 분기를 동시에 구분할 최소 구성이다.
- 메트릭은 활성 시계열 200개를 10초마다 기록하고 분당 10개를 교체한다. 데이터 포인트는 256바이트 이하다. 로그는 초당 40건에 각 512바이트 이하, 스팬은 초당 100건에 각 1,024바이트 이하로 정한다. 요청마다 루트와 네 자식을 두고 속성 합은 스팬당 512바이트 이하다. 로그·스팬은 전량 수집한다. 프로파일은 인스턴스당 초당 10표본에 각각 512바이트 이하다.
- 60초 예열, 정상 300초, 두 배 부하 60초, 저장소 중단 30초, 복구 120초를 차례로 적용한다. 정상 구간에 메트릭 수집 주기를 30회 포함하고 중단 길이의 네 배를 복구에 준다. 각 구간의 분모를 따로 둔다.
- 수집을 끈 동일 업무 부하와 비교해 앱 CPU 증가 10%, RSS 증가 128MiB, p95 증가 10%, p99 증가 15%까지를 초기 검토 한도로 정한다. 상위 지연 분포의 변화를 평균으로 가리지 않기 위한 구분이다. 기준값이 0이면 비율을 계산하지 않고 미판정으로 남긴다.
- 수집 p95는 1초, 검색 노출 p95는 3초, 질의 p95는 2초까지로 나눠 전송 지연과 조회 지연을 구별한다. 저장 총량은 2GiB까지로 두고 나머지 디스크는 색인 재작성과 복구 여유로 남긴다.
- 신호별 대기열은 32MiB와 60초 중 먼저 도달하는 값에서 제한한다. 가장 큰 스팬 입력도 두 배 부하 30초에 약 5.9MiB이므로 중단 구간의 전송 오버헤드를 수용할 여유가 있다. 재시도는 1·2·4초 간격으로 최대 세 번이며, 소진 후 미수집을 명시한다. 정상 유실, 원인 불명 유실, 중복 ID의 이중 집계는 각각 0건이어야 한다. 과부하 거절·충돌은 별도로 센다. 중지 요청은 10초, 복구는 120초 안에 끝나야 한다. 이 예산은 운영 서비스 수준 목표가 아니다.

### 사람의 독립 기대값 고정

[입력 도구](../../experiments/multisignal_preflight/record_oracle.py)는 첫 단계에서 위 합성 기대표나 평가기 출력을 읽지 않는다. 기존 답을 보지 않은 사람이 별도 터미널에서 입력 파일만 보고 여덟 사례를 판정한다. 그 뒤 생성된 해시를 별도로 기록하고 두 번째 명령으로만 비교한다. 기존 파일은 덮어쓰지 않는다. 입력 파일 자체는 작성자의 신원을 입증하지 않으므로 독립 작성 사실을 이슈에 별도로 기록한다.

```sh
python3 -B -m experiments.multisignal_preflight.record_oracle .local/expected.json
python3 -B -m experiments.multisignal_preflight.record_oracle .local/expected.json --check "$RECORDED_SHA256"
```

기존 합성 여덟 사례는 공통 조회 경계 시험이다. [아키텍처 계획의 여덟 조사](../OBSERVABILITY-ARCHITECTURE-REVIEW.md#독립-합성-입력과-시나리오-판정표)는 네 신호를 함께 사용하므로, 제품 비교에서는 해당 표의 원본 ID와 금지 관계를 별도로 검증해야 한다. 이 입력 도구의 통과는 실제 화면·후보 조사나 사람 참여의 증명이 아니다.
