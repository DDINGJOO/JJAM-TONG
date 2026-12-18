# 서비스 변경 이력과 정확한 실행 근거

상태: **제안 요구사항**. #155의 읽기 전용 탐색 계약 초안이며, 서비스
카탈로그·GitHub 수집·새 저장소·인가·이력 화면을 구현했다는 뜻이 아니다. 현재
`/service-analysis`는 명시한 한 서비스 분석본의 `current`/`baseline`과 같은 빌드의
Trace만 조회한다. 별도 [고정 이력 탐색](../contracts/SERVICE-HISTORY-QUERY.md#고정-이력-탐색)에서 로컬 서비스 목록과 PR(Pull Request, 변경 제안)·커밋 이력, URL 복원을 지원한다.

## 목표와 구분

사람과 에이전트는 논리 서비스에서 변경 이력(PR 또는 커밋), 정확한 빌드·분석본,
API·메서드, 그 빌드에서 실제 수집한 Trace(요청 실행 묶음)로 좁혀 이동한다.
정적 그래프·변경 비교·SBOM(Software Bill of Materials, 소프트웨어 구성 목록)은
빌드·분석본 범위 근거이며 Trace마다 복제하지 않는다. Trace 상세는 실제 요청·span과
Trace 범위 로그를 보이고, 정확한 빌드 근거로만 링크한다.

이 요구는 이름·파일 경로나 최신 브랜치로 연결을 추정하지 않는다. 소스 선언만 있는
분석은 `SOURCE_ONLY_UNVERIFIED`이며, 검증된 실행 빌드나 배포·실행 근거가 아니다.
PR은 빌드의 정식 식별자가 아니며 PR 없는 커밋도 이력에 남는다.

## 식별과 관계

모든 opaque ID는 플랫폼이 발급하거나 원본 어댑터가 안정적으로 보존한 식별자다. 표시
이름은 사람이 읽는 보조 정보이며 조인 키가 아니다. URL에는 opaque ID와 허용된 snapshot
ID만 넣고 토큰·서명·로컬 경로·원본 URL의 자격 증명을 넣지 않는다.

| 대상 | 안정 식별과 필수 근거 |
| --- | --- |
| 서비스 | `serviceId`, 조직/테넌트 범위, 표시명, 출처, 유효 시간과 `knownAt` |
| 저장소 | `repositoryId`, 원본 종류·범위·정규화 원본 참조(비밀 제외), 출처 |
| 서비스-저장소 연결 | 별도 `serviceRepositoryLinkId`; 다대다이며 역할·경로 범위·유효 시간·출처·신뢰 상태를 보존 |
| 변경 | `changeId`; `kind=PR|COMMIT`, `repositoryId`, commit SHA, 원본 참조와 수집 시각 |
| 빌드 | `buildId`, `repositoryId`, revision SHA, 외부 build 식별자와 출처; revision만으로 합치지 않음 |
| 모듈·산출물 | `moduleId` 및 빌드 안의 `artifactId`; 논리 모듈, artifact SHA-256, 유형·상태를 보존 |
| 분석 | `analysisRunId`, `indexSha256`, analyzer/schema/config 버전·해시와 입력 snapshot SHA. `analysisRunId`가 이 계약의 분석 실행 식별자다. |
| API·메서드 | 정확한 분석 ref 안의 불변 ID; 정적 후보임을 함께 표시 |
| Trace | `traceRef`와 수집원·수집 범위·정확한 build/analysis ref; Trace ID만으로 다른 빌드와 결합하지 않음 |

하나의 저장소는 여러 서비스를 포함하고, 한 서비스는 여러 저장소를 사용할 수 있다.
모듈 이동·이름 변경은 별도 매핑 근거에 이전/이후 `moduleId`, 이전/이후 경로 범위,
`origin`, `observedAt` 또는 `recordedAt`, 유효 시간과 `knownAt`을 보존한다. 이름이나
경로만으로 모듈 동일성을 추정하지 않는다. 하나의 커밋에는 여러 빌드·산출물이 가능하고, 하나의 빌드는
서로 다른 analyzer/schema/config으로 재분석될 수 있다.

PR의 head/base와 merge·squash·rebase 결과 commit 연결은 원본이 증명한 edge만 기록한다.
확인하지 못한 edge는 `UNRESOLVED`이며, 제목·브랜치·시간이나 최신 브랜치로 추론하지
않는다. commit은 PR 없이도 이력의 독립 변경이다.

## 조회 상태·시간·비공개 범위

각 레코드와 관계는 stable ID, `status {state, reasons}`, `origin`, `observedAt` 또는
`recordedAt`, `effectiveFrom`/`effectiveTo`, `knownAt`, 버전/해시를 담은 envelope를 갖는다.
알 수 없는 시각·유효 종료·버전은 임의 날짜나 값으로 채우지 않고 해당 필드를 `null`로
반환하며 `reasons`에 이유를 넣는다. 선택 snapshot은 immutable catalog/history/analysis
snapshot의 정확한 ID와 해시를 가리킨다. 이후 수집·정정은 선택 결과를 바꾸지 않는다.

| 상태 | 뜻 |
| --- | --- |
| `AVAILABLE` | 선택 snapshot에서 허용된 근거를 반환했다. 완전성 보장은 아니다. |
| `NOT_COLLECTED` | 이 종류를 수집하지 않았거나 선택 snapshot에 없다. |
| `MISSING` | 수집 범위 안에서 필요한 참조가 없다. 전체 부재의 증거가 아니다. |
| `PARTIAL` | 알려진 결과가 있으나 수집·해석·표시 범위가 불완전하다. |
| `STALE` | freshness 정책 또는 마지막 확인 시각 기준이 지났다. 정책·시간을 반환한다. |
| `UNRESOLVED` | 정확한 관계 또는 버전을 판정할 수 없다. 다른 build/analysis ref의 Trace에는 `BUILD_OR_ANALYSIS_MISMATCH` reason을 함께 반환한다. |
| `AUTHORIZATION_RESTRICTED` | 권한 문맥상 보이지 않는다. 숨긴 ID·개수·충돌을 노출하지 않는다. |
| `HIDDEN_BY_VIEW` | 사용자가 선택한 화면 필터로 숨겼다. 원본 부재와 다르다. |
| `TRUNCATED` | 서버 상한 또는 페이지 경계로 일부만 반환했다. 상한·계속 방법을 반환한다. |

요청에는 명시적 `authorizationContextRef`가 필요하다는 요구를 보존한다. 이 값의 해석,
인증, 권한 부여와 감사는 아직 구현되지 않았다. cursor를 Base64로 인코딩하거나 opaque
cursor를 발급하는 행위는 인가가 아니며, cursor에는 허용 범위 밖 ID를 넣지 않는다.

## 사람·에이전트 흐름과 현재 화면 경계

기존 서비스 분석 화면은 단일 분석본을 다룬다. 제안 서비스 화면에서는 서비스
선택 뒤 변경 이력의 페이지와 필터를 보여 주고, 선택한 변경에서
정확한 빌드·분석본 후보로 이동한다. 빌드 화면은 정적 비교/그래프/SBOM과 **BUILD 범위**
로그를 표시한다. Trace 상세는 실제 요청/span, 수집 상태와 **TRACE 범위** 로그를 표시하고
그 Trace의 exact build/analysis로 링크한다. 같은 빌드 로그나 SBOM 구성요소를 해당 요청의
실행·원인으로 승격하지 않는다.

에이전트는 같은 흐름을 작은 읽기 페이지로 요청하며, snapshot·상태·상한·원본 참조와
정확한 ID를 받는다. 인간 탐색은 표시명·비교·깊은 링크의 복원을 쓰고, 에이전트는 표시명
검색 결과를 identity로 오인하지 않는다. 현재 `current`/`baseline`은 한 workspace 내부
별칭일 뿐 서비스 카탈로그 또는 전체 이력 선택자가 아니다.

## 후속 구현 슬라이스와 의존성

1. 불변 서비스/저장소/연결과 catalog snapshot 읽기는 [로컬 카탈로그 계약](../contracts/SERVICE-REPOSITORY-CATALOG.md)으로 구현·검증한다. `jjamtong.tools.service_analysis.catalog`는 호출자가 고정한 바이트·snapshot ID·SHA-256·테넌트 범위와 명시 ID만 읽는다. 공통 출처·시간·버전·상태와 연결 신뢰를 보존하고, 입력 변조·잘못된 참조를 거부한다. JSON·사람용 CLI는 이 로컬 reader를 사용하며, 실제 수집·인증·인가·서비스 이력 웹 화면은 별도다. 이전의 축소 입력 형식은 수락 전 계약 보완으로 교체했으며 자동 추정해 수용하지 않는다.
2. `jjamtong.tools.service_analysis.history`는 catalog/history/analysis 세 고정 snapshot을 함께 읽는 제한된 로컬 reader다. 같은 commit의 서로 다른 build/artifact, 같은 build의 재분석, source-only와 잘못된 Trace 상위 관계를 stable ID·정확한 `analysisRunId`/`indexSha256`로 구분한다. 이 구현은 합성 입력만 읽으며 PR 증명·원격 수집·cursor·HTTP·조직 인가를 제공하지 않는다.
3. GitHub 등 원본별 change/commit 수집 어댑터와 proven-edge 저장을 구현한다. 원본 권한,
   보존 및 재확인·변경 알림 계약이 선행한다.
4. build/artifact/analysis catalog을 기존 build·analysis 메타데이터와 정확히 연결하고
   source-only 상태와 재분석을 시험한다.
5. 아래 제안 query 계약의 backend를 snapshot·cursor binding·인가와 함께 구현한다.
6. 서비스 이력 UI와 browser QA(정상·빈·제한·부분·오래됨·작은 화면·깊은 링크)를 수행한다.
   현 current/baseline UI를 서비스 이력 UI로 표시하지 않는다.

이 요구는 자동 GitHub 온보딩, 실제 서비스 목록·이력, 지속 Trace 수집, enterprise 인가 또는
전체 플랫폼 아키텍처의 채택을 주장하지 않는다.
