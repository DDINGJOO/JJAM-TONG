# 승인한 Gradle 서비스의 로컬 등록

[#30](https://github.com/DDINGJOO/JJAM-TONG/issues/30)의 도입 운영자는 승인한 프로젝트에서 서비스와 모듈의 연결 하나를 발행할 수 있다. 별도 카탈로그 명령에서 등록된 서비스, 저장소 참조, 리비전, 모듈 배치 경로와 선언 출처를 확인한다. [등록 발행 #365](https://github.com/DDINGJOO/JJAM-TONG/issues/365) · [Gradle 평가 결과 검토 #368](https://github.com/DDINGJOO/JJAM-TONG/issues/368)

## 승인 입력

운영자는 프로젝트 밖에 둔 승인 JSON과 그 파일 전체의 SHA-256 지문을 신뢰하는 경로에서 받는다. 지문은 정확히 승인한 바이트를 고정한다. 승인 권한과 최신성은 운영자가 확인한다. 아래 예시에는 실제 승인한 디렉터리의 식별과 파일 지문을 넣는다.

~~~json
{
  "schema": "jjamtong.local-gradle-catalog-approval.v1",
  "tenantId": "local-lab",
  "repositoryRef": "ref-rail",
  "directory": {"device": 100, "inode": 123456},
  "revision": "<전체 Git 리비전>",
  "serviceId": "svc-arrivals",
  "module": {
    "id": ":stations:arrivals",
    "path": "launch/sites/arrival-board",
    "descriptor": "launch/sites/arrival-board/build.gradle.kts"
  },
  "settingsPath": "settings.gradle.kts",
  "files": [
    {"path": "settings.gradle.kts", "sha256": "<설정 파일 바이트의 지문>"},
    {"path": "launch/sites/arrival-board/build.gradle.kts", "sha256": "<빌드 설명자 바이트의 지문>"}
  ]
}
~~~

- `tenantId`, `repositoryRef`, `serviceId`는 카탈로그 식별자다. 저장소 참조는 로컬 경로나 주소를 담지 않는 불투명 값으로 정한다. `revision`에는 승인하는 전체 Git 리비전의 소문자 16진수 40자리 또는 64자리를 적는다.
- `directory`에는 심볼릭 링크를 거치지 않는 실제 프로젝트 루트에 대해 `os.stat`으로 얻은 장치 번호 `st_dev`와 파일 시스템 객체 번호 `st_ino`를 정수로 적는다. 같은 커밋과 파일이 있는 다른 체크아웃을 등록하려면 그 디렉터리를 따로 승인해야 한다.
- `module.id`는 Gradle 프로젝트 ID이고, `module.path`는 Gradle 설정에 선언된 실제 배치 경로다. 루트 모듈은 ID `:`와 경로 `.`을 사용한다. `files`는 설정 파일과 선택한 모듈의 빌드 설명자를 포함한다. 각 항목에 루트 기준 상대 경로와 파일 바이트의 소문자 SHA-256 지문을 적는다.
- 승인 JSON의 `module.path`, `module.descriptor`, `settingsPath`, `files[].path`에는 정규화한 상대 경로를 적는다. 루트 모듈의 `module.path`에만 `.`을 쓴다. 그 밖의 경로에는 `.`·`..` 구성 요소, 연속 슬래시와 끝 슬래시를 쓸 수 없다.

## 발행과 조회

저장소 루트에서 실행한다. `--root`와 `--approval`에는 `..` 없이 실제 디렉터리와 파일을 지정한다. 출력에는 새 파일 이름을 사용한다.

빌드 설명자를 탐색하는 기존 `discover` 명령은 실제 디렉터리를 거치는 상위 이동을 허용한다. 예를 들어 `--root ./existing-child/..`에서 `existing-child`가 실제 디렉터리이면 현재 디렉터리를 탐색한다. 이동 중에 누락된 경로, 일반 파일, 심볼릭 링크가 있으면 탐색을 거절한다.

~~~sh
python3 -m jjamtong.tools.build_inventory publish-gradle-service \
  --root "$PROJECT_DIR" --approval "$APPROVAL_JSON" \
  --approval-sha256 "$APPROVED_DIGEST" --output "$CATALOG_JSON"
~~~

발행이 성공하면 종료 코드 0과 함께 `AVAILABLE`, `snapshotId`, `sha256`, `tenantId`가 표시된다. 등록본과 함께 신뢰하는 경로로 전달한 이 세 고정값을 별도 조회에 사용한다.

~~~sh
python3 -m jjamtong.tools.service_analysis.catalog_cli "$CATALOG_JSON" \
  --snapshot-id "$SNAPSHOT_ID" --sha256 "$CATALOG_DIGEST" --tenant-id "$TENANT_ID" \
  --service-id "$SERVICE_ID" --format json
~~~

조회에서 `service.serviceId`, `items[0].repository.sourceRef`, `pathScope`, `trust`를 확인한다. 연결의 `provenance.origin`은 `owner-approved-local-declaration`이다. 같은 출처에 승인 지문, 선언된 리비전, 모듈 ID와 경로, 대조한 설정 파일 및 빌드 설명자 지문이 남는다. 등록된 연결의 신뢰 수준은 `DECLARED`다. 등록본은 `jjamtong.service-repository-catalog.v1` 형식을 사용한다.

등록본에서 요청한 서비스가 없으면 조회 명령은 종료 코드 0과 `MISSING`, `SERVICE_ID_NOT_IN_SNAPSHOT`을 반환한다. 등록본을 읽을 수 없거나 스냅샷 ID·지문·테넌트 중 하나라도 다르면 종료 코드 2와 `catalog input rejected`를 반환한다.

## 읽기 범위와 실패 응답

열어 둔 프로젝트 루트의 장치와 파일 시스템 객체 번호를 승인값과 대조한 뒤, 해당 디렉터리를 기준으로 승인 목록의 일반 파일만 읽는다. 디렉터리와 파일의 심볼릭 링크는 거절한다. 운영체제가 검색 전용 디렉터리 열기를 지원하면 경로를 통과할 권한만으로 디렉터리를 연다. 승인 파일과 설명자에는 파일 읽기 권한이 필요하다. 바이트 지문이 맞는 파일만 격리된 임시 디렉터리에 옮겨 기존 Gradle 발견기로 분석한다. 발견기가 반환한 모듈 ID, 배치 경로, 설명자 경로와 지문이 승인과 일치할 때 발행한다. 다른 모듈의 설명자 탐색은 임시 디렉터리에서 이루어진다.

POSIX의 파일 설명자 기반 읽기를 지원한다. 설정 파일은 루트의 `settings.gradle` 또는 `settings.gradle.kts` 한 개이며 빌드 설명자는 모듈별 `build.gradle` 또는 `build.gradle.kts` 한 개다. 설정에서는 UTF-8로 작성한 최상위 리터럴 `rootProject.name`, `include`, `project(...).projectDir = file(...)`을 지원한다. 선택 모듈은 루트이거나 `include`에서 직접 선언되어야 한다. 모듈 ID에서 콜론으로 나뉜 각 이름에는 영문자, 숫자, 밑줄, 하이픈을 사용할 수 있다. 점은 이름 안에 쓸 수 있다. 중첩 모듈 자체의 리터럴 재배치를 지원한다. 부모 경로 재배치가 자식 경로에 영향을 줄 수 있는 설정, 외부 설정 적용, 조건문, 합성 빌드 및 사용자 정의 빌드 파일 이름은 미지원이다.

Gradle 설정의 `file(...)` 안에 쓴 상대 경로는 발견기가 정규화한다. 예를 들어 `./launch/sites/arrival-board`는 승인에 적은 `launch/sites/arrival-board`와 대조한다. 정규화한 결과가 프로젝트 루트 자체이거나 루트 밖을 가리키는 재배치는 `UNSUPPORTED`로 처리한다.

설정 파일의 문자열과 주석 밖에서 토큰을 구분할 때는 일반 공백, 가로 탭, LF 또는 CRLF 줄바꿈을 사용한다. 세로 탭 등 다른 공백 문자는 `UNSUPPORTED`로 처리한다. `include`의 마지막 인수 뒤에 쉼표를 붙인 형식과 Kotlin의 중첩 블록 주석도 미지원이다.

| 응답 | 판정 |
| --- | --- |
| `AUTHORIZATION_RESTRICTED` | 승인 지문, 디렉터리 식별, 모듈 배치 또는 승인 파일 지문 불일치, 안전하게 열 수 없는 승인 경로 |
| `UNKNOWN` | 승인이나 고정 근거 미확인, 기존 빌드 명세·스냅샷만 제시, 입력 처리 또는 발행 실패 |
| `UNSUPPORTED` | 승인 형식, Gradle 설정 또는 로컬 파일 읽기 환경 미지원 |
| `PARTIAL` | 승인된 파일 누락 또는 상한 도달. 승인 JSON 128 KiB, 승인 파일 128개, 설명자당 1 MiB와 합계 8 MiB, 기존 Gradle 발견기의 모듈 상한 적용 |

발행이 거절되면 종료 코드 1과 상태 및 사유 코드만 반환한다. 식별자, 건수, 원문과 절대 경로는 실패 응답에서 생략한다. 새 등록본은 모든 검증을 마친 뒤 하드 링크로 게시하며 같은 이름의 기존 파일은 그대로 보존한다. 출력 디렉터리는 하드 링크를 지원해야 한다. 게시 후 임시 파일 정리에 실패하면 발행 결과는 `AVAILABLE`이며 표준 오류에 `CATALOG_STAGING_CLEANUP_FAILED`가 기록된다. 발행 명령의 인수 오류는 종료 코드 2와 고정 안내 문구를 반환한다.

검증 범위는 승인된 로컬 연결과 지문을 대조한 설명자까지다. 리비전은 승인 선언에서 가져온다. Git 메타데이터, 작업 트리 전체, 승인 목록 밖 파일의 존재나 부재, 실제 Gradle 평가·빌드·배포는 별도 근거가 필요하다.

## 합성 검증

로컬 Git을 사용해 루트 모듈과 별도 경로로 옮긴 중첩 모듈이 있는 두 저장소를 준비한다. `LAB_DIR`에는 아직 없는 디렉터리 경로를 지정한다. 출력 JSON에는 각 입력의 경로와 승인 지문이 들어 있다.

~~~sh
python3 -m experiments.gradle_catalog.prepare --output "$LAB_DIR"
python3 -m unittest discover -s tests -p 'test_gradle_catalog_publish.py' -v
~~~

시험은 임시 디렉터리의 Git 저장소를 등록하고 별도 카탈로그 조회에서 선언 출처와 지문을 원본 Git 객체와 대조한다. 목록 읽기 권한 없이 통과할 수 있는 상위 경로에서도 발행과 기존 스냅샷 캡처를 확인한다. 절대 경로와 상대 경로로 상위 이동을 요청해 `discover`의 결과가 같은지, 발행은 설명자를 열기 전에 거절하는지 확인한다. 동일 리비전의 복제 디렉터리와 승인 경로 밖 재배치도 파일 열기 시도까지 확인한다. 상대 경로 리터럴은 정규화한 모듈 경로와 원본 설정 지문으로 조회되는지 확인한다. 설명자 변경, 동적 설정, 중첩 주석 속 선언, 파일 누락과 상한, 게시 후 정리 오류, 조회 고정값 불일치도 실제 명령으로 검증한다.
