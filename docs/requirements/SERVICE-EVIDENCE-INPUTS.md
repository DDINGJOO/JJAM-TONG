# 선택한 빌드의 로그·SBOM 입력

[#153](https://github.com/DDINGJOO/JJAM-TONG/issues/153)은 기존 서비스 분석 화면에
로그 메타데이터와 SBOM 요약을 연결한다. API 또는 메서드 선택을 유지하면서 같은 빌드의
추가 근거를 확인하는 로컬 읽기 전용 경로다. [시나리오](../../specs/features/16-service-evidence-inputs.feature)와
실제 시험 결과는 구분한다.
검증한 입력·화면과 남은 요구는 [로컬 검증 결과](../experiments/SERVICE-EVIDENCE-INPUTS.md)에 정리했다.

## 선택 계약

소스·산출물·색인 검증을 통과한 기존 실행 연결을 기준으로 빌드를 선택한다. 추가 설정은
`current` 또는 `baseline`과 정확한 `runId`·`indexSha256`을 명시한다. 분석 실행이나 해시가
다르면 최신 입력으로 대체하지 않는다. 로그의 외부 수집 범위와 telemetry 설정 해시,
SBOM 문서 해시는 기존 Trace 설정에 없으므로 별도로 제공해야 한다.
로그의 tenant 선언은 선택한 실행 연결의 tenant와 같아야 한다. 로그 source는 별도로
명시하며 Trace source 식별자를 복사해 만들지 않는다. 다른 tenant의 결합은 이 경로에서 지원하지 않는다.

`--evidence-inputs-config`로 전달하는 JSON의 버전은 `jjamtong.service-evidence-inputs.v1`이다.
아래 값은 형식을 설명하는 합성 예시이며 실제 분석·문서·산출물 해시로 바꾸어야 한다.

```json
{
  "schema": "jjamtong.service-evidence-inputs.v1",
  "bindings": [{
    "version": "current",
    "ref": {"runId": "analysis-42", "indexSha256": "<실제 색인 SHA-256>"},
    "logs": {
      "input": "logs.json",
      "tenant": "local-team",
      "source": "explicit-log-export",
      "telemetryConfigSha256": "<로그 수집 설정 SHA-256>"
    },
    "sbom": {
      "input": "sbom.normalized.json",
      "documentSha256": "<원본 SBOM 문서 SHA-256>",
      "artifactSha256": "<선택한 빌드의 산출물 SHA-256>"
    }
  }]
}
```

로그 입력은 기존 [OTLP 로그 도구](../../jjamtong/tools/log_evidence/README.md)의 JSON export다.
SBOM 입력은 기존 [SBOM importer](../../jjamtong/tools/sbom_evidence/README.md)가 만든 정규화 결과다.
둘 중 필요한 입력만 제공할 수 있다. 파일 경로는 설정 파일 기준 상대 경로 또는 명시한
절대 경로다. 서버 시작 시 바이트를 읽어 고정하며, 이후 원본 파일 교체를 자동 반영하지 않는다.
새 분석 세대에서도 ref가 맞지 않는 입력을 성공으로 재사용하지 않는다.

이 설정은 로컬 운영자가 선언한 출처다. 조직 권한이나 수집 주체의 신원을 인증하지 않으며,
SBOM 소비자는 importer가 기록한 문서·산출물 일관성을 검사한다. 서명이나 생성 출처의 진위를
새로 증명하는 기능은 포함하지 않는다.

## 지속 발행 작업공간의 입력

`--workspace-pointer`의 v1은 위 `--evidence-inputs-config`를 서버 시작 시 한 번 읽은 바이트로
고정한다. v1에서 추가 입력을 포인터로 발행하려 하면 실패하며, 기존 기본 동작을 조용히 바꾸지 않는다.

v2 포인터(`jjamtong.service-workspace.v2`)는 `evidenceInputs`에 설정과 원시 입력의 경로·SHA-256을
함께 발행한다. 서버는 포인터를 읽을 때 이 바이트를 캡처해 source·baseline·runtime 설정과 하나의
후보 bundle로 검증한다. 포인터가 같은 경우에도 v2 입력은 매 조회에서 상한 안으로 다시 해시한다.
변경·삭제·해시 불일치 후보는 현재 세대를 부분적으로 바꾸지 않고, 마지막 수락 bundle과
`STALE`/`WORKSPACE_UPDATE_REJECTED`를 유지한다. 첫 후보가 유효하지 않으면 기동하지 않는다.

v2는 외부 `--evidence-inputs-config`와 함께 실행할 수 없다. 포인터가 입력 소유자를 하나로 정하기
때문이다. config가 참조한 입력의 상대 경로, dependency manifest, 예산과 generation 고정 규칙은
[서비스 작업공간 v2 발행 계약](SERVICE-WORKSPACE-PUBLICATION.md)을 따른다. 이 캡처는 런타임
binding의 외부 artifact·index·프로젝트 검증을 대체하지 않는다.

## 사람과 에이전트의 조회

`GET /api/service/evidence-inputs`에 `version`과 정확히 하나의 `endpoint_id` 또는 `method_id`를
전달한다. `match=route|handler`는 기존 실행 근거 선택 계약을 따른다. 선택적으로 `trace_id`를
전달하면 해당 API·메서드에서 관측한 Trace인지 검사한 뒤 로그 문맥을 좁힌다.
지속 교체 모드의 `workspace_generation`도 기존 조회와 같이 유지한다.

| 결과 | 소비자의 해석 |
| --- | --- |
| `NOT_CONFIGURED` | 해당 추가 입력을 설정하지 않았다. 0건 또는 완전 수집을 뜻하지 않는다. |
| `UNRESOLVED` | 선택·입력의 일관성을 확인하지 못했거나 일치하는 로그가 없다. 사유를 확인한다. |
| `PARTIAL` | 알려진 항목은 있지만 거부한 로그나 불완전한 SBOM 사실이 있다. |
| `MATCHED` | 지원하는 입력 계약과 정확한 선택이 일치했다. 전체 운영 환경의 완전성은 별도다. |

로그의 빌드 범위(`BUILD`)와 선택한 Trace 범위(`TRACE`)를 구분한다. 같은 빌드의 로그라는
사실만으로 선택한 API의 실행이나 원인을 확정하지 않는다. Trace ID 연결도 로그 발생 메서드나
인과관계의 증명은 아니다. SBOM은 Trace를 열어도 항상 빌드의 구성 목록(`BUILD`)이다.
패키지 포함과 실제 실행, 취약점 존재·영향은 별도 근거다.

사람 화면은 상태와 건수를 먼저 보여 주고 세부 목록·사유·식별자는 펼쳐 본다.
에이전트는 구조화한 상태·범위·사유·정확한 ref를 함께 읽는다. 로그 본문과 임의 속성은
제거하며 입력 경로와 원본 예외는 응답하지 않는다. 조회 실패 시 선택을 유지하고 재시도한다.
API·버전·실행 근거 모드가 바뀌면 이전 요청의 응답을 폐기한다.

## 다음 연결

[#166](https://github.com/DDINGJOO/JJAM-TONG/issues/166)은 같은 검증 경계 안에서 SBOM 전체 목록의
검색·페이지와 선택 구성요소의 직접 관계 조회를 추가한다.
[입력·응답·실패 계약](../contracts/SBOM-CONSUMER-QUERY.md)은 로그 페이지와 독립된 위치를 사용한다.

이 경로는 제한된 파일 입력을 기존 소비자에 연결한다. Collector 수신, 내구 저장소,
입력의 자동 발행·온보딩, 운영 인가, 수집량·조회 성능 검증은 별도 작업으로 이어간다.
네 신호의 저장·분석 구성은 [#101](https://github.com/DDINGJOO/JJAM-TONG/issues/101)의 비교 범위를
유지한다. CMDB·SIEM·SBOM을 포함한 플랫폼 전체 범위를 이 로컬 입력 기능으로 대체하지 않는다.
