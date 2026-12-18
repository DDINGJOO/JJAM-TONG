# 로드맵과 기록 규칙

[위키 홈](Home.md) · 원본: [로드맵](../../ROADMAP.md), [기여 가이드](../../CONTRIBUTING.md), [프로젝트 정의](../PROJECT.md)

## 작업을 찾는 곳

[프로젝트 #1](https://github.com/DDINGJOO/JJAM-TONG/issues/1)에서 부모·자식 이슈를 따라가고, [전체 로드맵](../../ROADMAP.md)에서 에픽·스토리·태스크와 선행 조건을 확인한다. 마일스톤(milestone)은 작업의 목표 구간이며 확정 출시일을 뜻하지 않는다.

[30일 개선 계획](../engineering/CONTINUOUS-IMPROVEMENT-30D.md)에서 이번 구간의 검증 목표와 인수 기준, 먼저 검토할 이슈, 대기열이 빌 때 다음 작업을 준비하는 방법을 확인한다.

| 보고 싶은 것 | 바로가기 |
| --- | --- |
| 에픽·스토리 | [에픽](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22kind%3Aepic%22), [스토리](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22kind%3Astory%22) |
| 현재 착수·검토 | [진행 중](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22status%3Ain-progress%22), [검토 중](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22status%3Ain-review%22) |
| 다음 작업·차단 | [착수 가능](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22status%3Aready%22), [백로그](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22status%3Abacklog%22), [막힘](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aopen+label%3A%22status%3Ablocked%22) |
| 완료·변경 기록 | [닫힌 이슈](https://github.com/DDINGJOO/JJAM-TONG/issues?q=is%3Aissue+is%3Aclosed), [PR](https://github.com/DDINGJOO/JJAM-TONG/pulls?q=is%3Apr), [milestone](https://github.com/DDINGJOO/JJAM-TONG/milestones) |

위키에는 진행 상태나 완료율을 다시 적지 않는다. 실제 상태는 GitHub의 열림·닫힘 상태, 단일 `status:*` 라벨, 부모·자식 이슈 관계, 마일스톤이 기준이다. 에이전트마다 진행 중인 최하위 태스크는 하나다. 조율자는 소유 파일과 선행 조건이 독립적인 작업을 병렬 배정한다.

## 에이전트 조율과 사용 평가

[공통 운영 계약](../engineering/AGENT-ORCHESTRATION.md)은 Codex·Claude의 작업 배정, 근거 기록, 문서화와 완료 판정을 연결한다. [병렬 개발·SRE 평가 스토리 #86](https://github.com/DDINGJOO/JJAM-TONG/issues/86)에서 스킬·훅과 평가 작업을 추적한다. 구현자는 담당 결과를 검증하고, 독립 평가자는 구현된 사람 화면과 에이전트 조회를 각각 사용해 문제를 재현한다. 아직 제공하지 않는 경로는 미지원 상태와 평가 한계를 기록한다. 조율자는 중복 이슈를 확인하고 영향·근거·재검증 조건을 갖춘 후속 티켓으로 연결한다.

로컬 실행기는 배정할 하위 이슈가 없는 상태를 두 번 확인하면 PM 검토용 기록을 남긴다. 과거 중단을 검토해야 할 때는 이슈와 해당 실행을 기록에 연결한다. [인계 기준](../engineering/ISSUE-AUTOMATION.md) · [인계 검증 #204](https://github.com/DDINGJOO/JJAM-TONG/issues/204) · [예약 적용 #135](https://github.com/DDINGJOO/JJAM-TONG/issues/135)

격리 실행을 설정하면 로컬 설정으로 승인한 하위 이슈를 대기열에서 골라 별도 Git 작업 트리에서 시작한다. 이슈별 예약과 실행 기록으로 같은 작업의 중복 착수를 막는다. 실행기는 작업 결과를 기록하고, 조율자는 독립 검토를 거쳐 인수 여부를 판정한다. [격리 배정 기준](../engineering/ISSUE-AUTOMATION.md#pm-검토에서-다음-티켓-착수까지) · [구현 #222](https://github.com/DDINGJOO/JJAM-TONG/issues/222)

격리 실행기가 로드맵에서 새 작업을 찾지 못해 인계 기록을 남기면, 이미 배정한 이슈 중 번호가 작은 순서로 최대 20건의 변경 파일과 실행 기록을 다시 대조한다. [구현 근거 재검증](../engineering/ISSUE-AUTOMATION.md#이미-배정한-작업의-구현-근거-재검증)에서 이슈별 결과를 읽는 방법과 [독립 검토 인계 #246](https://github.com/DDINGJOO/JJAM-TONG/issues/246)의 범위를 확인한다.

[후속 작업 계획](../engineering/ISSUE-AUTOMATION.md#대기열을-다시-확인한-뒤-후속-작업-계획하기) 전에 현재 대기열과 검토 기록을 대조한다. 로컬 인계 도구는 대기열이 사용 중이거나 GitHub 조회가 일시적으로 실패한 경우에만 최대 두 번 더 확인한다. 검토 기록이 일치하지 않으면 인계를 멈춘다. [Git 후보 확인](../engineering/ISSUE-AUTOMATION.md#독립-검토를-마친-git-후보-확인하기)에서는 승인한 변경과 검증 명령의 실제 종료 근거를 확인한다. [검증 기준 #270](https://github.com/DDINGJOO/JJAM-TONG/issues/270)

예약 도구가 작업 지시를 전달한 뒤에는 [해당 회차의 종료 기록](../engineering/ISSUE-AUTOMATION.md#후속-실행의-종료-기록-확인하기)을 확인한다. 기록이 일치하면 검증 근거를 읽고 테스트 결과와 독립 검토 판정을 확인한다.

## 어떤 이야기를 어디에 남기는가

| 기록할 내용 | 원본 위치 | 연결할 근거 |
| --- | --- | --- |
| 목적·전체 범위·사용자 결과 | [VISION](../VISION.md), [PROJECT](../PROJECT.md) | 요구사항 에픽·스토리 |
| 행동·반례·지원 차이 | [BDD 인덱스](../requirements/README.md), feature | 시나리오 ID·검토/검증 태스크 |
| 설계 질문·대안·장단점 | [DISCUSSIONS](../DISCUSSIONS.md) | 관련 요구사항·판별 실험 이슈 |
| OSS 조사·버전·라이선스 | [RESEARCH](../RESEARCH.md), [OSS 비교](../OSS-ARCHITECTURE-COMPARISON.md) | 공식 원문·조사 시점·미확인 조건 |
| 선택·보류·변경 이유 | `docs/decisions/`의 [ADR](../decisions/0001-reconciliation-baseline.md) | 대안·검증·연결 이슈·이전 결정 |
| 실행·실패·실측·한계 | `docs/experiments/`의 [결과](../experiments/HYBRID-RESULTS.md) | 입력·코드 버전·환경·명령·판정 |
| 해야 할 일·진행 상태·완료 증거 | [Issues](https://github.com/DDINGJOO/JJAM-TONG/issues), PR | 부모·자식·milestone·시나리오·문서·commit |

## 갱신과 완료

실패한 현상·발견한 문제·설계 고민·결정이 필요한 선택은 관련 이슈에서 관리한다. 현상과 근거를 기록한 뒤 대안·판별 검증·결정 이유·후속 작업을 연결하고, 독립된 작업은 하위 이슈로 나눈다. 사용자 결정이 필요하면 해당 이슈와 선택지·영향·권고안을 함께 제시한다. 채팅의 합의도 이슈에 반영하며, 위키에는 상태를 복사하지 않는다.

논의로 요구나 선택이 바뀌면 해당 원본 문서를 수정하고, 같은 PR에서 영향받는 위키 페이지의 요약·링크를 맞춘다. 이슈·PR에 시나리오·토론·ADR·검증 결과를 연결한다. 과거 결정·실패 기록은 삭제해 새 결론처럼 보이게 하지 않는다.

문서 변경은 링크·원본 대응·공개 발행을 확인한다. 코드 변경은 관련 검증을 수행하고 미실행 범위를 적는다. 완료 조건과 근거를 확인한 태스크만 닫으며 부모의 완료는 별도 판정한다. 새 의존성은 소유자의 명시적 선택과 ADR 뒤 채택한다.

위키 원본 관리와 GitHub Wiki 발행 절차는 [관리 안내](README.md)에 있다. 실제 소스 비밀·payload·개인정보·토큰·보안 이벤트를 공개 기록에 넣지 않는다.
