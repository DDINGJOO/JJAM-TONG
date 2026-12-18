@draft @required
Feature: 서비스에서 변경과 정확한 빌드 및 실제 Trace 근거로 탐색한다
  # #155 제안 행동 명세. 현재 서비스 카탈로그, GitHub 이력 수집, 이력 UI는 구현되지 않았다.

  Scenario: BDD-HIST-001 서비스와 저장소의 다대다 매핑을 이름으로 추정하지 않는다
    Given 하나의 저장소에 두 논리 서비스가 있고 한 서비스는 두 저장소에 명시적으로 연결되어 있다
    When 사용자가 서비스의 연결 저장소와 변경 이력을 조회한다
    Then 안정 serviceId와 repositoryId, serviceRepositoryLinkId, 역할, 경로 범위, 유효 시간, knownAt, 출처와 신뢰 상태를 가진 매핑만 반환한다
    And 같은 표시명이나 모듈 이름으로 서비스 또는 저장소 연결을 만들지 않는다

  Scenario: BDD-HIST-002 PR 없는 커밋과 입증한 변경 edge를 보존한다
    Given PR에 연결되지 않은 커밋과 squash 결과가 원본으로 확인된 PR이 있다
    When 사용자가 변경 이력을 조회한다
    Then PR 없는 커밋을 독립 변경으로 반환한다
    And 확인한 merge 또는 squash edge만 반환하고 최신 브랜치로 edge를 추정하지 않는다

    And 각 변경과 입증 edge는 안정 ID 및 상태·출처·시간·버전 envelope를 보존한다

  Scenario: BDD-HIST-003 같은 커밋의 다른 산출물과 source-only 분석을 구분한다
    Given 같은 commit SHA에서 다른 artifact SHA-256을 가진 두 빌드와 소스만 분석한 기록이 있다
    When 사용자가 변경에서 빌드와 분석을 연다
    Then 각 buildId와 artifact SHA-256 및 source-only 상태를 구분한다
    And PR이나 commit SHA만으로 하나의 검증 빌드로 합치지 않는다

    And 빌드 안의 각 산출물은 artifactId와 해시·유형 및 상태·출처·시간·버전을 보존한다

  Scenario: BDD-HIST-004 같은 빌드의 재분석을 정확한 분석 ref로 선택한다
    Given 같은 buildId에 analyzer 또는 config이 다른 두 analysisRunId와 indexSha256이 있다
    When 사용자가 API 또는 메서드로 이동한다
    Then 선택한 analysisRunId와 indexSha256 및 analyzer schema config 버전을 유지한다
    And 최신 분석 실행으로 묵시적으로 대체하지 않는다

  Scenario: BDD-HIST-005 모듈 이동과 이름 변경을 원본 매핑으로 보존한다
    Given 모듈이 경로와 표시명을 바꾸었고 이전과 이후 매핑의 출처, 유효 시간과 knownAt이 있다
    When 사용자가 변경 전후의 빌드 근거를 비교한다
    Then 이전과 이후 moduleId, 경로 범위, 출처, 유효 시간과 knownAt을 반환한다
    And 동일한 이름 또는 경로라는 이유로 동일 모듈이라고 확정하지 않는다

  Scenario: BDD-HIST-006 Trace는 정확한 빌드와 분석에만 연결한다
    Given 선택한 API의 정적 그래프와 다른 buildId에서 수집한 같은 traceId가 있다
    When 사용자가 Trace 상세를 연다
    Then 정확한 buildId와 analysis ref가 일치하는 Trace만 실행 근거로 연결한다
    And 다른 빌드 또는 analysis ref의 Trace에는 UNRESOLVED 상태와 BUILD_OR_ANALYSIS_MISMATCH 사유를 반환하고 정적 그래프 또는 SBOM을 Trace 상세로 대체하지 않는다

  Scenario: BDD-HIST-007 빌드 범위와 Trace 범위 로그를 구분한다
    Given 빌드 범위 로그와 선택 Trace에 연결한 로그 및 SBOM이 있다
    When 사용자가 빌드 화면과 Trace 화면을 각각 연다
    Then 빌드 화면은 정적 비교 그래프 SBOM과 BUILD 범위 로그를 표시한다
    And Trace 화면은 실제 요청 span 및 TRACE 범위 로그와 빌드 링크를 표시한다

  Scenario: BDD-HIST-008 수집하지 않음, 부분 결과, 오래된 snapshot, 인가 제한을 빈 정상 목록으로 합치지 않는다
    Given 수집하지 않은 이력, 부분 결과, 오래된 snapshot 및 인가 제한 결과가 있다
    When 사람 또는 에이전트가 이력을 조회한다
    Then NOT_COLLECTED, PARTIAL, STALE, AUTHORIZATION_RESTRICTED 상태와 공개 가능한 사유를 구분한다
    And 제한된 대상의 ID 이름 개수 및 충돌 정보는 반환하지 않는다

  Scenario: BDD-HIST-009 모든 조회 상태를 원본 부재나 정상 빈 목록으로 합치지 않는다
    Given AVAILABLE, MISSING, UNRESOLVED, HIDDEN_BY_VIEW, TRUNCATED 상태와 각각의 공개 가능한 사유가 있다
    When 사람 또는 에이전트가 이력을 조회한다
    Then 각 상태와 사유 및 null 또는 계속 방법을 구분해 반환한다
    And MISSING 또는 HIDDEN_BY_VIEW를 AVAILABLE 빈 목록으로 바꾸지 않는다

  Scenario: BDD-HIST-010 cursor는 endpoint, snapshot, filter, sort, pageSize와 권한 문맥에 결속한다
    Given endpoint, immutable catalog history analysis snapshot, 정규화 filter, sort, pageSize 상한과 권한 문맥에 묶인 다음 페이지 cursor가 있다
    When 사용자가 endpoint, snapshot, filter, sort, pageSize 또는 권한 문맥을 바꾸어 cursor를 보낸다
    Then CURSOR_SCOPE_MISMATCH 또는 CURSOR_EXPIRED를 반환한다
    And cursor 인코딩을 인가로 해석하거나 다른 범위 결과를 반환하지 않는다

  Scenario: BDD-HIST-011 같은 범위의 만료 전 cursor 재읽기는 멱등적일 수 있다
    Given 만료 전이며 결속 범위를 바꾸지 않은 다음 페이지 cursor가 있다
    When 사용자가 같은 cursor를 다시 보낸다
    Then 같은 페이지를 반환할 수 있다
    And 일회성 재사용 금지가 필요하면 별도 제안에서 재시도 방식을 정한다

  Scenario: BDD-HIST-012 만료된 cursor는 다른 범위의 결과로 대체하지 않는다
    Given 만료된 다음 페이지 cursor가 있다
    When 사용자가 cursor를 보낸다
    Then CURSOR_EXPIRED와 공개 가능한 사유를 반환한다
    And 첫 페이지나 최신 snapshot 결과로 조용히 대체하지 않는다
