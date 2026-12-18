# 서비스 이력 읽기 조회 계약 v1 초안

상태: **#162의 로컬 reader·#168/#170의 Python 조회 경계와 #171의 로컬 HTTP 구현 + 후속 endpoint 제안**. 이 문서는
`/api/service/*`의 현재 API를 확장하거나 대체하지 않는다. `jjamtong.tools.service_analysis.history`는
호출자가 고정한 catalog/history/analysis 세 snapshot의 정확한 바이트·SHA-256·테넌트와
stable ID만 읽는다. `history_http`는 이 reader 위에서 호스트가 주입한 범위와 메모리 내 cursor를
검사한다. #171은 별도 loopback listener에서 세 GET만 연결한다. 독립 검토와 #174의 제한 상태
전파 검증을 포함한 인수 근거는 각 이슈에 기록한다. 별도의 [고정 이력 탐색](#고정-이력-탐색)은 명시한 로컬 자료를 조회한다. 원격 수집과 조직 인증·인가는 지원하지 않는다.
현재 웹 API는 단일 workspace의 `current`/`baseline`과 명시한 runtime binding만 읽는다.
기존 최소 전송 계약, 공개 레코드 형식과 후속 제안을 구분한다.

## 현재 구현한 Python 조회 경계

`HistoryHttpBoundary.query(endpoint, resource_id, request)`는 `change-builds`,
`build-analyses`, `trace` 세 내부 연산을 기본으로 지원한다. 호출자는 reader의 정확한 세 snapshot
선택과 `authorizationContextRef`를 전달한다. 참조 문자열만으로 권한이 생기지 않으며,
호스트가 만든 `HostLocalScope`의 테넌트와 참조가 일치해야 한다. 이 검사는 조직의 인증·인가
시스템을 대신하지 않는다.

현재 정렬은 `id:asc`만 지원하고, `filter`는 생략하거나 빈 객체여야 한다. 비어 있지 않은
필터를 보내면 `INVALID_HISTORY_QUERY`로 거절한다. 페이지 크기는 기본 25, 최대 100이다.
cursor는 해당 프로세스의 메모리에 저장되며 연산·대상 ID·세 snapshot·호스트 범위·정렬·페이지
크기에 결속한다. 응답의 중첩 객체를 수정해도 저장한 다음 페이지나 같은 cursor의 재조회가
바뀌지 않아야 한다. 프로세스 재시작 뒤 복원하거나 여러 서버가 cursor를 공유하는 기능은 없다.
cursor는 각 `query` 시작 시 만료 항목을 정리한다. 기본 보관 예산은 살아 있는 페이지 조회
세션 128개와 직렬화한 `binding/result/expiresAt` 합계 1,048,576 byte다.
`max_retained_cursors`는 continuation 문자열 수가 아니라 이 세션 수를 제한한다. 세션마다
고정 결과와 원래 만료 시각을 한 번 저장하고, 이후 페이지는 같은 결과를 사용한다. 따라서
세션 한도가 찬 뒤에도 이미 수락한 조회는 추가 보관량 없이 다음 페이지로 진행한다. continuation은
임의 세션 ID·offset·프로세스 내부 무결성 서명으로 검증하며 원본·snapshot·권한 참조를 담지 않는다.
페이지를 읽어도 만료가 연장되지 않고 이전 cursor 재조회는 같은 페이지를 반환한다.
길이·ASCII 문법·무결성 검사를 통과하지 못한 continuation은 비성공으로 거절한다. 다른 offset
표현을 같은 숫자로 보정해 서명을 수락하거나 잘못된 입력의 변환 예외를 호출자에게 내보내지 않는다.
새 세션의 발급은 두 예산을 함께 검사하는 원자 작업이며, 거절할 때 살아 있는 세션을 지우지 않는다.
호스트는 양의 정수로 더 작은 예산을 설정할 수 있다. 잘못된 보관 설정은
`INVALID_CURSOR_RETENTION`, count/byte 예산 초과는 `CURSOR_CAPACITY_EXCEEDED`이며 성공한 빈
페이지로 바꾸지 않는다. 정리된 세션의 ID는 같은 개수 상한의 tombstone에 남겨 해당 marker를
보관하는 동안 `CURSOR_EXPIRED`를 반환한다. marker가 제거되거나 알 수 없는 token은
`CURSOR_SCOPE_MISMATCH`다. 바이트 예산은 직렬화한 세션 내용의 한도이며 Python 객체·키·서명 키·
tombstone의 실제 메모리 크기를 측정한 값이 아니다. 이는 프로세스 내 합성 경계의 보관량
계약이지 heap/RSS, 처리량, HA, 여러 서버의 공유 수용량 측정이 아니다. 이를 선행 조건으로 한
실제 로컬 HTTP 연결은 [#171](https://github.com/DDINGJOO/JJAM-TONG/issues/171)에서 다룬다.

`safe_deep_link`는 호스트 범위와 snapshot뿐 아니라 해당 연산에서 대상이 실제로 조회되는지도
검사한다. 성공할 때만 상대 경로를 반환하고, 없거나 권한이 맞지 않는 대상을 성공 링크로
만들지 않는다. 이 상대 경로를 처리할 웹 라우트와 snapshot 복원 기능은 후속 구현이 필요하다.

이 구현의 검증과 남은 범위는 [#168](https://github.com/DDINGJOO/JJAM-TONG/issues/168)에
기록한다. 아래 공통 계약의 전체 envelope와 후속 endpoint는 최소 전송 구현을 넘어서는 요구다.

## 로컬 HTTP의 최소 전송 계약

`jjamtong.tools.evidence_web.history_main`은 명시한 manifest의 catalog/history/analysis를 시작 시 한 번
고정한다. 기존 PostgreSQL workspace 서버와 별도 프로세스이며 `current`나 최신 브랜치를 조회하지
않는다. schema는 `jjamtong.local-history-http-manifest.v1`이다. manifest의 필드, 실행 방법과
호출 예시는 [조회 서버 README](../../jjamtong/tools/evidence_web/README.md#별도-로컬-이력-http-조회)에 둔다.
manifest는 64 KiB, 각 snapshot은 4 MiB 이하이며, Unix의 no-follow·directory FD·nonblocking open
기능으로 파일을 읽는다. 필요한 기능이 없거나 파일 종류·크기·읽기 전후 식별·ID·SHA·tenant 검사가
실패하면 시작하지 않는다. 네트워크 파일 시스템의 원자성이나 여러 서버의 동기화를 보장하지 않는다.

현재 연결한 경로는 다음 세 개다.

| GET 경로 | 결과 |
| --- | --- |
| `/api/history/changes/{changeId}/builds` | 선택한 변경에 연결된 빌드·산출물 |
| `/api/history/builds/{buildId}/analyses` | 선택한 빌드의 독립 분석 실행 |
| `/api/history/traces/{traceRef}` | 정확한 빌드·분석본이 일치하는 Trace 참조 |

필수 query는 `authorizationContextRef`와 세 prefix `catalogSnapshot`, `historySnapshot`,
`analysisSnapshot` 각각의 `.snapshotId`, `.digestSha256`, `.tenantId`, 총 10개다. 호출자 값을
호스트의 선택으로 덮지 않는다. 선택 필드는 `pageSize`, `sort`, `cursor`, `filter`다. `filter`는
JSON 객체 문자열이며 생략하거나 `{}`만 지원한다. 비어 있지 않은 객체와 지원하지 않는 정렬은
조회 비성공이다. path와 raw query는 ASCII이며 percent-encoded 값은 strict UTF-8로 한 번 해석한다.
path는 escape·추가 세그먼트·trailing slash를 허용하지 않는다. target은 8,192자, query는 15개,
key는 64자, 각 raw/decoded 값은 2,048자가 상한이다. 중복·unknown key와 빈 값은 거절한다.
`pageSize`는 0 또는 1~9자리 정수의 정규 표기만 읽는다. 음수는 `-` 뒤에 0이 아닌 숫자로
시작하며 `+1`, `01`, `-0`, 소수 표기는 거절한다. 읽은 값이 1~100 밖이면 조회 비성공으로 남긴다.

전송 문법 오류는 HTTP 400, 알 수 없는 경로는 404다. 문법이 맞는 요청의 누락·미수집·버전/범위
불일치·cursor/예산 거절은 HTTP 200의 `status.state/reasons`로 구분한다. 200 자체를 조회 성공으로
판정하지 않는다. Host/Origin/cross-site 제한은 403, POST/PUT/PATCH/DELETE/OPTIONS/HEAD는 405, 응답 상한은 413,
동시 연결 상한은 503이다. no-store·nosniff·same-origin 정책을 유지한다.

최소 공개 record 필드는 build의 `buildId/changeId/repositoryId/artifacts/status`, artifact의
`artifactId/sha256/status`, analysis의 `analysisRunId/buildId/indexSha256/status`, trace의
`traceRef/buildId/analysisRunId/indexSha256/status`다. 추가·누락 필드는
`UNSUPPORTED_HISTORY_HTTP_RECORD`로 시작 전에 거절하며, 원본을 지운 성공으로 바꾸지 않는다.
출력 record와 응답 상태의 근거가 되는 change의 status는 `state/reasons`만 지원한다.
reason은 `[A-Z][A-Z0-9_]{0,127}` 코드 최대 32개다. 이는 값의 비밀 여부를 탐지하는 기능이 아니다.
발행하는 의미 값의 안전성은 신뢰하는 로컬 호스트의 책임이다.

기존 최소 형식에는 레코드별 출처와 시각이 없다. [고정 이력 탐색](#고정-이력-탐색)에서 별도로 지정한다.

### 공급된 제한 상태의 전파

[#174](https://github.com/DDINGJOO/JJAM-TONG/issues/174)는 이미 입력에 표시된
`AUTHORIZATION_RESTRICTED`를 전파한다. 빌드 목록은 catalog/history, 분석 목록과 Trace는
analysis까지 포함한 관련 collection의 제한을 대상 조회 전에 확인한다. 선택한 change·repository·
build/artifact·analysis·Trace의 실제 참조 관계에 제한이 있으면 join·정렬·페이지 나누기 전에
고정 사유 `AUTHORIZATION_RESTRICTED`와 빈 `items`를 반환한다. 알고 있는 제한은 부모 누락이나
빌드/분석 불일치보다 먼저 판단한다. 제한된 항목이 다음 페이지에 있어도 cursor나 숨긴 항목 수를
공개하지 않는다. 호출자가 이미 지정한 snapshot 선택은 유지하며 숨긴 record의 진단은 반사하지 않는다.

관계가 없는 다른 변경/빌드의 제한은 선택 범위에 섞지 않는다. 빌드 목록이 읽지 않는 analysis
collection의 제한도 빌드 목록을 막지 않는다. 이 동작은 조직 권한을 계산하거나 회수하는 기능이
아니다. 다른 상태의 일반적인 전파 정책과 현재 권한 체계의 구현은 별도 요구로 남아 있다.

## 고정 이력 탐색

[#173](https://github.com/DDINGJOO/JJAM-TONG/issues/173)의 공개 레코드 형식은
[#162](https://github.com/DDINGJOO/JJAM-TONG/issues/162)의 에이전트 조회와
[#163](https://github.com/DDINGJOO/JJAM-TONG/issues/163)의 화면에 같은 근거를 전달한다.
기존 로컬 manifest 최상위에 `"profile": "jjamtong.history-public-record.v1"`을 명시할 때만
활성화한다. 형식과 합성 입력 예제는 [소비자 시험](../../jjamtong/tools/evidence_web/test_history_public.py)의
`manifest_at`에서 확인할 수 있다. 세 원본의 내용이 달라지면 변경한 파일의 SHA-256도 다시 고정해야 한다.

```sh
python3 -m jjamtong.tools.evidence_web.history_main --manifest ./chosen.manifest.json --port 28741 --browse
```

단일 운영자가 통제하는 로컬 환경의 합성 데이터로만 실행한다. `--browse`를 지정하면
`http://127.0.0.1:28741/`에서 화면을 열 수 있다. 이 옵션은 같은 서버의
`GET /api/history/context`로 현재 선택 정보와 **공개 가능한** 범위 참조
`authorizationContextRef`를 로컬 클라이언트에 제공한다. 이 참조에는 자격 증명을 넣지 않는다.
사용자 인증이나 조직 권한을 제공하지 않으며, 다른 로컬 사용자가 접근할 수 있는 환경에서
민감한 자료를 열어서는 안 된다. 옵션을 생략하면 화면과 이 경로를 제공하지 않는다.

기존 세 요청에 다음 경로를 더한다. 모든 목록 요청에는 기존과 같은 스냅샷 식별자와 범위 참조가 필요하다.

| 경로 | 응답의 의미 |
| --- | --- |
| `GET /api/history/services` | 표시 이름이 같은 서비스도 명시적 서비스 ID로 구분한다. 자유 형식의 표시 이름은 공개하지 않는다. |
| `GET /api/history/services/{serviceId}/changes` | 명시적 서비스·저장소 연결 ID에 속한 변경만 반환한다. 같은 저장소를 공유해도 커밋이나 이름으로 다른 서비스에 연결하지 않는다. |
| `GET /api/history/analyses/{analysisRunId}/entries` | 고정된 분석 실행과 색인 해시 안에서 모듈, API와 메서드의 식별자를 조회한다. |

공개 항목은 `schema`, `record`, `status`, `provenance`를 갖는다. 자료 제공자가 지정한
출처만 허용하며 정의는 [검증기](../../jjamtong/tools/service_analysis/history_public.py)의
`_ORIGINS`에 있다. 시각은 UTC의 실제 날짜와 시간으로 검증한다. 모르는 시각은
`null`과 필드별 사유로 표시한다. 유효 구간 양끝이 모두 미상일 때는
`EFFECTIVE_TIME_UNKNOWN` 한 개로도 표시할 수 있다. 버전은 `v3.1` 같은 생산자 버전 또는
64자리 SHA-256으로 제한하며 카탈로그는 기존 `catalogRevision` 식별자를 유지한다.
버전이 미상이면 `VERSION_UNKNOWN` 사유와 함께 미해결 상태로 남긴다. 공개 형식에서 지원하지
않는 확장이나 잘못된 관계는 시작 전에 거부한다. 원본을 수정하거나 오류에 입력 내용을 싣지 않는다.
의미상 공개 가능한 식별자를 지정하는 책임은 발행자에게 있다.

PR(변경 제안)은 `integration`에 원본이 확인한 MERGE·SQUASH·REBASE 방식과 대상·기준·결과 커밋을
기록하고 결과와 변경의 정확한 해시가 일치해야 한다. 연결을 확인하지 못하면 `null`과 미해결 상태를
남긴다. 독립 커밋은 별도 항목이다. 빌드 사이에서 모듈 배치가 바뀌면 해당 빌드의 산출물에
명시된 모듈 ID로 제한한다. 이전 모듈과의 동일성은 추정하지 않는다. 분석본에 연결된 그래프,
소프트웨어 자재 명세서(SBOM)와 로그는 BUILD 범위의 참조다. 별도로 입력한 Trace는 빌드와
분석 실행, 색인 해시가 모두 일치해야 TRACE 범위의 로그 참조를 보여준다. 이력 화면은
참조를 대조하며 원시 로그나 전체 그래프, 개별 메서드의 실행 사실을 제공하지 않는다.

브라우저는 한 번에 25개를 조회한다. 주소의 `#` 뒤에 세 스냅샷과 범위의 지문 및 선택한
상위 항목과 색인의 ID를 보관한다. 페이지 커서와 범위 참조를 주소에 보관하지 않는다.
뒤로 가거나 주소를 다시 열 때 각 단계에서 최대 40페이지까지 상위 관계를 재확인한다.
한도를 넘으면 잘린 결과로, 만료된 커서는 만료로 표시한다. 더 최근의 다른 버전으로
대체하지 않는다.

2026-12-18에 Python 단위·로컬 HTTP 시험 91건이 통과했다. Chrome 159에서 합성
스냅샷을 읽는 로컬 서버를 띄워 1440×900과 390×900 화면의 키보드 선택, 뒤로 가기와 재로드,
잘못된 해시·빈 지문·다른 빌드·다른 분석본을 검증했다. 390px에서는 부분 수집·권한 제한·
만료·빈 결과·늦은 응답·조회 상한도 확인했다. HTTP 503과 부분 Trace 응답은 브라우저에서
주입해 시험했다. 원격 수집, 운영 환경 인증, 실제 참여자 평가를 수행한 결과는 아니다.

## 공통 요청·응답

모든 요청은 읽기 전용이고 `authorizationContextRef`, `catalogSnapshot`,
`historySnapshot`, `analysisSnapshot`을 명시한다. 세 snapshot은 immutable ID와 content
digest를 가진다. 서버는 선택과 다른 snapshot을 최신값으로 대체하지 않는다.

`pageSize`는 1~100, 기본 25이다. cursor는 서버가 발급한 opaque 값이며 endpoint, catalog/
history/analysis snapshot의 ID·digest, 정규화 filter, 정렬, pageSize 상한, authorization
context의 안정 fingerprint에 결속한다. 어느 하나가 바뀌면 `CURSOR_SCOPE_MISMATCH`, 만료되면
`CURSOR_EXPIRED`를 반환하고 다른 범위의 결과를 섞지 않는다. 같은 결속 범위에서 만료 전 cursor를
반복 읽는 것은 idempotent하게 같은 페이지를 반환할 수 있다. 일회성 재사용 금지가 필요하면
별도 proposal에서 재시도/새 cursor 발급 방식을 정하며, 이 초안은 backend 동작을 발명하지 않는다.
cursor는 인증·인가 정보가 아니며 Base64 JSON을 인가 수단으로 사용하지 않는다.

응답에는 `selection`, `items`, `page {nextCursor?, pageSize, truncated}`, 응답 `status`,
`provenance`를 넣는다. 각 반환 item과 관계도 stable ID, `status {state, reasons}`, `provenance`
envelope를 가진다. envelope는 `origin`, `observedAt` 또는 `recordedAt`, `effectiveFrom`,
`effectiveTo`, `knownAt`, 정확한 버전/해시를 포함한다. 알 수 없는 시각·유효 종료·버전은 `null`이며
`reasons`가 그 까닭을 설명한다. 응답 provenance는 snapshot ID/digest와 범위·상한을 포함한다.
`AUTHORIZATION_RESTRICTED` 응답은 숨긴 대상의 ID·이름·개수·원본·충돌을 넣지
않는다. 모든 외부 링크는 allowlist한 HTTPS 원본 또는 상대 deep link만 사용하며, URL query에
토큰·서명·로컬 경로·원본 credential을 넣지 않는다.

## 제안 endpoint

| endpoint | 선택/결과 | 경계 |
| --- | --- | --- |
| `GET /api/history/services` | 조직 범위와 표시명 filter; `serviceId`, 상태, 안전한 deep link | 서비스가 없으면 빈 `AVAILABLE`와 `NOT_COLLECTED`를 구분 |
| `GET /api/history/services/{serviceId}/changes` | `kind`, 시간 범위, repository link 역할; PR·commit 목록과 proven edge | PR 없는 commit 유지; commit/PR 이름 매칭 금지 |
| `GET /api/history/changes/{changeId}/builds` | exact change와 artifact/module filter; 빌드·산출물·분석 후보 | PR을 build ID로 사용하지 않으며 source-only를 구분 |
| `GET /api/history/builds/{buildId}/analyses` | build 내 `analysisRunId/indexSha256`, analyzer/schema/config filter | 재분석을 합치지 않음 |
| `GET /api/history/analyses/{analysisRunId}` | exact `indexSha256`; API/메서드 페이지와 build/graph/SBOM 링크 | 정적 후보와 실행 사실을 구분 |
| `GET /api/history/traces/{traceRef}` | exact build+analysis ref와 Trace span/TRACE 로그 링크 | 다른 build/analysis ref는 `UNRESOLVED`, reason은 `BUILD_OR_ANALYSIS_MISMATCH` |

각 항목의 `links`는 `self`, 허용된 다음 단계, `buildEvidence`, `traceEvidence`처럼 의미를
명시한다. `analysis`에서 `traceEvidence`를 만들려면 exact build와 analysis ref가 모두
필요하다. Trace가 존재하지 않거나 권한이 없으면 정적 그래프 결과를 Trace로 대체하지
않는다.

## 핵심 응답 형태

```json
{
  "selection": {
    "serviceId": "svc_opaque",
    "catalogSnapshot": {
      "id": "cat_42",
      "sha256": "..."
    },
    "historySnapshot": {
      "id": "hist_19",
      "sha256": "..."
    },
    "analysisSnapshot": {
      "id": "ana_7",
      "sha256": "..."
    }
  },
  "status": {
    "state": "AVAILABLE",
    "reasons": []
  },
  "items": [
    {
      "buildId": "bld_opaque",
      "status": {
        "state": "AVAILABLE",
        "reasons": []
      },
      "provenance": {
        "origin": "declared",
        "observedAt": null,
        "recordedAt": "2026-11-19T00:00:00Z",
        "effectiveFrom": "2026-11-19T00:00:00Z",
        "effectiveTo": null,
        "knownAt": "2026-11-19T00:00:00Z",
        "version": {
          "artifactSha256": "..."
        },
        "reasons": [
          "OBSERVED_AT_UNKNOWN",
          "EFFECTIVE_TO_OPEN"
        ]
      },
      "revision": {
        "repositoryId": "repo_opaque",
        "commitSha": "..."
      },
      "artifacts": [
        {
          "artifactId": "art_opaque",
          "sha256": "...",
          "type": "jar",
          "status": {
            "state": "AVAILABLE",
            "reasons": []
          },
          "provenance": {
            "origin": "build-adapter",
            "observedAt": null,
            "recordedAt": "2026-11-01T00:00:00Z",
            "effectiveFrom": null,
            "effectiveTo": null,
            "knownAt": "2026-11-01T00:00:00Z",
            "version": {
              "artifactSha256": "..."
            },
            "reasons": [
              "OBSERVED_AT_UNKNOWN",
              "EFFECTIVE_INTERVAL_UNKNOWN"
            ]
          }
        }
      ],
      "analysisRefs": [
        {
          "analysisRunId": "run_opaque",
          "indexSha256": "...",
          "analyzerVersion": "...",
          "schemaVersion": "...",
          "configSha256": "...",
          "status": {
            "state": "AVAILABLE",
            "reasons": []
          },
          "provenance": {
            "origin": "analysis-adapter",
            "observedAt": "2026-11-19T00:00:00Z",
            "recordedAt": null,
            "effectiveFrom": null,
            "effectiveTo": null,
            "knownAt": "2026-11-19T00:00:00Z",
            "version": {
              "indexSha256": "..."
            },
            "reasons": [
              "EFFECTIVE_INTERVAL_UNKNOWN"
            ]
          }
        }
      ],
      "links": {
        "self": "/api/history/builds/bld_opaque"
      }
    }
  ],
  "page": {
    "pageSize": 25,
    "truncated": false
  },
  "provenance": {
    "knownAt": "2026-11-19T00:00:00Z",
    "origin": "declared",
    "snapshots": {
      "catalog": {
        "id": "cat_42",
        "sha256": "..."
      },
      "history": {
        "id": "hist_19",
        "sha256": "..."
      },
      "analysis": {
        "id": "ana_7",
        "sha256": "..."
      }
    },
    "scope": {
      "serviceId": "svc_opaque",
      "operation": "change-builds",
      "normalizedFilters": {}
    },
    "limits": {
      "maxPageSize": 100,
      "pageSize": 25,
      "returnedItems": 1,
      "truncated": false
    }
  }
}
```

이 예시는 형식만 보여 주며 실제 endpoint, 스키마, 인증 또는 저장 구조를 구현한 결과가
아니다. `commitSha`와 digest는 데이터 식별 근거이고 비밀이 아니어야 한다. 원본 참조가
민감할 수 있으면 opaque ref와 권한 검사 뒤의 별도 이동을 사용한다.

## URL 상태 복원

제안 UI는 `serviceId`, `changeId`, `buildId`, `analysisRunId`, `indexSha256`, 페이지 cursor
대신 선택 filter와 immutable snapshot ID를 URL 상태로 복원할 수 있다. 만료된 cursor는 첫
페이지를 조용히 대체하지 않고 재시작 이유를 표시한다. 선택 ID가 권한·snapshot·정확한
상위 관계와 맞지 않으면 deep link를 중단하고 안전한 오류 상태를 반환한다. 이 문서는 현재
UI의 URL 상태 계약 변경을 승인하지 않는다.

## 검증 조건

backend는 다대다 서비스/저장소, PR 없는 commit, 동일 commit의 상이 artifact, 동일 build의
재분석, source-only, 모든 조회 상태, 다른 Trace build/analysis ref, cursor의 endpoint/snapshot/
filter/sort/pageSize/authorization 결속 및 만료를 독립 합성 fixture로 판별해야 한다. UI는 빌드와 Trace 화면의 로그 범위 차이, 정적/실행
근거 차이, 페이지/깊은 링크/오류 복원을 브라우저에서 검증해야 한다.
