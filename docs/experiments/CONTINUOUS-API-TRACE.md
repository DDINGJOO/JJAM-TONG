# Git 변경과 실제 요청을 같은 버전의 API와 Trace로 연결한다

공개 합성 Playground의 테스트 브랜치를 로컬에서 감시하고, 커밋이 바뀌면 새 Boot 빌드와 정적 분석을 만든다. 배포한 앱의 빌드 식별이 일치하면 화면에 새 분석을 게시하고 실제 HTTP 요청의 Trace를 이어서 수집한다. [작업 #117](https://github.com/DDINGJOO/JJAM-TONG/issues/117), [HTTP 경로 관측 #114](https://github.com/DDINGJOO/JJAM-TONG/issues/114), [개선 실행기 #116](https://github.com/DDINGJOO/JJAM-TONG/issues/116)에 검증을 연결한다.

## 변경에서 실행 근거까지

`Git push → 원본 브랜치 재확인 → 불변 checkout → 실제 빌드 → 소스·메서드 색인 → PostgreSQL 저장 → 별도 로컬 MSA 배포 → 검증한 분석 게시 → HTTP 요청 → OTel 기록 수집 → 화면의 저장 Trace 갱신`

소스 수집과 메서드 색인은 기존 도구를 재사용한다. 배포 앱에는 OpenTelemetry Java Agent 2.33.1을 사용하며 아티팩트 해시를 대조한다. PostgreSQL은 이번 실험의 버전 색인과 제한된 span 기록을 보관한다. 메트릭·로그·프로파일의 제품용 저장소를 여기서 확정하지 않는다.

정적 API와 실제 Trace는 같은 저장소·커밋·빌드·모듈·아티팩트·색인·설정 범위에서 연결한다. `SERVER` span에 직접 들어온 HTTP 메서드와 라우트만 `HTTP_ROUTE_OBSERVED`로 조회한다. URL 문자열이나 span 이름으로 경로를 추정하지 않는다. 경로와 소스 핸들러의 연결은 정적 분석 결과이며, 개별 메서드의 실행 여부는 수집한 메서드 span에서 따로 확인한다. 오버로드의 시그니처가 없으면 후보를 자동 확정하지 않는다.

기존 핸들러 실행 후보 조회도 유지한다. 예전 기록에 HTTP 경로가 없으면 경로가 관측됐다고 바꾸지 않는다. 화면에서 **HTTP 경로 직접 관측**과 **handler 실행 후보**를 전환한다.

## 분석을 교체하는 조건

`tools/service_analysis/live.py`는 소스·기준선·실행 연결 설정의 파일 해시를 확인한 뒤 하나의 포인터를 원자적으로 교체한다. 세대는 함께 게시되는 분석 입력의 식별자다. 서버는 유효한 새 세대를 읽으면 재시작 없이 교체한다. 파일 손상·경로 이탈·해시 불일치는 이전 분석을 유지하고 `STALE`로 알린다. 초기 유효 분석이 없으면 빈 성공 화면을 만들지 않는다.

조회에는 `workspace_generation`을 붙여 버전을 고정할 수 있다. 화면의 선택 뒤 새 세대로 바뀌면 이전 세대를 요구하는 조회는 409로 거부한다. 브라우저는 5초마다 새 분석과 선택한 API의 저장 Trace를 확인한다. 이 주기는 저장된 결과를 조회하는 주기이며, 수집기 프로세스가 살아 있다는 보장은 아니다. Trace 목록의 추가 페이지를 보는 동안에는 자동 목록 교체를 멈춘다.

## 로컬 실행과 경계

`experiments/continuous_api_trace.py`는 신뢰하는 공개 Playground와 `validation/` 테스트 브랜치만 대상으로 한다. 해당 저장소의 빌드 스크립트를 실행하므로 임의 저장소 온보딩에 쓰지 않는다. 입력 명세에는 저장소·브랜치, 로컬 seed, Maven 캐시, 계약 JAR, JDK, 에이전트, 기준 소스와 정확한 실행 연결, 출력 위치와 테넌트를 적는다. 원시 로그와 설정은 Git에서 제외한 `.local`에 보관한다.

```sh
.local/storage-lab/venv/bin/python -m experiments.continuous_api_trace \
  --manifest .local/continuous-loop/manifest.json --duration 3600 --interval 5
.local/storage-lab/venv/bin/python -m tools.service_analysis \
  --workspace-pointer .local/continuous-loop/live/workspace.json --port 28748
```

기존 로컬 PostgreSQL의 환경 변수를 설정해야 한다. 이번 앱은 별도 Compose 프로젝트 `jjamtong-continuous`와 포트 28480·28481을 사용한다. 기존 MSA의 포트·볼륨·컨테이너를 인계받지 않는다. 감시는 최대 1시간 실행하며, 출력은 최대 5세대·총 2 GiB를 예산으로 검사한다. 상한에 도달하거나 준비 결과가 바이트 예산을 넘으면 자료를 자동 삭제하지 않고 멈춘다. 화면과 앱은 별도 로컬 프로세스다. 저장소 변경이 없는 수집기 재시작은 저장한 수집 위치에서 이어간다. 준비 도중 중단된 불변 분석 디렉터리는 덮어쓰지 않고 확인이 필요한 실패로 남긴다.

이 검증은 로컬 pull 감시와 실제 Git push의 연결이다. GitHub Actions의 Boot 빌드 자동 수집, 클라우드 배포와 임의 Spring 프로젝트의 자동 등록은 별도로 연결해야 한다. 루트·중첩 모듈 매핑은 [#115](https://github.com/DDINGJOO/JJAM-TONG/issues/115)에서 다룬다.

## 실제 검증

2026-11-15 공개 테스트 브랜치 `validation/api-live-20261115`에 `0ea6a684`에서 `0702337b`로 push했다. 직접 만든 변경과 관측한 API 판정을 대조했다.

| 변경 | API 판정 | 실행 확인 |
| --- | --- | --- |
| `BoardController.summary` 추가 | `GET /posts/summary` 추가 | 실제 요청과 같은 빌드의 SERVER 기록을 조회한다. |
| 테스트 replay 핸들러 삭제 | `POST /_test/replay/{eventId}` 삭제 | 현재 앱은 404, 소스 탐색은 기준선에 남는다. |
| private `normalizeTitle` 본문 변경 | `POST /posts`, `PUT /posts/{id}` 영향 후보 | POST 201 요청을 만들어 해당 버전의 Trace를 확인했다. PUT의 실행은 이 요청으로 증명하지 않는다. |

POST 요청은 outbox 발행과 별도 활동 서비스의 소비 효과 1건을 확인했다. 요청 Trace에는 span 10개가 저장됐고 HTTP `POST /posts`와 Controller·Service·private 메서드 기록을 조회했다. outbox와 Kafka의 작업 전체가 이 한 Trace에 연결됐다는 판정은 하지 않는다. 수집 한계는 `PARTIAL`로 유지한다.

실제 브라우저에서 페이지를 다시 열지 않고 새 Git 분석 세대로 바뀌고, 선택한 API의 새 Trace가 나타나는 것을 확인했다. API·PostgreSQL 회귀, 실패 복구·화면 크기와 독립 검토의 최종 결과는 작업 #117에 남긴다. 이 작은 합성 입력의 결과를 기업 환경의 수용량이나 운영 안정성으로 확대하지 않는다.

## HTTP 경로 직접 관측의 로컬 수집 비용

같은 서버 스팬에 HTTP 메서드와 경로 템플릿을 추가하면 이 합성 입력에서 **한 건당 로그가 124바이트, PostgreSQL 관측 행이 24바이트** 늘었다. 처리 시간은 편차가 커서 유의미한 차이를 판단하기 어렵다.

| 측정 항목 | HTTP 속성 없음 | HTTP 속성 두 개 추가 |
| --- | ---: | ---: |
| 로그 한 줄의 바이트 수 | 838 | 962 |
| 관측 행 한 건의 크기(바이트) | 440 | 464 |
| 50건 수집 경과 시간 중앙값(ms) | 96.31 | 90.72 |
| 50건 수집 중 Python 프로세스의 CPU 시간 중앙값(ms) | 17.63 | 16.30 |
| 정확한 메서드와 경로가 저장된 건수 | 0/1,000 | 1,000/1,000 |

### 재현 방법과 판정

- 2026-12-18, macOS arm64에서 기존 Python 3.9.6, Psycopg 3.2.12와 로컬에 있는 PostgreSQL 17.11 Alpine 이미지를 사용했다. 임시 DB는 루프백에만 연결하고 실험이 끝난 뒤 폐기했다. 분석 기준은 합성 저장소 `local:synthetic`의 `rev-a`, 빌드 `build-a`, 모듈 `board`다. 검증한 Git 파일 객체는 `tools/trace_ingest/ingest.py`의 `589a3d87`, `test_ingest.py`의 `ddbd9c23`, `schema.sql`의 `1bd6d0e3`다.
- `tools.trace_ingest.test_ingest.IngestPostgresTests`의 기존 분석과 새 테넌트를 매번 준비했다. `line(kind=2)`에서 실행과 스팬 식별자를 1부터 50까지 고정 길이 16진수로 바꿨다. 비교군에만 `http.request.method=POST`와 `http.route=/posts/{postId}`를 추가했다. 두 조건 모두 서버 스팬 50개를 한 파일로 만들어 `TraceIngest.ingest`에 한 번 전달했다.
- 한 쌍을 예열한 뒤 순서를 번갈아 20쌍을 측정했다. 파일 생성과 사후 검증을 제외하고 분석 조회부터 저장 트랜잭션 완료까지 측정했다. 40회 모두 50건을 수락했고 전체 입력 바이트를 읽었다. 각 테넌트의 관측 행에서 `SERVER`와 메서드·경로가 모두 일치하는 건수를 검사하고 `avg(pg_column_size(o))`로 행 크기를 비교했다.
- 각 쌍에서 속성을 추가한 쪽의 시간에서 기준 시간을 뺀 차이의 중앙값은 경과 시간 +1.62ms, Python 프로세스의 CPU 시간 +0.09ms였다. 경과 시간 차이는 −313.82~+629.86ms까지 흔들렸다. 별도 예비 측정 10쌍에서도 차이의 중앙값은 −4.79ms로 방향이 바뀌었다. 조건별 중앙값과 쌍별 차이의 중앙값은 계산 순서가 다르다.
- 직접 관측과 기존 기록·클라이언트 스팬의 구분, 재수집 충돌, 조회 입력과 빌드 불일치를 검사하는 기존 PostgreSQL 회귀 시험 두 건도 통과했다. 실제 요청과 화면은 [기존 합성 Playground 검증](#실제-검증)에서 확인했다. 이번에는 실제 앱 요청을 재실행하지 않았다.

로그 크기는 압축 전 한 줄 기준이며 라우트 길이에 따라 달라진다. 행 크기에 인덱스, 페이지 여유 공간, 쓰기 전 로그와 보관 비용은 포함하지 않았다. 애플리케이션의 계측 부하, 실제 네트워크 전송량, DB 서버의 프로세서 사용량, 운영 환경의 처리량과 지연은 이 실험으로 판단할 수 없다.
