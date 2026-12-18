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

`fixture-v1.json`의 `validSyntheticManifest`는 이 타입 규칙을 증명하는 작은 양성 사례일 뿐이다. `a…a`/`b…b` hash는 해당 순수 함수의 호출자 제공 oracle을 검증하기 위한 합성 값이며 실제 후보·제품 버전·예산의 고정이나 채택이 아니다. 실제 버전, 환경, 하드웨어, 예산 및 선정 근거는 parent #103에서 아직 미완료다.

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

이 결과는 실제 네 신호 수집, 제품 후보 지원, 백엔드, 브라우저, 성능, 실제 버전/환경/예산 또는 parent #103의 성능 조사가 실행되었음을 보이지 않는다. 그 항목들은 계속 미완료다.
