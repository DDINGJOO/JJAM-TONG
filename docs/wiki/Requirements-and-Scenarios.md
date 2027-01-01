# 요구사항과 게시판 시나리오

[위키 홈](Home.md) · 원본: [BDD 인덱스](../requirements/README.md), [자동화 제품 기획](../requirements/AUTOMATION.md)

## 게시판을 기준으로 묻는 질문

아래는 **검증할 합성 시나리오**다. 실제 게시판 서비스·클러스터가 구현되거나 수락 테스트가 통과한 것으로 읽지 않는다.

| 상황 | 확인하려는 결과 | 명세와 작업 |
| --- | --- | --- |
| GitHub 모노레포를 연결했더니 게시판 API와 백그라운드 작업 서비스가 발견됨 | 등록 조건을 충족한 서비스 선언과 코드 구조에서 추정한 서비스 후보를 구분하고 중복 등록을 막음 | [온보딩](../../specs/features/10-automated-onboarding.feature), [S03 #10](https://github.com/DDINGJOO/JJAM-TONG/issues/10), [S09 #30](https://github.com/DDINGJOO/JJAM-TONG/issues/30) |
| `Controller → Service → private 검증 → Repository` | 코드상 호출 가능 관계와 실제 요청에서 실행된 관계를 따로 표현 | [메서드 관계](../../specs/features/01-code-relations.feature), [S01 #3](https://github.com/DDINGJOO/JJAM-TONG/issues/3) |
| 새 코드가 올라왔지만 운영은 이전 빌드 | 해당 요청이 실행한 빌드·소스·분석 버전을 찾아 연결 | [버전 식별](../../specs/features/02-version-identity.feature), [S02 #6](https://github.com/DDINGJOO/JJAM-TONG/issues/6) |
| 메서드 삭제·이름 변경, 알림 중복·역순·누락 | 자동 갱신과 실패·오래된 결과·수집 공백을 설명 | [관계 갱신](../../specs/features/03-graph-refresh.feature), [S03 #10](https://github.com/DDINGJOO/JJAM-TONG/issues/10) |
| 배포 뒤 게시글 조회가 느려짐 | 느린 실행과 비교 조건·누락을 조회하고 원인 가설과 사실을 구분 | [에이전트 근거](../../specs/features/04-agent-evidence.feature), [SRE 분석](../../specs/features/05-sre-analysis.feature), [S04 #13](https://github.com/DDINGJOO/JJAM-TONG/issues/13), [S05 #17](https://github.com/DDINGJOO/JJAM-TONG/issues/17) |
| 수집 큐나 저장소가 포화되거나 수집 연결이 끊김 | 업무 결과·예외·비동기 완료를 기준선과 대조하고 샘플링 제외, 확인된 유실, 유실 여부 미확인을 구분. 재시도 상한과 연결 재개 후 새 기록의 수신·영속 보관을 각각 검증 | [BDD-SRE-003~004](../../specs/features/05-sre-analysis.feature), [T10 #19](https://github.com/DDINGJOO/JJAM-TONG/issues/19), [보완 #281](https://github.com/DDINGJOO/JJAM-TONG/issues/281) |
| 요청·수집 부하와 코드·버전 규모가 늘거나 한 서비스가 폭주함 | 업무와 플랫폼의 목표 충족 부하, 적체·신선도·서비스별 격리와 부하 감소 후 복구를 각각 검증 | [수용량 계획](../experiments/CAPACITY-VALIDATION.md), [BDD-SRE-005~008](../../specs/features/05-sre-analysis.feature), [T10 #19](https://github.com/DDINGJOO/JJAM-TONG/issues/19) |
| 여러 조직·팀이 사용하며 권한 회수·장애·복원·업그레이드를 수행함 | 조직 격리와 현재 권한·감사·기업 운영 목표를 유지하고 검증 수준과 미측정을 설명 | [기업 운영 요구](../requirements/ENTERPRISE.md), [BDD-ENT-001~009](../../specs/features/11-enterprise-operations.feature) |
| 입력 폭주·자동 확장·축소와 자원 교체가 발생함 | 단계별 신호·기동·인계·후속 병목·예산을 판정하고 대상의 당시 배포/빌드 연결을 보존 | [자동 확장 요구](../requirements/AUTOSCALING.md), [BDD-ASC-001~009](../../specs/features/12-autoscaling.feature), [#19](https://github.com/DDINGJOO/JJAM-TONG/issues/19)·[#37](https://github.com/DDINGJOO/JJAM-TONG/issues/37) |
| EKS·ECS·일반 Kubernetes 배포가 같은 DB를 사용 | 서비스·배포·실제 자원·공유 관계를 시점과 출처로 구분 | [인프라](../../specs/features/06-infrastructure.feature), [합성 모델의 배포·실행 검증](../requirements/EVIDENCE-MODEL.md#배포실행인프라-근거-검증), [카탈로그 매핑](../../specs/features/09-catalog-mapping.feature), [S06 #20](https://github.com/DDINGJOO/JJAM-TONG/issues/20), [S09 #30](https://github.com/DDINGJOO/JJAM-TONG/issues/30) |
| 느린 요청과 노드 이벤트가 가까운 시각에 발생함 | 요청이 관측된 Pod와 노드 배치 근거를 조회하고 관계 미확인과 권한 제한을 구분 | [BDD-INF-003](../../specs/features/06-infrastructure.feature), [합성 모델 검증](../requirements/EVIDENCE-MODEL.md#배포실행인프라-근거-검증), [#266](https://github.com/DDINGJOO/JJAM-TONG/issues/266) |
| 자산 소유자가 바뀌거나 재배포 전후로 보안 이벤트가 수집됨 | 당시 소유권과 배포·자산 관계를 확인하고 허용된 보안 근거를 조회 | [CMDB](../../specs/features/07-cmdb.feature), [보안](../../specs/features/08-security.feature), [S07 #24](https://github.com/DDINGJOO/JJAM-TONG/issues/24), [S08 #27](https://github.com/DDINGJOO/JJAM-TONG/issues/27), [T15 #28](https://github.com/DDINGJOO/JJAM-TONG/issues/28) |

## 배포가 겹칠 때의 요청과 빌드 조회

서비스 신뢰성 엔지니어(SRE)는 “배포가 겹치는 동안 이 요청은 어느 빌드에서 처리됐는가?”를 묻는다. 같은 시각에 유효한 두 배포의 빌드가 다르면, 관측 근거가 있는 요청을 각각 해당 실행 인스턴스와 배포 리비전 및 빌드에 연결한다. 배포 연결을 뒤늦게 확보해도 실행 근거가 없는 요청의 연결은 미확인으로 남긴다. 수집 실패를 표시하려면 별도 근거가 필요하다. [BDD-INF-007](../../specs/features/06-infrastructure.feature) · [상위 반례 검토 #22](https://github.com/DDINGJOO/JJAM-TONG/issues/22) · [보완 #271](https://github.com/DDINGJOO/JJAM-TONG/issues/271)

- **사람 화면**에서는 서비스와 환경을 고르고 해당 시각의 요청에서 실행 인스턴스, 배포, 빌드, 원본 근거 순으로 이동할 수 있어야 한다. 실행 근거를 확인하지 못한 요청과 조회 상한으로 일부만 표시된 후보 목록을 구분할 수 있어야 한다.
- **에이전트 조회**에서는 조사할 요청의 발생 시각(`validAt`), 어느 시각까지 확보한 근거를 쓸지 정하는 조회 기준, 개별 관계 주장을 확보한 시각(`knownAt`)을 구분한다. 허용된 후보가 정확히 두 개면 상한 2에서 두 근거를 모두 반환한다(`MATCH`). 세 개면 두 근거와 부분 결과 상태 및 이유(`PARTIAL`/`QUERY_LIMIT`)를 반환한다. 권한 밖 근거의 식별자나 개수는 공개하지 않는다. [BDD-INF-008](../../specs/features/06-infrastructure.feature) · [합성 모델의 배포·실행 검증](../requirements/EVIDENCE-MODEL.md#배포실행인프라-근거-검증)

같은 조회 조건과 권한 범위에서 남은 근거를 이어서 조회하는 동작은 제품 요구로 남긴다. 후속 페이지의 요청 형식, 공급원 간 시계 오차의 허용 범위, 근거 보존 기간은 미결이다. 실제 공급자 수집과 화면 탐색은 제품 검증 항목이다. [근거 시간 모델](../requirements/EVIDENCE-MODEL.md) · [설계 토론](../DISCUSSIONS.md)

## 재배포 전후의 보안 근거 조회

보안 담당자가 “이 이벤트는 어느 배포 리비전과 자산에 연결되며 어떤 근거로 확인할 수 있는가?”를 묻는다. 이벤트 발생 시각에 유효한 서비스·불변 배포 리비전·자산 관계를 찾고, 리소스의 공급원과 계정·리전 등 원본 범위, 원본 ID, 생성 세대를 대조한다. 합성 사례에서는 배포 교체 경계, 같은 원본 ID의 다른 리소스, 플랫폼이 뒤늦게 알게 된 이벤트의 연결 결과를 확인한다. [BDD-SEC-001~003](../../specs/features/08-security.feature) · [근거의 식별과 시간 모델](../requirements/EVIDENCE-MODEL.md)

- **사람 화면의 판정 기준**은 서비스에서 배포 리비전과 조사 시간 범위를 고른 뒤 허용된 이벤트와 관계 근거에 도달하는 것이다. 다른 리비전을 선택하면 당시 관계를 다시 확인할 수 있어야 한다. 좁은 화면에서도 일치 기록 없음, 조회 오류, 접근 제한이나 수집 공백, 관계 충돌과 표시량 상한을 구분할 수 있어야 한다.
- **에이전트 조회의 판정 기준**은 조직·환경·대상·조사 구간·조회 기준 시각·응답 상한을 지정해 허용된 근거를 재조회하는 것이다. 조회 기준에는 그 시각까지 플랫폼이 알게 된 근거만 포함한다. 결과에는 출처, 발생 및 플랫폼 인지 시각(`knownAt`), 연결의 신뢰 수준과 이유, 확인한 범위가 있어야 한다. 상한에 도달하면 허용된 결과 중 일부만 반환했음을 밝히고 다음 조회 방법을 제공한다.

조회 범위와 대응 권한의 초안은 BDD-SEC-002·003에서 다룬다. 일치 건수는 수집이 완료되고 조회에 성공한 허용 구간에만 표시한다. 수집 지연·조회 실패·권한 거절이 있는 구간은 사유를 따로 표시한다. 사람은 같은 조사 구간에서 각 상태를 확인하고, 에이전트는 구조화된 결과에서 건수를 집계한 구간과 구간별 제한 사유를 확인한다. 확인된 0건은 해당 구간에서 조회한 기록의 결과다. [보안 BDD](../../specs/features/08-security.feature) · [T16 #29](https://github.com/DDINGJOO/JJAM-TONG/issues/29)

공급원 교체 전후에는 허용된 원본 근거의 참조(예를 들어 `siem-a/event-7`), 출처, 발생 시각과 플랫폼 인지 시각을 대조한다. 현재 읽기 권한이 있으면 해당 참조에서 허용된 원본 근거 필드를 확인할 수 있다. 권한을 회수하면 같은 참조를 열어도 접근이 제한된다. 새 연결에서 기존 권한을 확인할 수 없으면 해당 범위의 접근을 차단한다. [공급원 교체의 공통 명세 BDD-AGT-004](../../specs/features/04-agent-evidence.feature)

원본 본문·개인정보·토큰은 조회 결과와 감사 기록에서 제외한다. 읽기 권한만 가진 에이전트가 차단·격리·배포 변경·권한 변경·자산 삭제를 요청하면 플랫폼은 실행을 거절하고 사람이 검토할 근거를 제공한다.

보안 화면과 에이전트 조회는 검증 계획 단계다. 이 사례의 화면 탐색과 실제 공급원 조회는 제품에서 검증할 항목으로 남아 있다.

| 미결정 사항 | 결정에 필요한 근거 |
| --- | --- |
| 보안 정보 및 이벤트 관리(SIEM) 제품과 탐지·저장 파이프라인 | 공급원별로 원본 참조·수집 범위·지연을 어떻게 보존하는지 비교 |
| 공급원 교체 시 권한 매핑과 수집 지연 판정 기준 | 역할과 자원 범위가 다른 연결을 대조하고, 매핑 미확인 시 공개할 상태와 수집 지연을 판정할 신호를 검토 |
| 신뢰 수준의 표현과 시계 오차 허용 범위 | 출처가 충돌하거나 공급원 시각이 어긋날 때 연결을 보류하는 조건을 합성 사례로 확인 |

## 승인한 Gradle 서비스의 로컬 등록

[#30](https://github.com/DDINGJOO/JJAM-TONG/issues/30)의 도입 운영자는 `publish-gradle-service`에 별도 승인 파일과 그 지문을 주어 모듈 하나를 등록한다. 터미널에서 받은 스냅샷 ID·지문·테넌트로 `catalog_cli --format json`을 실행하면 저장소 참조, 승인 리비전, 모듈 경로와 선언 출처를 확인할 수 있다. 신뢰 수준은 `DECLARED`이며 실제 Gradle 평가와 배포에는 별도 근거가 필요하다. [발행·조회 방법과 합성 검증](../contracts/LOCAL-GRADLE-CATALOG.md)

발행할 때는 프로젝트 루트와 승인 파일 경로에 `..`를 쓸 수 없다. 기존 `discover` 명령은 실제 디렉터리를 거치는 상위 이동을 허용한다. Gradle 설정의 상대 경로 리터럴은 발견기가 정규화한 값으로 승인 경로와 대조한다. 동적 설정, 토큰 사이의 세로 탭, `include`의 마지막 인수 뒤 쉼표, Kotlin의 중첩 블록 주석은 `UNSUPPORTED`로 처리한다. 조회할 등록본에 서비스가 없으면 `MISSING`을 표시하고, 등록본을 읽을 수 없거나 고정값이 다르면 조회를 거절한다.

## 승인된 SDK를 포함한 Java 실행 이미지

[#6](https://github.com/DDINGJOO/JJAM-TONG/issues/6)의 Java 개발자는 [이미지 준비 방법](../../jjamtong/sdk/java/evidence-contract/README.md#승인된-sdk로-java-실행-이미지-만들기)에 따라 별도로 받은 릴리스 ID와 SHA-256 지문으로 SDK JAR을 대조한다. JDK 21로 앱 모듈을 컴파일하고 `jlink`로 실행 이미지를 만든다. 터미널에서는 이미지 준비 상태와 SDK 및 진입 모듈 JAR의 지문을 확인한다. 실행 장비에서 이미지의 `bin/java`로 앱을 시작하면 SDK가 만든 빌드 식별 정보에서 진입 모듈 JAR의 지문을 읽을 수 있다.

로컬 합성 시험은 단일 앱 모듈과 SDK 호출을 별도 모듈에 둔 앱을 확인한다. SDK, 진입 모듈, `--dependency-jar`로 지정한 모듈이 모두 이미지에 있어야 한다. `jlink`가 보고한 각 모듈의 출처는 파일시스템에서 작업 디렉터리의 해당 JAR과 같은 파일을 가리켜야 한다. 서비스 제공 모듈처럼 지정했지만 링크 결과에 없는 모듈은 `UNSUPPORTED`와 `reason=dependency-module-not-linked`로 처리한다.

게시 전에는 이미지에 넣은 진입 모듈 JAR을 다시 읽어 준비할 때 얻은 지문과 대조한다. 지문이 다르면 `PARTIAL`, 읽기가 거부되면 `RESTRICTED`를 표시하며 새 이미지를 게시하지 않는다. 앱이 보고하는 JAR 지문은 이미지의 진위를 인증하는 근거와 별개다. 승인이 누락되면 `UNKNOWN`을 표시한다. 이미지 생성이 중단되거나 출처를 확인하지 못하면 `PARTIAL`을 표시한다. 의존 모듈을 확인하는 도구가 신호로 종료돼도 `reason=interrupted`를 표시한다. 읽기나 쓰기가 거부되거나 출력 이름이 이미 있으면 기존 출력을 보존한다. 기존 이름을 보호하는 이름 변경 기능이 없거나 출력 경로에 경로 목록 구분자(`:`)가 있으면 `UNSUPPORTED`를 표시한다.

작업 디렉터리에서 이미지의 실행기로 모듈을 확인한다. 최종 경로에서는 모듈 저장소인 `lib/modules`를 제외한 상태에서 실행기의 접근 권한, 앱 JAR의 지문과 런타임 파일을 확인한다. 이미지 디렉터리의 탐색을 차단하고 실행 권한을 제거한 `bin/java`를 돌려놓는다. `bin`의 탐색을 차단한 상태에서 이미지 디렉터리를 다시 열고 모듈 저장소를 옮긴다. 최종 경로에서 앱 JAR의 지문을 다시 대조하고 모듈 저장소와 런타임 파일을 읽는다. 읽기가 거부되거나 런타임 파일이 사라지면 게시를 되돌리려 한다. `bin` 목록에 있는 `java`의 파일 번호와 열어 둔 실행기를 대조한다. macOS에서 이미지 디렉터리, `bin`, 실행기에 확장 접근 제어 목록(ACL)이 있으면 `RESTRICTED`와 `reason=output-acl`을 표시한다. 접근을 차단할 수 없는 파일시스템은 `UNSUPPORTED`로 처리한다. 확인을 통과하면 실행기의 실행 권한을 복원하고, 마지막으로 열어 둔 `bin`의 탐색 권한을 복원할 때 게시를 확정한다.

게시를 확정하기 전에 실패하면 이미지 디렉터리의 탐색을 차단하고 작업 디렉터리로 되돌리려 한다. 되돌렸는지 확인할 수 없으면 `publication=UNKNOWN`을 표시한다. 이미지 디렉터리의 탐색 차단도 확인할 수 없으면 `seal=UNKNOWN`을 함께 표시한다. 정리하기 전에 되돌린 이미지의 `bin`, 실행기, `lib` 디렉터리와 모듈 저장소가 준비할 때의 항목과 같은지 확인한다. 모듈 저장소를 읽을 수 없어도 파일 정보를 대조한다. 항목이 바뀌었거나 확인할 수 없으면 작업 디렉터리를 보존하고 `cleanup=UNKNOWN`을 표시하며 처음 실패한 사유를 유지한다. 출력이나 정리가 미확인이면 남은 후보를 실행하지 않는다. 작업 중인 프로세스가 종료된 뒤 각 이미지의 소유자와 기존 빌드 근거를 확인하고, 준비 작업이 남긴 파일로 확인된 항목만 정리한다. 준비는 개인 작업 공간에서 수행하며 작업이 끝날 때까지 출력 경로와 임시 디렉터리의 이름 및 접근 권한을 유지한다.

출력 부모를 심볼릭 링크로 지정해도 요청 경로에서 준비에 사용한 부모와 이미지 디렉터리를 확인한다. 다른 디렉터리를 가리키거나 접근이 거부되면 새 이미지의 게시를 확정하지 않고 이전 이미지를 보존한다. JDK 모듈 디렉터리의 목록이나 그 안의 JMOD 파일을 읽을 권한이 없으면 기존 이미지를 보존하고 `RESTRICTED`와 `reason=jdk-denied`를 표시한다.

JDK의 `jmods/java.base.jmod`가 이름 있는 파이프(FIFO)면 대기 없이 해당 후보를 거부한다. 경로를 직접 지정한 경우 `UNSUPPORTED`와 `reason=jdk-21-unavailable`을 표시하고, 자동 탐색 중이면 다음 후보를 확인한다. JDK를 확인하다 시간 초과가 발생하면 도구의 종료를 확인한 뒤 다음 후보를 검사한다. 종료 신호가 거부되면 출력 파이프를 닫고 최대 2초 동안 종료를 확인한다. 시간 초과 이후 사용할 후보를 찾지 못했거나 도구의 종료를 확인할 수 없으면 `PARTIAL`과 `reason=tool-timeout`을 표시하고 기존 이미지를 보존한다. 이미지 준비 중에 호출한 프로세스의 종료를 확인할 수 없다면 준비 명령은 `cleanup=UNKNOWN`을 표시하고 작업 디렉터리를 남긴 채 종료한다. 사용자는 해당 프로세스의 종료를 확인한 뒤 작업 디렉터리를 정리한다.

게시를 확인하거나 되돌리는 동안 `SIGINT`나 `SIGTERM`이 도착하면 그 결과를 반영한 뒤 중단한다. `bin`의 탐색 권한을 복원해 게시를 확정했다면 중단 결과에 `PARTIAL`과 `publication=CONFIRMED`를 함께 표시한다. 작업 디렉터리 정리를 확인할 수 없으면 `cleanup=UNKNOWN`을 표시한다. 정리 도중 연 하위 디렉터리를 닫지 못한 경우도 여기에 해당한다. 준비 스크립트의 `output_descriptor`가 관리하는 파일 디스크립터를 닫지 못하면 `descriptorClose=UNKNOWN`을 표시하고 앞서 실패한 사유가 있으면 유지한다. 실행 장비에서 앱 JAR이 없거나 읽을 권한이 없으면 예제 앱은 경로가 없는 고정 오류 문구를 표시하고 종료한다.

선언 이름이 중복되는 모듈은 거부한다. 별도로 승인한 구형 SDK 자동 모듈 JAR은 `jlink`에서 거부한다. 회귀 시험은 모듈 선언을 추가하기 전 커밋의 빌드 스크립트로 구형 JAR을 다시 만들고 클래스 경로 실행도 확인한다. macOS 격리 시험은 준비할 때 체크아웃·캐시·네트워크를 차단하고, 옮긴 이미지를 실행할 때는 호스트 JDK도 차단한다. 두 시험에서는 앱이 출력한 지문을 진입 모듈 JAR의 지문과 대조하고, 준비 스크립트와 시험 파일의 SHA-256을 출력한다. 이 값으로 시험 결과가 어느 변경본에 해당하는지 확인한다.

## BDD를 읽는 규칙

BDD는 사용자의 행동과 기대 결과를 시나리오로 표현하는 방식이다. 보안 시나리오를 포함해 `@draft @required`가 붙은 명세에서 `@required`는 구현 대상을, `@draft`는 검토 중인 세부 행동을 뜻한다. 현재는 시나리오를 실행하는 테스트 도구가 없으므로 명세를 작성한 것과 수락 테스트를 통과한 것을 구분한다. 시나리오 ID와 상위 스토리·검증 태스크의 연결 관계는 [원본 인덱스](../requirements/README.md)와 [로드맵](../../ROADMAP.md)에서 확인한다.

새 요구는 먼저 사용자·전제·행동·기대 결과를 쓰고, 정상 예와 함께 누락·충돌·권한·버전 불일치 반례를 붙인다. 기존 시나리오에 연결할 수 있으면 중복 이슈를 만들지 않는다. 구현 전에는 검증용 예제와 입력(fixture), 판정 방법, 아직 정하지 않은 정책을 이슈에 남긴다.

## 계속 지켜야 할 구분

- 정적 호출 후보와 실제 관측 호출을 구분한다. 관측하지 못했다고 호출 불가능으로 단정하지 않는다.
- 소스 commit, 실제 build/artifact, 배포, 분석기·스키마·설정 버전을 구분한다.
- 선언한 자원 관계와 수집한 사실, 추정 매핑과 확인한 매핑을 구분한다.
- 연결·조회 권한을 배포·수정·보안 대응 실행 권한으로 확대하지 않는다.

[로컬 비교 명령](../../jjamtong/tools/analysis_reuse/README.md#두-승인-빌드의-정적-호출-경로-비교)은 Java 발행본 두 개와 소유자가 빌드별로 별도 전달한 [#371 정적 경로 조회](https://github.com/DDINGJOO/JJAM-TONG/issues/371) 형식의 승인값을 사용한다. [릴리스 조사 #6](https://github.com/DDINGJOO/JJAM-TONG/issues/6)에서는 저장소·모듈과 분석 설정이 일치할 때 첫 호출 이후의 경로 변경을 분석기별로 확인할 수 있다. 발행본과 빌드 지문으로 양쪽 근거를 식별한다. 호출 해석이나 도달 여부에 공백이 있거나 탐색 상한에 도달한 분석기의 추가·제거 판정은 보류한다. 실제 실행 상태는 `NOT_COLLECTED`로 표시한다.

끝점 입력에는 승인된 원래 모듈 ID를 사용한다. 하이픈으로 시작하는 ID는 `--from-module`과 `--to-module`로 전달한다. 응답의 `methods[].module`에는 원래 ID에서 계산한 고정된 SHA-256 참조를 표시한다. 응답과 출처 정보에는 원래 모듈 ID, 로컬 절대 경로, 소스 본문을 싣지 않는다. 반환할 경로의 클래스·메서드 이름이나 JVM(자바 가상 머신) 서술자가 표시 범위를 벗어나면 `UNSUPPORTED`로 응답하고 경로와 건수를 생략한다.

아직 정하지 않은 API 필드·보존 정책·계측 범위·비용 상한은 [설계 토론](../DISCUSSIONS.md)에서 검토한다.

[대규모 레거시 코드 분석 요구](../requirements/CODE-ANALYSIS-SCALE.md)는 공통 모듈 집중·순환·다형성·생성 코드·프레임워크와 이벤트를 검증 대상으로 둔다. [BDD-UPD-005~010](../../specs/features/03-graph-refresh.feature)은 정확 입력 재사용, 무효화, 손상·동시 요청·자원 실패와 복잡 구조의 후보·해석 공백을 명세한다. 한정된 CLI 검증과 전체 제품 수락 테스트는 구분한다.

같은 명세의 BDD-UPD-011·012는 최적화 전후에 소스 위치·관계를 보존하고 패키지·소스 배치가 다른 입력을 처리하도록 요구한다. [파서 메모리 검증](../experiments/JAVA-PARSER-MEMORY.md)은 그중 한정된 Java 도구의 실제 결과다. 분석 작업·빌드 발견·서비스 간 근거의 공통 계약은 후속 이슈에서 검증하며, 두 시나리오는 실행기 없는 Draft 상태를 유지한다.

[분석 작업 공통 계약](../requirements/ANALYSIS-JOB.md)과 BDD-UPD-013~018은 입력 버전·실행 시도·필수 단계·자원·완료·실패를 구분한다. 같은 내용의 단일 파일·분할 발행은 [로컬 계약 실험](../experiments/ANALYSIS-JOB-CONTRACT.md)에서 비교했으며 기존 Java·DB·화면 전환은 #68로 연결한다.

[근거의 식별과 시간 모델](../requirements/EVIDENCE-MODEL.md)과 [BDD-MDL-001~013](../../specs/features/13-evidence-model.feature)은 같은 커밋의 다른 산출물, 모듈·서비스의 다대다, 롤링 배포, 자원 재생성·공유, 지연 수집·정정·충돌·조회 제한을 다룬다. #65의 하위 #76에서 작은 계약 실험과 기존 분석의 메타데이터 연결을 검증하며, 전체 도메인 수집·운영 권한 구현과 구분한다.

[로컬 SBOM 입력 계약](../../jjamtong/tools/sbom_evidence/README.md)은 소프트웨어 자재 명세서(SBOM)에 선언된 구성요소·직접 관계와 출처를 기록한다. CycloneDX JSON 1.6과 SPDX JSON 2.3의 합성 입력으로 문서 바이트의 SHA-256을 기록하고, 로컬 산출물의 SHA-256을 호출자가 선언한 값과 대조하는 동작을 검증했다. 원본의 구성요소와 관계는 작성자의 선언으로 보존하며, 출처의 신뢰성 검증에는 별도 근거가 필요하다. 공백뿐인 대상 선언은 그대로 보존하며, 산출물 바이트의 해시가 일치해도 연결은 미확인(`UNKNOWN`)으로 남긴다. [#143](https://github.com/DDINGJOO/JJAM-TONG/issues/143) · [#152](https://github.com/DDINGJOO/JJAM-TONG/issues/152)

[서비스별 변경 이력](../requirements/SERVICE-HISTORY.md)은 서비스와 저장소를 구분하고 `서비스 → PR·커밋 → 정확한 빌드·분석본 → API·메서드 → 같은 빌드 Trace`의 탐색 계약을 제안한다. #162의 로컬 reader는 세 고정 snapshot에서 build·artifact·재분석·source-only·잘못된 Trace 상위 관계를 독립 합성값으로 판별한다. [BDD-HIST-001~012](../../specs/features/17-service-history.feature)와 합성 oracle 26개는 기대값이며 서비스 목록·이력 화면 구현은 아니다. 빌드의 정적 그래프·SBOM과 개별 Trace의 실제 실행·로그 범위는 다르게 읽는다.

[로컬 HTTP 조회 #171](https://github.com/DDINGJOO/JJAM-TONG/issues/171)은 이 reader의 세 연산을
별도 loopback listener로 연결한다. 호출자가 지정한 세 snapshot과 호스트 범위를
유지하며, 누락·미수집·불일치를 성공한 빈 목록으로 바꾸지 않는다. 최소 record만 지원하는
[현재 전송 계약](../contracts/SERVICE-HISTORY-QUERY.md#로컬-http의-최소-전송-계약)과 전체 이력
요구를 구분한다. 제한 상태의 하위 항목 전파는 [#174](https://github.com/DDINGJOO/JJAM-TONG/issues/174)에서
검증하고, record별 출처·시각·확장 정보는 [#173](https://github.com/DDINGJOO/JJAM-TONG/issues/173)의
[구현 전 공개 record 설계](../experiments/HISTORY-PUBLIC-RECORD-DESIGN.md)에서 대안·판별 회귀를
정리한다. 기존 서비스 분석 화면에 이력 탐색이 연결됐다는 뜻은 아니다.

[원자적 세대 발행](../requirements/SERVICE-WORKSPACE-PUBLICATION.md)은 손상된 새 후보를 거부하면 이전 분석 전체와 `STALE`을 유지한다. [로컬 결과](../experiments/SERVICE-WORKSPACE-PUBLICATION.md)는 단위·HTTP·브라우저 판정과 화면의 경고 보완, 입력을 매번 다시 읽는 비용을 구분한다.

[Datadog 역량 참조와 근거 중심 탐색 매핑](../requirements/DATADOG-CAPABILITY-MAP.md)은 #188에서 인프라·Trace·로그·프로파일·보안·SBOM의 서비스 중심 탐색을 기존 BDD와 연결한다. 정적·관측·추론·합성 근거와 권한·시간·부분 상태를 섞지 않는 상세 행동 제안이며 실행 수락 결과가 아니다.
