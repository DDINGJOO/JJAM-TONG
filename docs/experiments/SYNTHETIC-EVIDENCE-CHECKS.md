# 배포 전후에 어떤 근거를 연결할 수 있는가

배포 직후 요청이 느려졌다. 이 요청을 처리한 빌드는 무엇이고, 어떤 관계 지도를 봐야 하는가? 지연 원인을 배포로 좁힐 수 있는가? 버전 식별, 관계 갱신, 근거 조회, 자원 연결의 네 영역에서 이런 질문을 합성 자료로 검토했다. 네 영역의 결과를 하나의 사건으로 해석하지 않는다.

같은 영역에서 앞선 시험을 재사용한 경우가 있다. #8은 #7의 비교 함수를, #12는 #11의 빌드 자료를, #15는 #14의 조회 조건을 사용한다.

## 질문별 판정과 재현 자료

| 질문과 이슈 | 확인한 결과 | 합성 입력과 검증 코드 |
| --- | --- | --- |
| [#7](https://github.com/DDINGJOO/JJAM-TONG/issues/7) 버전 표기가 같으면 같은 빌드인가? | 같은 커밋에서도 빌드가 다를 수 있다. 재분석한 결과에는 각각의 분석기·설정과 출처가 남는다. | [버전과 출처](../../specs/examples/version-identity-v1.json) · [시험](../../tests/test_version_identity_contract.py) |
| [#8](https://github.com/DDINGJOO/JJAM-TONG/issues/8) 이전 버전의 지도를 찾지 못하면 어떻게 표시하는가? | 비교할 정보가 부족하면 `unknown`, 해당 시점의 기록이 없다고 확인하면 `no-snapshot`으로 구분했다. 두 경우 모두 임의로 최신 지도를 연결하지 않았다. | [버전 반례](../../specs/examples/version-identity-counterexamples-v1.json) · [시험](../../tests/test_version_identity_counterexamples.py) |
| [#11](https://github.com/DDINGJOO/JJAM-TONG/issues/11) 분석이 늦게 끝나면 관계 지도가 바뀌는가? | 새 빌드 B의 지도를 반영한 뒤에 끝난 이전 빌드 A의 분석은 이력에만 남겼다. 분석에 실패하거나 일부만 수집하면 마지막으로 확인한 지도를 유지했다. | [갱신과 실패](../../specs/examples/graph-refresh-v1.json) · [시험](../../tests/test_graph_refresh_contract.py) |
| [#12](https://github.com/DDINGJOO/JJAM-TONG/issues/12) 배포를 A로 되돌리면 최신 지도도 A로 바뀌는가? | 합성 시각 250초에 배포를 A로 되돌렸다. 원본의 최신 지도는 B로 유지했고, 같은 리비전으로 만든 별도 산출물 C에는 B를 연결하지 않았다. | [배포 되돌리기](../../specs/examples/graph-rollback-v1.json) · [시험](../../tests/test_graph_rollback_contract.py) |
| [#14](https://github.com/DDINGJOO/JJAM-TONG/issues/14) 배포가 지연의 원인인가? | 두 요청의 지연 시간은 140밀리초 차이가 났다. 이 차이와 배포 시각만으로 원인을 확정할 수 없었다. | [조회 근거](../../specs/examples/agent-evidence-v1.json) · [시험](../../tests/test_agent_evidence_contract.py) |
| [#15](https://github.com/DDINGJOO/JJAM-TONG/issues/15) 빈 응답은 무엇을 뜻하는가? | 조회를 마쳤지만 일치하는 결과가 없는 경우를 수집 공백, 조회 실패, 접근 거절과 구분했다. 같은 배포에 대해 두 출처가 서로 다른 빌드를 가리키면 충돌로 기록했다. | [조회 반례](../../specs/examples/agent-evidence-counterexamples-v1.json) · [시험](../../tests/test_agent_evidence_counterexamples.py) |
| [#31](https://github.com/DDINGJOO/JJAM-TONG/issues/31) 두 서비스가 같은 데이터베이스를 쓰면 어떻게 보이는가? | 두 서비스가 하나의 자원을 공유한다는 기록을 유지했다. 이름이 같은 후보는 따로 두고, 자원 조회 권한이 없으면 과거 기록에도 제한을 적용했다. | [시점별 자원 연결](../../specs/examples/catalog-mapping-v1.json) · [시험](../../tests/test_catalog_mapping_contract.py) |

관련 행동 명세는 [버전 식별](../../specs/features/02-version-identity.feature), [관계 갱신](../../specs/features/03-graph-refresh.feature), [근거 조회](../../specs/features/04-agent-evidence.feature), [카탈로그 매핑](../../specs/features/09-catalog-mapping.feature)에서 확인할 수 있다.

## 재현 방법과 한계

2026년 12월 14일, JJAM-TONG의 기준 커밋 `6267e242094de15f897a49d6da72312447565e81`에 위 예제와 시험을 추가한 작업 폴더에서 Python 3.9.6으로 확인했다. 저장소 루트에서 다음 명령을 실행한다.

```sh
python3 -B -m unittest \
  tests.test_version_identity_contract tests.test_version_identity_counterexamples \
  tests.test_graph_refresh_contract tests.test_graph_rollback_contract \
  tests.test_agent_evidence_contract tests.test_agent_evidence_counterexamples \
  tests.test_catalog_mapping_contract
```

버전 식별 7건, 관계 갱신 8건, 근거 조회 11건, 카탈로그 매핑 7건으로 총 33건이 통과했다. 시험 메서드를 기준으로 집계했다. 한 메서드에서 여러 입력을 대조하기도 한다.

각 시험은 정해진 입력으로 판정 규칙을 확인한다. 실제 배포의 동시성, 공급원 장애 복구 시간, 운영 환경의 접근 권한 집행과 화면 응답은 측정하지 않았다.

## 후속 검증에서 확인한 경계

- [#32의 게시판 자원 매핑 반례](../../specs/examples/catalog-mapping-counterexamples-v1.md)에서는 공급원 연결이 끊긴 뒤에도 마지막으로 확인한 자원 정보를 유지했다. 자원, 배포와의 관계, 보안 이벤트마다 조회 권한을 따로 적용했다.
- [#5의 호출 관계 검증](../../specs/examples/relationship-fixtures-v1.md)에서는 코드상 가능한 호출과 합성 실행 기록을 나눠 대조했다. 재귀 호출의 깊이와 비동기 연결을 바꾸거나 분석기 정보를 빼면 차이를 검출했다.
- [#11의 페이지 누락과 복구 시험](../../experiments/reconciliation_lab/PAGED-RECOVERY.md)에서는 원본 조회가 네 번 실패하는 동안 마지막 성공 시각과 파일 목록을 유지했다. 복구 후 저장소에서 직전 오류가 지워졌다. 실패한 시점은 시험에서 별도로 기록했고, 관측하지 못한 중간 버전의 파일은 복원할 수 없었다.

위 33건에 #32의 반례 8건, #5의 호출 관계 6건, [과거 시점 재생](../../tests/test_historical_replay_contract.py) 7건과 [자산 이력 반례](../../tests/test_cmdb_counterexamples.py) 5건을 더한 회귀 시험 59건이 통과했다. 원본 조회 실험은 별도로 실행했다.

```sh
python3 -B -m unittest \
  tests.test_version_identity_contract tests.test_version_identity_counterexamples \
  tests.test_graph_refresh_contract tests.test_graph_rollback_contract \
  tests.test_agent_evidence_contract tests.test_agent_evidence_counterexamples \
  tests.test_catalog_mapping_contract tests.test_catalog_mapping_counterexamples \
  tests.test_relationship_fixtures tests.test_historical_replay_contract tests.test_cmdb_counterexamples
```

## 다중 환경과 조회 범위

이전 검증에서 다루지 못한 네 가지 조건을 추가했다. #14와 #15에서는 같은 합성 조회 자료를 사용해 공급원 변환과 페이지별 접근 제한을 각각 확인했다.

| 질문 | 확인한 결과 |
| --- | --- |
| [#7 같은 빌드를 여러 번 분석하면 어떤 결과를 연결하는가?](../../specs/examples/version-identity-candidates.md) | 요청에서 지정한 분석 조건에 맞는 기록이 하나일 때만 연결했다. 같은 실행 번호에 서로 다른 기록이 있으면 충돌을 표시했다. |
| [#14 공급원이 바뀌어도 같은 근거를 읽을 수 있는가?](../../specs/examples/agent-evidence-conversion.md) | 중첩 구조와 시간 표기가 다른 두 입력에서 출처와 원본 참조를 대조했다. 권한을 해석할 수 없거나 변환에 실패하면 앞서 읽은 기록도 반환하지 않았다. |
| [#15 다음 페이지를 읽을 때 권한이 줄면 어떻게 되는가?](../../specs/examples/agent-evidence-pagination.md) | 먼저 읽은 기록에도 줄어든 권한을 적용했다. 조회 횟수까지 모두 소진한 경우 두 제한을 함께 표시했다. |
| [#12 한 환경의 배포만 되돌리면 다른 환경도 영향을 받는가?](../../specs/examples/graph-environment.md) | 서쪽 환경만 이전 빌드로 되돌렸을 때 동쪽 환경의 관계 지도는 유지됐다. 코드 버전이 같아도 산출물이 다르면 연결을 보류했다. |

저장소 루트에서 다음 네 모듈의 시험 16건을 실행했다. 앞서 실행한 59건을 함께 재검증해 75건이 통과했다. 실제 공급원과의 연동이나 운영 배포를 재현한 결과로 해석할 수는 없다.

```sh
python3 -B -m unittest tests.test_version_identity_candidates tests.test_agent_evidence_conversion \
  tests.test_agent_evidence_pagination tests.test_graph_environment_contract
```

## 로컬 데이터베이스와 조율자 재시작 검증

아래 실험은 앞선 시험 건수에 포함하지 않았다. 각 링크에 실행 명령과 판정 조건을 정리했다.

- [#15 조직별 조회](../../experiments/tenant_reads/README.md)에서 두 조직에 같은 분석 실행을 저장하고 분석본·메서드·호출 행을 대조했다. [조회 서버 시험](../../experiments/workspace_checks/README.md)에서는 조직마다 다른 계정으로 접속해 허용된 결과와 권한 회수 후의 거절을 확인했다.
- [#81 같은 빌드의 분석 실행 구분](../../experiments/analysis_concurrency/README.md)에서 실행마다 다른 메서드 목록과 진단 위치를 대조했다. 같은 빌드라도 다른 실행의 해시를 지정하면 조회를 거절했다.
- [#145 조율자 중단 후 결과 복구](../../experiments/restart_ledger/README.md)에서 판정을 확정하기 전에 중단되면 같은 출력이 남아 있어도 다시 실행했다. 확정한 성공 기록은 출력이 그대로일 때 재사용했다. 세 번 연속 중단되면 그 결과가 필요한 작업은 시작하지 않았고 독립 작업의 성공 기록은 보존했다.
