# 버전별 메서드 근거의 로컬 저장 공통부

분석 결과를 다시 조회할 때 다른 빌드의 메서드가 섞이면 잘못된 디버깅 근거가 된다. 이 도구는 기존 `method_evidence`가 만든 색인을 PostgreSQL에 보관하고, 선택한 분석의 정적 호출 후보와 실제 trace(요청 처리 중 기록한 호출 구간)를 각각 조회한다. 별도 대상 앱의 코드는 복사하지 않는다.

**첫 로컬 구현은 PostgreSQL 17.11과 기존 실험의 Psycopg 3.2.12를 재사용한다.** 저장 계약 `AnalysisRepository`와 그래프 조회 계약 `GraphQueryPort`를 나눴다. 계약은 소비자가 DB 제품을 몰라도 호출할 수 있는 Python 인터페이스다. 현재 PostgreSQL 어댑터가 둘을 구현하며, Neo4j 어댑터는 아직 없다. [선택 범위와 대안](../../../docs/decisions/0005-local-versioned-evidence-store.md), [검증 결과](../../../docs/experiments/VERSIONED-EVIDENCE-STORE.md)를 함께 읽는다.

## 로컬에서 실행한다

저장소 루트에서 Python 3.9 이상과 Docker Compose를 사용한다. 기존 가상 환경이 있으면 재사용한다. 의존성 목록은 기존 저장소 실험의 고정 버전이다.

```sh
python3 -m venv .local/evidence-store-venv
.local/evidence-store-venv/bin/pip install -r experiments/storage_lab/requirements.txt
export PYTHON=.local/evidence-store-venv/bin/python
docker compose -f jjamtong/platform/evidence/compose.yaml up -d --wait
export JJAMTONG_EVIDENCE_DSN='postgresql://evidence:synthetic-local-only@127.0.0.1:29632/evidence'
"$PYTHON" -m jjamtong.platform.evidence init
"$PYTHON" -m jjamtong.platform.evidence publish --tenant local-team --index "$INDEX_JSON"
"$PYTHON" -m jjamtong.platform.evidence graph \
  --tenant local-team --run-id "$ANALYSIS_RUN_ID" --index-sha256 "$INDEX_SHA256" \
  --analyzer wala --root "$MODULE" "$CLASS" "$METHOD" "$JVM_DESCRIPTOR" \
  --depth 4 --nodes 200 --edges 500
"$PYTHON" -m jjamtong.platform.evidence trace \
  --tenant local-team --run-id "$ANALYSIS_RUN_ID" --index-sha256 "$INDEX_SHA256" \
  --log "$OTLP_LOG" --trace-id "$TRACE_ID" --telemetry-config "$TELEMETRY_CONFIG_SHA256"
"$PYTHON" -m unittest jjamtong.platform.evidence.test_contracts jjamtong.platform.evidence.test_postgres \
  jjamtong.tools.method_evidence.test_evidence -v
docker compose -f jjamtong/platform/evidence/compose.yaml down
```

`INDEX_JSON`은 [기존 색인 생성 명령](../../tools/method_evidence/README.md)에서 받은 파일이다. `analysisRunId`와 `indexSha256`도 그 파일에서 가져온다. `--root`에는 모듈·클래스·이름·JVM descriptor 네 값을 모두 지정한다. descriptor는 인수·반환 타입을 포함한 메서드 식별자다. 이름은 같지만 인수 형식이 다른 메서드(overload)는 자동으로 선택하지 않는다. `-`로 시작하는 이름은 현재 CLI에서 지원하지 않는다.

Compose는 루프백 주소의 포트 29632에만 연결하며 CPU 1개·메모리 1 GiB로 제한한다. 예제 비밀번호는 합성 로컬 전용이다. `down`은 컨테이너·네트워크를 정리하고 데이터 볼륨을 보존한다. 기존 다른 Compose 프로젝트는 변경하지 않는다. DSN은 연결 정보를 담은 문자열이며 환경 변수로 읽는다. `jjamtong.platform.evidence` 하위 명령은 성공하면 JSON을 출력하고, 실패하면 종료 코드가 0이 아니다.

## 저장과 조회 계약

| 조건 | 실제 동작 |
| --- | --- |
| 새 조직 라벨·분석 실행 ID | 원본 색인과 분석기별 메서드·호출 관계를 같은 트랜잭션으로 발행 |
| 같은 ID·같은 색인 해시 재시도 | `created: false`; 기존 데이터를 그대로 반환 |
| 같은 ID·다른 색인 | `SnapshotConflict`; 덮어쓰지 않음 |
| 동시 발행 중 실패 | 원본과 그래프가 함께 롤백되어 일부 결과를 공개하지 않음 |
| 없는 이력 | `HISTORY_NOT_COLLECTED`; 최신 브랜치나 다른 빌드로 대체하지 않음 |
| 요청 해시와 원본·그래프 해시 불일치 | `VersionMismatch`; 결과를 연결하지 않음 |
| JavaParser / WALA 선택 | 각각의 메서드 목록·관계 종류·출처를 보존하고 두 관계를 합치지 않음 |
| 분석기 목록에 없는 호출 끝점 | 노드를 새로 만들지 않고 `danglingCalls`에 집계; 원본 호출은 색인에 보존 |
| 실제 trace | 기존 허용 항목 수집·빌드/설정 대조·미해결 overload 판정을 그대로 사용 |

트랜잭션은 원본과 조회용 관계를 전부 저장하거나 전부 취소하는 DB 작업 단위다. 원본 색인의 저장소·커밋·빌드·모듈·artifact 해시, 분석기·스키마·설정 버전을 보존한다. 분석 실행 ID가 같더라도 다른 조직 라벨의 데이터는 다른 행이다. **조직 라벨별 SQL 조건은 인증·인가가 아니다.** DB에 직접 연결할 수 있는 사용자를 신뢰하는 로컬 도구이며, 행 수준 접근 통제·기업 인증을 구현하지 않는다.

## 그래프 결과를 읽는다

선택한 분석기의 정확한 메서드에서 시작해 **나가는 호출 후보**를 단계별로 조회한다. 같은 메서드는 한 번 방문하므로 순환 호출도 종료한다. 결과의 `calls`는 탐색한 호출 지점의 근거이며, 도달한 모든 노드 사이의 관계나 모든 경로를 열거한 결과는 아니다. 마지막 깊이의 메서드에서 나가는 호출은 포함하지 않는다. 그 호출이 아직 방문하지 않은 메서드로 이어지면 `DEPTH_LIMIT`을 남긴다.

기본 상한은 깊이 4·메서드 200개·호출 근거 500개다. 최대 지정값은 12·5,000·10,000이다. 상한에 걸리면 `PARTIAL`과 `DEPTH_LIMIT`·`NODE_LIMIT`·`EDGE_LIMIT` 중 알려진 이유를 반환한다. 탐색 중 5초 예산과 DB 문장 시간 초과는 `PARTIAL`·`TIME_BUDGET`으로 반환한다. 시작 메서드를 확인하기 전에 시간 초과가 나면 `UNRESOLVED`·`TIME_BUDGET`으로 반환한다. 연결·락 대기와 취소 지연을 포함한 종단 응답 시간 5초를 보장하지 않는다.

저장소의 `walk()`는 미해결·제외 항목과 목록 밖 호출이 하나라도 있으면 분석 전체의 집계를 기준으로 `PARTIAL`을 반환한다. 명령줄과 화면에서 사용하는 `EvidenceReader.graph()`는 같은 분석 ID와 해시로 확인한 원본을 읽고 [선택 경로 진단 #81](https://github.com/DDINGJOO/JJAM-TONG/issues/81)을 적용한다. 이 조회 정책의 버전은 `jjamtong.graph-diagnostics.v1`이다. 기존 색인과 해시, 분석기의 원래 집계(`coverage`)는 바꾸지 않는다.

- `diagnostics.selected`는 조회한 메서드에서 확인한 진단 건수다. 모듈·클래스·이름·메서드 서명이 일치하는 선언이나 호출자를 기준으로 삼는다. 호출 대상만 일치하는 경우는 제외한다.
- `outside`는 조회를 끝까지 수행해 경로 밖으로 확인한 진단 건수다. 조회 상한이나 집계 불일치로 판단하기 어렵거나 소유 메서드가 불분명하면 `unknown`에 포함한다.
- `normalDeclarations`는 본문이 없고 네이티브 메서드가 아닌 추상 선언의 수다. 이전 색인에서 이런 선언을 `no-body-declaration`으로 기록했어도 같은 선언을 실패로 중복 집계하지 않는다.
- 선택 경로의 진단이나 영향 미확인 항목, 진단 목록 누락, 집계 불일치, 탐색 제한이 있으면 부분 결과를 유지한다. 경로 밖 진단이나 정상 선언만 있으면 `STATIC_CANDIDATES`를 반환한다. 실제 실행이나 분석의 완전성을 보장하지 않는다. 그래프를 얻지 못했으면 진단도 확인할 수 없다.


기존 파일 저장 도구는 같은 ID의 재시도를 거부한다. 이 DB 경로는 **동일 해시 재시도만 허용하는 별도 계약**이며 기존 파일 동작을 변경하지 않는다. 해시는 변경 탐지 수단이다. 호출자가 제공한 색인을 가져오며, 이 도구가 빌드 출처를 인증하거나 원격 JAR을 다시 검사하는 것은 아니다.

## 앞으로 검증할 항목

Neo4j를 연결할 때는 같은 분석 해시가 준비된 결과만 공개하는지 먼저 검증한다. 원본을 Neo4j로 옮기려면 저장 계약도 구현해야 한다. PostgreSQL의 로컬 물리 복제와 조직별 읽기는 아래에서 다룬다. Neo4j와의 비동기 복제·재구축·outbox, 보존·삭제·마이그레이션, 기업 인증·인가·감사, 운영 환경의 고가용성·재해복구와 대형 그래프의 지속 수용량은 별도 과제다. 자동 온보딩·배포·AWS/EKS/ECS/Kubernetes 지원 완료도 이번 산출물의 범위가 아니다.

## 조직별 읽기 역할

[조직별 조회 실험](../../../experiments/tenant_reads/README.md)을 바탕으로 [역할 관리 함수](tenant_reader.py)를 추가했다. 기존 조회 계정이 없는 새 전용 데이터베이스에서만 관리자가 명시적으로 실행한다. 행 수준 보안(RLS)은 테이블을 읽을 때 계정에 허용된 행만 반환하는 PostgreSQL 기능이다. 이 설정은 테이블 전체에 적용되므로 다른 일반 계정의 조회에도 영향을 준다.

1. 관리자가 테이블을 초기화한 뒤 관리용 연결에서 `provision_reader(conn, tenant, role)`을 호출한다. 새 역할은 직접 로그인할 수 없으며 분석본·메서드·호출 테이블에서 해당 조직의 행만 읽는다. 기존 역할은 재사용하지 않는다.
2. 관리자는 다른 권한이 없는 조직별 로그인 계정에 해당 역할 하나만 부여한다. 조회 서버는 이 로그인 계정으로 연결하고 같은 조직을 `--tenant`에 지정한다. 소유자나 슈퍼유저 계정으로는 이 격리를 확인할 수 없다.
3. `revoke_reader(conn, role)`은 부여한 읽기 권한과 스키마 사용 권한을 회수한다. 역할과 행 정책은 남긴다. 변경한 트랜잭션을 확정한 뒤 새 조회로 결과를 확인한다.

서버를 시작할 때 역할을 만들거나 바꾸지 않는다. 이 설정은 데이터베이스에 저장한 세 테이블에만 적용한다. 웹 사용자 인증과 별도 파일에서 읽은 실행 기록의 접근 제어는 포함하지 않는다. [제한된 계정으로 HTTP 응답을 대조한 결과](../../../experiments/workspace_checks/README.md)를 참고한다.

## 단일 데이터베이스의 조회 연결

조회 서버가 한 조직의 고정된 DB 계정으로 단일 데이터베이스를 읽을 때는 [조회 연결](read_connections.py)을 동시 요청 한도 안에서 최대 16개까지 재사용한다. 조회를 마칠 때마다 트랜잭션을 롤백한다. 다음 조회를 시작할 때 연결을 연 지 30초 이상 지났으면 새로 연결한다. 오류가 난 연결은 버린다. 대기 중인 연결을 30초마다 일괄 종료하지는 않는다.

같은 연결에서 읽기 권한 회수 후 다음 조회가 거절되는지 [시험했다](test_read_connections.py). DB 로그인 암호를 바꾸는 즉시 기존 연결이 끊긴다는 보장은 없다. 복제본을 읽는 두 모드에서는 연결을 재사용하지 않는다.

## 복제본의 조회 시점

[StreamingReader](streaming.py)는 고정된 PostgreSQL 주 DB와 읽기 전용 물리 복제본 한 쌍을 사용한다. 서버가 복제 환경을 자동으로 만들거나 권한을 추가하지 않는다. [로컬 실험](../../../experiments/workspace_checks/CONTINUOUS.md)에서만 일회용 DB 두 대를 만든다.

각 조회 연결에서 주 DB가 디스크에 기록한 변경 로그(WAL)의 위치를 읽는다. 복제본이 그 위치까지 로그를 **적용**했는지 확인한다. 두 DB의 클러스터 식별자와 체크포인트의 타임라인, DB 이름, 로그인 계정, 현재 역할을 대조한다. 확인에 사용한 트랜잭션을 종료하고 같은 복제본 연결에서 새 읽기 트랜잭션을 시작한다. 복제 지연을 기다리는 시간은 0.5초이며 연결과 SQL 실행 제한 시간은 별도다.

기본 백업 직후에는 아직 디스크에 쓰지 않은 로그 페이지의 헤더가 삽입 위치에 반영될 수 있었다. 새 쓰기가 없을 때도 조회할 수 있도록 디스크 기록 위치를 기준으로 삼았다. 이 조건은 게시와 권한 변경을 포함해 쓰기 측이 주 DB의 디스크 기록을 기다리는 동기 커밋을 사용한다고 가정한다. **주 DB의 커밋과 복제본의 적용에는 시차가 있다.** 확인 시점 이후의 변경이나 비동기로 커밋한 자료까지 보장하지 않는다.

운영자가 두 DB의 복제 관계를 미리 확인해야 한다. 체크포인트 정보만으로 분기 이력이 같은지 증명할 수 없다. 주 DB 교체, 승격, 복제 원본 변경, 쓰기 전환은 지원하지 않는다. 주 DB의 위치를 읽지 못하거나 복제본이 따라오지 못하면 이전 결과로 대체하지 않는다.

### 보관 요청 관계 대조

로컬 조회 화면의 **보관 요청 관계 대조**(`/trace-call-graph`)에서 승인 파일, `EvidenceReader.graph`의 정적 그래프(GraphResult), `method_evidence query`의 단일 요청 기록(Trace)을 차례로 선택한다. 세 파일은 UTF-8 JSON이다. 브라우저에서만 읽으며 파일을 업로드하거나 저장하지 않는다. 여러 요청을 합친 Flow는 대조할 수 없다.

신뢰하는 자료 제공자가 현재 열람 범위를 확인한 뒤 아래 필드를 담은 승인 객체를 별도로 전달해야 한다. 요청 기록에는 조직 정보가 없고 그래프에는 전체 빌드 정보가 없다. 제공자가 두 원본의 바이트 지문을 해당 조직과 빌드에 연결한다. 이 로컬 도구는 발급자의 신원이나 승인 철회를 검증하지 못한다. 입력 파일에서 승인값을 직접 만들어 권한 확인을 대신해서는 안 된다.

- `read`는 참이어야 하며 현재 조직 `tenant`와 요청에 허용된 조직 `traceTenant`가 같아야 한다.
- `graphSha256`과 `traceSha256`은 각 파일을 다시 직렬화하지 않고 계산한 SHA-256 지문이다. 모든 지문은 소문자 16진수 64자리다.
- 분석 실행 `analysisRunId`, 색인 지문 `indexSha256`, 분석기 `analyzer`(`wala` 또는 `javaparser`), 분석 설정 `analysisConfigSha256`, 계측 설정 `telemetryConfigSha256`, 요청 식별자 `traceId`를 지정한다.
- `buildIdentity`에는 `repository`, `revision`, `build`, `module`, `artifactSha256`을 모두 넣는다.

승인은 64 KiB, 나머지 파일은 각각 10 MiB까지 읽는다. 메서드 200개, 호출 위치 600개, 요청 구간 100개를 넘으면 부분 결과로 표시한다. 더 작은 그래프 조회 한도가 우선한다. 정적 후보는 같은 메서드 쌍을 한 번 세고 관측 관계는 수집한 부모·자식 구간마다 센다. 같은 색인에서 양끝의 모듈·클래스·메서드명·서명이 유일하게 일치해야 두 근거를 함께 보여 준다. 이름이 같은 메서드를 구별할 수 없어도 직접 관측한 관계는 남긴다.

[#367](https://github.com/DDINGJOO/JJAM-TONG/issues/367)의 공개 Boot 기록 대조는 저장소 최상위에서 `node --test tests/test_trace_call_graph.cjs`로 재현한다. 실제 Chrome에서 키보드 탐색과 실패 후 복구를 확인하려면 `node tests/test_trace_call_graph_consumers.cjs`를 실행한다.
