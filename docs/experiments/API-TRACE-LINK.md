# API와 클래스에서 같은 빌드의 실행 기록을 조회한다

API 경로에서 핸들러와 정적 호출 후보를 확인하고, 그 핸들러의 실행이 포함된 저장 Trace로 이동하는 로컬 연결이다. 별도의 클래스 목록에서도 메서드와 실행 기록을 찾는다. [연결 계약 ADR 0015](../decisions/0015-source-runtime-build-link.md)와 [작업 #109](https://github.com/DDINGJOO/JJAM-TONG/issues/109)에 판단과 검증을 연결한다.

## 탐색 흐름과 근거

`POST /posts → BoardController.create → 같은 빌드의 Trace 후보 → 관측한 클래스·메서드와 부모·링크`

소스 스냅샷은 저장소의 여러 모듈을 포함하지만, 첫 실행 색인은 `board-api` 한 모듈을 분석했다. 전체 소스의 해시와 해당 모듈의 소스 해시는 서로 다른 범위로 대조한다. 커밋이 같더라도 소스 바이트가 다르면 기존 빌드의 Trace를 붙이지 않는다. 선택한 테넌트·수집원·분석 실행·색인 해시도 유지한다.

이 절에서 재조회한 이전 수집 기록에는 HTTP 경로가 없다. 새 수집 기록의 직접 경로 관측과 Git 갱신은 [지속 연결 검증](CONTINUOUS-API-TRACE.md)에서 다룬다. API 목록에서 제공하는 것은 **핸들러 실행을 근거로 찾은 후보**이며, 해당 URL로 들어온 요청의 확정 목록이 아니다. 오버로드를 구분할 정보가 없으면 여러 시그니처 후보를 남긴다. 정적 호출 후보와 실제로 수집한 실행 문맥은 별도로 표시한다.

클래스 목록은 **수집된 메서드가 있는 클래스**를 제공한다. 메서드가 없는 타입이나 도구가 생성하는 모든 DTO 접근자를 수집했다는 뜻은 아니다. 클래스별 메서드에서 private 표시를 바꾸어도 원본 근거는 보존한다.

## 조회 계약

| 경로 | 조회 범위 |
| --- | --- |
| `/api/service/classes` | 버전·모듈·검색·페이지별 클래스와 수집 메서드 수. `coverage=METHOD_BEARING_CLASSES`로 범위를 명시한다. |
| `/api/service/methods?class_name=...` | 정확한 클래스 이름과 모듈의 메서드. 기존 전체·연결됨·private 필터를 유지한다. |
| `/api/service/runtime-context` | 현재와 기준 스냅샷의 실행 연결 상태. |
| `/api/service/runtime` | `version`과 `endpoint_id` 또는 `method_id`로 해당 빌드의 Trace 후보를 조회한다. |
| `/api/service/runtime-trace` | 같은 선택과 `trace_id`로 상세 기록을 조회한다. 선택과 무관한 Trace로 대체하지 않는다. |

실행 연결 상태는 `LINKED`, `NOT_CONFIGURED`, `MISMATCH`, `UNRESOLVED`로 구분한다. 일치하는 기록이 없는 경우와 입력을 아직 수집하지 않은 경우도 수집원 상태로 구분한다. `LINKED`는 빌드 연결 상태이며 Trace 전체가 수집됐다는 판정이 아니다. 부분 수집·시간·부모·링크·심볼 후보의 한계를 함께 확인한다.

## 로컬 실행

기존 Java 수집기와 PostgreSQL을 재사용한다. 대상 앱은 별도 Playground이며 업무 코드를 이 저장소로 복사하지 않는다. `JJAMTONG_EVIDENCE_DSN`은 [기존 로컬 DB 안내](../../jjamtong/platform/evidence/README.md)를 따른다.

```sh
python3 -m jjamtong.tools.service_analysis.collect \
  --source /path/to/playground \
  --output .local/api-trace-link/source-b1.json \
  --java-home /path/to/jdk21 --label public-synthetic-playground

.local/storage-lab/venv/bin/python -m jjamtong.tools.service_analysis \
  --snapshot .local/api-trace-link/source-b1.json \
  --runtime-config .local/api-trace-link/runtime-b1.json --port 28746
```

연결 설정은 `jjamtong.service-runtime-binding.v1`의 `bindings` 배열이다. 각 항목은 `version`, `sourceRoot`, `repository`, `revision`, `module`, `index`, `manifest`, `artifact`, `tenant`, `sourceId`, `ref`를 명시한다. `sourceRoot`는 수집기의 프로젝트 루트이고, `ref`는 `runId`와 `indexSha256`다. 입력 자료의 실제 바이트와 근거가 일치해야 하며, 설정에 적은 해시만으로 연결하지 않는다. 설정과 원시 수집 기록은 로컬에 보관한다.

이번 입력은 커밋 `0ea6a6845550a86114c28bcbf660723ac3575561`의 소스와 `boot-evidence-b1` 빌드다. 불변 분석 `boot-local-b1-r2`를 사용하며, 이전 [실제 HTTP 201 요청](API-CHANGE-IMPACT.md)의 저장 기록을 새 화면에서 재조회했다. 이번 화면 연결 검증은 새 요청의 생성이나 지속 수집을 검증한 것이 아니다.

연결 검증은 이름 있는 최상위 모듈 `board-api`를 대상으로 했다. 현재 어댑터는 `project/<module>/src/main/java` 구조를 가정한다. 루트 단일 모듈과 중첩·별도 소스 루트의 매핑은 [후속 #115](https://github.com/DDINGJOO/JJAM-TONG/issues/115)에서 검증한다. 임의 Spring 저장소 자동 온보딩이 완료됐다고 표현하지 않는다. HTTP 요청 진입점의 직접 관측은 [#114](https://github.com/DDINGJOO/JJAM-TONG/issues/114)로 구분한다.

## 검증 기록

통합 사전 점검에서 mock 조회 시험이 실제 `SourceWorkspace`의 버전 조건을 검사하지 못했고, 전체 소스와 단일 모듈의 해시 범위를 혼동한 문제가 발견됐다. [수정 기록 #110](https://github.com/DDINGJOO/JJAM-TONG/issues/110#issuecomment-6891410656)에 재현과 수정 조건을 남겼다. 실제 입력·PostgreSQL·HTTP·브라우저의 재검증 결과는 같은 작업 이슈에 연결한다.

2026-11-15 로컬 인수 결과는 다음과 같다.

| 확인한 흐름 | 관측 결과 |
| --- | --- |
| 공개 합성 소스 재수집 | 메서드 142개·API 23개·메서드가 있는 클래스 36개. 수집 0.693초, 최대 RSS 197,459,968바이트. 기업 규모의 성능 보장은 아니다. |
| `POST /posts` → 저장 Trace 상세 | 핸들러 실행 후보 1건과 span 10개. `PARTIAL` 및 수집원 신선도·갱신 시각을 목록과 상세에서 표시했다. |
| 클래스 → private 메서드 | 모듈과 정확한 클래스 범위를 유지했다. private 표시를 꺼도 선택한 루트와 Trace는 유지됐다. |
| 미관측·모호함 | `GET /posts/{id}`는 빈 후보, `validate`는 오버로드 후보 2개로 미해결. 빈 결과를 미실행으로 판단하지 않았다. |
| 소스·선택 불일치 | 같은 커밋의 다른 소스는 `MISMATCH`, 선택과 무관한 Trace는 `UNRESOLVED`로 거부했다. |
| 기준선·삭제 API | 기준선 클래스에서 고른 메서드와 삭제 API의 상세·그래프·Trace 선택이 `baseline`을 유지했다. 미설정 실행 연결을 다른 버전으로 대체하지 않았다. |
| 실패 복구·늦은 응답 | 브라우저에 503과 지연 응답을 주입했다. 재시도는 같은 선택을 복구했고, 수동 갱신·API 변경 뒤 예전 상세 응답은 표시하지 않았다. 실제 DB 장애 실험은 아니다. |
| 실제 브라우저 | Orca 1370×950 및 390×844에서 조작·캡처를 확인했다. Trace 패널은 전체 폭을 사용하고 가로 넘침이 없었다. |

브라우저 검증 중 좁은 Trace 패널, 수동 갱신 후 상세의 재등장, 기준선 메서드 선택이 현재 버전으로 돌아가는 결함을 재현해 [#111](https://github.com/DDINGJOO/JJAM-TONG/issues/111)에 기록하고 수정했다. 수정한 반례를 다시 실행했다. 독립 backend·개발·UX 검토와 AI 국문 기술 문장 검토를 거쳤다. 검토자가 직접 실행하지 못한 환경의 시험은 통과로 세지 않았다.

최종 회귀 68개, JavaScript 구문 검사와 `git diff --check`가 통과했다. 위키 8개 파일의 로컬 내보내기와 문서 상대 링크도 확인했다. 재현 명령은 다음과 같다.

```sh
.local/storage-lab/venv/bin/python -m unittest \
  jjamtong.tools.service_analysis.test_workspace \
  jjamtong.tools.service_analysis.test_collector_contract \
  jjamtong.tools.service_analysis.test_resolution_causes \
  jjamtong.tools.service_analysis.test_runtime \
  jjamtong.collectors.trace_ingest.test_ingest \
  jjamtong.tools.evidence_web.test_workspace -v
node --check jjamtong/tools/evidence_web/static/service.js
node --check jjamtong/tools/evidence_web/static/app.js
git diff --check
python3 scripts/export_wiki.py --output .local/api-trace-link/wiki-export
```

PostgreSQL 시험에는 기존 로컬 DB 환경 변수가 필요하다. 입력·상세 결과·브라우저 재현 스크립트·캡처는 Git에서 제외한 `.local/api-trace-link/`에 보존했다. 이 결과를 지속 수집량·저장량·운영 수용량 실측으로 사용하지 않는다.

BDD-SRE-009~012는 [행동 명세](../../specs/features/05-sre-analysis.feature)다. Gherkin 실행기를 통한 통과로 취급하지 않으며, Python 계약 시험과 브라우저 조작의 실제 결과를 따로 기록한다.

## PostgreSQL과 네 신호의 저장 책임

현재 PostgreSQL은 버전별 코드 색인과 제한된 메서드 관측 기록을 보관한다. 메트릭·로그·프로파일까지 모두 이 DB에 넣는 구성은 채택하지 않았다. 고용량 관측 데이터의 저장·검색과 코드·빌드·자산의 연결 근거를 어떤 경계로 나눌지 [네 신호 비교 계획](../OBSERVABILITY-ARCHITECTURE-REVIEW.md)에서 검증한다.

PostgreSQL은 시간 파티션과 파티션 단위 삭제로 큰 테이블의 보존 관리를 구성할 수 있다. 이것만으로 전체 관측성 처리량의 우위를 입증하지는 않는다. [공식 파티셔닝 문서](https://www.postgresql.org/docs/current/ddl-partitioning.html)

비교 후보에는 [Elastic의 수집·Elasticsearch·Kibana 구성](https://www.elastic.co/docs/reference/opentelemetry/architecture), [Tempo의 객체 저장소 기반 Trace 보관](https://grafana.com/docs/tempo/latest/introduction/architecture/), [ClickStack의 로그·Trace·메트릭 통합](https://clickhouse.com/docs/clickstack/overview)이 있다. 프로파일 종류별 지원과 권한·라이선스·운영 비용은 별도 비교 항목이다. 현재 제품의 기능 설명을 우리 환경의 성능 실측으로 바꾸어 해석하지 않는다.

판별할 값은 초당 span 수, 초당 로그 바이트, 활성 메트릭 시계열과 라벨 조합 수, 프로파일 표본률, 수집·대표 조회의 p95, 신호별 일일 저장량과 보존 기간이다. 같은 조건에서 큐 포화의 거절·유실·중복·복구 시간과 운영 비용까지 비교한다. 신호별 저장 제품을 늘릴 때 발생하는 권한·업그레이드·교차 조회의 운영 부담도 포함한다.
