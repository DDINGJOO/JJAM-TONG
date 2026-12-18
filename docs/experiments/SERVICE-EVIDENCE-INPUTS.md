# 서비스 분석에서 같은 빌드의 로그·SBOM을 조회한다

2026-11-19, [#153](https://github.com/DDINGJOO/JJAM-TONG/issues/153)의 로컬 구현·검증 결과다.
기존 API·메서드 선택에서 로그 메타데이터와 소프트웨어 구성 목록(SBOM)을 확인하도록 연결했다.
새 수집기나 운영 저장소를 도입하지 않고, 명시한 파일 입력을 기존 공개 로그·SBOM 소비자로 조회한다.
[입력 계약](../requirements/SERVICE-EVIDENCE-INPUTS.md),
[실행 안내](../../jjamtong/tools/service_analysis/README.md),
[BDD 명세](../../specs/features/16-service-evidence-inputs.feature)를 함께 읽는다.
BDD 파일은 행동 명세이며 아래 회귀 시험과 별도로 관리한다.

## 확인하려던 질문과 실제 결과

| 조사 질문 | 확인한 결과 |
| --- | --- |
| 지금 선택한 소스·빌드의 입력인가? | 기존 소스·산출물·색인 검증 뒤 정확한 분석 실행과 색인 해시를 대조한다. 다른 ref나 로그 tenant는 `UNRESOLVED`로 남긴다. |
| API를 열었으니 해당 API의 로그인가? | 기본 로그는 빌드 범위다. 해당 API·메서드에서 관측한 Trace를 선택한 뒤에만 Trace 범위로 좁힌다. 로그 발생 메서드나 인과관계를 확정하지 않는다. |
| 입력이 없거나 일부만 수집됐을 때 알 수 있는가? | `NOT_CONFIGURED`, `UNRESOLVED`, `PARTIAL`을 보존한다. 불완전한 로그·SBOM을 `MATCHED`로 바꾸지 않는다. |
| 다른 버전이나 요청의 결과가 화면에 남는가? | 선택 변경 시 이전 목록을 비우고, 취소 이후 늦게 도착한 응답도 폐기한다. 실패 시 이전 행을 보이지 않고 재시도를 제공한다. |
| 특정 프로젝트 배치에 의존하는가? | 서로 다른 루트·중첩 모듈 배치의 로컬 입력을 조회했다. 공통 경로에 대상 저장소·서비스·API 이름에 따른 분기를 넣지 않았다. 임의 프로젝트의 자동 온보딩 완료는 아니다. |

SBOM은 Trace를 선택해도 빌드의 구성 목록이다. 패키지 포함은 해당 요청의 실행이나 취약점 영향을
증명하지 않는다. 로그 응답에는 본문·임의 속성·입력 경로를 넣지 않고, SBOM도 허용한 요약 필드만 반환한다.

## 회귀 시험

기존 로컬 PostgreSQL 시험 환경을 명시적으로 사용해 관련 시험 **119건을 통과했다. 생략된 시험은 없다.**
Python 3.9.6과 Node.js 26.3.1을 사용했다. JavaScript 구문 검사와 변경 Python 파일의 구문 검사도 통과했다.
아래 명령의 `envrun.py`는 해당 로컬 환경의 실행 보조 파일이며 저장소의 공용 실행 도구가 아니다.
다른 환경에서는 [Trace 저장 시험 안내](../../jjamtong/collectors/trace_ingest/README.md)에 따라 로컬 시험 DB를 설정한다.

```sh
python3 .local/api-trace-link/envrun.py .local/storage-lab/venv/bin/python -m unittest \
  jjamtong.tools.service_analysis.test_workspace \
  jjamtong.tools.service_analysis.test_evidence_inputs \
  jjamtong.tools.service_analysis.test_evidence_inputs_edges \
  jjamtong.tools.service_analysis.test_runtime \
  jjamtong.tools.service_analysis.test_live \
  jjamtong.tools.evidence_web.test_workspace \
  jjamtong.collectors.trace_ingest.test_ingest \
  tests.test_log_evidence tests.test_sbom_evidence -q
node --check jjamtong/tools/evidence_web/static/service.js
```

새 입력 시험은 실제 임시 Git 저장소·소스·산출물·색인 검증을 거친다. 잘못된 ref, tenant 불일치,
로그 설정·빌드 불일치, 부분 수집, SBOM 요약의 비정상 필드와 알 수 없는 provenance 필드,
깊게 중첩된 JSON의 실제 HTTP 응답을 확인했다. 전역 설정 오류는 명시적으로 거부하고,
개별 입력 해석 실패는 경로나 원본 예외 없이 미해결 상태로 반환한다.

## 실제 브라우저 검증과 독립 검토

Orca 브라우저에서 합성 로컬 입력으로 **12개 시나리오를 통과했다.**
화면 시험의 원시 JSON과 1280×900·390×844 캡처는 작업 환경의
`.local/continue-20261119/browser-qa/`에 보존했다. 이 경로는 공개 저장소에 포함되지 않는다.

| 범위 | 실제 확인 |
| --- | --- |
| 선택·탐색 | 메서드 조회에서 경로 일치 모드를 잘못 보내지 않음, 키보드로 세부 목록 열기 |
| 페이지 나누기 | 마우스·키보드 각각 20건에서 23건까지 조회, 마지막 버튼이 사라지면 새 행으로 초점 이동 |
| 지연·실패 | 취소 뒤 도착한 Trace 응답 폐기, 새 Trace 검증 실패 시 이전 행 제거, 네트워크 오류 뒤 재시도 |
| 입력·버전 | 기준선에서 현재 입력 재사용 금지, 다른 중첩 배치 조회, 미설정 상태 표시 |
| 좁은 화면 | 390px 너비에서 긴 메타데이터 줄바꿈, 문서의 가로 넘침 없음 |

지연 응답·관측하지 않은 Trace 후보·네트워크 실패는 검증 스크립트의 통제 주입이다.
일반 조회는 기존 로컬 DB의 합성 Trace를 읽고, 추가 로그·SBOM은 합성 파일을 사용했다.
현재·기준선 전환 시험은 같은 소스 스냅샷과 서로 다른 입력 설정을 사용했으므로 실제 배포 간 비교는 아니다.

별도 AI 코드 검토와 UX·프런트엔드 검토가 최종 바이트를 확인해 모두 통과했다.
실제 인간 사용자 시험이나 기업 규모의 성능 검증을 뜻하지 않는다.
검토 중 메서드 조회의 잘못된 파라미터, 더 보기 제어의 가림, 깊은 JSON 입력의 응답 단절을 발견해
수정했고 해당 회귀를 다시 통과했다. tenant 불일치와 SBOM 비정상 필드도 판별 시험을 먼저 추가해 보완했다.
LSP 진단 실행 파일은 사용할 수 없어 구문 검사와 회귀 시험을 사용했다.

## 남은 요구와 다음 단계

입력 파일은 서버 시작 시 읽어 고정한다. 새 소스·실행 세대를 발행해도 추가 입력을 자동으로
교체하지 않으며, ref가 달라지면 미해결 상태를 유지한다. 소스·실행·추가 입력을 같은 세대로
발행하는 후속 작업이 필요하다. 수집기의 상시 수신, 내구 저장, 운영 인가, 자동 온보딩,
수집량·조회 지연·복구 성능은 이 검증에서 완료하지 않았다.

네 신호의 저장·분석 구조 비교는 [#101](https://github.com/DDINGJOO/JJAM-TONG/issues/101)에서 이어간다.
CMDB·SIEM·SBOM과 인프라를 포함한 전체 구현 범위와 이 로컬 소비자 연결의 결과를 구분한다.
