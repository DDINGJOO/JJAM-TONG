# 로컬 메서드 근거 화면

PostgreSQL에 보관한 분석본을 브라우저에서 선택하고 메서드의 호출 후보와 저장된 실제 Trace를 확인한다. Trace는 요청 처리 중 기록한 실행 구간의 묶음이다. 대상 앱의 업무 소스는 가져오지 않으며 기존 `EvidenceReader`의 버전 대조·부분 수집 판정을 사용한다.

## 실행

Python 3.9 이상과 기존 Psycopg(PostgreSQL용 Python 드라이버) 환경을 사용한다. 새 패키지나 JavaScript 빌드 도구는 필요하지 않다. DB 준비 방법은 [저장 공통부](../evidence_store/README.md)를 따른다.

```sh
export JJAMTONG_EVIDENCE_DSN='postgresql://evidence:synthetic-local-only@127.0.0.1:29632/evidence'
.local/storage-lab/venv/bin/python -m tools.evidence_web --tenant "$TENANT"
```

`http://127.0.0.1:28740`을 연 뒤 분석본을 직접 선택한다. `--port`로 포트를 바꿀 수 있다. 서버는 로컬 루프백 주소에만 연결한다. DB 연결 문자열은 서버 환경 변수에서 읽으며 브라우저에 전달하지 않는다.

실행 기록을 함께 보려면 기존 OTel(OpenTelemetry) 로깅 파일과 당시 계측 설정의 SHA-256 해시를 지정한다. 선택한 Trace만 공개하려면 `--trace-id`도 지정한다.

```sh
.local/storage-lab/venv/bin/python -m tools.evidence_web \
  --tenant "$TENANT" --trace-log "$OTLP_LOG" \
  --telemetry-config "$TELEMETRY_CONFIG_SHA256" --trace-id "$TRACE_ID"
```

파일은 **서버가 시작할 때 한 번** 읽고 허용 항목만 메모리에 보관한다. 파일이 바뀌어도 자동으로 다시 읽지 않는다. Trace는 이 단계에서 DB에 저장하지 않는다. `Ctrl+C`로 서버를 종료하며 DB나 다른 컨테이너를 정리하지 않는다.

## 기존 제품 화면 재사용

실제 조회 화면은 기존 JJAM-TONG 프로토타입 HTML의 밝은 화면과 왼쪽 메뉴를 재사용한다. 빌드를 선택하면 선택 영역이 접히며 `변경`에서 다시 열 수 있다. 다른 메뉴를 보고 서비스 분석으로 돌아와도 선택한 빌드·메서드·조회 결과를 유지한다.

`/demo`에서는 기존 전사 제품 시안을 그대로 체험한다. 전사 현황, 서비스 분석, 인프라·네트워크·구성 관리 데이터베이스(CMDB), 운영·보안, 자동화, 플랫폼 관리와 확대 수준별 그래프를 확인할 수 있다. 상단의 `제품 데모 · 합성 데이터` 표시는 화면을 이동해도 유지된다. 실제 조회 화면의 연결 전 메뉴에는 수치 대신 연결 상태와 해당 데모로 가는 링크를 표시한다.

| 주소 | 데이터와 코드 |
| --- | --- |
| `/` | 실제 조회 API를 사용하는 `app.js`와 플랫폼 메뉴 `platform.js`를 읽는다. 합성 데이터를 정의한 스크립트는 읽지 않는다. |
| `/demo` | 기존 시안의 `prototype.js`를 읽으며 실제 조회 API를 사용하는 스크립트는 읽지 않는다. 브라우저 정책으로 네트워크 연결도 막는다. |

기존 스타일은 `prototype.css`로 공유한다. 데모의 카드 위치·막대 표현을 유지하기 위해 `/demo` 문서에만 인라인 스타일을 허용하며 인라인 JavaScript는 허용하지 않는다. 실제 조회 화면과 API의 브라우저 보안 정책은 그대로 유지한다.

## 화면과 조회 계약

| 흐름 | 조회와 해석 |
| --- | --- |
| 분석본 선택 | 서버에 설정한 조직 라벨의 목록만 조회한다. run ID의 문자열 역순이며 생성 시간순이 아니다. 최신 빌드를 자동 선택하지 않는다. |
| 메서드 검색 | 선택한 분석본·분석기의 모듈·클래스·메서드·JVM descriptor를 검색한다. descriptor는 매개변수와 반환 타입을 포함한 식별자다. |
| 정적 그래프 | 나가는 호출 후보를 조회한다. 실제 실행을 뜻하지 않으며 JavaParser와 WALA를 합치지 않는다. |
| 메서드에서 Trace 찾기 | 그래프 노드를 선택하고 **이 메서드의 Trace 찾기**를 누른다. 선택한 빌드와 계측 설정에 일치하는 실행 구간이 있는 Trace를 열 수 있다. |
| Trace 상세 | 선택한 분석 ID·해시의 빌드와 수집 기록을 대조한다. 다른 빌드면 `MISMATCH`로 표시하고 메서드를 연결하지 않는다. |
| 불확실성 | 부분 수집·미수집 부모·미해결 overload를 그대로 표시한다. 이름 후보가 하나여도 실행 시 descriptor를 직접 관측했다는 뜻은 아니다. |

목록·그래프·Trace의 기본 표시는 `BoardController.create`처럼 클래스명부터 시작한다. 전체 패키지·모듈·descriptor는 상세에서 확인하며 검색·메서드 식별에는 원래 값을 사용한다. 같은 짧은 클래스명이 겹치면 패키지를 덧붙여 구분한다. 그래프는 시작점 주변을 읽기 좋은 배율로 열고, `전체`·`시작점`·확대/축소·드래그로 탐색한다. 작은 배율에서는 메서드 이름을 줄여 표시한다.

`GET /api/context`, `/api/snapshots`, `/api/snapshot`, `/api/methods`, `/api/graph`, `/api/method-traces`, `/api/traces`, `/api/trace`를 제공한다. 분석본을 사용하는 요청에는 `run_id`와 `index_sha256`이 모두 필요하다. 조직 라벨·파일 경로·DB 주소를 요청에서 바꾸는 기능은 없다. 저장·분석 실행·대상 앱 변경 API도 제공하지 않는다.

`/api/method-traces`는 `analyzer`, `module`, `class`, `name`, `descriptor`를 함께 받는다. 고정 캡처의 허용 항목을 조회하고 Trace ID 문자열 순서로 페이지를 반환한다. 페이지당 기본값은 50개, 상한은 100개다. 전체 후보가 10,000개를 넘으면 `PARTIAL`로 반환하며 첫 10,000개까지만 열 수 있다.

일치하는 후보가 있으면 `MATCHED`, 후보가 있고 수집 한계나 제외된 기록이 있으면 `PARTIAL`이다. `EMPTY`는 조회한 캡처에서 일치하는 실행 구간을 찾지 못했다는 뜻이다. 후보가 없고 식별이나 수집 범위를 확인하기 어려우면 `UNRESOLVED`, 같은 실행 이름의 기록이 빌드나 계측 설정의 불일치로만 제외되면 `MISMATCH`다. 조회 결과에 원본 실행 구간이나 다른 빌드의 Trace ID를 포함하지 않는다. 서버 운영자가 해당 조직 라벨에 배정한 파일을 읽으며, 실행 이름과 빌드 메타데이터는 수집기가 제공한 값이다.

후보 조회 상태는 메서드와 실행 구간의 연결을 설명한다. Trace 상세에는 수집 범위 밖 부모, 유효하지 않은 시각 등 Trace 전체에서 확인된 수집 한계가 추가로 표시될 수 있다. 상세 응답이 4 MiB 한도를 넘으면 `RESPONSE_BUDGET`을 반환한다.

기본 그래프 상한은 깊이 4·노드 80·호출 근거 200개이며 HTTP 최대값은 12·200·500이다. 원본 저장 계약의 최대값보다 화면 범위를 좁혔다. 목록은 페이지 단위로 읽고 DB 쿼리 예산을 재사용한다. HTTP 동시 처리 상한은 8개이며 초과 요청에는 503을 반환한다. JSON 응답 상한은 4 MiB다. 이는 자원 사용 제한이며 검증된 엔터프라이즈 수용량을 뜻하지 않는다.

## 검증과 범위

```sh
JJAMTONG_EVIDENCE_DSN="$JJAMTONG_EVIDENCE_DSN" \
  .local/storage-lab/venv/bin/python -m unittest tools.evidence_web.test_workspace -v
node --check tools/evidence_web/static/app.js
```

실제 PostgreSQL 시험은 DSN을 명시해야 실행한다. 브라우저 QA(Quality Assurance, 품질 검증)와 실제 Boot 근거의 연결은 [로컬 화면 검증](../../docs/experiments/LOCAL-EVIDENCE-WORKSPACE.md)에 기록한다. 저장된 자유 형식의 진단·출처 설명은 브라우저에 그대로 보내지 않고 정해진 설명과 원본 한계 항목 수만 전달한다. 시작·종료 시간이 없거나 역전된 실행 구간은 시간값을 제거하고 부분 결과로 표시한다.

조직 라벨은 조회 범위이며 사용자 인증·인가가 아니다. HTTP 서버는 개발용이며 운영 인터넷 공개·프록시 배포·기업용 접근 통제를 지원하지 않는다. 정적 분석본은 목록을 새로고침해 확인하고 Trace는 시작 파일의 고정 캡처를 사용한다. 지속 수집·실시간 화면 갱신·전체 MSA 타임라인과는 구분한다.
