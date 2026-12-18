# 코드 변경과 API 영향 검증

Java 소스의 이전·현재 스냅샷을 비교해 변경된 코드와 관련된 HTTP API를 찾는다. 컨트롤러의 경로 변경뿐 아니라 하위 메서드 변경에서 호출자를 거슬러 올라가 API 진입점까지 연결한다. 결과는 수집한 정적 호출 후보를 기준으로 한 영향 후보이며, 실제 요청의 실행은 별도의 Trace로 확인한다.

작업은 [#104](https://github.com/DDINGJOO/JJAM-TONG/issues/104)에서 조율하고 [분석 #105](https://github.com/DDINGJOO/JJAM-TONG/issues/105), [화면 #106](https://github.com/DDINGJOO/JJAM-TONG/issues/106), [실제 요청 검증 #107](https://github.com/DDINGJOO/JJAM-TONG/issues/107)로 나눴다. 요구 시나리오는 [BDD-UPD-019부터 024](../../specs/features/03-graph-refresh.feature)에 있다. BDD는 동작을 설명하는 명세이며 Python 회귀 시험과는 별개다.

## 변경과 영향의 구분

| 표시 | 의미 |
| --- | --- |
| 추가됨 또는 삭제됨 | 비교할 수 있는 스냅샷 사이에서 API 매핑이 생기거나 사라졌다. 삭제된 경로는 이전 스냅샷으로 조회한다. |
| 수정됨 | 같은 API 매핑의 선언이나 연결된 진입 메서드가 달라졌다. |
| 영향 있음 | 이전 또는 현재 그래프에서 변경 선언까지 이어지는 호출 후보 경로를 찾았다. |
| 변경 없음 | 비교에 필요한 정보가 있는 범위에서 선언 변화와 영향 경로를 찾지 못했다. 동적 호출의 영향이 없다는 보장은 아니다. |
| 판정 불가 | 수집 실패나 비교 정보 부족으로 변경 여부를 확정하지 못했다. |

메서드 식별에는 모듈·클래스·이름·시그니처·소스 경로를 사용하고 줄 번호는 사용하지 않는다. 선언 내용은 해시로 비교하므로 공백 줄의 이동을 삭제·추가로 처리하지 않는다. 메서드 본문이나 문자열 리터럴을 비교 결과에 노출하지 않는다.

호출이 삭제된 경우 현재 그래프만 보면 과거 연결을 잃는다. 따라서 두 버전에서 각각 역방향으로 탐색하고 근거 경로에 버전을 남긴다. 새 호출 관계의 피호출자가 바뀌지 않았다면 그 피호출자를 부르는 다른 API까지 영향 대상으로 확장하지 않는다. 화면의 private 필터와 그래프 표시 깊이는 이 탐색과 독립적이다.

저장소·분석 정책·의존성 입력이 다르면 정상적인 코드 변경과 분석 조건의 차이를 구분해야 한다. 비교할 수 없는 입력은 `INCOMPATIBLE`, 파싱 실패나 필드·상수 변경의 영향처럼 전체 판정을 뒷받침하지 못하는 경우는 `PARTIAL`로 표시한다. 파싱 실패로 목록에서 빠진 경로를 곧바로 삭제된 API라고 단정하지 않는다.

## Playground에서 확인하는 흐름

대상은 공개 합성 프로젝트 [JJAM-TONG-playground](https://github.com/DDINGJOO/JJAM-TONG-playground)다. 원본 체크아웃을 보존하고 Git에서 제외한 로컬 복사본 두 개에서 이전·현재 소스를 수집한다. [수집·서버 실행 방법](../../jjamtong/tools/service_analysis/README.md#변경된-코드에서-관련-api-찾기)에 따라 두 JSON을 지정한다.

로컬 비교 화면은 `http://127.0.0.1:28743/service-analysis`다. `변경 영향`에서 `변경·영향 API`를 선택하고 API를 눌러 변경 선언과 버전을 확인한다. API 경로를 바꾸면 이전 경로의 삭제와 새 경로의 추가가 각각 남는다. 호출하지 않는 보조 메서드를 바꾼 경우에는 API 영향 경로를 만들지 않는다.

핵심 회귀 시나리오는 공통 피호출자 때문에 생기는 무관한 API의 오탐, 긴 호출 체인의 누락, 파싱 실패의 삭제 오판, 의존성 JAR 변경, 기준선에서만 남은 호출 경로다. 판정 근거의 각 연결이 지정한 버전의 실제 정적 간선에 있는지도 대조한다.

에이전트는 다음 순서로 조회한다.

1. `/api/service/comparison`에서 비교 가능 여부와 기준·현재 소스 식별자를 확인한다.
2. `/api/service/endpoints?impact=changed`에서 후보 API와 `changeStatus`를 읽는다.
3. `snapshotVersion`을 유지해 `/api/service/method`와 `/api/service/graph`를 조회한다. `impactEvidence`의 경로는 그 근거에 적힌 버전에서 확인한다.

이 비교 경로는 로컬 JSON 두 개를 읽는다. 기존 PostgreSQL의 불변 빌드 색인을 교체하거나 Git 변경을 자동 수집하는 기능은 아니다. 소스를 고친 뒤에는 다시 수집하고 비교 서버를 해당 결과로 실행해야 한다.

## 실제 요청과 저장된 Trace

별도 로컬 Boot 실행에서 새 `POST /posts` 요청이 HTTP 201로 성공했다. OpenTelemetry가 요청 처리 중 기록한 span 10개를 PostgreSQL에 저장해 조회했다. 브라우저는 `boot-local-b1-r2` 분석본과 정확한 색인 해시를 선택해 해당 실행을 대조한다. 다른 빌드 입력은 수집 단계에서 거부했으며, 다른 분석본으로 전환하면 이 실행을 연결하지 않는다.

런타임 화면은 `http://127.0.0.1:28744`다. `boot-evidence-b1`을 고르고 `Trace` 탭에서 실행을 선택한다. `실행 기록 새로고침`은 지정한 수집 경로의 DB 기록을 다시 읽는다. 수집 로그 전체에는 일치하지 않는 기록도 있어 Trace는 `PARTIAL`로 남는다. `validate`의 오버로드처럼 실행 시 시그니처를 확보하지 못한 항목은 후보를 유지한다.

정적 소스 스냅샷과 Boot 빌드 색인은 별도 입력 계약을 사용한다. 이번 화면에서 두 저장 형태를 자동으로 결합하지 않는다. 한 번의 실제 HTTP 요청과 저장·조회 경로를 확인한 범위이며 지속 수집, Kafka 이벤트 전파, 서비스 간 전체 실행 경로는 이후 검증 범위다.

## 검증 명령

```sh
.local/storage-lab/venv/bin/python -m unittest \
  jjamtong.tools.service_analysis.test_workspace \
  jjamtong.tools.service_analysis.test_collector_contract \
  jjamtong.tools.service_analysis.test_resolution_causes -v

# 기존 로컬 PostgreSQL의 JJAMTONG_EVIDENCE_DSN 환경 변수를 지정한 뒤 실행한다.
.local/storage-lab/venv/bin/python -m unittest \
  jjamtong.collectors.trace_ingest.test_ingest jjamtong.tools.evidence_web.test_workspace -v

node --check jjamtong/tools/evidence_web/static/service.js
node --check jjamtong/tools/evidence_web/static/app.js
```

독립적으로 `PostWriteService.appendEvent`의 본문만 바꿔 다시 수집했을 때 `POST /posts`, `PUT /posts/{id}`, `DELETE /posts/{id}`가 영향 후보로 나왔고 조회용 GET 경로는 포함되지 않았다. 모든 근거 경로는 해당 버전의 실제 정적 간선으로 이어졌고 마지막 선언은 변경한 `appendEvent`였다. 관련 회귀 시험은 실제 PostgreSQL 시험을 포함해 58개 통과했다.

Orca 브라우저에서는 변경 영향 필터, private 표시 전환, 삭제된 API의 이전 그래프, 비교 불가 상태에서의 버전 유지와 390px 화면을 확인했다. 페이지 내부에 조회 실패와 응답 지연을 주입한 시험에서는 비교 실패 안내와 재시도 후의 최신 상태 유지도 확인했다. 기존 단일 스냅샷 화면은 비교 기능이 없는 서버에서도 탐색을 유지했다.

실제 입력 JSON·수집 로그·브라우저 캡처는 `.local/change-impact-analysis/`와 `.local/change-impact-runtime/`에 보존한다. 비공개 업무 소스와 로그를 이 문서나 이슈에 옮기지 않는다. 작은 합성 프로젝트의 결과를 기업 규모의 정확도·성능 보장으로 확대하지 않는다.
