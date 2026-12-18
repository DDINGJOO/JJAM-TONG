# 한 Trace에서 서비스별 정확한 코드 버전 조회하기

관련 이슈: [다중 서비스 Trace #180](https://github.com/DDINGJOO/JJAM-TONG/issues/180),
[API·메서드에서 Trace로 이동 #109](https://github.com/DDINGJOO/JJAM-TONG/issues/109).
이 계약은 로컬 조회 서버에서 명시적으로 등록한 서비스들을 연결한다. 운영용 인증·인가나
임의 서비스의 자동 발견을 구현한 결과는 아니다.

## 연결 기준

Trace ID만 같다고 서로 다른 저장 기록을 합치지 않는다. 먼저 사용자가 선택한 API 또는
메서드와 Trace가 현재 화면의 검증된 runtime binding에 속하는지 확인한다. runtime binding은
소스·빌드·저장 범위를 연결하는 명시적 설정이다. 여기에서 얻은 tenant(분리된 저장 범위),
sourceId(수집 출처), 빌드 식별과 SnapshotRef가 등록된 서비스 하나에 정확히 일치해야 한다.
SnapshotRef는 `runId`와 `indexSha256`으로 특정 분석 실행과 인덱스를 가리킨다.

이후 같은 Trace ID를 다른 등록 서비스의 **각기 검증한 범위**에서 조회한다. 각 서비스는
자신의 저장소·리비전·모듈·빌드 산출물·소스와 분석 인덱스를 확인한다. 최신 브랜치나
다른 서비스의 소스를 대신 쓰지 않는다. 처음 선택한 서비스의 검증이 실패하면 다른 서비스의
조회로 대신 성공시키지 않는다.

이 설정은 로컬 운영자가 허용한 조회 대상 목록이다. 조회자가 보낸 tenant·소스 경로·임의
SnapshotRef를 받아 대상을 넓히지 않는다. 같은 tenant만 등록할 수 있으나, 이 검사가 실제
사용자의 조직 소속이나 조회 권한을 인증하지는 않는다.

## 등록 형식

`--federation-config`에 시작 시 읽을 JSON 파일을 지정한다. 아래 경로와 식별자는 형식 예시다.
실제 운영 경로나 자격증명을 공개 설정에 넣지 않는다.

```json
{
  "schema": "jjamtong.runtime-federation.v1",
  "environment": "local-test",
  "members": [{
    "id": "orders",
    "sourceSnapshot": "/explicit/captured/source.json",
    "runtimeBinding": {
      "sourceRoot": "/explicit/clean-source",
      "repository": "https://example.invalid/team/orders.git",
      "revision": "<exact-commit>",
      "module": "orders-http",
      "index": "/explicit/index.json",
      "manifest": "/explicit/manifest.json",
      "artifact": "/explicit/app.jar",
      "tenant": "local-test",
      "sourceId": "orders-otel",
      "ref": {"runId": "<analysis-run>", "indexSha256": "<sha256>"}
    }
  }]
}
```

`runtimeBinding`은 기존 `jjamtong.service-runtime-binding.v1`의 binding 필드에서
`version`만 제외한 형태다. 복수·중첩 소스 루트는 기존 계약의 `sourceRoots`로 명시한다.
서비스 ID와 tenant·sourceId·SnapshotRef 조합의 중복은 거부한다. 설정은 최대 1 MiB,
등록 대상은 1~8개, 대상별 소스 snapshot은 최대 10 MiB다. 각 분석본의 바이트는 서버 시작 시
고정한다. 새 버전 등록과 자동 발견은 별도 갱신 경로가 필요하다.

## 조회와 코드 이동

설정을 켜면 기존 `GET /api/service/runtime-trace` 응답에 `federation`이 추가된다.
`GET /api/service/federated-trace`도 같은 연결을 조회한다. 설정이 없을 때 기존 Trace 상세의
형태와 조회 방식을 유지하고, `federated-*` HTTP 경로는 열지 않는다.

| 조회 필드 | 의미 |
| --- | --- |
| `endpoint_id` 또는 `method_id` | 현재 화면에서 선택한 원본 진입점. 둘 중 하나를 지정한다. |
| `trace_id` | 그 진입점에서 관측한 저장 Trace의 ID |
| `version`, `match` | 기존 소스 버전과 직접 HTTP 경로 관측/메서드 후보 구분 |
| `workspace_generation` | 교체 가능한 workspace의 세대. 오래된 선택은 HTTP 409로 거부한다. |
| `member_id` | 원본 서비스가 맞는지 확인하는 선택적 단언. 조회 대상을 바꾸지 않는다. |

`federation.members`는 서비스별 `buildIdentity`, `ref`, 상태·사유, 저장 spans와 소스
위치를 반환한다. 각 span의 class·method가 선택한 모듈의 선언 하나와 유일하게 맞거나
정확한 signature까지 맞는 경우에만 `sourceMethods`에 넣는다. 오버로드가 여러 개인데
signature가 없으면 `unresolvedSourceMethods`에 후보와 사유를 남기고 확정 이동을 제공하지 않는다.

`GET /api/service/federated-method`와 `GET /api/service/federated-graph`에는 위 원본 선택을
유지하면서 `target_member_id`와 `target_method_id`를 더한다. 서버는 원본 Trace를 재검증하고,
선택한 메서드가 그 서비스의 `sourceMethods`에 포함되는지 다시 확인한다. 관측한 연결이
없으면 `FEDERATION_TARGET_NOT_OBSERVED`로 남긴다.

코드 그래프의 `executionCoverage`는 `STATIC_CANDIDATES_ONLY`다. 관측 메서드에서 출발한
정적 호출 후보이며, 표시한 모든 호출이 이 요청에서 실행됐다는 뜻은 아니다. 관측 parent와
span link도 따로 반환하며 둘을 직접 동기 소스 호출로 바꾸지 않는다.

## 조회 예산과 불확실성

| 경계 | 동작 |
| --- | --- |
| Trace spans | 서비스당 최대 100개, 전체 최대 400개. 원본 서비스 예산을 먼저 확보한다. |
| DB 읽기 | SQL `LIMIT`으로 필요한 상한과 초과 확인용 1개만 읽고, 초과는 `TRACE_SPAN_LIMIT`로 남긴다. |
| 원본 불일치·누락 | `UNRESOLVED`이며 다른 등록 서비스를 대신 조회하지 않는다. |
| 개별 서비스 검증 실패 | 해당 항목은 `MISMATCH`다. 다른 서비스의 정상 근거는 보존한다. |
| 일부 근거만 확인 | 전체는 `PARTIAL`이다. 빈 결과·미등록 대상·미수집을 미실행으로 해석하지 않는다. |
| 화면의 코드 후보 | 최대 선언 20개·직접 후보 30개를 표시하고, 반환된 선언 수와 표시 수를 구분한다. |

등록 목록 밖 서비스 전체를 자동 열거하거나 다른 Trace의 link를 따라 추가 조회하지 않는다.
운영 환경의 조직별 인가 연결, 여러 버전의 자동 등록,
장시간 부하와 응답 크기·동시성 조합은 앞으로 검증한다. 기존 로컬 HTTP 서버의 응답 상한도
적용되며, 이 작은 통합 시험을 엔터프라이즈 수용량 보장으로 확대하지 않는다.

## 로컬 계정별 조회 범위

고정한 소스와 실행 설정을 사용할 때는 `--snapshot`과 `--runtime-config`에
`--accounts`, `--tls-cert`, `--tls-key`, `--service-access`를 함께 지정할 수 있다.
HTTPS는 전송을 암호화하고, [기존 로컬 계정 파일](../../jjamtong/tools/evidence_web/README.md)은
매 요청의 사용자를 확인한다. 서비스 접근 정책은 시작할 때 한 번 읽는다. 정책을 바꾸면
서버를 다시 시작한다. 계정 비활성화는 다음 요청부터 적용된다. 실행 중 분석본이 바뀌는
`--workspace-pointer`와 이 접근 정책을 함께 지정하면 시작을 거부한다.

아래는 `--service-access`에 지정하는 합성 예시다.

```json
{
  "schema": "jjamtong.service-access.v1",
  "tenant": "local-test",
  "users": {
    "viewer": {"runtime": false, "evidenceInputs": false, "peers": []},
    "investigator": {"runtime": true, "evidenceInputs": true, "peers": ["orders"]}
  }
}
```

계정과 현재·기준선의 실행 설정, 등록한 서비스의 테넌트가 일치해야 한다.
정책에 있는 사용자는 고정된 소스 선언과 정적 호출 후보를 열 수 있다. `runtime`은
원본 서비스의 실행 기록과 무결성 대조를, `evidenceInputs`는 같은 빌드의 로그·소프트웨어
자재 명세서(SBOM)를, `peers`는 원본 외에 조회할 수 있는 등록 서비스 ID를 정한다.
여러 모듈의 상태를 한꺼번에 반환하는 수집 상태 조회는 이 모드에서 차단한다.
정책에 없는 계정은 근거를 읽을 수 없다. 권한 설정을 생략한 기존 로컬 모드에는
이 계정별 제어가 적용되지 않는다.

인증 실패는 HTTP 401, 조회 권한 부족은 HTTP 403이다. 원본 조회는 허용되지만
다른 서비스의 조회가 제한되면 원본과 허용된 서비스만 반환한다. 전체 상태는
`PARTIAL`, 사유는 `PEER_ACCESS_DENIED`다. 제한된 서비스의 이름·빌드·메서드·개수를
따로 반환하지 않는다. 원본에 기록된 부모와 링크는 원본의 관측 문맥으로만 취급한다.
권한이 없는 서비스와 존재하지 않는 서비스로 코드 이동을 요청하면 똑같이
`FEDERATION_TARGET_NOT_OBSERVED`를 반환한다.

## 미등록 서비스와 참조 누락

조회 대상과 별도로 예상하는 수집 범위를 명시하려면 등록 설정에 선택 필드
`expectedStreams`를 추가한다. 항목은 최대 8개다. 각 항목의 서비스 `id`와
수집 출처 `sourceId`, 실행 `runId`, 인덱스 해시 `indexSha256`을 대조한다.
예상한 서비스가 없으면 `SERVICE_NOT_REGISTERED`, 등록된 출처나 분석본이 다르면
`BUILD_NOT_REGISTERED`로 전체 결과를 `PARTIAL`로 표시한다. 다른 서비스의 등록
빌드가 기대값과 다르면 그 빌드를 대신 조회하지 않는다. 직접 고른 원본 기록은 자체
검증을 통과한 범위에서 그대로 보존한다. 예상 범위는 새 조회 권한을 부여하지 않는다.

부모 스팬과 스팬 링크는 각각 `observedParents`, `observedSpanLinks`에 남는다.
현재 Trace에서 허용된 대상이 하나로 정해지지 않으면 `PARENT_TARGET_UNKNOWN` 또는
`SPAN_LINK_TARGET_UNKNOWN`을 반환한다. 다른 Trace로 이어지는 링크가 있어도
그 Trace를 조회하지 않는다. 조회에 성공해도 등록 목록 밖의 범위는
`outsideRegistry: UNKNOWN`이다. 서비스 자동 발견과 운영 환경의 조직별 권한 연동은
이 로컬 검증에 포함하지 않는다.

## 검증한 범위

2026년 12월 18일 로컬 HTTPS 서버와 임시 계정 세 개로 확인했다. Chrome 390픽셀 화면에서
소스만 허용한 계정은 실행 근거 조회를 거부하는 안내를, 원본 실행만 허용한 계정은 허용된
서비스 하나와 권한 제한 사유를 확인했다. 1,440픽셀에서 다른 서비스까지 허용한 계정은
두 서비스의 기록을 보고 두 번째 서비스의 코드 그래프로 이동했다. 이 브라우저 시험은
합성 Trace 저장소를 사용했다. 별도 임시 PostgreSQL 17.11에서 다른 Trace의 링크와
같은 ID를 가진 부모가 있어도 현재 Trace에서 부모를 확인했다고 판정하지 않는지 검증했다.


2026년 11월 24일 별도 합성 MSA에서 실제 피드 요청 하나를 실행했다. 자동 수집기가 저장한
기록은 command 13개·projection 7개·query 7개였고, 같은 Trace 상세에서 세 서비스의 정확한
빌드·리비전·SnapshotRef를 대조했다. 서비스별 코드 그래프 HTTP 조회도 확인했다.
소스에 연결된 유일 메서드는 각각 11개·3개·3개다. span 수와 메서드 수는 다른 지표다.

소스 연결의 회귀에는 원본과 다른 Git 저장소·커밋·모듈 배치를 가진 peer를 사용했다. 잘못된
tenant/sourceId, 오래된 workspace 세대, 불일치한 분석본, 오버로드, 등록 순서와 합계 상한,
현재 LiveSourceWorkspace의 실제 메서드 디스패치도 검증했다. 원본의 bounded 조회가 없을 때
무제한 조회로 대체하지 않는다.

실제 저장 기록은 파일 교체와 관측 범위 밖 부모 사유를 가진 `PARTIAL`이다. 이 결과는
중단 기간의 유실 복원이나 전체 서비스 지원의 증거가 아니다. 실행 근거는 Git에서 제외한
`.local/continuation-20261124/federation-http-verification.json`과
`federated-live-detail.json`에 있다. 수집 복구의 범위와 재시작 검증은
[수집 복구 기록](../experiments/TRACE-CAPTURE-RECOVERY.md)을 따른다.
