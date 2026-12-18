# 선택한 Trace에서 원본 대조 보고서 읽기

검증일: 2026-11-27(KST). 조정 작업은 [#192](https://github.com/DDINGJOO/JJAM-TONG/issues/192), 구현은 [#194](https://github.com/DDINGJOO/JJAM-TONG/issues/194)·[#195](https://github.com/DDINGJOO/JJAM-TONG/issues/195)·[#196](https://github.com/DDINGJOO/JJAM-TONG/issues/196)이다. [ADR 0016](../decisions/0016-trace-integrity-query.md)과 [BDD-SRE-015~017](../../specs/features/05-sre-analysis.feature)에 연결한다.

## 조사 질문과 범위

SRE(사이트 신뢰성 엔지니어)가 API 또는 메서드에서 과거 Trace(요청 단위 실행 기록)를 열었을 때, 별도로 획득한 후보 입력과 저장 당시 원본의 차이를 확인할 수 있는가? 에이전트도 같은 선택 범위와 불확실성을 조회할 수 있는가?

이번 구현은 로컬 읽기 전용 조회다. 비교 보고서를 만들고 화면에서 읽어도 원시 입력이나 DB의 과거 span을 바꾸지 않는다. 제공한 입력 간의 차이를 확인하는 기능이며, 원본의 진위나 수집 이전의 전체 요청 이력을 보증하지 않는다. 영구 보고서 이력·보존·삭제·후보 입력의 명시적 채택은 #192·[#185](https://github.com/DDINGJOO/JJAM-TONG/issues/185)에 남아 있다.

코드 기준은 커밋 `b0ada318e1dfa756c981eafe91c05ce3051595c2`에 적용한 로컬 변경이다. 아직 커밋·배포하지 않은 구현이며, 아래 수치는 별도 Community MSA 합성 대상의 두 과거 입력에 관한 결과다. 임의 프로젝트 지원이나 엔터프라이즈 수용량 검증으로 확대하지 않는다. 실행 장부와 원본 보존 검사 결과는 Git에서 제외한 `.local/trace-query-20261126/`에 보관한다.

## 전체 보고서에서 선택한 Trace의 보고서로

기존 v1 보고서는 파일 전체의 차이와 제한된 예시 목록을 제공한다. 여러 Trace가 섞인 파일에서 예시가 없다는 이유만으로 특정 Trace가 일치한다고 판정할 수 없다.

대조 도구에 `--trace-id`를 추가했다. 지정하지 않으면 v1 계약을 유지하고, 지정하면 전체 입력의 읽기·해시·파싱·예산 검사를 거친 뒤 정확히 그 Trace의 span ID 집합과 내용을 비교하는 v2 보고서를 만든다. 다른 Trace의 차이를 합산하지 않으며, 다른 레코드의 손상이나 예산 초과를 숨기지도 않는다. 선택한 Trace가 한쪽 입력에 없으면 완전한 일치로 판정하지 않는다.

조회 서버는 시작할 때 명시한 레지스트리의 보고서 바이트와 SHA-256을 고정한다. `GET /api/service/trace-integrity`는 기존 API·메서드의 실행 연결을 먼저 검증하고, 그 결과의 테넌트·수집원·분석 실행·색인 해시·Trace ID와 양쪽 보고서 출처가 모두 맞을 때 요약을 반환한다. 요청에서 파일 경로나 테넌트를 지정해 조회 범위를 넓힐 수 없다. 현재 workspace 세대가 아니면 HTTP 409를 반환한다.

레지스트리는 64 KiB·보고서 32개, 보고서는 각각 256 KiB·총 8 MiB로 제한한다. JSON 깊이 32·항목 수 4,096과 일반 파일 여부도 검사한다. 이는 유한한 조회 경계를 정한 것이며 처리량 목표나 운영 수용량을 측정한 결과는 아니다.

## 실제 HTTP 조회 결과

합성 대상의 동일한 command 모듈·분석본에서 다음 결과를 확인했다. `span`은 Trace 안의 개별 실행 구간 기록이다. 아래 원본·후보 수는 해당 Trace에서 비교한 고유 span 수다.

| 조사 경로 | 원본 / 후보 | 대조 결과 | 기존 DB |
| --- | --- | --- | --- |
| `POST /api/posts`에서 연결한 Trace | 26 / 26 | 내용 변경 1건 | 26개, `PARTIAL` 유지 |
| 관측된 `OutboxPublisher.dispatch`에서 연결한 Trace | 2 / 27 | 후보에만 25개 | 2개, `PARTIAL` 유지 |

두 번째 Trace의 원본에는 `dispatch`와 이름이 없는 span만 남아 있다. POST 핸들러나 HTTP SERVER 기록이 없어 해당 API에서 조회하면 `UNRESOLVED`다. 메서드 연결이 검증되는 경로에서만 비교 결과를 읽는다. 후보에만 있는 25개를 DB에 복구했다거나 원래 API 실행 전체를 확인했다고 표현하지 않는다.

추가 HTTP 확인에서는 다음을 구분했다.

- 연결은 되지만 등록한 보고서가 없는 Trace: `NOT_FOUND`.
- 현재 선택에서 실행 연결을 확인할 수 없는 Trace 또는 다른 모듈의 요청: `UNRESOLVED`.
- 예전 workspace 세대: HTTP 409. 파일 경로·테넌트 덮어쓰기와 유효하지 않은 Trace ID: HTTP 400.
- 기준선이 없는 현재 workspace에서 기준선 조회: HTTP 400. 최신 분석본으로 대체하지 않음.

`AVAILABLE`은 보고서를 읽을 수 있다는 뜻이다. 입력의 일치나 복구 성공을 뜻하지 않는다. 응답은 가용 상태와 `MISMATCH`·`PARTIAL_INPUTS` 등의 대조 결과를 나누며, 원시 속성과 로컬 파일 경로를 반환하지 않는다. `authority`는 운영자의 출처 선언일 뿐 인증이 아니며, 과거 수집의 무결성은 `UNVERIFIED`로 유지한다.

## 사람 화면과 에이전트 조회

사람은 API 또는 메서드를 선택하고 같은 버전의 Trace 후보에서 상세를 연다. 원본 대조 패널은 상태와 원본에만 있는 수·후보에만 있는 수·내용 변경 수를 먼저 보여 준다. 보고서 버전·해시, 양쪽 입력의 크기·해시·완전성, 출처·세대·시간 구간과 자동 채택하지 않는 정책은 접힌 상세에 둔다.

브라우저에서 API 경로의 내용 변경 1건과 메서드 경로의 후보에만 있는 25개를 각각 확인했다. 다른 Trace를 선택하면 이전 보고서가 사라지고 해당 Trace의 보고서 없음 상태가 표시됐다. 가로 1,369px와 390px에서 문서의 가로 넘침이 없었다. 자동 조회가 5초마다 실행되어도 같은 보고서라면 펼친 상세가 유지되는 것을 모바일 화면에서 확인했다. 이 조작 구간에서 수집한 브라우저 콘솔 오류는 없었다.

에이전트 경로는 같은 HTTP 응답에서 검증한 선택 범위·출처·차이 건수·정책을 읽는다. 보고서가 없거나 연결이 미확정인 응답을 일치로 바꾸지 않는다. 브라우저 조작 결과와 HTTP 결과를 별도로 기록했으며, HTTP 통과만으로 모든 화면 상태를 검증했다고 처리하지 않는다.

## 실패를 통해 보완한 계약

초기 구현의 독립 검토와 실제 연동에서 다음 문제가 드러나 수정했다.

| 발견한 문제 | 보완한 규칙과 검증 |
| --- | --- |
| 실시간 workspace를 경유하면 내부 Trace 조회 상한이 전달되지 않음 | 명시적인 bounded 조회 경로에서 span 상한 1을 전달하고 세대 충돌을 보존 |
| 입력 실패 이유가 있는데도 성공 결과를 허용하거나 건수가 모순됨 | 입력 상태와 결과의 정합성, 원본·후보 수와 차이 건수의 보존 관계 검사 |
| 잘못된 이유 자료형에서 예외 발생, 정상 v1을 잘못 분류 | 자료형 검증과 v1의 명시적 `UNSUPPORTED` 처리 |
| 화면이 실제 API와 다른 입력 요약 필드명을 사용 | 실제 생산 도구 → 조회기 → 화면 계약 테스트에서 재현한 뒤 응답 스키마에 맞춤 |
| 5초 자동 조회가 펼친 상세를 닫음 | 같은 선택·같은 유효 보고서일 때 DOM을 유지하고, 다른 응답·오류·선택 변경 시 교체 |

혼합 Trace 입력, 서로 다른 ResourceSpans 묶음 구조, 다른 이름·범위의 선택, 부분 입력·건수 모순·출처 불일치 등을 회귀 입력으로 사용한다. 특정 서비스 이름이나 경로를 공통 코드의 성공 조건으로 쓰지 않는다. 독립 코드 검토는 최종 통합 변경과 자동 조회 수정에 각각 `APPROVE`를 남겼다.

## 검증 명령과 남은 확인

주요 회귀 검증은 다음과 같다. 독립 검증 에이전트가 각 종료 코드 0을 확인했고, 최종 보존 검사와 함께 실행 장부에 기록했다.

```sh
python3 -m unittest jjamtong.tools.trace_integrity.test_compare jjamtong.tools.service_analysis.test_trace_integrity jjamtong.tools.service_analysis.test_trace_integrity_edges jjamtong.tools.service_analysis.test_live -v
python3 -m unittest jjamtong.tools.service_analysis.test_sbom_queries -v
node jjamtong/tools/evidence_web/test_service_presentation.cjs
node jjamtong/tools/evidence_web/test_trace_integrity_contract.cjs
node jjamtong/tools/evidence_web/test_trace_integrity_state.cjs
node jjamtong/tools/evidence_web/test_sbom_state.cjs
node --check jjamtong/tools/evidence_web/static/service.js
git diff --check
```

Trace 관련 Python 40개와 SBOM 조회 5개, 실제 생산 도구·조회기·렌더러 계약과 요청 상태 등을 포함한 Node 회귀 검증 4종이 통과했다. JavaScript·Python 구문 검사와 diff 공백 검사도 통과했다. SBOM은 소프트웨어 구성요소 명세이며, 이 변경이 취약점 영향이나 실제 실행 여부를 새로 입증하는 것은 아니다. [별도 검증 기록](SBOM-QUERY-AND-PRIVATE-VIEW.md)에 입력 연결과 한계를 남긴다.

로컬 조회 서버 세 개만 기존 선택 포인터와 실행 옵션을 보존해 재시작했다. Collector와 대상 앱을 재시작하거나 과거 입력을 재수집하지 않았다. 독립 최종 보존 검사에서 고정한 입력·출처 설명·v1 보고서 10개 파일의 바이트 수와 SHA-256이 모두 변경 전과 일치했다. 두 Trace도 기존 DB 기록 26개·2개와 각각의 정규화 기록 해시가 일치했고 `PARTIAL` 상태를 유지했다. 계속 증가할 수 있는 수집 로그 전체의 불변성을 주장하는 검사는 아니다.

운영용 인증·인가, 보고서 영구 이력과 보존·삭제, 후보 채택 권한, 배포·고가용성·수용량 검증은 남아 있다. 실제 두 빌드의 기준선 전환 화면도 이번 workspace에서는 검증하지 못했다. 현재 로컬 조회의 성공을 이 요구사항의 완료로 바꾸지 않는다.
