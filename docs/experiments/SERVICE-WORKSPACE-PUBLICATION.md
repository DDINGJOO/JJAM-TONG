# 서비스 작업공간 v2 발행 실험

[#159](https://github.com/DDINGJOO/JJAM-TONG/issues/159)의 로컬 합성 검증은 서비스 분석 작업공간 v2가 변경 중인 포인터 후보를 전체 세대로 다루는지 확인했다. 계약은 [서비스 작업공간 v2 발행](../requirements/SERVICE-WORKSPACE-PUBLICATION.md), 로그·SBOM 입력의 의미는 [서비스 입력 요구사항](../requirements/SERVICE-EVIDENCE-INPUTS.md)에 있다.

## 결과

소스 HEAD는 `b0ada318e1dfa756c981eafe91c05ce3051595c2`였고, 검증 당시 관련 소스는 커밋하지 않은 변경 상태였다. 실제 파일 해시와 상세 실행 기록은 Git 제외 `.local/progress-20261119/`에 보관했다. 이 문서는 그 로컬 산출물의 요약이며 재현 가능한 공개 benchmark나 운영 성능 주장으로 쓰지 않는다.

| 확인 항목 | 결과 |
| --- | --- |
| v2 A → B 발행과 current·baseline·런타임·입력의 동시 선택 | 통과 |
| 같은 포인터에서 dependency 변경·삭제 시 이전 bundle 유지 | 통과, `STALE` / `WORKSPACE_UPDATE_REJECTED` |
| 복구한 유효 후보 수락 | 통과 |
| 이전 `workspace_generation` 요청 | 실제 HTTP 409 |
| 브라우저 자동 폴링, stored Trace 범위, 390 px 화면 | 13개 시나리오 통과 |
| v1 호환, v1 evidence 발행 거부, v2 외부 startup config 거부 | 단위 시험 통과 |

브라우저 시나리오는 포트 `28756`에서 실행했다. 처음 작성한 harness는 잘못된 시험 endpoint 식별자와 JavaScript `const` 이름 재선언 때문에 실패했으며, 둘은 제품 결함이 아니라 harness를 고친 뒤의 최종 13개 통과 결과와 구분한다. 대상은 합성 로컬 fixture와 기존에 저장한 로컬 Trace이며, 실제 서비스·GitHub·운영 수집기를 검증하지 않았다.

## 검증 근거

관련 76개 시험과 전체 관련 144개 시험은 모두 통과했고 skip은 없었다. 실행 명령과 원문 출력은 `.local/progress-20261119/final-tests.log`, 이번 종합 확인은 `.local/progress-20261119/final-verification.json`에 있다. BDD feature 파일은 Gherkin runner로 실행하지 않았다. 여기의 단위·HTTP·Orca 브라우저 시험은 feature의 행동을 부분적으로 대조한 근거다.

독립 코드 검토는 0개 finding으로 승인했다. 이전 기반 구현에서 발견한 상속 생성자 초기화 문제는 수정했고 회귀 시험으로 확인했다. 검토 범위와 파일 해시는 `.local/progress-20261119/integration-review.md`에 남겼다.

[#160](https://github.com/DDINGJOO/JJAM-TONG/issues/160)의 독립 화면 검토에서는 긴 로그 목록 아래에서 상단 `STALE` 경고가 보이지 않는 문제가 발견됐다. 선택 API·버전·마지막 수락 세대를 표시하는 경고를 조사 영역에 고정했다. 로그 11번째 카드의 데스크톱 위치와 16번째 카드의 390 px 위치에서 경고가 실제 뷰포트 안에 있는지 확인했고, 정상 복구 뒤에는 숨겨지는지 확인했다. 이 보완을 포함한 브라우저 판정이 위 13개다. 별도 AI UX 재검토는 PASS였고, 프론트엔드 코드 검토는 조치할 지적 0개였으나 JS LSP 진단 서비스가 없어 공식 판정은 COMMENT였다. 조율자는 실제 브라우저·구문 검증 근거로 이 로컬 수정을 수용하고 정적 진단 공백을 기록했다.

AI SRE의 에이전트 조회 평가는 실제 HTTP로 15개 판정을 통과했다. current와 baseline의 서로 다른 분석 ref, BUILD/TRACE 로그 범위와 BUILD SBOM, 다른 빌드 Trace 거부, 본문·입력 경로 비노출, 잘못된 후보의 이전 묶음 보존·복구를 확인했다. 저장된 Trace의 `PARTIAL`과 `NOT_RESOURCE_SPANS` 사유는 그대로 남겼다. 실제 사용자 연구나 완전 수집의 판정은 아니다.

재현용 회귀 명령은 다음과 같다. 기존 로컬 DB와 제공된 환경 래퍼를 사용하며 새 의존성을 설치하지 않는다.

```sh
python3 .local/api-trace-link/envrun.py .local/storage-lab/venv/bin/python -m unittest \
  jjamtong.tools.service_analysis.test_workspace jjamtong.tools.service_analysis.test_evidence_inputs \
  jjamtong.tools.service_analysis.test_evidence_inputs_edges jjamtong.tools.service_analysis.test_runtime \
  jjamtong.tools.service_analysis.test_live jjamtong.tools.service_analysis.test_live_v2 \
  jjamtong.tools.service_analysis.test_captured_snapshots jjamtong.tools.service_analysis.test_evidence_input_snapshots \
  jjamtong.tools.evidence_web.test_workspace jjamtong.collectors.trace_ingest.test_ingest \
  tests.test_log_evidence tests.test_sbom_evidence -q
```

## 재검증 비용 측정

두 입력 조합을 각각 세 번 직렬로 검증했다. 공유 조합은 current와 baseline이 하나의 64 MiB 소스 경로를 가리킨다. 별도 경로 조합은 current와 baseline이 각각 64 MiB인 다른 경로를 가리킨다. 두 경로의 소스 내용은 같은 합성 데이터이며, 독립적으로 빌드한 두 앱을 비교한 실험은 아니다.

두 조합 모두 런타임 설정 1 MiB, 입력 설정 1 MiB, 고유 추가 입력 4개 각 10 MiB, 포인터 64 KiB를 읽었다. 공유 조합은 한 회당 `111214592` bytes(106 MiB + 64 KiB)를 고유 파일 8회로, 별도 경로 조합은 `178323456` bytes(170 MiB + 64 KiB)를 고유 파일 9회로 읽었다.

| 검증 회차 | 공유 소스 경로 | 별도 current·baseline 경로 |
| --- | ---: | ---: |
| 1 | 0.418127초 | 0.442423초 |
| 2 | 0.410314초 | 0.440921초 |
| 3 | 0.416840초 | 0.438100초 |

이는 매 조회의 전체 재검증 경로를 같은 장비에서 짧게 관찰한 값이며, HTTP 요청 지연이나 전체 분석기 성능이 아니다. 메모리 할당, 다중 클라이언트, SLO, 운영 트래픽은 측정하지 않았다. 동시 조회·메모리·수용량 평가는 [#164](https://github.com/DDINGJOO/JJAM-TONG/issues/164)에서 이어간다. 원시 측정값은 `.local/progress-20261119/validation-cost.json`에 있다.

## 남은 범위

이 실험은 원자 발행과 로컬 조회 계약만 검증한다. 인증·권한, 원격 또는 자동 발행, provenance 서명, collector, 내구 저장소, 전체 이력 화면, 운영 부하와 엔터프라이즈 수용량은 미구현·미검증이다.
