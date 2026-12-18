# 선택한 빌드의 SBOM 목록과 직접 관계 조회

[#166](https://github.com/DDINGJOO/JJAM-TONG/issues/166)은 기존 로컬 서비스 분석 화면의
`GET /api/service/evidence-inputs`를 확장한다. 설정한 문서·산출물 해시와 소스·실행 색인의
정확한 연결을 먼저 확인하며, 다른 빌드의 문서로 대체하지 않는다.
[입력 설정](../requirements/SERVICE-EVIDENCE-INPUTS.md)은 그대로 사용한다.
이 경로는 loopback 읽기 전용 도구다. 운영 인증·인가, 자동 SBOM 생성·수집을 제공하지 않는다.

## 요청과 범위

API 또는 메서드, `current`/`baseline`, 실행 근거 모드와 선택 Trace는 기존 계약을 따른다.
발행 workspace에서는 기존 `workspace_generation`도 고정한다. 로그의 `limit`/`offset`과
아래 SBOM 페이지는 서로 독립적이다. Trace를 선택해도 SBOM의 범위는 항상 `BUILD`다.

| 입력 | 기본값과 상한 | 의미 |
| --- | --- | --- |
| `sbom_q` | 빈 문자열; 공통 query 문자열 상한 1,500자 | ID·이름·버전·투영된 purl의 대소문자를 구분하지 않는 부분 문자열 검색 |
| `sbom_offset` | 0; 0~100,000 | 검색 후 목록의 시작 위치 |
| `sbom_limit` | 20; 1~100 | 한 번에 반환할 구성요소 수 |
| `sbom_component_id` | 생략 | 원본에서 정규화한 ID의 정확한 일치; 이름으로 대체하지 않음 |
| `sbom_relationship_offset` | 0; 0~100,000 | 선택 ID에 직접 닿는 관계의 시작 위치 |
| `sbom_relationship_limit` | 20; 1~100 | 한 번에 반환할 직접 관계 수 |

잘못된 query 형식·상한은 HTTP 400이다. 구성요소 ID도 공통 문자열 상한을 적용한다.
offset은 입력 상한이고, 문서 전체의 수집 상한은 importer의 50,000개 구성요소·관계 합계다.
SBOM 전용 query는 소스 선택·Trace 조회의 별도 입력 계약으로 전달하지 않는다.

## 응답을 읽는 방법

- `componentCount`와 `relationshipCount`는 검증한 문서 전체의 정규화된 레코드 수다.
- `components`는 현재 구성요소 페이지다. `componentPage`의 `total`, `filterCount`,
  `offset`, `limit`, `hasMore`로 전체 수와 검색 결과 수, 다음 페이지를 구분한다.
- `detail`은 생략한 선택에서는 `null`이다. 정확한 ID가 없거나 중복되면 그 상세만
  `UNRESOLVED`이며 `SBOM_COMPONENT_ID_UNKNOWN` 또는 `SBOM_COMPONENT_ID_AMBIGUOUS`를 남긴다.
  중복 ID에서 특정 구성요소를 임의로 고르지 않는다.
- `relationships`는 유일하게 선택한 구성요소에 들어오거나 나가는 **명시된 직접 관계**다.
  `relationshipPage`는 해당 관계의 `total`, `offset`, `limit`, `hasMore`다. 원래의
  `from`, `to`, `relationship`, `state`를 보존하며 전이 관계를 계산하지 않는다.

구성요소는 ID·이름·버전·식별 상태와 허용한 purl 문자열만 투영한다. 현재 purl은
CycloneDX가 정규화한 `identifiers.purl`에서 읽는다. SPDX의 `externalRefs`에서 purl을
추출하는 기능은 이번 구현에 없으며, purl 필드가 없다고 패키지 식별자가 없다고 판단하면 안 된다.
원본 identifiers 맵·임의 속성·입력 파일 경로는 반환하지 않는다. 문자열이 아닌 purl은
`UNRESOLVED / EVIDENCE_INPUT_MALFORMED`로 처리한다.

## 빈 결과와 실패

`MATCHED`는 입력과 선택의 일치를 뜻하며 전체 공급망의 완전성이나 진위를 보증하지 않는다.
`PARTIAL`은 그대로 보존한다. 끊긴 참조와 모호한 관계도 원래 상태를 유지한다.
미설정은 `NOT_CONFIGURED`, 문서·산출물·색인 불일치나 읽을 수 없는 입력은 `UNRESOLVED`다.
검색 결과 0개는 문서 전체 구성요소 0개와 다르다.

화면의 로그·구성요소·직접 관계 추가 조회는 각각의 위치를 유지한다. 재시도는 실패한 선택과
검색·구성요소·페이지를 유지한다. API·버전·실행 모드·Trace·workspace가 달라지면 이전 응답은
폐기한다. 빌드 연결을 더 이상 확인할 수 없으면 이전의 성공 목록을 그대로 표시하지 않는다.
패키지 포함, 메서드 실행, 취약점, 도달 가능성, 신뢰할 수 있는 생성 출처는 각각 다른 근거다.
