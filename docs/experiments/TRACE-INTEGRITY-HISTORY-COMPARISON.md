# 같은 Trace의 무결성 대조 보고서를 다시 찾기

한 Trace를 여러 입력으로 대조하면 보고서가 여러 개 생긴다. 서비스 화면은 선택한 Trace와 정확히
연결된 과거 보고서를 보여줘야 하고, 에이전트는 같은 검색을 작은 페이지로 반복할 수 있어야 한다.
[#200](https://github.com/DDINGJOO/JJAM-TONG/issues/200)에서 현재 파일 기반 조회와 임시 SQLite
메타데이터 인덱스를 같은 v2 보고서로 비교했다. 보고서 이력 저장 정책은
[#192](https://github.com/DDINGJOO/JJAM-TONG/issues/192)의 [ADR 0018](../decisions/0018-trace-history-index.md)에 기록했다.

## 두 방식이 읽는 데이터

현재 조회는 시작할 때 레지스트리와 보고서 파일의 SHA-256을 확인하고, 최대 32개를 메모리에 올린다.
선택한 Trace ID, 테넌트, 수집원, 분석 실행 ID, 분석 인덱스 해시가 모두 같은 보고서를 돌려준다.
원본을 담는 파일의 위치와 해시는 레지스트리에 명시한다.

실험안은 같은 파서를 사용한다. 원본과 후보 양쪽의 조회 범위가 일치하면 원본 쪽의 테넌트·수집원·
분석본과 Trace ID를 보고서 ID와 함께 SQLite 복합 인덱스에 기록한다.
목록은 마지막 ID 다음부터 읽고, 상세를 열 때는 보고서 파일을 다시 읽어 등록 당시 해시와 대조한다.
이 방식에서 ID 순서는 페이지 탐색 기준이다. 조사 시각이나 최신 비교 우선순위는 별도로 정의해야 한다.
파일과 색인은 실행마다 임시 디렉터리에 만들고, 종료하면 정리한다.

## 판별 결과

| 입력 | 로컬 결과 |
| --- | --- |
| 양쪽에서 읽을 수 있는 32개 보고서 | 조회 범위와 전체 보고서 ID가 동일하다 |
| 128개 및 512개 보고서 | 현재 레지스트리는 상한으로 조회를 거부한다. 인덱스는 전체 ID를 각각 8페이지·32페이지로 순서대로 한 번씩 읽었다 |
| 같은 Trace ID, 다른 조회 범위 | 다른 테넌트·수집원·분석 실행 ID·인덱스 해시의 보고서를 현재 선택에서 읽을 수 없다 |
| 같은 조회 범위의 반복 대조 | 서로 다른 후보 입력 세대의 보고서를 각각 찾을 수 있다 |
| 해시가 정확하지만 원본과 후보의 수집원이 다른 보고서 | 양쪽 방식에서 로드를 거부했다 |
| 첫 읽기 전 해시 불일치 | 현재 레지스트리와 SQLite 모두 새로 열 때 조회를 거부했다 |
| 색인 생성 후 파일 변경 | 현재 조회는 이미 검증해 둔 메모리 스냅샷을 반환했다. SQLite는 색인을 다시 연 뒤 상세 파일의 해시가 달라 조회를 거부했다 |
| 색인 다시 열기 | 새 연결에서도 메타데이터와 일치하는 원본을 조회한다 |

## 재현과 판단 범위

```sh
python3 -m experiments.trace_integrity_history_lab
python3 -m experiments.trace_integrity_history_lab --measure
python3 -m experiments.trace_integrity_history_lab --large-counts 512 --page-size 1
```

기본 페이지는 16개다. 512개를 페이지당 1개로 읽는 경우에도 전체 ID가 한 번씩 반환됐다.
같은 32개 입력에서 CLI를 7회 실행한 중앙값을 밀리초 단위로 기록했다.

| 측정 구간 | 현재 레지스트리 | SQLite 실험 |
| --- | ---: | ---: |
| 시작 시 검증과 준비 | 2.68 ms | 5.60 ms |
| 전체 32개 ID에 해당하는 목록 조회 | 0.034 ms | 0.033 ms |
| 색인 상세에서 원본을 다시 읽고 검증 | 해당 경로 없음 | 0.137 ms |

현재 조회의 시작 측정에는 첫 목록 요청이 포함된다. SQLite의 시작 측정은 검증과 색인 생성까지다.
SQLite의 목록 측정에는 두 페이지의 ID와 순서를 검증하는 비용도 포함된다. 이 측정값은 각 방식이
어느 단계에서 파일을 읽는지 보여주는 로컬 관측값으로만 사용한다.

목록 전체 읽기와 상세 파일 재검증은 하는 일이 다르므로 시간도 별도로 읽는다. 현재 조회는 이미
검증해 둔 보고서의 조회용 필드를 반환하며, 실험안의 목록은 메타데이터에서 ID만 반환한다. 현재 파일 조회에
별도 상세 파일 재검증 경로는 없다. 단일 호스트의 짧은 합성 실행이라 OS 파일 캐시, 동시 쓰기,
장애 복구, 여러 서버의 접근 제어를 평가하기에는 부족하다.

## 격리한 PostgreSQL에서 같은 ID를 비교한다

[PostgreSQL 비교 실험](../../experiments/trace_integrity_history_postgres_lab.py)은 SQLite 실험에 쓴
합성 보고서 32개, 128개, 512개를 두 인덱스에서 끝까지 읽고 ID와 순서를 비교한다. 페이지당
16개를 지정하면 각각 2, 8, 32페이지다. 중복 등록의 롤백, 범위 격리, 해시 불일치, 읽는 중에
커밋한 변경의 가시성을 포함해 12가지 조건을 검사한다. SQLite 단독 결과는 위 표에 기록했다.
PostgreSQL 비교를 Unix 소켓으로 재생했는지는 아래 절차에서 보존하는 JSON 원출력으로 확인한다.

제품 인덱스는 보고서 전용 스키마를 사용하고, 기존 조회 경로에 명시적으로 주입한다.
비교 실험에서는 한 읽기 트랜잭션에서 두 페이지를 대조했다. 제품은 커밋 순번을 페이지 토큰에
고정하므로 여러 요청에서도 처음 정한 범위를 이어 읽을 수 있다. 새 제품 인덱스의 권한 회수와
페이지 토큰은 별도의 통합 시험으로 확인한다. 파일 레지스트리는 기존 명령줄의 기본 경로다.

### 전용 Unix 소켓에서 재실행한다

저장소 루트에서 PostgreSQL 17.11의 `initdb`와 `pg_ctl`, Python의 PostgreSQL 연결 패키지
Psycopg 3.2.12를 사용한다. 아래 명령은 합성 데이터 전용 클러스터를 만들고 TCP 연결을 끈다.
`PGHOST`에는 실행 계정만 접근할 수 있는 전용 Unix 소켓 디렉터리(권한 `0700`)를 지정한다.
비교와 통합 시험은 초기화 역할 `runner`(`PGUSER`)와 데이터베이스 `postgres`(`PGDATABASE`)를
요구한다. 제품 통합 시험은 `runner`로 조회와 등록에 쓸 별도의 임시 로그인 역할을 만들고,
시험이 끝나면 각자 만든 스키마와 역할을 정리한다.

```sh
(
  set -e
  trace_history_run=$(mktemp -d /tmp/jjamtong-trace-history.XXXXXX)
  export PGHOST="$trace_history_run/socket" PGUSER=runner PGDATABASE=postgres PGPORT=5432
  unset PGHOSTADDR PGSERVICE
  mkdir -m 700 "$PGHOST"
  initdb -D "$trace_history_run/data" --username=runner --auth-local=trust --auth-host=reject
  pg_ctl -D "$trace_history_run/data" -l "$trace_history_run/postgres.log" \
    -o "-c listen_addresses='' -c unix_socket_directories='$PGHOST' -p $PGPORT" -w start
  trap 'pg_ctl -D "$trace_history_run/data" -w stop' EXIT

  python3 -B -m experiments.trace_integrity_history_postgres_lab --with-unix-socket \
    --common-count 32 --large-counts 128,512 --page-size 16 > "$trace_history_run/history-comparison.json"
  printf '%s\n' "$trace_history_run/history-comparison.json"
  python3 -B -m json.tool "$trace_history_run/history-comparison.json"

  JJAMTONG_TEST_TRACE_HISTORY=1 JJAMTONG_TEST_TRACE_HISTORY_HTTP=1 \
    python3 -B -m unittest discover -s tests -p 'test_trace_integrity_history*.py' -v
)
```

이미 새 합성 클러스터를 준비했다면 전용 소켓 경로와 실제 포트를 `PGHOST`와 `PGPORT`에 각각
지정한다. `PGUSER=runner`, `PGDATABASE=postgres`를 설정하고 `PGHOSTADDR`와 `PGSERVICE`를
해제한 뒤 비교와 시험 명령을 실행한다.

검토에 사용한 커밋 또는 스테이징 트리와 `history-comparison.json` 원본을 [#192]에 함께 연결한다.
JSON에는 `postgres.transport: unix-socket`, `postgres.version: 17.11`, `measurements.enabled: false`와
`true`인 판정 12개가 있어야 한다. `common`에는 비교한 ID 목록이 담긴다. `large`에는 전체 ID와
순서를 대조한 뒤 센 건수와 페이지 수가 담긴다. Docker 이미지 태그와 측정 설정만 남은
이전 기록으로는 Unix 소켓에서 같은 결과를 재현했는지 확인할 수 없다.

통합 시험은 로컬 조회 서버에 실제 HTTP 요청을 보내 목록과 상세를 확인한다. 파일과
PostgreSQL에서 미지원 버전이 섞인 응답을 대조하고, PostgreSQL에서는 미지원 행만 있는
페이지에서 계속 읽을 수 있는지와 권한 회수 후 토큰이나 ID로 조회할 수 없는지를 검사한다.

SQLite와 PostgreSQL을 비교하는 실험에는 `_entries()`가 직접 만든 v2 JSON 보고서를 사용한다.
이 보고서의 입력 크기와 해시는 합성 값이다. 줄과 배치 구성이 다른 OpenTelemetry 파일은
대조기와 HTTP 조회를 함께 확인하는 시험에서 사용한다. 이와 별도로 통합 시험인
`test_live_app_captures_link_through_ingest_and_public_history`에서는 로컬 합성 앱 두 개가 실제
HTTP 요청을 처리하면서 기록한 구간을 사용한다. 수집 전에는 실행 범위가 확인되지 않는다.
수집 후에는 해당 요청을 실행 기록에 연결하고 PostgreSQL에 등록한 대조 결과를 공개 조회 경로로 확인한다.
이 시험으로 운영 수집의 완전성, 출처의 독립 인증, 장기 보관과 복구, 처리 성능을 판정할 수는 없다.

[#192]: https://github.com/DDINGJOO/JJAM-TONG/issues/192
