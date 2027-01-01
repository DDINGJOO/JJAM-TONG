# Local trace ingest v1

This bounded local adapter incrementally reads complete `logging-otlp`
`ResourceSpans` lines from a synthetic file and stores allowlisted method and
direct HTTP route observations in the existing local PostgreSQL evidence
database.  It is not an
OTLP receiver, collector, SDK/exporter selection, or a claim of all-span
coverage.

## Staged plan and tests

1. Verify the caller-selected immutable analysis with
   `PostgresEvidenceStore.load(SnapshotRef(...))`; no latest-analysis fallback
   exists.
2. Read only appended, newline-terminated input.  Leave an incomplete final
   line at the durable cursor so a later append (or restart) can read it.  A
   cursor records rotation/truncation recovery, never raw log bytes.
3. In one PostgreSQL transaction write accepted/rejected/replay metadata,
   allowlisted observations, conflict markers, and the new cursor.  A failure
   before commit leaves all of them unmodified.
4. Query an exact selected analysis and trace, returning source freshness,
   budgets and reasons alongside observed context and method-resolution state.

HTTP route evidence is stored only when a span declares `kind: 2` (or the
exact `SERVER`/`SPAN_KIND_SERVER` enum), `http.request.method` (or legacy
`http.method` when the modern key is absent), and `http.route`. Method and
route values are bounded and validated; routes containing a query, fragment,
control character, or full URL are not retained. The adapter never derives a
route from span names, URL/path attributes, queries, or bodies. Route lookup
uses `query_traces_for_route(tenant, source_id, ref, http_method, http_route,
limit=50, offset=0)` and returns `{traces, hasMore, offset, limit, source,
reasons, selection: {httpMethod, httpRoute}, basis: "HTTP_ROUTE_OBSERVED"}`.
`trace_matches_route(...)` applies the same exact source/build/ref scope.
Trace detail includes nullable `spanKind`, `httpMethod`, and `httpRoute` for
each stored span; existing rows remain null rather than being inferred or
backfilled.

`test_ingest.py` uses only synthetic lines.  It checks parser parity with the
existing supported reader, append/restart, incomplete input, duplicate and
conflicting replay, build/config mismatch, missing analysis, line/span caps,
rotation/truncation, query states, and rollback before commit.  PostgreSQL
tests run only when `JJAMTONG_EVIDENCE_DSN` is explicitly supplied.

## Use

The database is the existing local `jjamtong/platform/evidence` PostgreSQL 17.11
instance and existing Psycopg dependency.  Initialize this schema separately:

```sh
.local/storage-lab/venv/bin/python -m jjamtong.collectors.trace_ingest init
.local/storage-lab/venv/bin/python -m jjamtong.collectors.trace_ingest ingest \
  --tenant local-team --source-id synthetic-log --log synthetic.log \
  --run-id analysis-A --index-sha256 "$INDEX_SHA256" \
  --telemetry-config "$TELEMETRY_CONFIG_SHA256"
```

The command requires `JJAMTONG_EVIDENCE_DSN`; it never prints it.  It stores no
raw messages, baggage, TraceState, request/SQL/exception payloads, arguments,
or return values.  Analyzer configuration is retained only in the selected
analysis and is never substituted for the separate expected telemetry config.

## Receiver boundary

The existing logging file is the implemented v1 input because its ResourceSpans
format already has a tested local allowlist.  A native OTLP receiver could avoid
file rotation and polling but would introduce server/protocol/operational
choices; an SDK/exporter path would couple application startup to this tool.
Neither is selected or implemented here.

This adapter selects an already published `jjamtong.method-index.v1` analysis
through the existing evidence-store contract. It does not import legacy
artifact-index files or convert `jjamtong.service-source.v1` source-explorer
snapshots. Later consumer work can use `TraceIngest.query_trace` with this exact
supported index contract.

Source freshness is evaluated as of the last ingest, whose timestamp is
returned; it does not attest that an application or collector is currently
running. Persisted recovery or consumed-input gaps keep the source `PARTIAL`
across quiet polls. An unfinished final line or an unread byte-budget boundary
can clear after its remaining input is processed. Object-recreation tests do
not restart PostgreSQL or prove database restart resilience.

## 로컬 요청 두 건에서 하나를 골라 조사하기

`first-request`는 별도 데이터베이스 없이 동기식 Java 핸들러를 조사한다. **실행까지 승인한 신뢰할 수 있는 로컬 JAR만 사용한다.** 앱은 실행 계정의 권한을 가지며 이 명령은 격리 장치가 아니다. 쓰기 주체가 한 명인 전용 작업 폴더와 신뢰하는 JDK 17 또는 21의 절대 경로(`JAVA_HOME`)가 필요하다. 입력과 보고서는 폴더 바로 아래에 둔다. 다른 앱의 로그나 환경 변수를 수집하지 않는다.

### 합성 앱으로 시작하기

저장소 루트에서 아래 명령을 실행한다. [예제 앱](../../../experiments/first_request/LocalHttpApp.java)은 [RequestCapture](../../sdk/java/request-capture/src/main/java/io/jjamtong/requestcapture/RequestCapture.java)의 `Handler`를 구현하고, `handle` 안에서 하위 작업 하나를 `child.run`으로 감싼다. 실행용 진입점에서 `RequestCapture.serve`에 이 핸들러를 넘긴다.

```sh
set -eu
export PYTHONPATH="$PWD"
work=$(mktemp -d)
"$JAVA_HOME/bin/javac" -d "$work/classes" \
  jjamtong/sdk/java/request-capture/src/main/java/io/jjamtong/requestcapture/RequestCapture.java \
  experiments/first_request/LocalHttpApp.java
cd "$work"
"$JAVA_HOME/bin/jar" --create --file app.jar --main-class sample.LocalHttpApp -C classes .
jar_hash=$(shasum -a 256 app.jar | cut -d ' ' -f1)
printf '{"format":"java-http-pair-v1","buildId":"demo-1","handler":"sample.LocalHttpApp","route":"/check","buildFingerprint":"%s"}' "$jar_hash" > approval.json
pin=$(shasum -a 256 approval.json | cut -d ' ' -f1)
python3 -B -m jjamtong.collectors.trace_ingest first-request \
  --jar app.jar --approval approval.json --sha256 "$pin" --select 2 --report request.html
```

위 예제는 합성 자료로 승인 절차를 흉내 낸다. 실제 도입 시에는 빌드 ID, JAR의 SHA-256 지문, 계측 형식과 핸들러 클래스, 요청 경로를 담은 명세를 검토하고 **별도로 승인받은 명세 지문**을 사용한다. 핸들러와 계측 코드는 같은 일반 실행 JAR에 있어야 한다. 외부 클래스 경로, 중첩 JAR을 읽는 전용 클래스 로더와 실행 에이전트는 지원하지 않는다.

### 등록된 서비스와 연결하기

등록한 서비스까지 조사하려면 승인 명세에 다음과 같은 `registration` 필드를 추가한 다음 전체 명세를 다시 승인받는다. `sha256`은 등록 영수증의 `snapshot.digestSha256`을 사용한다. 실행 명령에는 `--snapshot catalog.json`을 추가한다.

```json
{"registration":{"tenantId":"lab","serviceId":"accounts","snapshotId":"signed-one","sha256":"<승인한 스냅샷 지문>"}}
```

카탈로그의 조직·서비스와 스냅샷을 대조해 출처가 하나로 확인될 때만 실행한다. 승인자가 연결한 저장소·리비전·모듈을 상세에 표시한다. 소스와 JAR의 관계는 승인자의 선언에 의존한다. 실행 중 대조한 JAR의 지문과 JVM 세션은 이 선언과 구분한다.

### 판정 읽기

런처가 대조한 JAR 사본을 새 자바 가상 머신(JVM)에서 실행한다. 그 프로세스의 표준 출력 파이프를 전용 채널로 사용한다. 앱은 루프백 주소에서 같은 경로의 GET 두 건을 처리하고 끝난다. 각 응답의 요청 ID와 두 실행 기록의 빌드·세션·요청 ID를 모두 대조한다. HTTP 본문과 앱 로그는 보고서에 담지 않는다.

명령 결과와 `request.html`에서 선택한 요청 번호, HTTP 상태, 전체·하위 작업 시간을 확인한다. 시간 단위는 나노초(ns)다. Tab으로 상세에 이동하고 Space로 근거를 연다. `MATCHED`는 요청과 빌드가 연결됐다는 뜻이다. HTTP 500이면 연결에 성공했어도 작업은 실패했다. 다른 요청은 표시하지 않는다.

`UNKNOWN`은 근거 부족, `MISMATCH`는 대조 실패, `UNSUPPORTED`는 지원하지 않는 형식, `RESTRICTED`는 접근 제한을 뜻한다. 명세 8 KiB, JAR 32 MiB, 채널 한 줄 1,024바이트를 넘기거나 실행이 중단되면 `PARTIAL`로 남긴다. JVM 실행 제한은 15초다. `loopback-unavailable`이면 해당 환경에서 루프백 주소에 수신 소켓을 열 수 있는지 확인한다. 같은 보고서 경로를 다시 지정하면 실행 전에 미완료 화면으로 교체한다. 서로 다른 출력 위치를 지정하거나 보고서 파일을 쓸 수 없는 경우에는 기존 파일을 신뢰하지 말고 명령 결과를 먼저 확인한다.
