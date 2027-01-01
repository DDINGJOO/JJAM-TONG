# 로컬 Maven 서비스를 카탈로그에 등록하기

소스 관리자가 Git 커밋에서 내보낸 모듈을 운영자가 승인 JSON과 대조하고, 별도 조회에서 등록한 서비스의 저장소·모듈·커밋을 확인한다. [등록 작업 #337](https://github.com/DDINGJOO/JJAM-TONG/issues/337) · [카탈로그 계약](../contracts/SERVICE-REPOSITORY-CATALOG.md#승인된-소스-묶음으로-한-서비스-등록하기)

## 소스 관리자가 묶음 만들기

JJAM-TONG 저장소 루트에서 실행한다. 소스 프로젝트 밖에 운영자가 소유한 비공개 디렉터리를 준비하고 실제 경로를 `$work`에 지정한다. `$repository`는 읽기가 승인된 로컬 Git 저장소의 경로, `$revision`은 승인 대상 커밋의 전체 식별자다. 해당 커밋의 POM(Project Object Model, Maven 프로젝트 설정 파일)만 내보낸다. 아래 예는 시작 모듈 `apps/ledger`와 그 POM이 선언하는 하위 모듈 `apps/ledger/api`를 포함한다.

```sh
python3 -B -m jjamtong.tools.build_inventory.maven_archive_cli export \
  --repository "$repository" --revision "$revision" \
  --entry-pom apps/ledger/pom.xml --allow-pom apps/ledger/pom.xml \
  --allow-pom apps/ledger/api/pom.xml --output "$work/source.tar"
```

출력의 `archiveSha256`을 `$archive_sha256`에 저장해 다음 명령에 전달한다. 실제 카탈로그에 사용할 공급원 참조와 저장소 ID를 지정한다. 시작 모듈을 포함해 내보낸 POM마다 `--module-path`를 한 번씩 적는다. 저장소 루트가 시작 모듈이면 앞 명령에는 `--entry-pom pom.xml --allow-pom pom.xml`, 아래 명령에는 `--entry-module-path . --module-path .`을 사용한다. 하위 모듈이 있으면 두 명령에 해당 경로도 추가한다. [Git TAR 내보내기 조건](../contracts/LOCAL-MAVEN-DISCOVERY.md#내보내기-범위와-실패)

```sh
python3 -B -m experiments.catalog_registration.prepare_exports \
  --directory "$work" --archive source.tar --archive-sha256 "$archive_sha256" \
  --source-ref source-team --repository-id repo-ledger --revision "$revision" \
  --entry-module-path apps/ledger --module-path apps/ledger --module-path apps/ledger/api \
  --output source.export
```

운영자에게 `source.export`를 보내고 출력의 `exportSha256`은 별도 신뢰 경로로 전달한다. 이 값은 TAR의 `archiveSha256`과 다르다.

## 운영자가 등록하고 별도 세션에서 확인하기

권한 담당자는 조직·서비스·저장소·커밋·모듈을 확인하고, 승인할 커밋에서 읽은 해당 POM의 SHA-256을 넣는다. `declarationRef`에는 승인 선언을 다시 찾을 수 있는 불투명 ID를 넣는다. 아래 예의 커밋과 지문은 실제 승인 값으로 바꾼다. 파일을 비공개 작업 디렉터리의 `approval.json`으로 전달한다.

```json
{
  "schema": "jjamtong.service-registration-approval.v1",
  "tenantId": "tenant-team",
  "serviceId": "svc-ledger",
  "repositoryId": "repo-ledger",
  "sourceRef": "source-team",
  "revision": "0123456789012345678901234567890123456789",
  "modulePath": "apps/ledger/api",
  "pomSha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef",
  "declarationRef": "onboarding-decision-17",
  "readAccess": "granted",
  "writeAccess": "granted"
}
```

별도로 받은 `exportSha256`을 `$export_sha256`에 넣는다. `--output`에는 작업 디렉터리에서 사용하지 않은 파일 이름을 지정한다.

```sh
python3 -B -m jjamtong.tools.service_analysis.catalog_cli register \
  --directory "$work" --source-export source.export --export-sha256 "$export_sha256" \
  --approval approval.json --tenant-id tenant-team \
  --snapshot-id ledger-first --output catalog.json
```

`REGISTERED` 응답에서 `snapshot.digestSha256`을 확보해 별도 읽기 세션의 `$snapshot_sha256`에 전달한다. 아래 명령은 승인한 `svc-ledger`의 저장소와 모듈 경로, 커밋, 승인 선언 출처를 출력한다. 등록 응답에서 `apps/ledger`는 `REGISTRATION_PENDING` 후보로 남는다.

```sh
python3 -B -m jjamtong.tools.service_analysis.catalog_cli "$work/catalog.json" \
  --snapshot-id ledger-first --sha256 "$snapshot_sha256" \
  --tenant-id tenant-team --service-id svc-ledger --format text
```

등록이 거부되거나 입력이 빠졌다면 결과의 `status`와 `reason`으로 원인을 확인한다. 등록 근거는 이 로컬 승인과 내보내기에 한정된다. [등록 실패 상태와 처리 상한](../contracts/SERVICE-REPOSITORY-CATALOG.md#승인된-소스-묶음으로-한-서비스-등록하기)
