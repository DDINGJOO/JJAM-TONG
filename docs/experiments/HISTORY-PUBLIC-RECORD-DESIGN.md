# 이력 공개 record 계약 설계 초안

아래는 **#173의 구현 전 설계 기록**이다. 현재 구현과 실제 시험 범위는 [고정 이력 탐색](../contracts/SERVICE-HISTORY-QUERY.md#고정-이력-탐색)에 기록했다.

이 문서는 현재 로컬 HTTP의 최소
record를 구현 완료로 확대하지 않으며, 의존성·조직 인증·인가·UI를 추가하지 않는다.

## 문제와 현재 경계

`HistorySnapshot`과 `AnalysisSnapshot`은 원본 JSON을 immutable 값으로 보존하고
reader는 복사본을 돌려준다. 반면 현재 transport는 시작 전에 build, artifact, analysis,
trace의 허용 키 집합을 정확히 대조한다. 따라서 알려지지 않은 필드는 원본 reader에는
남을 수 있지만 HTTP에는 나오지 않고 시작이 거절된다. 이 차이는 원본 보존과 공개
projection을 구분하는 안전한 현재 경계이지만, record별 출처·시각·버전 정보를 공개할
정식 경로는 아직 없다.

상위 조회 계약은 각 반환 item과 관계에 stable ID, `status`, provenance envelope를
요구한다. `origin`, `observedAt`, `recordedAt`, `effectiveFrom`, `effectiveTo`, `knownAt`,
정확한 version/hash를 서로 다른 의미로 유지하며, 모르는 시간·종료·버전은 `null`과
reason으로 표현한다. 수집 시각을 유효 시각으로 추정하거나, `AVAILABLE`을 원본의
신뢰성·실행 사실로 바꾸지 않는다.

| 층 | 현재 보존/검사 | 공개 상태 |
| --- | --- | --- |
| reader 원본 | 고정 snapshot의 JSON과 record의 기존 필드 | 원본에 unknown field가 있어도 reader는 삭제하지 않는다. |
| 최소 HTTP transport | 열거한 최소 키만 정확히 허용 | 추가·누락 키는 시작 전 `UNSUPPORTED_HISTORY_HTTP_RECORD`이다. |
| 상위 제안 조회 계약 | item/관계별 status와 provenance envelope | 아직 최소 HTTP record로 구현되지 않았다. |

## 비교한 대안과 결정

| 대안 | 장점 | 거절 또는 보류 이유 |
| --- | --- | --- |
| 원본 record 전체를 HTTP로 복사 | 구현이 작다 | unknown 확장·원본 body/debug/local path를 공개할 수 있어 공개 계약이 없다. |
| 자유 형식 `metadata` map | producer 변화에 유연하다 | 키·중첩·타입·공개 가능 범위가 불명확해 소비자가 version별 의미를 판별할 수 없다. |
| 원본 URL/파일 경로 참조 | 큰 원본을 전송하지 않는다 | local path·credential·원본 접근 권한을 노출하거나, reference 자체를 허위 접근 권한으로 오인할 수 있다. |
| **versioned typed public DTO + 닫힌 extension schema** | 공개 의미와 원본을 분리하고 consumer가 버전을 판별한다 | 새 DTO/adapter와 구조적으로 다른 회귀가 필요하다. 첫 구현 leaf로 제한한다. |

첫 구현은 `jjamtong.history-public-record.v1`이라는 **닫힌 DTO**를 선택한다. 각 공개
record는 기존 최소 식별·관계 필드와 `status`, 그리고 아래 `provenance`만 가진다.
`extensions`는 DTO에 직접 포함하지 않는다. 지원할 확장이 생기면 별도의 namespace,
정확한 version, 허용 키·타입·중첩 상한, 공개 가능 의미를 명세한 뒤 다음 버전에서만
추가한다. 알 수 없는 입력 확장은 원본에 남되 public DTO 생성은
`UNSUPPORTED_HISTORY_PUBLIC_EXTENSION`의 비성공 결과로 남긴다. 빈 `metadata`나
확장을 삭제한 `AVAILABLE`로 바꾸지 않는다.

```json
{
  "schema": "jjamtong.history-public-record.v1",
  "record": { "buildId": "…", "changeId": "…", "repositoryId": "…", "artifacts": [] },
  "status": { "state": "AVAILABLE", "reasons": [] },
  "provenance": {
    "origin": "synthetic-history-fixture",
    "observedAt": null,
    "recordedAt": "2026-01-01T00:00:00Z",
    "effectiveFrom": null,
    "effectiveTo": null,
    "knownAt": "2026-01-01T00:00:00Z",
    "version": "fixture-v1",
    "reasons": ["OBSERVED_AT_UNKNOWN", "EFFECTIVE_TIME_UNKNOWN"]
  }
}
```

`origin`은 allowlist한 논리 출처 식별자이며 URL, 로컬 경로, 요청 body, credential이
아니다. 시간은 UTC RFC 3339 `Z` 형식 또는 `null`이다. `null`은 각 필드의 reason 없이는
허용하지 않는다. `observedAt`은 관측 시각, `recordedAt`은 플랫폼이 기록한 시각,
`effectiveFrom`/`effectiveTo`는 주장한 유효 구간, `knownAt`은 그 근거를 알게 된
시각이다. 이 값들은 서로 대체하지 않는다. `version`은 입력 schema/producer version 또는
정확한 content hash를 명시적으로 표현하며, 추정해서 채우지 않는다.

공개 DTO는 원본 snapshot의 ID·digest와 현재 response `selection`을 계속 사용한다. 이는
원본 자체를 받을 권한·경로가 아니라, 반환 근거를 다시 선택할 식별자다. host scope가 없거나
제한 상태가 관련 record에 있으면 #174의 기존 우선순위를 유지하고 공개 DTO·원본 참조·숨긴
이유를 만들지 않는다.

## 구현 전 판별 회귀

다음 검사는 DTO/adapter를 만들기 **전에** 독립 expected value로 고정한다. 모두 실제
loopback HTTP consumer까지 확인하되, UI 변경이 없으므로 브라우저 QA는 해당 없음으로 기록한다.

| 사례 | 기대 판정 |
| --- | --- |
| 이름·모듈 배치가 다른 두 build 입력 | 같은 구조 규칙으로 각 exact ID와 provenance를 반환하며 fixture 이름을 분기하지 않는다. |
| `observedAt` 미상, `recordedAt`만 존재 | `observedAt: null`과 `OBSERVED_AT_UNKNOWN`; recorded 시각을 복사하지 않는다. |
| 중첩 unknown metadata 또는 배열/객체의 잘못된 타입 | 원본 bytes는 유지하고 public projection은 고정 non-success; HTTP 성공 빈 목록이 아니다. |
| 선택 version이 없거나 hash/version이 충돌 | `UNRESOLVED`와 reason; 최신 snapshot이나 다른 version으로 대체하지 않는다. |
| artifact/analysis/trace의 잘못된 상위 관계와 같은 build 재분석 | 기존 exact join·재분석 분리를 유지하고 provenance가 관계를 성공으로 승격하지 않는다. |
| 관련 record의 제한 상태 | `AUTHORIZATION_RESTRICTED`, 빈 items, 숨긴 ID·count·origin·시간·extension을 노출하지 않는다. |
| body/debug/error에 source body·로컬 path·credential 모양 값 | DTO validator가 값이나 원본을 반사하지 않고 안정 코드만 반환한다. 이는 비밀 탐지 기능이 아니다. |
| 공개 응답 변조 뒤 같은 cursor 재조회 | 저장한 원본/다음 page가 변하지 않는다. |

기존 세 GET, strict query/cursor, atomic startup, host scope와 최소 profile의 회귀도 함께
실행한다. HTTP 200의 non-success `status`는 product 성공이 아니다.

## 소비자와 다음 leaf

에이전트는 각 public record의 exact selection, schema, status, provenance와 제한을
구조화해 받아야 한다. 사람용 화면은 아직 범위 밖이다. 후속 UI가 생기면 요약에는 origin과
알려진/미상 시간의 의미를 보이고, 상세에서 reason과 exact version을 복구하는 흐름을 별도로
브라우저 검증한다.

독립 architect/critic 검토가 이 설계를 통과하면 다음 leaf는
`jjamtong/tools/service_analysis/history.py`, `jjamtong/tools/evidence_web/history_transport.py`, 해당 unit/HTTP
consumer 시험, 이 계약 문서의 구현 상태를 소유한다. 그 leaf는 public DTO가 원본을 변형하지
않고 실제 HTTP에서 조회되는지 증명해야 하며, 새 의존성·조직 인증·인가·UI를 추가하지 않는다.

## 근거와 한계

- reader의 immutable snapshot/복사 경계: `jjamtong/tools/service_analysis/history.py`.
- 최소 공개 필드의 시작 전 거절: `jjamtong/tools/evidence_web/history_transport.py`.
- 현재 세 GET·cursor·host scope: `docs/contracts/SERVICE-HISTORY-QUERY.md`.
- 상위 envelope 제안: 같은 계약의 공통 요청·응답 절.

이 설계는 합성 로컬 snapshot을 위한 공개 projection 제안이다. 실제 원격 수집, 원본
authorization, 확장 namespace 등록, 전체 이력 UI, 운영 비밀 탐지와 엔터프라이즈 인증을
지원 완료로 주장하지 않는다.
