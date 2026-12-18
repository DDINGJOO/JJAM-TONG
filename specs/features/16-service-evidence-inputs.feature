@draft @local @required
Feature: 명시한 로그와 SBOM을 선택한 빌드의 근거로 조회한다
  # #153. 아래 시나리오는 로컬 조회 계약이다. 실행 근거는 이슈와 검증 문서에 기록한다.

  Scenario: BDD-INPUT-001 설정하지 않은 입력을 추정해서 연결하지 않는다
    Given 소스와 Trace의 연결만 설정했고 추가 근거 입력은 설정하지 않았다
    When 사용자가 API 또는 메서드를 선택한다
    Then 로그와 SBOM은 NOT_CONFIGURED로 표시된다
    And Trace의 수집 식별자나 OTLP 속성으로 추가 입력 설정을 만들어내지 않는다

  Scenario: BDD-INPUT-002 정확한 빌드의 메타데이터와 요청 실행을 구분한다
    Given 선택한 소스와 산출물의 검증을 통과한 빌드가 있다
    And 추가 입력은 같은 분석 실행과 색인 해시를 명시한다
    When 사용자가 선택한 빌드의 로그와 SBOM 요약을 연다
    Then 알려진 목록과 출처 및 부분 수집 상태를 얻는다
    And 빌드에 포함된 로그나 패키지를 해당 API의 실행 또는 장애 원인으로 표시하지 않는다

  Scenario: BDD-INPUT-003 선택한 Trace와 연결할 때 수집 문맥과 빌드를 함께 검사한다
    Given 같은 Trace ID가 다른 빌드 또는 다른 telemetry 설정의 로그에도 있다
    When 사용자가 현재 API에서 관측한 Trace를 선택한다
    Then 정확한 빌드와 명시한 외부 수집 범위 및 telemetry 설정에 맞는 로그만 조회된다
    And 선택한 API에서 관측하지 않은 Trace는 실행 근거로 연결하지 않는다
    And SBOM의 범위는 선택한 빌드의 구성 목록으로 유지된다

  Scenario: BDD-INPUT-004 부분 결과와 미해결 입력을 정상 결과로 바꾸지 않는다
    Given 일부 로그 레코드를 거부했고 SBOM에 끊긴 참조가 있다
    When 일치하는 로그와 SBOM을 조회한다
    Then 알려진 항목과 함께 PARTIAL 상태와 사유를 표시한다
    And 설정된 문서 또는 산출물 해시가 다르면 UNRESOLVED로 남긴다
    And 미관측을 미실행 또는 안전의 근거로 바꾸지 않는다

  Scenario: BDD-INPUT-005 선택이 바뀌면 늦은 응답을 폐기한다
    Given 이전 API 또는 Trace의 추가 근거 요청이 아직 끝나지 않았다
    When 사용자가 API나 스냅샷 또는 실행 근거 모드를 바꾼다
    Then 이전 선택의 응답은 현재 선택을 덮어쓰지 않는다
    And 현재 선택의 로딩 또는 실패 상태와 재시도 동작을 유지한다

  Scenario: BDD-INPUT-006 로그 본문과 입력 경로를 조회 화면에 전달하지 않는다
    Given 합성 로그에 본문과 임의 속성이 포함되어 있다
    When 사람 또는 에이전트가 추가 근거를 조회한다
    Then 허용한 로그 메타데이터와 제한한 SBOM 요약만 응답한다
    And 원본 로그 본문과 임의 속성 및 로컬 파일 경로는 응답하지 않는다

  Scenario: BDD-INPUT-007 v2 발행은 캡처한 입력으로 하나의 세대를 선택한다
    Given current·baseline·런타임 설정과 추가 근거 설정·원시 입력을 선언한 v2 포인터가 있다
    When 서버가 그 후보를 검증해 수락한다
    Then source와 runtime 및 추가 근거는 같은 캡처 바이트로 만든 하나의 세대가 된다
    And source-only v2에서는 runtime과 추가 근거가 null일 수 있다
    And 외부 artifact와 index 및 프로젝트는 런타임 조회에서 별도로 다시 검증한다

  Scenario: BDD-INPUT-008 같은 v2 포인터의 변경된 입력을 수락하지 않는다
    Given 서버가 이전 v2 세대를 수락했고 포인터 바이트는 바뀌지 않았다
    And 선언한 추가 근거 입력의 바이트 또는 해시가 바뀌거나 파일이 사라졌다
    When 다음 조회가 후보를 다시 검증한다
    Then 이전 수락 bundle을 계속 조회한다
    And workspace 상태는 STALE이고 사유는 WORKSPACE_UPDATE_REJECTED다

  Scenario: BDD-INPUT-009 v2 경로·예산·이전 세대 고정을 검사한다
    Given 발행 디렉터리 기준 canonical 상대 경로와 제한된 입력 예산을 사용한다
    When 사용자가 이전 workspace_generation으로 새 세대 뒤의 조회를 요청한다
    Then 서버는 HTTP 409으로 이전 선택을 거부한다
    And 경로 이탈·심볼릭 링크·중복 또는 초과한 입력은 수락하지 않는다
