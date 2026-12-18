# PM 첫 요구사항 검토: 네 신호 비교 계획

판정: 요구 범위는 PRD에 보존되어 있으며 제품 선택은 보류다. 아래는 #102의 첫 검토로서, 구현 또는 지속 PM 자동화를 주장하지 않는다.

추적: [요구사항 검토 #102](https://github.com/DDINGJOO/JJAM-TONG/issues/102) · [비교 계획 #101](https://github.com/DDINGJOO/JJAM-TONG/issues/101) · [네 신호 비교 계획](../OBSERVABILITY-ARCHITECTURE-REVIEW.md) · [PM 운영 계약](PM-REQUIREMENTS.md).

| 범위와 소비자 | PRD 대조 결과 | 처분 · 소유자 · 다음 판별 확인 |
| --- | --- | --- |
| 메트릭 | 요청량·오류율·지연, 자원·큐·DB 풀, 재시작·단위·histogram·카디널리티·보존과 exemplar 한계가 명세됐다. | 계약 작업 유지 · root가 아키텍트에 배정 · 후보별 필수/선택 필드와 라벨 상한을 같은 입력으로 확정한다. |
| 로그 | 구조화·검색·마스킹·권한·만료와 trace 문맥 부재 시 후보 연결을 구분한다. | 계약 작업 유지 · root/보안 · 민감 필드 허용표와 빈 검색·수집 실패의 독립 기대값을 고정한다. |
| 트레이스 | 부모·링크, 비동기·재시도, 부분·지연·중복, 샘플링과 버전 오연결 반례가 있다. | 제한 구현과 분리 · root/아키텍트 · #98·#99 결과를 네 신호 완료로 세지 않는 연결 규칙을 시험한다. |
| 프로파일 | CPU·할당·힙·wall-clock·락을 다른 종류로 보존하고, 정확 연결과 시간대 후보를 구분한다. | 지원표 계획 · root/아키텍트 · Java·환경·후보별 종류, 권한, 심볼 해석의 지원/미지원을 표로 검증한다. |
| 코드·버전 | 정적 후보와 실제 관계, 빌드·분석·계측·수집 정책의 별도 버전, 혼합 배포 반례가 있다. | 계약 작업 유지 · 개발자/독립 QA · 이전·새 빌드와 누락 심볼 입력에서 잘못된 확정 연결이 0건인지 판정한다. |
| 인프라·CMDB·SIEM | EKS/ECS/Kubernetes·온프레미스/AWS, 공유 자원·유효 시간·출처·현재 권한·지연 사건을 범위에 둔다. | 후속 BDD와 어댑터 계약 · root/보안/QA · Pod 교체·공유 RDS·소유권 변경·권한 회수에서 금지 정보 비노출을 확인한다. |
| 사람·에이전트 | 사람은 화면 조사, 에이전트는 구조화 근거를 조회한다. 각자의 인증 주체·현재 권한에 같은 정책을 적용하고 연결 종류·한계를 보존해야 한다. | 독립 QA 필수 · root/독립 QA · 여덟 시나리오를 화면 조작과 API 조회로 각각 실행한다. |

구체 공백은 PRD가 이미 후속으로 둔 실제 JSON 필드·호환 기간, 신호별 상관 계약, 환경 지원표, 수치 목표와 실험 예산이다. 현재 확인한 구성 요소의 구현과 전체 요구의 인수 검증은 별개다. A Elastic 중심, B 신호별 전문 backend, D ClickHouse 중심을 동일 질문으로 비교한다. C 연합 조회는 backend 선택과 별개인 보존·접근 방식의 축으로 비교한다. 비교 뒤 채택 제안은 ADR에 기록하며 제품 범위를 실질적으로 바꾸는 선택은 사용자 판단으로 남긴다.

첫 검토 후 root는 합의 여부와 구현·검증의 상태 어휘를 분리하고, 사람과 에이전트의 권한 집합이 동일하다는 오해를 수정했다. 이 문서는 해당 버전의 검토 근거이며 실제 제품 인수 시험 결과가 아니다.

다음 배정 전 결정: 비교 판단 기준의 가중치와 최초 검증 대상 환경·수치 예산은 아직 합의되지 않았다. PM은 선택지를 정리하고, root가 의미 있는 사용자 판단이 필요할 때만 상정한다.

## 첫 적용 장부 v1

아래는 위 일곱 범위를 실제 추적 레코드로 만든 것이다. 사용자 원문은 합의한 결과의 근거이며 제품·DB·프로토콜 선택의 승인이 아니다. `owner`는 이번 요구 추적의 단일 책임자인 PM 검토자다. root가 후속 구현자를 배정하며, 표의 협업 역할은 이 책임을 분산하지 않는다. `verification`은 각 전체 요구의 제품 인수 시험을 뜻한다. 구성 요소 시험을 참조한 경우에도 전체 요구를 통과로 올리지 않았다. 이 버전은 #102의 검토 댓글에 영속 보관한다.

```json
[
  {
    "stable_id": "REQ-OBS-001",
    "source": "사용자 원문: 메트릭 트레이싱 로그 프로파일링 등등 지표를 수집하느 거자나 사실 트레이싱만 하면되는게아니라; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "요청량·오류율·지연·자원 메트릭과 다른 근거를 함께 조사한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: 각 신호에 필요한 계약, S01·S02·S05·S06",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/101",
    "owner": "PM 검토자",
    "dependencies": [
      "#76 식별자·시간",
      "신호별 계약·지원표·사전 예산 후속 태스크"
    ],
    "acceptance": "단위·집계·카디널리티를 보존하고 미수집을 0으로 바꾸지 않는다. exemplar 부재는 메트릭 실패가 아니다.",
    "evidence": [
      "비교 PRD와 계획 검토만 존재하며 네 신호 제품 인수 시험은 실행하지 않았다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "S01·S02·S05·S06의 화면/API 인수 시험",
      "executed_at": null
    },
    "open_decisions": [
      "수치·라벨 상한·집계/보존 정책",
      "후보 제품·환경·실험 예산"
    ]
  },
  {
    "stable_id": "REQ-OBS-002",
    "source": "사용자 원문: 메트릭 트레이싱 로그 프로파일링 등등 지표를 수집하느 거자나 사실 트레이싱만 하면되는게아니라; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "로그 검색과 실제 문맥·부분 수집·보존·권한의 근거를 조회한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: 각 신호에 필요한 계약, S01·S05·S07",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/101",
    "owner": "PM 검토자",
    "dependencies": [
      "#76 식별자·시간",
      "보안 검토",
      "신호별 계약·지원표·사전 예산 후속 태스크"
    ],
    "acceptance": "문맥 없는 로그를 직접 trace로 확정하지 않고, 빈 검색·수집 실패·만료를 구분하며 금지 필드를 노출하지 않는다.",
    "evidence": [
      "PRD의 로그·권한·누락 시나리오. 실제 후보 수집·검색 검증은 아직 없다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "S01·S05·S07의 화면/API 인수 시험",
      "executed_at": null
    },
    "open_decisions": [
      "검색·필드 허용표·마스킹·보존·삭제",
      "후보 제품·권한 경로"
    ]
  },
  {
    "stable_id": "REQ-OBS-003",
    "source": "사용자 원문: 개별 Trace 기준: 그 요청에서 실제로 실행된 병렬 호출·비동기 연결·메서드 ㅇㅇㅇㅇ; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "특정 trace의 실제 부모·링크·병렬·비동기·재시도와 해당 버전 메서드 근거를 구분해 조회한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: S03·S04·S05·S06",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/101",
    "owner": "PM 검토자",
    "dependencies": [
      "#66 HTTP·이벤트 관계",
      "#98 제한 수집",
      "#99 조회·화면 연결"
    ],
    "acceptance": "링크를 parent로 바꾸거나 병렬 시간을 단순 합산하지 않는다. 버전 불일치·부분 수집과 미실행을 구분한다.",
    "evidence": [
      "#98의 제한된 수집·재전송 구성 요소 검증은 https://github.com/DDINGJOO/JJAM-TONG/issues/98#issuecomment-6887417426 참조. 전체 흐름 인수 통과는 아니다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "S03·S04·S05·S06의 종단 화면/API 인수 시험",
      "executed_at": null
    },
    "open_decisions": [
      "SDK·Exporter·지속 수집 경로",
      "샘플링·지연·권한·보존 정책"
    ]
  },
  {
    "stable_id": "REQ-OBS-004",
    "source": "사용자 원문: 메트릭 트레이싱 로그 프로파일링 등등 지표를 수집하느 거자나 사실 트레이싱만 하면되는게아니라; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "프로파일로 실행 자원 사용을 조사하고 코드·버전·trace와 연결 근거 및 한계를 확인한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: 프로파일 종류별 계약, S01·S02·S04",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/101",
    "owner": "PM 검토자",
    "dependencies": [
      "#76 식별자·시간",
      "Java·환경·프로파일 종류별 지원표"
    ],
    "acceptance": "CPU·할당·힙·wall-clock·락 지원을 각각 확인하며 직접 근거와 시간대 후보를 구분한다. CPU 표본 부재를 미실행 증명으로 쓰지 않는다.",
    "evidence": [
      "공식 문서 기반 조사와 PRD만 있다. Java 후보의 실제 수집·상관 인수 시험은 실행하지 않았다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "S01·S02·S04 및 종류별 지원 입력",
      "executed_at": null
    },
    "open_decisions": [
      "필수 프로파일 종류의 우선순위",
      "프로파일러·권한·심볼·샘플 주기·예산"
    ]
  },
  {
    "stable_id": "REQ-OBS-005",
    "source": "사용자 원문: 코드상 호출 가능 관계 + 실제 요청의 실행 흐름을 함께 보기; 분석 마다 코드의 버전 같은것도 같이 들어가야하지; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "가능한 정적 관계와 실제 실행을 구분하고 정확한 저장소·빌드·모듈·분석 버전으로 조회한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: 연결할 식별자와 연결의 강도, S04",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/101",
    "owner": "PM 검토자",
    "dependencies": [
      "#76 식별자·시간",
      "#94 정적 분석 한계",
      "#99 코드·trace 조회"
    ],
    "acceptance": "혼합 배포에서 일치한 artifact·analysis만 연결하고 최신 브랜치로 대체하지 않는다. 미해결·미수집·표시 접힘을 구분한다.",
    "evidence": [
      "#94 구성 요소 시험 https://github.com/DDINGJOO/JJAM-TONG/issues/94#issuecomment-6887417089. 전체 자동 온보딩·동적 호출·신호 결합 인수 통과는 아니다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "S04 혼합 빌드의 종단 인수 시험",
      "executed_at": null
    },
    "open_decisions": [
      "source explorer·method-index 명시적 변환/조회 계약",
      "지원 언어·생성 코드·동적 호출 범위"
    ]
  },
  {
    "stable_id": "REQ-OBS-006",
    "source": "사용자 원문: aws ( eks , ecs ) , k8s 지원; 카탈로그 기반으로 온프레미스 , aws 리소스로 매핑; CMDB·SIEM은 미래 범위 ㄴㄴ 전부다 할거야!; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "서비스·네트워크·인프라·자산·보안 사건을 유효 시간·출처·현재 권한과 함께 연결한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: S07·S08; 기존 인프라·카탈로그 BDD",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/101",
    "owner": "PM 검토자",
    "dependencies": [
      "#76 식별자·시간",
      "인프라·보안 검토",
      "카탈로그·CMDB·SIEM 공급원별 계약"
    ],
    "acceptance": "Pod 교체·공유 RDS·소유권 변경·지연 사건에서 당시 관계와 현재 권한을 구분하고 금지 ID·관계·존재 정보를 누출하지 않는다.",
    "evidence": [
      "AGENTS.md와 PRD의 구현 대상 및 시나리오. 이 문서는 실제 공급원 수집·지원 완료의 증거가 아니다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "S07·S08의 화면/API 인수 시험",
      "executed_at": null
    },
    "open_decisions": [
      "최초 환경·공급원·권한·갱신/보존 계약",
      "각 환경의 지원 수준과 적용 순서"
    ]
  },
  {
    "stable_id": "REQ-OBS-007",
    "source": "사용자 원문: 우리가 이제 이걸 사람도 보지만 에이전트도 볼거자나; 사용자 / 에이전트 두항목으로 지속적으로 계속 분석해서 이슈티켓을 발행해야해; 원문 발췌의 조율자 전사 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380",
    "decision_status": "ACCEPTED",
    "decision_source": "사용자 결과의 합의를 조율자가 전사한 고정 기록: https://github.com/DDINGJOO/JJAM-TONG/issues/102#issuecomment-6887545380; GitHub에서 사용자가 직접 제품 채택을 승인한 기록은 아니다.",
    "accepted_scope": "사람의 조사 화면과 에이전트의 구조화 근거 조회를 각각 사용 평가하고 발견을 이슈로 연결한다.",
    "spec_or_bdd": "docs/OBSERVABILITY-ARCHITECTURE-REVIEW.md: 조사 시나리오와 판정 계획; docs/engineering/AGENT-ORCHESTRATION.md",
    "ticket": "https://github.com/DDINGJOO/JJAM-TONG/issues/102",
    "owner": "PM 검토자",
    "dependencies": [
      "#89 두 소비자 SRE QA",
      "해당 기능의 구현·독립 평가자",
      "root의 후속 배정"
    ],
    "acceptance": "화면을 실제 조작하고 API도 별도 조회한다. 각 주체의 현재 권한에 같은 정책을 적용하며, 화면 접힘을 원본 삭제로 바꾸지 않는다.",
    "evidence": [
      "공통 운영 계약과 첫 요구 검토. 여덟 시나리오의 실제 화면/API 인수 시험은 실행하지 않았다."
    ],
    "verification": {
      "status": "NOT_RUN",
      "target_version": null,
      "test": "영향받는 S01~S08의 화면/API 독립 평가",
      "executed_at": null
    },
    "open_decisions": [
      "변경 영향별 평가 범위·조회 예산",
      "사용성·권한·부분 상태의 구체적 화면 판정"
    ]
  }
]
```

검증이 실행되면 `verification`에 정확한 대상 버전·실행 시각·시험 결과·독립 판정 근거를 채우고 이전 레코드와 연결한다. 지금의 `null`은 실행되지 않았다는 뜻이며 확인한 시각이나 버전을 발명하지 않는다. 실제 진행 상태는 각 티켓 링크에서 읽는다.
