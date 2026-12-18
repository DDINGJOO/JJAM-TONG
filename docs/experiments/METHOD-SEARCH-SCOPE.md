# 메서드 검색의 빈 결과와 부분 수집

플랫폼 개발자와 SRE(사이트 신뢰성 엔지니어)는 검색 목록이 비었을 때 표시 필터로 숨긴 선언이 있는지, 수집한 선언 중 일치하는 항목이 없는지 확인해야 한다. 수집에 실패한 파일이 있다면 해당 파일의 선언은 확인할 수 없다. [상위 이슈 #90](https://github.com/DDINGJOO/JJAM-TONG/issues/90)과 [회귀 검증 #223](https://github.com/DDINGJOO/JJAM-TONG/issues/223)은 [BDD-AGT-002의 근거 부족 시나리오](../../specs/features/04-agent-evidence.feature)를 로컬 소스 조회에 적용한다.

## 회귀 시나리오

JDK 21.0.11과 JavaParser 3.28.2를 사용해 기존 분석기로 합성 Java 소스를 수집했다. 테스트는 수집 결과에서 조회에 필요한 필드를 남기고 메서드 식별자를 읽기 쉬운 값으로 바꾼 `jjamtong.service-source.v1` 스냅샷 두 개를 사용한다. 각 스냅샷에서는 같은 `SourceWorkspace` 인스턴스로 검색과 요약을 조회한다.

| `SourceWorkspace.methods` 입력과 조회 | `total` | `hiddenCount` | `items` |
| --- | ---: | ---: | --- |
| 루트 모듈에서 공개 메서드 `publishLabel` 검색 | 1 | 0 | `publishLabel` |
| `validateLabel` 검색 후 `private` 표시 끄기 | 0 | 1 | 빈 목록 |
| 같은 검색에서 `private` 표시 켜기 | 1 | 0 | `validateLabel` |
| 고립된 `previewLabel`을 기본 보기에서 검색 | 0 | 1 | 빈 목록 |
| `previewLabel`을 전체 보기에서 검색 | 1 | 0 | `previewLabel` |
| 루트 모듈에서 `retireLabel` 검색 | 0 | 0 | 빈 목록 |
| 두 모듈에서 `validateParcel` 검색 후 `private` 표시 끄기 | 1 | 1 | `shared/audit`의 공개 선언 |
| 같은 검색을 `shared/audit`로 한정 | 1 | 0 | `shared/audit`의 공개 선언 |
| 같은 검색을 `services/dispatch`로 한정 | 0 | 1 | 빈 목록 |
| `services/dispatch`에서 `private` 표시 켜기 | 1 | 0 | `services/dispatch`의 비공개 선언 |
| `services/dispatch`에서 `recoverMissingParcel` 검색 | 0 | 0 | 빈 목록 |

`total`은 검색과 표시 필터를 통과한 선언 수다. `hiddenCount`는 검색어와 모듈 조건이 일치하지만 표시 필터에 가려진 선언 수다. Java의 `private`은 선언의 접근 제한을 나타내며 여기서는 목록 표시 조건으로 사용한다.

## 같은 스냅샷의 수집 범위 확인

첫 검색 전과 각 검색 직후에 `summary({})`를 조회한다. 응답의 소스 해시 `service.sourceSha256`, 수집 범위 `service.scope`, 모듈 정보와 파일 진단을 입력 스냅샷과 대조한다. 루트 입력에서는 파일 1개를 파싱했다. 중첩 입력에서는 파일 3개 중 2개를 파싱했고 `fileDiagnosticCount`는 1이다. `fileDiagnostics`에는 `PARSE_FAILURE`, 모듈 `services/dispatch`, 상대 경로 `services/dispatch/src/main/java/routing/UnparsedParcel.java`가 남는다. `recoverMissingParcel`을 검색하면 수집된 선언 중 일치 항목이 없다. 요약은 파싱에 실패한 파일의 선언을 확인할 수 없다는 한계를 알려 준다.

## 재현과 검증 범위

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_method_search_scope -v
```

[회귀 테스트](../../tests/test_method_search_scope.py)는 Python 표준 라이브러리로 `SourceWorkspace.methods`와 `SourceWorkspace.summary`의 구조화된 응답을 확인한다. 재현 명령은 고정 스냅샷을 읽으므로 Java 재수집이나 외부 서비스 연결이 필요 없다. 브라우저에서 빈 결과와 파일 진단을 찾아가는 흐름은 미평가 상태다. 검색 응답에서 수집 한계를 직접 전달하는 개선은 상위 이슈 #90에서 다룬다. [서비스 소스 탐색 문서](../../jjamtong/tools/service_analysis/README.md)와 [실험 위키](../wiki/Research-and-Experiments.md)에서 관련 범위를 확인할 수 있다.
