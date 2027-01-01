# 서비스·저장소 카탈로그의 로컬 읽기 계약

이 계약은 [#161](https://github.com/DDINGJOO/JJAM-TONG/issues/161)의 로컬 조회와 [#337](https://github.com/DDINGJOO/JJAM-TONG/issues/337)의 승인된 Maven 서비스 한 건 등록에 적용한다. 전체 [서비스 이력 조회 계약](SERVICE-HISTORY-QUERY.md)과 조직 인증·인가는 별도 범위다. 현재 서비스 분석 웹 화면은 한 작업공간의 `current`/`baseline`을 조회한다.

## 고정한 입력과 실제 지원 범위

`CatalogSnapshot(payload, snapshot_id, digest_sha256, tenant_id)`는 호출자가 먼저 확보한 불변 `bytes`만 받는다. SHA-256은 그 바이트 전체와 일치해야 하고, JSON의 `snapshotId`·`tenantId`는 호출자가 고정한 두 값과 같아야 한다. 파일·네트워크·Git·빌드 도구를 이 reader 안에서 탐색하지 않는다. 같은 표시명, 비슷한 경로 또는 최신 브랜치는 조인 키가 아니다.

스냅샷은 하나의 선언된 테넌트 범위에 속한다. 테넌트 일치 검사는 로컬 입력 범위 검증이며 사용자의 신원을 인증하거나 그 범위에 권한을 부여하지 않는다. 실제 수집·인가 계층이 준비되기 전에는 이를 운영용 조회 API로 노출하지 않는다.

입력 형식은 `jjamtong.service-repository-catalog.v1`이다. 최상위 키는 `schema`, `snapshotId`, `tenantId`, `status`, `provenance`, `services`, `repositories`, `links`이며 다른 키는 거부한다. 내용 전체의 해시는 외부 인자로 고정한다. 자기 자신을 포함하는 해시를 JSON 안에 넣지 않는다.

| 레코드 | 필수 업무 필드 | 공통 근거 |
| --- | --- | --- |
| 서비스 | `serviceId`, `displayName` | `status`, `provenance` |
| 저장소 | `repositoryId`, `displayName`, `sourceKind`, `sourceScope`, `sourceRef` | `status`, `provenance` |
| 연결 | `serviceRepositoryLinkId`, `serviceId`, `repositoryId`, `displayName`, `role`, `pathScope`, `trust` | `status`, `provenance` |

저장소 원본 참조 `sourceRef`는 자격 증명이 없는 불투명 ID다. 원본 URL을 이 필드에 넣거나 그 문자열에서 저장소를 추정하지 않는다. `sourceKind`·`sourceScope`는 생산자가 선언한 원본 종류와 범위이며, 실제 커넥터 검증을 뜻하지 않는다. 수집 전 비밀·개인정보를 제거하는 책임도 생산자에게 있다.

한 저장소에 여러 서비스가 연결되거나 한 서비스가 여러 저장소를 참조할 수 있다. 연결의 `trust`는 `DECLARED`, `VERIFIED`, `UNKNOWN`, `CONFLICTING` 중 선언한 값을 그대로 유지한다. `AVAILABLE`은 조회 가능한 근거라는 뜻이며, `DECLARED` 연결을 검증된 사실로 승격하지 않는다. 중복 ID와 스냅샷 안에 없는 서비스·저장소를 가리키는 연결은 거부한다.

`pathScope`는 저장소 루트 `.` 또는 정규 상대 경로이며, 마지막 절에만 `**`를 붙일 수 있다. 예를 들어 `applications/payments/src/**`는 지원한다. 절대 경로·역슬래시·빈 절·중간 `.`/`..`·제어 문자·나머지 와일드카드는 거부한다. 이는 선언된 경로 범위의 문법 검사이며 실제 파일 탐색이나 글로브 실행이 아니다. 모듈 이동은 같은 ID의 새 스냅샷에 새 경로를 명시하며 과거 스냅샷을 바꾸지 않는다.

## 출처·시각과 미상 값

모든 레코드와 스냅샷의 `status`는 정확히 `{state, reasons}`다. 입력 상태는 `AVAILABLE`, `NOT_COLLECTED`, `MISSING`, `PARTIAL`, `STALE`, `UNRESOLVED`, `AUTHORIZATION_RESTRICTED`이며 정상 외 상태에는 이유 코드가 필요하다. 출력 상한 때문에 생기는 `TRUNCATED`는 조회 결과 상태다.

`provenance`는 `origin`, `observedAt`, `recordedAt`, `effectiveFrom`, `effectiveTo`, `knownAt`, `version`, `reasons`를 가진다. `origin`은 선언된 근거 출처, `knownAt`은 그 근거를 알게 된 시각이다. 시각은 UTC의 `YYYY-MM-DDTHH:MM:SS[.소수초]Z` 형식이며 존재하는 날짜여야 한다. 유효 시작·종료가 모두 있으면 시작이 종료보다 늦을 수 없다. 시각을 이용해 최신값·수집 완전성 또는 권한을 추정하지 않는다.

모르는 시각은 `null`이며 해당 이유를 보존한다. `observedAt`, `recordedAt`, `knownAt`에는 각각 `OBSERVED_AT_UNKNOWN`, `RECORDED_AT_UNKNOWN`, `KNOWN_AT_UNKNOWN`을 쓴다. 유효 시작 미상에는 `EFFECTIVE_FROM_UNKNOWN` 또는 `EFFECTIVE_INTERVAL_UNKNOWN`, 종료에는 `EFFECTIVE_TO_OPEN`, `EFFECTIVE_TO_UNKNOWN` 또는 `EFFECTIVE_INTERVAL_UNKNOWN`이 필요하다. 관측·기록 시각 둘 다 모르는 경우도 두 이유를 명시하면 허용한다. 날짜를 만들어 채우지 않는다.

`version`은 비어 있지 않은 선언 버전 객체다. 버전 값이 `null`이면 `VERSION_UNKNOWN`을 보존한다. 버전 선언·파일 해시는 수집자 서명이나 조직 인증의 증거가 아니다.

## 두 조회와 상태 해석

`ServiceRepositoryReader(snapshot).services(limit=25)`는 서비스 목록을, `repositories_for_service(service_id, limit=25)`는 정확한 서비스 ID의 명시 연결을 읽는다. 표시명으로 검색하거나 모듈 위치에서 대응 서비스를 추정하지 않는다. 결과는 안정 ID로 정렬한다.

일반 응답은 `snapshot`, `selection`, `items`, `status`, `sourceStatus`, `collectionStatus`, `provenance`, `limits`, `truncated`를 포함한다. 저장소 조회는 선택 서비스의 전체 레코드인 `service`도 포함한다. 각 항목에는 연결의 전체 근거와 해당 `repository` 레코드를 보존한다. 모든 응답은 원본과 분리된 복사본이며, 공개 스냅샷 매핑과 그 내부 값은 수정할 수 없다.

`collectionStatus`는 입력 스냅샷의 상태이고 `sourceStatus`는 출력 상한 적용 전 관련 근거를 합친 상태다. 하나의 비정상 상태만 있으면 그 상태를, 여러 종류가 섞이면 `PARTIAL`과 원래 이유들을 반환한다. 연결·저장소의 원래 상태도 항목에 남는다. 상한에 걸리면 `status=TRUNCATED`와 `QUERY_LIMIT_REACHED`를 표시하되 상한 전 상태·원래 이유를 지우지 않는다.

| 조회 상황 | 결과 |
| --- | --- |
| 완전한 서비스 목록에 서비스가 없음 | `AVAILABLE`, 빈 목록 |
| 정확한 서비스 ID가 스냅샷에 없음 | `MISSING`, `SERVICE_ID_NOT_IN_SNAPSHOT` |
| 정상 서비스에 명시 연결이 없음 | `MISSING`, `NO_EXPLICIT_REPOSITORY_LINK` |
| 스냅샷 또는 서비스가 미수집·누락·미해결 | 그 상태와 빈 항목; 정상 연결을 대신 내보내지 않음 |
| 관련 연결·저장소가 부분 결과 또는 오래된 근거 | 정상으로 승격하지 않고 상태·이유·항목별 근거 유지 |
| 선택 범위에 제한된 근거가 필요함 | 아래의 고정 제한 응답 |

제한된 근거가 필요한 조회는 보수적으로 전체 결과를 가린다. 응답은 정확히 다음과 같으며 스냅샷 해시·선택 ID·표시명·원본·개수·숨긴 이유·충돌 정보를 넣지 않는다. 서비스 목록에는 서비스 레코드만 필요하므로 무관한 저장소·연결의 제한이 서비스 목록을 가리지는 않는다. 정확한 서비스 조회는 출력 상한 뒤에 있는 연결까지 제한 여부를 확인한다.

```json
{"status":{"state":"AUTHORIZATION_RESTRICTED","reasons":["CATALOG_SCOPE_RESTRICTED"]},"items":null}
```

이 동작은 입력의 제한 상태를 안전하게 소비하는 규칙이다. 실제 조직 권한 판정이나 존재 여부 전반에 대한 보안 보장을 구현한 것은 아니다.

## 입력·출력 예산

입력은 4 MiB 이하의 불변 바이트다. 중복 JSON 키·비유한 숫자·과도한 중첩은 거부하며 JSON 깊이는 32, 서비스·저장소는 각각 2,048개, 연결은 4,096개 이하로 제한한다. ID는 128자 이하의 정해진 불투명 ID 문법, 일반 문자열·경로 범위는 512자 이하로 제한한다. 이유는 32개 이하의 코드, 버전 객체는 16개 이하의 항목이다.

조회 `limit`는 1~100이며 기본 25다. bool·실수·문자열을 정수로 추정하지 않는다. 이 로컬 증분에는 페이지 커서가 없고, 상한을 넘는 결과는 `TRUNCATED`로 남는다. 전체 이력의 페이지·권한 결속과 계속 조회는 [#162](https://github.com/DDINGJOO/JJAM-TONG/issues/162)에서 구현한다. 입력 크기 상한은 메모리·처리량·기업 운영 성능의 보장이 아니다.

## 로컬 CLI와 재현 가능한 합성 입력

[입력 예제](../../specs/examples/service-repository-catalog-v1.json)는 파서에 넣을 수 있는 합성 JSON이다. 같은 표시명의 서비스 둘과 저장소 둘을 서로 다른 ID로 연결하고, 연결별 `pathScope`를 서로 다른 위치로 둔다. [독립 예상 관계](../../specs/examples/service-repository-catalog-expected-v1.json)는 reader 출력으로 생성하지 않고 구현 보완 전에 별도로 작성했다.

저장소 루트에서 다음과 같이 실제 로컬 CLI를 실행한다. 새 패키지는 필요 없다.

```sh
python3 -m jjamtong.tools.service_analysis.catalog_cli specs/examples/service-repository-catalog-v1.json \
  --snapshot-id catalog-layout-a --sha256 18fd804d9976d0f8a2486902b8367d073d1b07c7ffc676262e2edbf296accbd0 \
  --tenant-id tenant-alpha --service-id svc-checkout --format text
```

`--service-id`를 생략하면 서비스 목록을 조회하고 `--format json`은 같은 범위의 전체 구조를 반환한다. `--format text`는 사람이 읽을 스냅샷·테넌트·상태·표시 상한과 서비스/저장소·연결 범위를 보여준다. 조회 명령은 파일을 상한까지 한 번 읽는다. `python3 -B`로 실행하면 Python 바이트코드 캐시도 기록하지 않는다. 제한 응답에는 명령 인자도 다시 출력하지 않는다.

검증된 조회 상태는 종료 코드 0과 구조화한 상태로, 잘못된 입력·읽기 실패는 민감한 경로·원본 값을 뺀 오류와 종료 코드 2로 반환한다. 종료 코드만으로 `AVAILABLE`을 판정하지 않는다. 웹 서비스 목록·PR/커밋 이력·빌드/Trace 이동 화면은 [#163](https://github.com/DDINGJOO/JJAM-TONG/issues/163)의 별도 범위다.

## 승인된 소스 묶음으로 한 서비스 등록하기

운영자는 승인 담당자가 전달한 JSON, 소스 관리자가 내보낸 묶음, 별도 신뢰 경로에서 확보한 묶음 전체의 SHA-256을 지정한다. [내 프로젝트에서 묶음을 만들고 등록하는 절차](../wiki/Service-Registration.md)에 명령과 승인 JSON 예시가 있다.

묶음의 첫 줄은 UTF-8 JSON이며 줄바꿈(`LF`) 바로 뒤에 선택한 `pom.xml` 파일만 포함한 비압축 Git TAR 바이트가 온다. 헤더 필드는 `schema`(`jjamtong.service-source-export.v1`), `sourceRef`, `repositoryId`, `revision`, `entryModulePath`, `modulePaths`다. `sourceRef`와 `repositoryId`는 소스 관리자가 부여한 불투명 ID다. `revision`은 Git 전체 커밋 식별자이며 TAR의 커밋 기록과 일치해야 한다. `modulePaths`는 시작 모듈을 포함한 중복 없는 저장소 기준 상대 POSIX 경로 목록이다. 루트는 `.`로 적고 각 경로는 해당 디렉터리의 `pom.xml`을 가리킨다. SHA-256은 헤더와 줄바꿈과 TAR 전체에 적용한다.

별도 승인 JSON의 스키마는 `jjamtong.service-registration-approval.v1`이다. 필드는 `schema`, `tenantId`, `serviceId`, `repositoryId`, `sourceRef`, `revision`, `modulePath`, `pomSha256`, `declarationRef`, `readAccess`, `writeAccess`다. 운영자가 고정한 테넌트와 승인서의 `tenantId`가 같고 `readAccess`와 `writeAccess`가 모두 `granted`일 때 묶음을 읽는다. `declarationRef`는 승인 선언의 출처를 식별하는 불투명 ID다. ID는 영문자 또는 숫자로 시작하며 영문자·숫자·점·밑줄·콜론·하이픈을 포함해 128자 이내다. 커밋은 소문자 16진수 40자 또는 64자이며 SHA-256은 소문자 16진수 64자다.

등록기는 전체 지문과 헤더의 공급원·저장소·리비전을 대조한다. TAR을 풀지 않고 기존 Maven 발견 규칙으로 시작 모듈에서 선택한 모듈 트리를 읽는다. 승인한 경로에서 실제로 읽은 POM 지문이 `pomSha256`과 같아야 발행한다. 승인으로 선택하지 않은 발견 모듈은 등록 결과의 `candidates`에 `REGISTRATION_PENDING`으로만 표시한다. 프로필 등 실행이 필요한 Maven 설정을 평가하거나 모듈 이름에서 서비스 ID를 추정하는 기능은 이 계약의 범위 밖이다. [Maven 모듈 발견 규칙](LOCAL-MAVEN-DISCOVERY.md)

운영자가 소유하고 다른 사용자의 접근을 차단한 안정적인 로컬 디렉터리를 `--directory`로 지정한다. 실제 디렉터리 경로를 지정하며 입력·출력은 그 안의 단일 파일 이름을 쓴다. 상위 이동과 심볼릭 링크를 통한 입력을 거부한다. 같은 디렉터리에 완성한 새 스냅샷을 쓰고, 하드 링크로 지정한 이름에 발행한다. 이름이 이미 쓰이고 있으면 기존 바이트를 보존한다. 디렉터리 접근 통제와 승인·지문 전달 경로의 신뢰는 운영자의 책임이다.

승인 JSON과 묶음 헤더는 각각 1 MiB, TAR은 32 MiB, POM은 파일당 1 MiB까지다. Maven 발견의 모듈·깊이 상한도 적용한다. 결과는 다음과 같다.

| 등록 상태 | 의미 |
| --- | --- |
| `REGISTERED` | 새 스냅샷을 발행했다. 종료 코드 0이다. `snapshot`의 ID·지문·테넌트로 별도 조회한다. |
| `UNKNOWN` | 출처·리비전 근거가 빠졌거나 파일을 확보할 수 없다. |
| `UNSUPPORTED` | 스키마, 묶음의 형식 또는 파일 입출력 환경이 지원 범위 밖이다. |
| `PARTIAL` | 모듈을 확보하지 못했거나 탐색이 불완전하거나 처리 상한에 도달했다. 발행 중단도 이 상태로 표시한다. |
| `MISMATCH` | 전체 지문, 공급원, 저장소, 리비전, TAR의 모듈 범위 또는 POM 지문이 다르다. |
| `AUTHORIZATION_RESTRICTED` | 승인 범위나 로컬 접근 조건을 충족하지 못했거나 출력 이름이 이미 사용 중이다. |
| `INVALID` | 모듈 경로, JSON 구조, TAR 항목 또는 POM이 계약을 위반한다. |

`REGISTERED` 외 결과는 종료 코드 2이며 새 스냅샷을 발행하지 않는다. 스냅샷은 위 v1 조회 형식을 사용한다. 연결의 `pathScope`와 `provenance.version.modulePath`는 승인된 모듈 경로이고, `provenance.version`은 `revision`, `pomSha256`, `declarationSha256`, `sourceExportSha256`도 보존한다. `provenance.origin`은 `declarationRef`이고 연결의 `trust`는 `DECLARED`다. 등록으로 확인한 범위는 제공받은 로컬 승인본과 자료의 일치까지다. 배포·실행 관측과 실제 조직 권한은 별도로 확인한다.

## 초기 증분과 호환성

시간별 작업이 남긴 첫 reader는 스냅샷 헤더·테넌트·공통 envelope가 없는 축소 JSON을 사용했다. 현재 저장소에서 그 형식의 소비자는 해당 단위 시험뿐이었다. 수락 전 입력 형식을 완전한 로컬 계약으로 교체했으며, 축소 입력은 성공처럼 보정하지 않고 거부한다. 첫 시험 4개의 질문은 새 계약에서도 유지하고, 반환 객체 변조·부분 상태·잘못된 JSON과 범위의 판별 시험을 추가한다.

판정과 실행 근거는 [#161](https://github.com/DDINGJOO/JJAM-TONG/issues/161)에 연결한다. 여기의 입력·CLI 계약은 전체 서비스 이력 제품의 수락이나 운영 인증을 뜻하지 않는다.
