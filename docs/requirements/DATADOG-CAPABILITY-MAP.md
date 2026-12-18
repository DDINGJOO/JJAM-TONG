# Datadog 역량 참조와 근거 중심 탐색 요구 매핑

상태: **요구사항 초안 / #188, 부모 [#101](https://github.com/DDINGJOO/JJAM-TONG/issues/101)**. 이 문서는 Datadog 채택, 기능 동등성, 현재 구현 또는 수락 시험 통과를 주장하지 않는다. 2026-11-26에 확인한 Datadog 공식 문서로 서비스 중심 탐색의 참고 형태를 정리하고, JJAM-TONG의 더 엄격한 근거·권한·시간 계약을 연결한다.

## 읽는 법과 공통 경계

- **제품 목표**: 아래 모든 영역은 구현 대상이다. 구현 순서와 지원 조합은 별도 비교·ADR·검증으로 정한다.
- **상세 행동 제안**: `서비스 → API → Trace → 소스/로그/프로파일/인프라/보안` 탐색에서 tenant, 권한, 시간 범위, 환경, build/analysis snapshot, 필터를 유지한다. 기계 조회용 구조화 근거와 사람이 읽는 요약·노이즈 필터는 분리한다.
- **현재 증거**: 기존 BDD와 한정된 로컬 실험뿐이다. 외부 제품 UI·요금제·권한·성능은 검증하지 않았다.
- `DIRECT`, `TIME_WINDOW_CANDIDATE`, `UNRESOLVED`를 구분하고 `NOT_COLLECTED`, `PARTIAL`, `STALE`, `AUTHORIZATION_RESTRICTED`를 빈 정상 결과로 바꾸지 않는다. 이름·태그·동시 발생만으로 동일성·원인·실행을 확정하지 않는다.

## 역량 매핑

| 영역 | 공식 참고와 탐색 패턴 | JJAM-TONG 상세 행동 제안 | 기존 BDD·공백 |
| --- | --- | --- | --- |
| 인프라·클라우드·Kubernetes·ECS·네트워크 | [Cloud Network Monitoring](https://docs.datadoghq.com/network_monitoring/cloud_network_monitoring/setup/)은 컨테이너·task·pod·cluster 등의 통신을 다루며 Agent/OS/eBPF 제약을 밝힌다. | 서비스에서 당시 deployment·pod/task·node·network edge로 이동한다. 관측 edge와 inferred edge, 수집기·권한·버전을 분리한다. | `BDD-INF-001~006`, `BDD-CAT-001~006`; 실패 연결, 공유 자원, 수집 범위·제약의 판별 fixture가 남아 있다. |
| APM·분산 Trace·서비스·API·코드 버전 | [Service Page](https://docs.datadoghq.com/tracing/services/service_page/)의 의존성·Trace·DB·Kubernetes 탐색과 [inferred service](https://docs.datadoghq.com/tracing/services/inferred_services/)의 추론 한계를 참고한다. | 서비스/API에서 정확한 buildId·artifact·analysisRunId가 일치하는 Trace만 실행 근거로 연결한다. source/API 후보와 직접 HTTP 관측을 구분한다. | `BDD-SRE-009~014`, `BDD-HIST-003~006`, `BDD-REL-003`; API·정적·실행의 통합 수락은 미실행이다. |
| 로그·메트릭·프로파일 | [Log Explorer](https://docs.datadoghq.com/logs/explorer/)와 [Log Side Panel](https://docs.datadoghq.com/logs/explorer/side_panel/)은 로그와 Trace의 보존·샘플링이 독립적일 수 있음을 설명한다. | 허용된 로그 메타데이터에서 Trace/서비스/자원으로 이동한다. signal별 freshness·sampling·retention·truncation과 profile 종류·심볼/빌드 일치, 직접 링크와 시간창 후보를 보인다. | `BDD-INPUT-001~009`, `BDD-SRE-001~008`, `BDD-HIST-007~009`; 지속 수집·프로파일 backend·보존 정책은 미입증이다. |
| DB 모니터링 | Service Page의 [DB/Queries](https://docs.datadoghq.com/tracing/services/service_page/) 탐색을 참고한다. | DB resource와 query 표본을 Trace·배포·시간에 연결하되 SQL 본문·바인드값은 권한·마스킹 아래 둔다. | `BDD-INF-*`, `BDD-CAT-*`, `BDD-INPUT-006`; 공유 DB·표본·민감정보의 세부 BDD가 필요하다. |
| RUM·Session Replay·Synthetics | [RUM](https://docs.datadoghq.com/real_user_monitoring/), [Session Replay](https://docs.datadoghq.com/session_replay/), [Synthetics](https://docs.datadoghq.com/synthetics/platform/)의 교차 탐색과 privacy·표본 경계를 참고한다. | user session/replay/synthetic run은 `sourceKind`와 동의·마스킹·보존을 표시한다. 직접 상관 근거가 없으면 backend Trace를 만들지 않는다. | 신규 상세 BDD가 필요하다. `BDD-SRE-*`·`BDD-SEC-*`의 권한·부분 결과 원칙을 적용한다. |
| 대시보드·노트북·알림·SLO·사건 대응 | [Notebooks](https://docs.datadoghq.com/notebooks/)와 [SLO](https://docs.datadoghq.com/service_level_objectives/)는 조사 기록, 계산 방식·기간, error budget을 구분한다. | overview에서 고른 시간·서비스·환경 필터를 drill-down에 보존한다. 상태 요약은 monitor/SLO/incident 원본·모집단·보정·조회 시각으로 이동시킨다. | `BDD-SRE-005~008`; signal 지연·집계·결측 및 SLO 보정의 수락 조건이 남아 있다. |
| 보안·SIEM·cloud/workload/app security | [Cloud SIEM](https://docs.datadoghq.com/security/cloud_siem/), [Cloud Security](https://docs.datadoghq.com/getting_started/security/cloud_security_management/), [Workload Protection](https://docs.datadoghq.com/security/workload_protection/)은 조사 신호와 enforcement를 구분한다. | 서비스·배포·자산에서 time-bounded signal/finding·rule version·원본·redaction으로 이동한다. 읽기 조회는 차단·격리·배포 변경 권한을 부여하지 않는다. | `BDD-SEC-001~003`, `BDD-CMDB-*`; late arrival의 eventTime/ingestedAt/knownAt 및 rule-version 반례가 남아 있다. |
| CI·오류·정적 보안 분석 | [Code Security](https://docs.datadoghq.com/security/code_security/)와 [CI Visibility](https://docs.datadoghq.com/getting_started/ci_visibility/)는 SAST/SCA/IAST/secret/IaC 및 pipeline/job/step을 분리한다. | repository/commit → CI run·artifact → analysis run/static finding → deployment/service/Trace는 명시된 evidence edge로만 이동한다. | `BDD-REL-*`, `BDD-VER-*`, `BDD-HIST-001~006`; CI run·artifact digest·analyzer/config/schema envelope의 통합 계약이 남아 있다. |
| 공급망·SBOM | [SCA](https://docs.datadoghq.com/security/code_security/software_composition_analysis/)는 정적 manifest/lockfile과 런타임 loaded library를 구분한다. | component 포함, 런타임 load, 정적 후보, 호출, 취약점 영향·악용 가능성을 별도 상태로 반환한다. | `BDD-SBOM-001~006`; 런타임 load도 호출·도달성 증명이 아니라는 반례를 유지한다. |
| CMDB·카탈로그 | Service Page의 catalog 진입 형태를 참고하되 카탈로그 객체를 관측 사실로 취급하지 않는다. | 논리 service·environment deployment·실물 resource의 식별 공간과 source·유효 시간·충돌을 보존한다. | `BDD-CAT-001~006`, `BDD-MDL-001~013`; 실제 CMDB 공급원 연동은 미입증이다. |

## 공통 근거 행과 화면 수락 기준

최소 응답은 `tenantId`, 대상·환경·deployment/resource 식별자, repository/commit, buildId·artifactDigest, analysisRunId·indexSha256, `sourceKind`, 원본·schema/collector 버전, event/observed/collected/ingested/known/queried 시간, link strength·reason, coverage·sampling/retention·truncation, authorization/redaction 결정을 보존한다. 정확한 wire format은 미결이다.

1. 선택한 서비스·API·기간·tenant·권한·환경·build/analysis snapshot·필터는 Trace와 소스/로그/프로파일/인프라/보안으로 이동한 뒤에도 유지한다. 비동기 응답은 새 선택을 덮지 않는다.
2. 각 패널은 원본·시간·버전·연결 강도와 `observed | inferred | static | synthetic | manual`의 sourceKind를 보인다. 사람용 요약·노이즈 필터는 구조화된 원본 근거와 별도다.
3. 권한 부족, 미수집, 부분 수집, 샘플링/보존 만료, 지원하지 않는 collector는 성공·무사건·미실행으로 표시하지 않는다.
4. 화면 QA는 정상·빈 결과·오류·부분 수집·불일치·권한 회수·공유 DB·inferred dependency·trace missing·RUM privacy·late security arrival를 실제 사람 탐색과 기계 조회에서 각각 판정한다.

## 저장소 경계와 남은 결정

코드·분석 원장은 현재 PostgreSQL 로컬 구현이며, ClickHouse와 Elasticsearch는 신호 backend 후보 비교다. 표준 채택·migration·benchmark는 이 문서의 결론이 아니다. 신호 backend는 signal별 원본 책임·재구축·retention 뒤의 `partial`/`unavailable`과 현재 권한을 공통 계약으로 드러내야 한다.

남은 검증은 collector/SDK/Agent·OS·Kubernetes·언어별 지원표, 네 신호 ingest→조회→UI/agent 시나리오, tenant·권한 회수·backend 재시작·late arrival·retention의 오연결 반례, 지속 부하·비용·라이선스 비교다. Datadog 기능 가용성도 site/plan/preview와 Agent·SDK·OS 버전에 따라 달라질 수 있다. [보존 기간](https://docs.datadoghq.com/data_security/data_retention_periods/)이 신호별로 다르므로 과거 교차 링크의 재현을 가정하지 않는다.

## 출처와 중단 조건

공식 Datadog 문서만 참조했으며 로그인 UI 조작, 요금제·권한·성능 검증, Datadog 도입·의존성 추가·운영 권한 확대는 수행하지 않았다. 이 초안은 #188의 요구사항 매핑으로 멈춘다. 각 상세 행동은 BDD·fixture·독립 검증 근거가 생길 때에만 구현 또는 지원 완료로 주장할 수 있다.
