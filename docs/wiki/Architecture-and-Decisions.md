# 아키텍처와 설계 결정

[위키 홈](Home.md) · 원본: [구조 제안](../ARCHITECTURE.md), [설계 토론](../DISCUSSIONS.md)

## 토론할 책임과 데이터 흐름

아래는 책임을 논의하기 위한 개념도다. 배포 단위·제품 스택을 확정한 그림이 아니다.

```mermaid
flowchart LR
    Sources[GitHub · CI · 런타임 · 인프라 · CMDB · SIEM] --> Collect[발견 · 수집 · 변경 확인]
    Collect --> Evidence[버전 · 출처 · 시점 · 권한을 가진 근거]
    Evidence --> Relations[정적 후보 · 실제 관측 · 선언 관계]
    Relations --> Read[근거 조회]
    Read --> Consumers[에이전트 · SRE · 사람의 탐색]
```

논리 서비스·배포·실제 자원을 구분하고, 근거에 담을 정보와 의미를 정하는 공통 계약을 검토한다. 영역별 분석·수집 도구를 연결하는 구성 요소(adapter)의 책임도 논의한다. 에이전트 조회와 운영 변경 실행의 권한·정책은 따로 명세한다. 언어별 정적 해석 수준이나 공급원마다 다른 수집 의미를 공통 형식만으로 같다고 가정하지 않는다.

## 기록된 결정

| 결정 | 채택한 범위 | 아직 남은 선택 |
| --- | --- | --- |
| [ADR 0001: 관계 갱신의 검증 기본안](../decisions/0001-reconciliation-baseline.md) | 관계의 원본을 주기적으로 다시 확인하고, 변경 알림을 받으면 확인 시점을 앞당김. 두 경로는 같은 재확인 작업으로 연결 | 공급원별 연동 방식, 운영 주기와 보존 정책, 제품 언어·DB·메시지 중개 도구, 상시 실행 작업자 |
| [ADR 0002: 로컬 빌드 식별 계약](../decisions/0002-experimental-build-identity.md) | Java 실험 API에서 빌드 메타데이터의 일치·불일치·누락 비교 | 자동 분석·계측, 출처 검증, 플랫폼 형식·호환·보존 계약 |
| [ADR 0003: 실행 모델 비교의 경계](../decisions/0003-execution-model-comparison.md) | 별도 로컬 모듈에서 MVC·가상 스레드·Netty와 수동 이벤트 문맥을 비교 | 제품 실행 모델·계측 도구, 자동 호출 관계와 실행 기록의 결합 |
| [ADR 0004: 메서드 근거 비교](../decisions/0004-method-evidence-comparison.md) | JavaParser·WALA 후보와 OTel 실행을 지정한 빌드·분석에 연결하는 로컬 실험 | 정확한 overload 계측·부분 재분석·운영 수집과 제품 도구 채택 |
| [ADR 0005: 버전별 메서드 근거 저장](../decisions/0005-local-versioned-evidence-store.md) | 첫 로컬 공통부에 PostgreSQL 적용. 불변 분석 보관과 그래프 조회 계약을 분리하고 버전 혼입을 거부 | 실제 대체 엔진, 보존·삭제·마이그레이션·기업 권한·지속 수용량과 전체 플랫폼 스택 |
| [ADR 0006: GitHub 분석 결과의 로컬 수집](../decisions/0006-github-method-evidence-pull.md) | 별도 Java 검증 모듈을 Actions에서 분석하고, 로컬 수집기가 출처·버전·해시 대조 후 DB에 발행 | Spring Boot 서비스 전체 분석·상시 실행 관리·장기 보존·운영 권한과 호출 예산 |
| [ADR 0007: 실제 Boot 메서드 근거의 로컬 연결](../decisions/0007-local-boot-method-evidence.md) | 원본 실행 JAR과 파생 클래스·라이브러리 해시를 구분하고 실제 요청을 같은 빌드의 색인으로 조회 | Spring 호출 조건의 정밀 분석·Boot CI 발행·trace 지속 수집·운영 검증 |
| [ADR 0008: 정확 입력 분석 재사용](../decisions/0008-exact-input-analysis-reuse.md) | 소스·원본 JAR·분석 설정·도구가 같은 전체 입력 결과를 로컬에서 재사용 | 큰 단위 내부의 증분 분석·의존성 변경 전파·작업 큐·CI/DB/화면 연동 |
| [ADR 0009: Java 파서의 보관 정책 분리](../decisions/0009-java-parser-retention.md) | 직접 파싱의 소스 위치를 유지하고 타입 조회용 파서의 토큰·주석 보관과 캐시 항목 수를 제한 | 전체 프로세스 자원 제한·최적 캐시 크기·고밀도 입력·작업과 출력 분할 |
| [ADR 0010: 분석 작업의 완료 증거와 발행 비교](../decisions/0010-analysis-job-publication.md) | 로컬 실험에서 입력·시도·필수 단계와 검증한 완료 증거를 분리하고 단일 파일·분할 결과를 비교 | 기존 생산자·소비자·DB·화면 전환, 운영 자원 예산·분산 소유권·내구성 |
| [ADR 0011: Java v1 공백 제거와 상한 보존](../decisions/0011-java-compact-publication.md) | 같은 v1 JSON의 공백을 줄이고 단계별 10 MiB 제한을 유지. 합성 이전·새 빌드의 색인·DB·브라우저 경로를 검증 | 상한을 넘는 결과의 분할 소비, 실제 기업 코드·지속 수용량·전체 소비자 메모리 |
| [ADR 0012: 근거의 식별자와 시간 모델](../decisions/0012-evidence-identity-time-model.md) | 타입·버전·유효 시간과 지식 기준 시점의 작은 계약 실험. 기존 분석의 메타데이터를 정확하게 연결 | 자동 발견·실제 수집·전체 도메인 저장·운영 권한·물리 DB 선택 |
| [ADR 0014: OpenTelemetry API 문맥 연동](../decisions/0014-otel-api-runtime-boundary.md) | 사용자 선택에 따라 런타임 인터페이스를 OTel API로 정하고, 유효한 문맥과 명시적 분석·빌드·계측 설정을 연결하는 첫 어댑터를 검증 | SDK·Exporter·자동 계측 범위, Reactor·메시지 전파, 지속 수집·저장·화면 갱신 |
| [ADR 0015: 소스와 실행 근거의 빌드 연결](../decisions/0015-source-runtime-build-link.md) | 소스·산출물·색인을 대조한 뒤 API 핸들러 또는 메서드의 저장 Trace 후보를 같은 빌드에서 조회 | 직접 경로 관측·지속 갱신의 로컬 검증을 확장하며, 모든 신호의 저장소·운영 수용량은 미결 |
| [ADR 0016: 선택한 Trace의 무결성 보고서 조회](../decisions/0016-trace-integrity-query.md) | 전체 입력을 검사한 뒤 선택한 Trace만 대조한 v2 보고서를 정확한 실행 범위에 연결한다. 기본 경로는 시작할 때 고정한 파일을 읽는다. | 보고서 이력 저장은 ADR 0018에서 이어서 다룬다. |
| [ADR 0018: Trace 무결성 보고서 이력 인덱스](../decisions/0018-trace-history-index.md) | 별도 PostgreSQL 인덱스에서 수집원별 권한으로 이력을 조회한다. 지원하지 않는 버전이 섞여도 같은 실행 범위의 검증된 보고서와 대조 중단 사유를 읽을 수 있다. | [#192](https://github.com/DDINGJOO/JJAM-TONG/issues/192)의 [Unix 소켓 재생](../experiments/TRACE-INTEGRITY-HISTORY-COMPARISON.md#전용-unix-소켓에서-재실행한다)은 합성 보고서를 비교한다. 별도 통합 시험에서는 로컬 합성 앱의 실제 요청을 수집해 이력을 조회했다. 운영 수집의 완전성, 출처의 독립 인증, 보관·복구와 성능은 검증하지 않았다. 후보 채택과 화면의 중단 사유 표시는 후속 범위다. |

[논리 모델과 관계도](../requirements/EVIDENCE-MODEL.md)는 저장소·모듈·빌드·서비스·배포·실행·인프라·자산·보안을 구분한다. [#76](https://github.com/DDINGJOO/JJAM-TONG/issues/76)은 [#65](https://github.com/DDINGJOO/JJAM-TONG/issues/65)의 첫 하위 작업으로, DB를 추가하기 전에 재빌드·롤링 배포·공유 자원·지연 수집의 오연결을 검증한다. 이 관계도 전체가 수집·저장된다는 의미는 아니다.

[빌드 명세와 기준선 비교](../requirements/BUILD-INVENTORY.md)·[ADR 0013](../decisions/0013-build-inventory-baselines.md)·[#78](https://github.com/DDINGJOO/JJAM-TONG/issues/78)은 정적 발견 후보와 검증 명세를 분리한다. 선언한 모듈 의존 관계를 기준선과 비교하며 실제 요청의 실행 경로로 바꾸어 해석하지 않는다. 과거 에이전트의 정답표와 재생은 [#79](https://github.com/DDINGJOO/JJAM-TONG/issues/79)에 연결한다.

관계 갱신 기본안은 현재 상태 복구에 관한 것이다. **놓친 중간 커밋·trace·보안 사건의 발생 이력이 자동 복원되지는 않는다.** 갱신 실험의 색인은 파일·blob 관계다. 별도 [메서드 근거 실험](../experiments/METHOD-OBSERVABILITY-RESULTS.md)은 실제 빌드·분석·span을 연결하며, 빠진 이력과 overload 식별의 한계를 그대로 반환한다.

## 폴링과 알림을 함께 비교하는 이유

| 방식 | 기대 이점 | 확인할 부담·실패 |
| --- | --- | --- |
| 주기 확인 | 알림을 못 받거나 놓쳐도 원본 현재 상태를 다시 확인 | 변경이 없어도 발생하는 조회 비용, 다음 확인까지의 반영 지연, 확인 사이에 놓친 중간 이력 |
| 변경 알림 | 변경을 빠르게 감지 | 중복·역순·누락·재전송·초기 상태 |
| 주기 확인 + 알림 | 빠른 감지와 현재 상태 복구를 조합 | 공통 재확인·작업 병합·재시도·호출 예산과 이력 보존 |

비교 근거는 [첫 실험](../experiments/RESULTS.md)과 [원본 재확인 실험](../experiments/HYBRID-RESULTS.md)에 있다. Kubernetes list/watch 등 실제 공급원의 동작은 별도 검증 대상이다.

## 다음에 결정할 질문

보관 방식은 [동일 질문·권한·시간·빌드 반례](../experiments/VERSIONED-EVIDENCE-COMPARISON.md)로 비교 조건을 구체화했다. 정적 분석과 실행 관측은 [후보별 능력·누락·자원 예산](../experiments/CODE-ANALYSIS-COMPARISON.md)을 따로 검증한다. 문서상 예상 판정으로 우승안이나 제품 스택을 정하지 않는다.

근거 중앙 보관과 연합 조회, 정적 분석기·런타임 계측, 버전 식별과 보존, 조회 API·CLI·MCP, 배포 환경·이식성, 카탈로그 충돌 처리, 권한과 운영 실행 정책이 열려 있다. 대안·예상 이점·부담·판별 실험은 [D01~D13 설계 토론 원본](../DISCUSSIONS.md)에서 관리한다.

[기업 운영 요구](../requirements/ENTERPRISE.md)는 조직 격리·기업 인증·감사·고가용성·재해복구·업그레이드를 설계 검토의 기준으로 둔다. 전용/공유 설치와 격리 단위·기술·수치 목표는 D11에서 논의하며 현재 운영 적합성이나 인증 완료를 주장하지 않는다.

[자동 확장·축소 요구](../requirements/AUTOSCALING.md)와 D12에서는 고정 용량·부하 반응형·사전 확보를 비교한다. 단계별 신호·지표 장애·자원 확보 지연·후속 포화·종료 중 인계·제어 충돌과 비용을 판정하며 플랫폼 자체의 확장과 관측 대상의 확장 관측을 구분한다. HPA·ECS·이벤트 기반 연동은 비교 후보이고 설치 환경·도구·수치는 미결이다.

결정할 때는 문제·근거·대안·선택 또는 보류·영향·검증·연결 이슈를 ADR로 남긴다. 기존 결정을 바꾸면 이전 기록과 변경 이유를 보존한다. 위키를 수정했다는 이유로 제품 기술을 채택하지 않는다.

[ADR 0017](../decisions/0017-work-history-and-review.md)은 작업의 시작·종료, 결정을 바꾼 검증, 작성자와 평가자의 토론을 연결하는 로컬 기록 계약을 설명한다. [개발 흐름과 평가표](../engineering/AGENT-ORCHESTRATION.md#개발-흐름)에서 수정 요청과 재판정이 다음 작업으로 이어지는 위치를 확인할 수 있다.

[계측 적용 전후의 실제 비용](../experiments/EXECUTION-PERFORMANCE-RESULTS.md)도 같은 빌드의 세 구성으로 비교했다. 정확성과 적용 비용을 함께 확인하며, 작은 호출의 지연만으로 제품 스택이나 운영 예산을 확정하지 않는다.

[네 신호와 코드·인프라 근거 비교 계획](../OBSERVABILITY-ARCHITECTURE-REVIEW.md)은 메트릭·로그·트레이스·프로파일과 코드 버전·런타임·인프라·CMDB·SIEM을 같은 조사 흐름에서 비교하는 제안이다. 직접 연결·시간대 후보·미해결, 최소 보존·원본 연합 조회를 분리해 검증하며 제품 선택은 D13에서 계속 열어 둔다.

[코드 변경과 API 영향 검증](../experiments/API-CHANGE-IMPACT.md)은 이전·현재 소스의 변경 선언에서 API 진입점까지 정적 호출 후보를 역으로 탐색한다. 삭제된 연결은 이전 버전에서 확인하며 실제 요청 Trace와 구분한다. 이 비교는 로컬 JSON 입력을 사용하고 Git 자동 재수집과 PostgreSQL 빌드 색인의 자동 결합은 별도 범위로 둔다.

[서버 재시작 실패 후 정적 근거 복구](../requirements/SERVICE-WORKSPACE-PUBLICATION.md#서버를-재시작할-수-없을-때-정적-근거-복구)는 정상 게시 때 보관한 소스 전용 v2 포인터와 별도로 승인한 지문을 사용한다. 운영자가 관리하는 비공개 발행 디렉터리에서 소스와 기준선을 검증하고 새 이름에 복구 포인터를 게시한다. 성공 응답을 보내기 전에 원래 절대 경로에서 같은 디렉터리를 다시 열고 조회 서버가 사용할 포인터의 바이트를 대조한다. 경로 확인에 실패해도 이미 게시한 파일은 보존한다. 운영자는 서버가 포인터와 입력을 열 때까지 경로와 읽기 권한을 유지하고, 복구 세대를 지정해 현재 버전과 기준선의 API 및 호출 후보를 조회한다. [#333](https://github.com/DDINGJOO/JJAM-TONG/issues/333)

[소스와 실행 기록 연결](../experiments/API-TRACE-LINK.md)은 명시한 소스·빌드·색인의 일치를 확인한 뒤 기존 PostgreSQL의 제한된 Trace를 조회한다. 이전 수집 기록은 API 핸들러 실행 후보로 표시한다. [Git 변경과 실제 요청 연결](../experiments/CONTINUOUS-API-TRACE.md)은 새 SERVER span의 직접 경로 관측과 로컬 Git 감시·새 분석 게시·화면 갱신을 검증한다. PostgreSQL을 메트릭·로그·Trace·프로파일 전체의 운영 저장소로 결정한 것은 아니다. Elastic·ClickHouse 중심 구성과 신호별 저장소 구성을 같은 수용량·조회·보존·운영 비용 조건에서 비교한다.

[공통 프로젝트 분석 입력](../requirements/PROJECT-ANALYSIS.md)은 논리 모듈과 실제 소스 경로를 분리하고, 호출자가 제공한 빌드 근거를 같은 진입점으로 대조한다. 소스만 수집한 경우와 빌드 연결을 구분한다. 동적 빌드 설정의 자동 평가·원격 온보딩·여러 서비스의 동시 실행 연결은 별도 구현 요구로 유지한다.

[프로젝트 발견의 혼합 비교 계획](../experiments/CODE-ANALYSIS-COMPARISON.md#프로젝트-발견의-혼합-전략과-성과-비교)은 빌드 선언·Spring 실행 진입점·평가된 빌드·선택적 런타임 등록 정보를 비교한다. 독립 정답표와 정확도·누락·자동화율·비용·사람과 에이전트의 조사 성과를 먼저 정의한다. 실행 진입점 발견과 혼합 전략 비교는 [#123](https://github.com/DDINGJOO/JJAM-TONG/issues/123)의 남은 구현·검증이며, 기존 소스·Trace 연결 결과로 완료 처리하지 않는다.
