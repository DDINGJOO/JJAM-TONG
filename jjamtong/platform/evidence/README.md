# 버전별 메서드 근거의 로컬 저장 공통부

분석 결과를 다시 조회할 때 다른 빌드의 메서드가 섞이면 잘못된 디버깅 근거가 된다. 이 도구는 기존 `method_evidence`가 만든 색인을 PostgreSQL에 보관하고, 선택한 분석의 정적 호출 후보와 실제 trace(요청 처리 중 기록한 호출 구간)를 각각 조회한다. 별도 대상 앱의 코드는 복사하지 않는다.

**첫 로컬 구현은 PostgreSQL 17.11과 기존 실험의 Psycopg 3.2.12를 재사용한다.** 저장 계약 `AnalysisRepository`와 그래프 조회 계약 `GraphQueryPort`를 나눴다. 계약은 소비자가 DB 제품을 몰라도 호출할 수 있는 Python 인터페이스다. 현재 PostgreSQL 어댑터가 둘을 구현하며, Neo4j 어댑터는 아직 없다. [선택 범위와 대안](../../../docs/decisions/0005-local-versioned-evidence-store.md), [검증 결과](../../../docs/experiments/VERSIONED-EVIDENCE-STORE.md)를 함께 읽는다.

## 승인된 설치 파일로 오프라인에서 시작한다

[#332](https://github.com/DDINGJOO/JJAM-TONG/issues/332)의 첫 설치에는 Python 3.9 이상과 `jjamtong/` 아래의 제품 파일이 필요하다. 운영 디렉터리에 `jjamtong/platform/evidence/`와 `jjamtong/tools/method_evidence/`를 같은 상대 경로로 복사하고 그 디렉터리에서 실행한다. `.git`, `experiments/`, Java 빌드 캐시 없이 설치할 수 있다. `EVIDENCE_VENV`에는 새 Python 가상 환경을 만들 절대 경로를 지정한다. `APPROVED_WHEELHOUSE`에는 실행 환경에 맞는 Psycopg와 `psycopg-binary` 3.2.12의 승인된 설치 파일(wheel)을 준비한다. 해당 Python에서 필요한 전이 의존성도 승인된 wheel로 준비한다.

아래 명령은 셸의 pip 환경 변수와 설정 파일을 배제한다. 지정한 로컬 디렉터리에 필요한 wheel이 모두 있어야 설치가 끝난다. 여러 Python이 설치되어 있으면 `PYTHON3`에 사용할 실행 파일을 지정한다. 각 단계를 순서대로 실행하고 실패한 단계에서 멈춘다.

```sh
(
set -eu
test -d "$APPROVED_WHEELHOUSE"
"${PYTHON3:-python3}" -I -B -m venv "$EVIDENCE_VENV"
env -i PATH=/usr/bin:/bin PIP_CONFIG_FILE=/dev/null \
  "$EVIDENCE_VENV/bin/python" -I -B -m pip --disable-pip-version-check install \
  --no-index --no-cache-dir --only-binary=:all: \
  --find-links "$APPROVED_WHEELHOUSE" -r jjamtong/platform/evidence/requirements.txt
)
```

이 예시는 새 전용 데이터베이스 `jt_first_store`를 사용한다. 관리자는 `REVOKE ALL ON DATABASE jt_first_store FROM PUBLIC`을 실행하고 `jt332_initializer`, `jt332_publisher`, `jt332_reader` 로그인 계정에 각각 `CONNECT`를 부여한다. 초기화 계정에는 스키마를 만들 수 있도록 `GRANT CREATE ON DATABASE jt_first_store TO jt332_initializer`를 실행한다. `INIT_DSN`, `PUBLISH_DSN`, `READ_DSN`에는 각 계정의 접속 문자열을 지정하고 `ADMIN_DSN`에는 권한과 행 정책을 설정할 관리자 계정의 접속 문자열을 지정한다.

```sh
JJAMTONG_EVIDENCE_DSN="$INIT_DSN" "$EVIDENCE_VENV/bin/python" -B -m jjamtong.platform.evidence init
```

초기화가 끝났으면 `TENANT`를 지정한다. 아래 명령은 새로 만든 테이블에 해당 조직의 발행·조회 권한을 부여한다. 발행 계정은 세 테이블에 삽입하고 `analysis`에서 발행 결과 확인에 필요한 세 열을 읽는다. 읽기 계정에는 [조직별 읽기 역할](#조직별-읽기-역할)을 부여한다.

```sh
ADMIN_DSN="$ADMIN_DSN" "$EVIDENCE_VENV/bin/python" -B - "$TENANT" <<'PY'
import os
import sys

import psycopg
from psycopg import sql
from jjamtong.platform.evidence.tenant_reader import provision_reader

tenant = sys.argv[1]
with psycopg.connect(os.environ["ADMIN_DSN"]) as conn:
    provision_reader(conn, tenant, "jt332_read_scope")
    conn.execute("GRANT jt332_read_scope TO jt332_reader")
    conn.execute("ALTER ROLE jt332_reader SET default_transaction_read_only = on")
    conn.execute("GRANT USAGE ON SCHEMA jjamtong_evidence_v1 TO jt332_publisher")
    conn.execute("GRANT SELECT (tenant_id, run_id, index_sha256) ON jjamtong_evidence_v1.analysis TO jt332_publisher")
    conn.execute(sql.SQL("CREATE POLICY publisher_read_receipts ON jjamtong_evidence_v1.analysis "
                         "FOR SELECT TO jt332_publisher USING (tenant_id = {})").format(sql.Literal(tenant)))
    for table in ("analysis", "method", "call"):
        relation = sql.Identifier("jjamtong_evidence_v1", table)
        conn.execute(sql.SQL("GRANT INSERT ON {} TO jt332_publisher").format(relation))
        conn.execute(sql.SQL("CREATE POLICY publisher_insert ON {} FOR INSERT TO jt332_publisher "
                             "WITH CHECK (tenant_id = {})").format(relation, sql.Literal(tenant)))
PY
```

`INDEX_JSON`은 [기존 생성 명령](../../tools/method_evidence/README.md)으로 소스와 JAR 바이트를 대조해 만든 단일 모듈 v1 색인의 절대 경로다. `MODULE`, `CLASS`, `METHOD`, `JVM_DESCRIPTOR`에는 시작 메서드의 모듈, 클래스, 이름, JVM 서술자(인수와 반환 타입을 나타내는 문자열)를 지정한다. 읽기 명령은 원본과 그래프를 같은 읽기 전용 트랜잭션에서 읽는다.

```sh
(
set -eu
PYTHON="$EVIDENCE_VENV/bin/python"
RECEIPT=$(JJAMTONG_EVIDENCE_DSN="$PUBLISH_DSN" "$PYTHON" -B -m jjamtong.platform.evidence publish \
  --tenant "$TENANT" --index "$INDEX_JSON")
ANALYSIS_RUN_ID=$(printf '%s\n' "$RECEIPT" | "$PYTHON" -B -c 'import json,sys; print(json.load(sys.stdin)["analysisRunId"])')
INDEX_SHA256=$(printf '%s\n' "$RECEIPT" | "$PYTHON" -B -c 'import json,sys; print(json.load(sys.stdin)["indexSha256"])')
JJAMTONG_EVIDENCE_DSN="$READ_DSN" "$PYTHON" -B -m jjamtong.platform.evidence graph \
  --tenant "$TENANT" --run-id "$ANALYSIS_RUN_ID" --index-sha256 "$INDEX_SHA256" \
  --analyzer javaparser --root "$MODULE" "$CLASS" "$METHOD" "$JVM_DESCRIPTOR" \
  --depth 4 --nodes 200 --edges 500
)
```

[격리 설치 시험](../../../tests/test_first_static_store.py)이 읽기 전용 계정으로 다시 조회한 `counter-before` 결과에서 `status`와 `calls`의 호출자·대상 이름을 뽑아 요약하면 다음과 같다.

```json
{
  "status": "STATIC_CANDIDATES",
  "calls": [["count", "check"], ["count", "settle"], ["check", "settle"]]
}
```

전체 응답의 `provenance`에는 조직, 빌드, 분석기 버전, 분석 설정 지문, 원본 색인의 실행 ID와 지문이 들어 있다. URL을 포함해 표시용 이름 형식에 해당하지 않는 저장소 식별자는 `repositorySha256`으로 참조한다. 이 값은 원래 식별자를 UTF-8 JSON 문자열로 인코딩해 계산한 SHA-256 지문이다. 조회할 빌드를 별도로 대조하려면 `--build-identity` 뒤에 승인한 원본 저장소 식별자, 리비전, 빌드명, 모듈, JAR 지문을 순서대로 붙인다. 빌드명이 같아도 나머지 식별자나 지문이 다르면 명령이 종료 코드 2를 반환한다.

PostgreSQL 17에서 외래 키가 참조하는 테이블과 이를 참조하는 쪽의 검사 트리거가 일반 세션에서 모두 동작해야 한다. 한쪽이라도 비활성화되면 초기화를 중단한다. 기존 저장소에서는 테이블을 소유한 계정으로 `init`을 다시 실행한다. 명령은 상속 관계가 없는 일반 v1 테이블의 열 순서, 자료형, 필수 값과 키 제약을 대조한다. v1 기본 키 외에 중복을 막는 고유 인덱스나 명시된 값 조합의 공존을 막는 배제 인덱스가 있거나, 테이블 구조 또는 `call_outbound` 정의가 다르면 종료 코드 2를 반환하고 기존 분석본과 스키마를 보존한다. 호환되는 스키마에서 `call_outbound`가 빠졌으면 그 인덱스만 추가한다. 그 밖의 일반 인덱스는 보존한다.

### 격리 데이터베이스에서 재현한다

PostgreSQL 17.11의 `initdb`, `pg_ctl`, `createdb`가 들어 있는 `PG_BIN`을 지정한다. 새 클러스터는 현재 OS 사용자만 접근할 수 있는 임시 소켓에서 시작한다. 시험은 `jt332_initializer`, `jt332_publisher`와 두 조직의 읽기 계정 `jt332_reader`, `jt332_relay_reader`를 만들고, 초기화·발행·조회 권한을 각각 확인한다. `JDK21_HOME`, `JJAMTONG_ANALYZER_DEPENDENCIES`, `APPROVED_WHEELHOUSE`는 이미 확보한 로컬 경로다. 시험은 승인 wheel로 새 가상 환경을 만들고, 합성 Java 프로젝트의 소스와 색인은 임시 디렉터리의 `experiments/`에서 관리한다. 설치·초기화·발행·재조회가 모두 성공해야 인수 시험을 통과한다.

```sh
(
set -eu
export JDK21_HOME JJAMTONG_ANALYZER_DEPENDENCIES
replay=$(mktemp -d /tmp/jt332.XXXXXXXX)
"$PG_BIN/initdb" -D "$replay/data" -A trust --no-locale --encoding=UTF8
"$PG_BIN/pg_ctl" -D "$replay/data" -l "$replay/server.log" \
  -o "-c listen_addresses='' -k $replay -p 5432" -w start
trap '"$PG_BIN/pg_ctl" -D "$replay/data" -m fast -w stop' EXIT
"$PG_BIN/createdb" -h "$replay" -p 5432 -U "$(id -un)" jt_first_store
JJAMTONG_FIRST_STORE_ADMIN_DSN="host=$replay port=5432 dbname=jt_first_store user=$(id -un)" \
JJAMTONG_FIRST_STORE_WHEELS="$APPROVED_WHEELHOUSE" \
JJAMTONG_FIRST_STORE_PG=1 python3 -B -m unittest tests.test_first_static_store.FirstStaticStoreTest -v
)
```

키·인덱스·권한 변경은 위 명령으로 새로 만든 합성 DB에만 적용한다. 위 설치 예시에 쓸 색인을 따로 만들려면 저장소 최상위에서 아래 명령을 실행한다. 생성기에는 JDK 21과 승인된 분석기 JAR가 필요하다. 생성한 색인은 제품 CLI를 실행할 때 절대 경로로 지정한다.

```sh
export JDK21_HOME JJAMTONG_ANALYZER_DEPENDENCIES
synthetic=$(mktemp -d)/experiments/first_static_store
python3 -B -m experiments.first_static_store.prepare_indexes --output "$synthetic"
INDEX_JSON="$synthetic/indexes/counter-before.json"
TENANT=counting
MODULE=counter CLASS=demo.count.Counter METHOD=count JVM_DESCRIPTOR='(I)I'
```

저장소의 정적 조회 계약만 확인할 때는 `python3 -B -m unittest jjamtong.platform.evidence.test_contracts -v`를 실행한다.

로컬 개발에서 [Compose 설정](compose.yaml)을 사용하는 기존 방법도 있다. Compose는 포트 29632를 루프백 주소에만 연결한다. 이미 발행한 색인의 실행 ID와 지문을 `ANALYSIS_RUN_ID`, `INDEX_SHA256`에 지정하면 수집한 실행 기록과 대조할 수 있다. 별도 읽기 계정으로 다음 명령을 실행한다.

```sh
JJAMTONG_EVIDENCE_DSN="$READ_DSN" "$EVIDENCE_VENV/bin/python" -B -m jjamtong.platform.evidence trace \
  --tenant "$TENANT" --run-id "$ANALYSIS_RUN_ID" --index-sha256 "$INDEX_SHA256" \
  --log "$OTLP_LOG" --trace-id "$TRACE_ID" --telemetry-config "$TELEMETRY_CONFIG_SHA256"
```

## 저장과 조회 계약

| 조건 | 실제 동작 |
| --- | --- |
| 새 조직 라벨·분석 실행 ID | 원본 색인과 분석기별 메서드·호출 관계를 같은 트랜잭션으로 발행 |
| 같은 ID·같은 색인 해시 재시도 | `created: false`; 기존 데이터를 그대로 반환 |
| 같은 ID·다른 색인 | `SnapshotConflict`; 덮어쓰지 않음 |
| 동시 발행 중 실패 | 원본과 그래프가 함께 롤백되어 일부 결과를 공개하지 않음 |
| 없는 이력 또는 행 수준 보안으로 가려진 이력 | `UNRESOLVED`와 `HISTORY_NOT_COLLECTED`, 빈 결과 |
| 요청 해시와 원본·그래프 해시 불일치 | `VersionMismatch`; 결과를 연결하지 않음 |
| 시작 메서드가 색인 밖 모듈에 있음 | `UNSUPPORTED`와 `CROSS_MODULE_NOT_SUPPORTED` |
| JavaParser / WALA 선택 | 각각의 메서드 목록·관계 종류·출처를 보존하고 두 관계를 합치지 않음 |
| 분석기 목록에 없는 호출 끝점 | 노드를 새로 만들지 않고 `danglingCalls`에 집계; 원본 호출은 색인에 보존 |
| 실제 trace | 기존 허용 항목 수집·빌드/설정 대조·미해결 overload 판정을 그대로 사용 |

트랜잭션은 원본과 조회용 관계를 전부 저장하거나 전부 취소하는 DB 작업 단위다. 원본 색인의 저장소·커밋·빌드·모듈·JAR 지문과 분석기·스키마·설정 버전을 보존한다. 분석 실행 ID가 같더라도 다른 조직의 데이터는 다른 행이다. 조직별 접근 제어에는 관리자가 설정하는 아래의 읽기 역할과 행 수준 보안이 필요하다.

## 그래프 결과를 읽는다

선택한 분석기의 정확한 메서드에서 시작해 **나가는 호출 후보**를 단계별로 조회한다. 같은 메서드는 한 번 방문하므로 순환 호출도 종료한다. 응답의 `calls`에는 탐색한 호출 지점의 근거가 담긴다. 깊이 상한에 처음 도달한 메서드에서 나가는 호출은 생략한다. 이미 방문한 메서드로 향하는 호출도 이 때문에 빠지면 `PARTIAL`과 `DEPTH_LIMIT`을 반환한다. 예시에서 `--depth 1`을 지정하면 `count`에서 `check`와 `settle`을 모두 찾지만 `check`에서 `settle`로 향하는 호출이 생략된다.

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
