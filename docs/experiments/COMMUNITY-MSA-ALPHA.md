# 실제 커뮤니티 MSA로 검증하는 코드·실행 연결

관련 이슈: [Story #175](https://github.com/DDINGJOO/JJAM-TONG/issues/175), [command #176](https://github.com/DDINGJOO/JJAM-TONG/issues/176), [projection·query #177](https://github.com/DDINGJOO/JJAM-TONG/issues/177), [로컬 통합 #178](https://github.com/DDINGJOO/JJAM-TONG/issues/178), [수집기 Git 출처 #179](https://github.com/DDINGJOO/JJAM-TONG/issues/179).

이 실험은 별도 소비자 앱을 실제로 실행하고, 그 앱의 정확한 빌드에 코드와 Trace를 연결한다. 애플리케이션은 `JJAM-TONG-playground` 로컬 체크아웃의 `enterprise/`에 둔다. 플랫폼의 공통 분석·저장·조회 코드는 특정 저장소나 게시판 이름으로 분기하지 않는다.

## 사용자가 하려는 일

작성자는 글을 쓰고 수정·삭제한다. 요청이 재전송되거나 동시에 들어와도 같은 멱등 키로 글과 이벤트를 중복 생성하지 않는다. 읽기 사용자는 쓰기와 다른 사용자의 내부 관리 기능을 실행할 수 없다.

조회 모델은 이벤트를 받아 갱신된다. 아직 도착하지 않은 데이터는 PENDING으로 표시한다. 통합 조회는 두 소스를 병렬 호출하며, 한쪽이 느리면 성공한 쪽의 데이터를 유지하고 PARTIAL과 TIMEOUT을 표시한다. 캐시가 실패하면 DB 출처를 명확히 표시하고, 복구 뒤에는 오래된 캐시를 반환하지 않아야 한다.

SRE는 실패·재시도·중복 처리·버전 충돌이 어디서 발생했는지 확인한다. 에이전트는 관측 근거의 모듈·리비전·빌드·산출물·수집 설정을 고정하여 같은 소스만 조회한다. 정적 호출 후보와 관측 parent/link는 서로 다른 근거다.

## 실행 구조

```mermaid
flowchart LR
    U[인증한 사용자] --> C[command · MVC와 가상 스레드]
    C --> DB1[(command DB · post와 outbox)]
    C --> R[(Redis 읽기 캐시)]
    DB1 --> P[outbox publisher · OTel 문맥 복원]
    P --> K[Kafka]
    K --> A[activity 소비자 그룹]
    K --> N[notification 소비자 그룹]
    A --> DB2[(projection DB)]
    N --> DB2
    U --> Q[query · WebFlux와 Netty]
    Q -->|병렬 HTTP| C
    Q -->|병렬 HTTP| V[projection 조회 API]
    V --> DB2
    C -. OTLP .-> O[로컬 Collector]
    Q -. OTLP .-> O
    V -. OTLP .-> O
```

Kafka의 두 그룹은 별도 listener로 실행된다. 각 그룹의 이벤트 ID 중복 제거와 조회 모델 갱신은 같은 PostgreSQL 트랜잭션에서 처리한다. 오래된 버전으로 조회 모델을 덮어쓰지 않는다. 쓰기와 outbox도 같은 트랜잭션에 저장하며, 발행은 최소 한 번 전달을 전제로 한다.

기존 Sandbox의 인프라는 재사용하되 새 DB 두 개, 전용 토픽과 캐시 접두사를 사용한다. 기존 앱의 테이블을 변경하거나 기존 컨테이너를 재시작하지 않는다. Docker 메모리 사용 표본과 새 컨테이너의 상한을 검사하지만, 이 표본을 처리량이나 HA의 검증으로 보지 않는다.

## 빌드와 수집의 근거

편집 중인 원본을 clean으로 바꾸지 않는다. 합성 앱을 무시되는 새 로컬 Git 저장소에 복사하고 캡처 커밋을 만든 뒤, 그 소스에서 세 모듈을 빌드한다. 원본 저장소에는 커밋하거나 push하지 않는다. 실행 JAR의 SHA-256, 캡처 리비전과 모듈·빌드 ID를 같은 실행 설정과 OTel 리소스 속성에 전달한다. 이 기록은 로컬 호출자가 만든 근거이며 원격 CI의 빌드 증명은 아니다.

공통 `project_analysis`는 명시적인 모듈·소스 루트·산출물·manifest를 입력받는다. 정확한 분석 인덱스를 PostgreSQL에 게시하고, 소스·리비전·산출물·인덱스가 맞는 경우에만 runtime binding을 연결한다. 잘못된 산출물, 수집 설정, 인덱스 해시와 없는 분석본은 성공으로 연결하지 않는지 별도로 확인한다.

실제 통합 중 수집기 결함도 발견했다. 고정 Java 바이트를 출력 디렉터리 아래에서 분석하면서, 그 상위 저장소의 Git 정보를 원본 출처로 읽고 있었다. #179는 파싱할 고정 바이트의 경로와 원본 Git 출처를 분리한다. 서로 다른 원본·출력 저장소, 출력 위치 이동, Git이 없는 입력, 수집 도중 출처 변경을 회귀로 검사한다. 기존 실패 snapshot을 고쳐 성공으로 보이게 만들지 않는다.

브라우저 검증에서는 `POST /api/posts`의 `service.create(auth.getName(), ...)`가 정적 호출 후보에 나타나지 않았다. 같은 소스 바이트에 빌드가 사용한 Spring Security 의존성 JAR을 제공하자 `Authentication.getName()`의 반환 타입을 해석하고 Service 호출을 연결했다. 이 대조에서 해당 진입점의 직접 후보는 0건에서 1건으로 바뀌었다. 호출 누락의 원인이 모두 Spring 의존성 주입에 있는 것은 아니며, 인수의 외부 타입을 해석할 정보가 부족한 경우도 구분해야 한다.

[#182](https://github.com/DDINGJOO/JJAM-TONG/issues/182)는 프로젝트 입력에서 이 명시적 의존성을 전달하는 경로를 다룬다. 실제 실행 JAR 내부의 의존성을 해시로 고정하고, 분석기에는 제한된 공통 classpath를 전달한다. classpath는 타입 해석에 사용할 클래스 경로다. 전체 Maven 캐시를 자동으로 신뢰하거나 대상 빌드를 실행하여 수집하지 않는다. 모듈별 의존성이 충돌하는 경우와 제공하지 않은 타입은 별도 분석·미해결 범위로 남는다.

## 검증과 결과 해석

행동 명세는 소비자 앱의 `enterprise/specs/community.feature`, 실제 HTTP 검증은 `enterprise/verify.py`다. 결과는 로컬 `verification.json`에 시나리오별로 남기며, 장애 주입 해제 실패도 실패로 기록한다. 인증·권한, 동시 멱등성, 두 Kafka 그룹, 중복 재전송, 소비 재시도, Redis HIT·fallback·쓰기 중 장애 복구, timeout, rollback, 버전 충돌, 워커 재시작과 삭제 전파를 검사한다. 기동 직후 timeout은 준비 과정의 관측값으로 남기고, 이후 행동 검증은 소스 어댑터의 준비를 확인한 뒤 실행한다.

`experiments/community_msa_evidence.py`는 Collector의 실제 OTLP JSON과 회전된 파일을 읽는다. 현재 빌드의 정확한 리소스만 관계 판정에 사용하고 이전 빌드의 span은 별도 집계한다. 병렬 실행은 지연 시간의 합으로 추정하지 않고, 같은 Trace에 연결된 두 내부 HTTP span의 시간 구간이 겹치는지 확인한다. Kafka 전달은 실제 parent 또는 span link로 연결하고, 서로 다른 소비자 그룹 속성 두 개를 요구한다. 같은 그룹의 두 번 재시도를 독립 소비로 세지 않는다.

`experiments/community_msa.py`의 로컬 poller는 실제 앱의 `logging-otlp` 출력을 현재 지원하는 파일 어댑터에 전달한다. 빈 poll은 IDLE, 재전송은 REPLAYED로 구분하며 0건을 새 근거 수집 성공으로 주장하지 않는다. Collector의 OTLP 수신과 화면의 파일→DB 수집은 별도로 검증한다. Collector 파일을 직접 받는 네트워크 수신기를 구현한 결과는 아니다.

## 사람이 확인할 화면

| 화면 | 주소 | 실행 근거의 범위 |
| --- | --- | --- |
| command 코드·API·Trace | http://127.0.0.1:28761/service-analysis | command 빌드에 연결한 기록 |
| projection 코드·API·Trace | http://127.0.0.1:28762/service-analysis | projection 빌드에 연결한 기록 |
| query 코드·API·Trace | http://127.0.0.1:28763/service-analysis | query 빌드에 연결한 기록 |

각 화면에서 세 모듈의 정적 소스를 탐색할 수 있다. Trace 조사 시작점은 화면별 runtime binding에 맞는 API를 선택한다. command에서는 `POST /api/posts`, query에서는 `GET /api/feed/{id}`를 선택해 호출 후보 그래프 → 같은 버전의 Trace 후보 → 서비스별 관측 메서드 순서로 조사한다. 다른 모듈의 API를 고르면 연결을 추정하지 않는다. 화면의 전체 미해결 건수는 선택한 요청의 오류 건수를 뜻하지 않는다.

[#180](https://github.com/DDINGJOO/JJAM-TONG/issues/180)의 [다중 서비스 Trace 계약](../contracts/RUNTIME-FEDERATION.md)을 적용한 로컬 화면에서는 등록한 세 서비스의 정확한 분석본을 함께 조회한다. 실제 피드 Trace의 command·projection·query 기록은 13/7/7개였고, 각 서비스의 관측 메서드에서 해당 버전의 정적 코드 후보로 이동했다. 관측 parent·link와 정적 후보는 구분한다. 임의 서비스의 자동 등록이나 운영용 사용자 인가를 완료한 결과는 아니다.

11월 24일에는 128 MiB 파일 상한으로 종료됐던 수집기를 복구했다. [수집 복구와 재시작 검증](TRACE-CAPTURE-RECOVERY.md)은 기존 파일 보존, 저장 커서 이후 자동 수집, 실제 요청을 재시작 전후로 저장한 근거를 기록한다. 화면의 최근 heartbeat와 빌드 `LINKED`는 별개이며, 중단 구간·파일 교체의 부분 상태를 유지한다.

[#181](https://github.com/DDINGJOO/JJAM-TONG/issues/181)의 화면 개선은 명시한 역할에 따라 업무 API를 먼저 선택하고 관리·내부 API도 전체 목록에 보존한다. 독립 브라우저 검증에서 역할 필터와 선택 상세의 유지, 미설정 로그·SBOM의 구분을 확인했다. 별도 합성 화면에서는 81개 API를 두 페이지로 나눠, 첫 페이지에 해당 역할이 없어도 다음 페이지로 이동할 수 있는지 검증했다. 이 합성 화면은 새 소스 분석이나 실제 사람의 작업 시간·오선택 측정 결과가 아니다.

## 앞으로 검증할 범위

로컬 Basic 인증과 역할 경계는 운영용 SSO·TLS·테넌트 인가를 대체하지 않는다. 이 실험은 단일 command 인스턴스 기준이며 다중 인스턴스의 캐시 일관성, outbox claim/lease, 수용량과 오토스케일을 증명하지 않는다. poison message 처리 정책, 네 신호의 운영 저장소·보존·유실 관리, SBOM·CMDB·SIEM 연계도 각 요구사항의 검증이 필요하다. Kafka·Redis·DB 장애는 실제 중단과 명시적 어댑터 장애 주입을 구분해서 평가한다.
