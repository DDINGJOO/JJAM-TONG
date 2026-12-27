# JJAM-TONG Platform 위키

이 위키는 JJAM-TONG Platform의 목표·요구사항·설계 결정·검증 결과를 정리한다. JJAM-TONG은 **가시성을 자동으로 유지하고, 그 근거로 에이전트와 SRE 담당자의 분석·운영을 돕는 플랫폼**을 목표로 한다. SRE는 서비스의 신뢰성을 관리하는 엔지니어링 활동이다.

현재는 사용자 행동을 시나리오로 정리하는 BDD 방식으로 요구사항을 작성·검토하고, 제한된 비교 실험을 수행하는 단계다. 아래에서 제품 목표, 설계 제안, 채택한 결정, 실제 검증 결과를 구분해 찾아볼 수 있다.

[기능별 작업 배정과 검토](../engineering/AGENT-ORCHESTRATION.md#작업-배정과-책임) · [제품 코드 위치](../../jjamtong/README.md) · [실험 실행과 결과 보관](../../experiments/README.md) · [구조 변경 이슈 #326](https://github.com/DDINGJOO/JJAM-TONG/issues/326)

## 분야별 문서

| 분야 | 이 페이지에서 찾을 것 |
| --- | --- |
| [제품 비전과 전체 범위](Product-and-Scope.md) | 왜 만드는가, 누구를 위한 것인가, 코드·인프라·CMDB·SIEM의 구현 범위 |
| [요구사항과 게시판 시나리오](Requirements-and-Scenarios.md) | BDD, 버전별 호출 관계, GitHub 자동 등록, 장애·보안 분석 질문 |
| [아키텍처와 설계 결정](Architecture-and-Decisions.md) | 논리 경계, 버전·근거 계약, 주기 확인과 알림의 비교, 설계 결정 기록(ADR)과 미결 선택 |
| [OSS 조사와 비교 실험](Research-and-Experiments.md) | Backstage·Flux 등 오픈소스 소프트웨어(OSS)의 비교 자료, 재현 방법, 성공·실패·미검증 근거 |
| [로드맵과 기록 규칙](Roadmap-and-Workflow.md) | 에픽·스토리·태스크, 현재 작업, 논의→결정→구현→검증 추적 |

## 처음 읽는 순서

프로젝트를 이해하려면 **제품 비전 → 게시판 시나리오 → 아키텍처**를 읽는다. 기술 선택을 토론하려면 **OSS 조사 → 실험 결과 → 설계 결정**을 읽는다. 작업을 시작하려면 **로드맵과 기록 규칙 → 해당 이슈 → 연결된 명세·근거**를 확인한다.

## 근거를 따라가는 방법

사용자 질문을 [BDD 원본](../requirements/README.md)과 작업 이슈에 연결하고, 대안은 [설계 토론](../DISCUSSIONS.md), 선택은 [ADR](../decisions/0001-reconciliation-baseline.md), 실제 판정은 [실험 결과](../experiments/HYBRID-RESULTS.md)에서 확인한다. 예를 들어 관계 자동 갱신은 [S03 #10](https://github.com/DDINGJOO/JJAM-TONG/issues/10) → [비교 실험 S10 #34](https://github.com/DDINGJOO/JJAM-TONG/issues/34) → ADR 0001 → 결과와 [PR #39](https://github.com/DDINGJOO/JJAM-TONG/pull/39)로 이어진다. 제한된 실험이 통과했더라도 제품 BDD 전체를 검증한 것으로 판단하지 않는다.

SRE 분석 초안의 합성 예제는 요청 지연을 실행 당시 빌드의 코드와 대조하고, 업무 저장과 비동기 알림의 결과를 각각 확인한다. 구간의 중첩 시간과 CPU 미측정, 수집 공백의 표시 방법도 다룬다. [BDD-SRE-001~004](../../specs/features/05-sre-analysis.feature) · [태스크 #18](https://github.com/DDINGJOO/JJAM-TONG/issues/18)

상세 명세·결정·결과의 원본은 저장소 문서이고, 작업 상태의 기준은 [GitHub Issues](https://github.com/DDINGJOO/JJAM-TONG/issues)다. 위키는 이를 연결하는 입구다. [위키 원본과 발행 방법](README.md)에서 갱신 규칙을 확인한다.

Gradle 평가에서 확인한 Java 소스로 특정 커밋의 API와 정적 호출 후보를 조회하는 절차를 로컬에서 재현할 수 있다. [명세 생성과 조회 방법](../../jjamtong/tools/build_inventory/README.md#소유자-gradle-실행에서-java-소스-명세-생성-208) · [#208](https://github.com/DDINGJOO/JJAM-TONG/issues/208)

Playground 검증 브랜치에서 실제 GitHub Actions가 생성한 두 커밋의 Gradle 소스 명세를 가져와 API 변경과 버전별 호출 그래프를 확인했다. [정확한 실행의 수집 계약](../../jjamtong/collectors/github_evidence_sync/README.md#특정-actions-실행의-gradle-java-소스를-가져온다) · [#209](https://github.com/DDINGJOO/JJAM-TONG/issues/209)

`watch-gradle`은 지정 브랜치의 새 커밋과 Actions 실행을 발견한다. 검증된 자료를 게시하면 열려 있는 서비스 분석 화면이 갱신된다. Playground에 커밋을 추가로 푸시해 수집기가 실행 ID 입력 없이 발견했고, Actions 실행 중에는 이전 버전을 유지했다. 새 API의 추가와 이전 API의 삭제는 새로고침 없이 표시됐다. [상시 수집 실행 방법](../../jjamtong/collectors/github_evidence_sync/README.md#github-브랜치의-gradle-소스-명세를-계속-수집한다) · [#211](https://github.com/DDINGJOO/JJAM-TONG/issues/211)

로컬 개발 Mac에는 로그인할 때 수집기와 조회 서버를 함께 실행하도록 설정했다. [자동 시작과 상태 확인](../../jjamtong/collectors/github_evidence_sync/README.md#macos-로그인-시-자동-시작) · [#212](https://github.com/DDINGJOO/JJAM-TONG/issues/212)

로컬에서 서비스 이력을 조회할 때는 [서비스·저장소 카탈로그 읽기 계약](../contracts/SERVICE-REPOSITORY-CATALOG.md)을 따르는 `jjamtong.tools.service_analysis.history`를 사용한다. catalog/history/analysis의 고정 snapshot ID·digest·테넌트 범위에서 명시 관계를 읽고, 같은 commit의 다른 build/artifact·같은 build의 재분석·source-only·잘못된 Trace 상위 관계를 정확한 ID로 구분한다. 이 reader는 합성 로컬 입력만 다루며 표시명 추정·원격 수집·조직 인가·cursor·HTTP·전체 이력 화면은 포함하지 않는다. 전체 탐색 요구는 [서비스 이력 요구사항](../requirements/SERVICE-HISTORY.md)에서 이어진다.

소스 관리자는 선택한 커밋에서 허용된 Maven 설정 파일만 내보낸다. 도입 운영자는 체크아웃 없이 별도로 승인된 Git TAR에서 첫 서비스의 Maven 등록 후보와 커밋 근거를 확인할 수 있다. 로컬 명령의 입력과 부분 결과 판정, 독립 QA 재현 절차는 [Maven 모듈 발견 계약](../contracts/LOCAL-MAVEN-DISCOVERY.md)에 있다.

도입 운영자는 체크아웃 없이 승인된 Git TAR에서 첫 서비스의 Maven 등록 후보와 커밋 근거를 확인할 수 있다. 로컬 명령의 입력과 부분 결과 판정, 독립 QA 재현 절차는 [Maven 모듈 발견 계약](../contracts/LOCAL-MAVEN-DISCOVERY.md)에 있다.

Java 앱 개발자는 [기동 시 빌드 확인](../contracts/LOCAL-JAVA-STARTUP-BUILD.md)에서 승인 명세와 실행 파일을 대조하고 계측 코드에 빌드 식별 정보를 전달하는 방법을 확인할 수 있다.
