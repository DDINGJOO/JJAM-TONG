# 빌드 발견과 기준선 비교 도구

Maven·Gradle 모듈과 [Cargo 워크스페이스의 Rust 대상](../../../docs/requirements/BUILD-INVENTORY.md#rust-코어와-실행-프로그램-구분하기)을 발견하고, 소유자가 제공한 공통 명세의 파일을 검사하며, 정확히 선택한 두 기록을 비교한다. 파이썬 표준 라이브러리를 사용한다. 발견 과정에서 빌드 스크립트를 실행하지 않는다.

명세와 제한은 [빌드 명세 계약](../../../docs/requirements/BUILD-INVENTORY.md), 선택 이유는 [ADR 0013](../../../docs/decisions/0013-build-inventory-baselines.md)에 있다. 아래 절차로 Gradle의 Java 소스 명세를 생성하고 로컬 분석 화면에 연결할 수 있다. Maven 명세 생산과 분석 작업 자동 예약은 후속 범위다.

소유자가 이미 실행한 Gradle 빌드·CI의 평가 출력은 `jjamtong.gradle-evaluated-model.v1`으로 내보낸다. `jjamtong.tools.build_inventory.evaluated_gradle.to_build_manifest()`는 이를 기존 명세와 출처 정보를 담은 보조 파일(sidecar)로 변환하며 Gradle을 실행하지 않는다. `projectDir`·`buildFileName`, 프로젝트 경로, 소스 집합(source set), Gradle/Wrapper 버전을 보존한다. 평가 출력의 산출물 경로와 해시는 소유자가 선언한 값이다. 변환만으로 실제 산출물 바이트를 검증하지 않으며, 기존 명세 검증 단계에서 해당 파일을 읽어 SHA-256을 확인한다. 부분·미해결 모델은 관례적인 기본 소스 경로로 보완하지 않는다. Maven 혼합과 composite `includeBuild`는 이 형식의 지원 범위가 아니다.

소유자가 이미 실행한 Gradle 빌드·CI의 평가 출력은 `jjamtong.gradle-evaluated-model.v1`으로 내보낸다. `jjamtong.tools.build_inventory.evaluated_gradle.to_build_manifest()`는 이를 기존 명세와 출처 정보를 담은 보조 파일(sidecar)로 변환하며 Gradle을 실행하지 않는다. `projectDir`·`buildFileName`, 프로젝트 경로, 소스 집합(source set), Gradle/Wrapper 버전을 보존한다. 평가 출력의 산출물 경로와 해시는 소유자가 선언한 값이다. 변환만으로 실제 산출물 바이트를 검증하지 않으며, 기존 명세 검증 단계에서 해당 파일을 읽어 SHA-256을 확인한다. 부분·미해결 모델은 관례적인 기본 소스 경로로 보완하지 않는다. Maven 혼합과 composite `includeBuild`는 이 형식의 지원 범위가 아니다.

```sh
python3 -m jjamtong.tools.build_inventory --help
python3 -m jjamtong.tools.build_inventory discover --root /absolute/authorized/repo --adapter gradle
python3 -m jjamtong.tools.build_inventory capture --root /absolute/authorized/repo \
  --manifest build-manifest.json --tenant local-example --output /absolute/output/baseline.json
python3 -m jjamtong.tools.build_inventory inspect --snapshot /absolute/output/baseline.json
```

`--root`는 심볼릭 링크를 거치지 않는 명시적인 절대 루트다. `--manifest`는 그 루트에 대한 상대 경로이며, 파일 입력도 같은 루트 아래에 있어야 한다. 출력 디렉터리는 먼저 준비하고 기존 기록과 다른 파일명을 지정한다. 후보 발견 결과와 검증용 명세는 서로 다른 형식이다.

```sh
python3 -m jjamtong.tools.build_inventory compare \
  --baseline /absolute/output/baseline.json --current /absolute/output/current.json \
  --baseline-sha256 '<baseline manifestSha256>' \
  --current-sha256 '<current manifestSha256>' --limit 100
```

비교는 명세 해시 두 개를 필수로 받으며 최신 기록으로 대체하지 않는다. 검사 기록의 별도 해시와 두 시각도 출력한다. `DECLARED` 모드의 경로는 모듈 의존 선언의 영향 후보다. 실제 요청 Trace나 모든 메서드의 호출 흐름을 의미하지 않는다. 미수집 입력과 표시·탐색 상한은 부분 결과로 설명한다.

```sh
python3 -m jjamtong.tools.build_inventory link \
  --snapshot /absolute/output/baseline.json --index /absolute/input/index.json \
  --module board-api --artifact .local/artifacts/build-1/board-api.jar \
  --index-sha256 '<indexSha256>' --config-sha256 '<configSha256>'
```

연결은 기존 분석의 메타데이터만 확인한다. 모듈·산출물과 다섯 빌드 필드, 색인·설정 해시가 모두 일치해야 한다. CLI의 JSON 입력·출력 상한은 10 MiB다. 큰 분석본의 운영용 로딩·조회 경로를 이 명령으로 대체하지 않는다.

시험과 로컬 실험:

```sh
python3 -m unittest jjamtong.tools.build_inventory.test_inventory \
  jjamtong.tools.build_inventory.test_discovery jjamtong.tools.build_inventory.test_baseline \
  experiments.build_inventory_lab.test_run -v
python3 -m experiments.build_inventory_lab.run --output /absolute/output/build-inventory-run.json
```

실험은 합성 바이트 파일과 명시적인 의존 관계를 사용한다. 이미 보존된 공개 대상의 산출물과 분석본을 추가로 읽는 방법은 [실험실](../../../experiments/build_inventory_lab/README.md)에 있다. 대상 업무 코드를 이 저장소에 복사하지 않는다.

## Explicit evaluated source-root bridge (#151)

`source_layout.to_source_layout(declaration, selection, allowed_root)` accepts a
separate `jjamtong.gradle-evaluated-source-roots.v1` declaration. Each declared
module has `id` and `sourceSets`. Each set has `name`, `status`, and `directories`
containing explicit repository-relative `path` and owner-declared `origin`.
The caller selects module IDs and source-set names with
`{"modules":[{"id":"component","sourceSets":["custom"]}]}`. Selection requires
the caller's explicit choices and directory declarations.

The caller root must be absolute and must not cross a root or ancestor symlink.
Only selected `complete` sets with nonempty existing directories produce the
existing `jjamtong.source-layout.v1` payload for `jjamtong.tools.service_analysis.collect`.
A missing, ambiguous, or non-complete selected set raises `ValueError`.
Malformed paths, symlinks, `.git` metadata roots, and duplicate or overlapping
directories also raise `ValueError`, even when unselected. Directory checks use
filesystem identity, including aliases on case-insensitive filesystems. Sets
marked `unknown`, `unresolved`, or `partial` require an empty directory list.

Preserve the declaration and its checkout/build version separately. The output
contains only module IDs and paths. The existing evaluated-model v1 converter
preserves the declared file list and hashes.

`python3 -m unittest jjamtong.tools.build_inventory.test_source_layout -v` exercises
custom and generated layouts using the real source-only collector. The bridge
converts an owner-supplied declaration locally without running Gradle.

## Verify Gradle inputs before source collection (#207)

```sh
python3 -m jjamtong.tools.project_analysis collect --project project.json \
  --gradle-evidence gradle-evidence.json --run-id source-check --output ./analysis-result
```

`gradle-evidence.json` uses schema `jjamtong.gradle-source-evidence.v1`.
The envelope contains `schema`, `model` (the evaluated Gradle export),
`sourceRoots` (the explicit source-root declaration), and `selection` (explicit
module/source-set choices). The evaluated model must have complete module
coverage, identify the current clean Git checkout, and record its origin URL
without a trailing `.git`. The selected roots must match the explicit project
configuration. Selected Java paths with Git assume-unchanged or skip-worktree
flags are rejected.

The verifier checks the build manifest's declared file hashes and requires
the Java files throughout the selected directories to match the corresponding
source sets exactly. Include selected generated Java in its source set's file
evidence. The collector stages its output privately and rechecks both the
captured Java inputs and the checkout before publishing. The receipt records the
repository, commit, declared build, and hashes for the Gradle model, checked
manifest, source selection, and captured Java inputs. The checked manifest and
its verification are saved together in `gradle-build-snapshot.json`.

Use this option for local static source collection without an explicit
classpath or runtime build inputs. The manifest comes from the owner and
supplies the declared build identifier. Exact file matching verifies the
collector's input set. The owner can generate the manifest with the Gradle task below.
Remote build attestation requires additional evidence.

## 소유자 Gradle 실행에서 Java 소스 명세 생성 (#208)

소유자는 전체 프로젝트를 평가하는 Gradle 실행에서 분석할 소스 집합을 명시한다. `modules`에는 Java 소스 집합 컨테이너가 있는 모든 프로젝트를 적는다. `projectPath`는 `settings.gradle`에 정의된 Gradle 경로다. 소스 분석에서 제외할 프로젝트에는 빈 `sourceSets`를 지정한다. 하나 이상의 프로젝트에서 소스 집합을 선택해야 한다.

```json
{
  "repository": "https://example.invalid/team/warehouse",
  "revision": "0000000000000000000000000000000000000000",
  "build": "warehouse-ci-42",
  "wrapperVersion": "8.7",
  "modules": [{"id": "shipping", "projectPath": ":shipping-query", "sourceSets": ["reports"]}]
}
```

예시의 저장소 주소는 체크아웃의 `origin`에서 `.git`을 뺀 값으로, 리비전은 해당 체크아웃의 실제 Git SHA로 바꾼다. `build`와 `wrapperVersion`은 소유자 빌드에서 확인한 값이다. 생성 소스를 포함하려면 내보내기 전에 생성하고 대상 Java 소스 집합에 등록한다.

조회 서버는 Psycopg가 설치된 Python 3.9 이상 환경에서 실행한다. [로컬 화면 실행 환경](../evidence_web/README.md#실행)

```sh
# 분석 대상의 소유자 체크아웃에서 실행
./gradlew --no-configuration-cache \
  --init-script /absolute/JJAM-TONG/jjamtong/tools/build_inventory/export_gradle_source_evidence.init.gradle \
  -PjjamtongEvidenceSpec=/absolute/ci/owner-spec.json \
  -PjjamtongEvidenceOutput=/absolute/ci/source-evidence.json \
  :jjamtongExportSourceEvidence

# JJAM-TONG 체크아웃에서 실행
python3 -m jjamtong.tools.project_analysis collect-gradle \
  --gradle-evidence /absolute/ci/source-evidence.json \
  --checkout /absolute/warehouse --java-home /absolute/jdk-21 --tenant local-example \
  --output /absolute/analysis --run-id warehouse-ci-42

python3 -m jjamtong.tools.service_analysis \
  --workspace-pointer /absolute/analysis/workspace.json --port 0
```

명세는 평가된 디렉터리, Java 파일 목록과 SHA-256을 기록한다. 명세 출력에는 하드 링크를 지원하는 기존 디렉터리에 새 파일명을 사용한다. 수집기는 Git 리비전과 실제로 읽은 소스 바이트를 대조한 뒤 조회용 작업공간을 공개한다. 소비자는 `receipt.json`에서 검사 결과를, 로컬 `/service-analysis`에서 해당 버전의 API와 정적 호출 후보를 확인할 수 있다.

검증 범위는 Java 단일 프로젝트와 한 빌드 안의 멀티모듈 프로젝트다. Composite build는 거부한다. 빌드 산출물·classpath·의존성·조건 평가의 출처와 빌드 실행자 증명은 후속 범위다. 소유자의 GitHub Actions 실행에서 생성한 명세는 [지정 실행 또는 브랜치 수집기](../../collectors/github_evidence_sync/README.md)로 가져올 수 있다.

## 승인한 Gradle 서비스 한 개를 로컬에 등록 (#365)

`python3 -m jjamtong.tools.build_inventory publish-gradle-service`는 프로젝트 밖의 승인 JSON과 승인 파일의 SHA-256 지문을 받는다. 승인된 디렉터리에서 허용 목록의 설명자만 대조한 뒤 서비스와 모듈의 선언된 연결을 카탈로그에 발행한다. 별도 `catalog_cli`에서 고정한 등록본을 조회할 수 있다. 리비전은 승인 선언에서 가져오며 동적 Gradle 설정은 미지원이다. [실행 방법과 입력 계약](../../../docs/contracts/LOCAL-GRADLE-CATALOG.md)

## Gradle 평가 결과로 첫 서비스 연결 검토 (#368)

도입 운영자는 위 Gradle 작업이 내보낸 JSON과 소유자가 별도로 승인한 연결 선언을 입력한다. 승인 선언에는 내보내기 파일 전체의 SHA-256 지문과 연결할 테넌트·서비스·저장소·리비전·모듈·경로를 고정한다. 호출자가 소유자와 빌드 루트 위치를 확인하고 승인 선언을 전달한다. 검토 명령에서 SHA-256은 승인 선언과 입력 바이트가 서로 대응하는지 확인하는 데 쓰인다. 예시 값은 합성 데이터다.

```json
{
  "schema": "jjamtong.evaluated-catalog-approval.v1",
  "exportSha256": "<소유자가 승인한 내보내기 파일의 SHA-256>",
  "tenantId": "tenant-local",
  "serviceId": "service-shipping",
  "repositoryRef": "repo-ref-shipping",
  "repository": "https://example.invalid/team/warehouse",
  "revision": "0000000000000000000000000000000000000000",
  "moduleId": "shipping",
  "gradleBuildRoot": ".",
  "allowedPath": "components/warehouse"
}
```

`repository`는 내보내기의 저장소 값과 대조한다. 검토본에 표시하는 저장소 원본에는 승인한 불투명 참조 `repositoryRef`를 쓴다. `gradleBuildRoot`는 저장소 안에서 Gradle 빌드 루트가 있는 위치다. 두 루트가 같으면 `.`을 명시한다. 빌드 루트가 `tooling/analytics`이고 Gradle이 `components/warehouse`를 내보내면 검토 명령에서 사용할 모듈 경로는 `tooling/analytics/components/warehouse`다. 빌드 파일과 선택한 소스 집합의 디렉터리 및 파일에도 같은 변환을 적용한다. Gradle 프로젝트 식별자 `projectPath`는 `:shipping-query` 같은 원래 값을 사용한다.

`allowedPath`는 변환된 경로를 포함해야 하는 저장소 상대 경로다. `.`은 저장소 전체를 허용한다. 두 경로 필드에는 와일드카드 없이 경로를 명시하며, 승인 범위는 경로 구성 요소 단위로 비교한다. 검토본은 한 모듈에서 선택한 소스 집합만 다룬다.

```sh
python3 -m jjamtong.tools.build_inventory.evaluated_catalog_review \
  --export source-evidence.json --approval approved-link.json > review-result.json

python3 - <<'PY'
import json
from pathlib import Path
from jjamtong.tools.build_inventory.inventory import canonical_json

result = json.loads(Path("review-result.json").read_bytes())
review = result.get("review")
if review is None:
    raise SystemExit(result["status"])
Path("catalog-review.json").write_bytes(canonical_json(review))
print(review["snapshotId"], result["reviewSha256"])
PY

python3 -m jjamtong.tools.service_analysis.catalog_cli catalog-review.json \
  --snapshot-id '<출력한 snapshotId>' --sha256 '<출력한 reviewSha256>' \
  --tenant-id tenant-local --service-id service-shipping --format json
```

`sourceSelection`에서 Gradle이 선택한 소스 집합과 저장소 기준 디렉터리를 확인할 수 있다. 카탈로그 조회에는 저장소 기준 모듈과 빌드 파일 경로, 리비전, Gradle 평가 출처, 선언된 연결 `DECLARED`와 등록 대기 상태 `PARTIAL/REGISTRATION_PENDING`이 남는다. 빌드 루트의 위치는 소유자 승인 출처에서 확인한다. 평가에서 확인하지 못한 산출물과 클래스 경로 등의 항목은 이유 코드로 표시한다.

승인에 유효한 빌드 루트 위치가 없거나 선택한 경로 근거가 불충분하면 `UNKNOWN`, 내보내기 파일이 없으면 `MISSING`, 지원하지 않는 스키마는 `UNSUPPORTED`를 반환한다. 바이트 지문·저장소·리비전·선택 모듈이 승인과 다르거나 저장소 기준 경로가 승인 범위를 벗어나면 `AUTHORIZATION_RESTRICTED`만 반환한다. 이 경우 결과에서 검토본과 식별자, 건수, 경로가 빠진다. 각 판정은 JSON의 상태 필드에서 확인한다.

검토 명령은 내보내기와 승인 선언 두 파일만 읽어 경로와 버전을 대조하고 결과를 표준 출력으로 반환한다. Git 리비전과 체크아웃의 실제 파일 바이트를 대조하는 절차는 소스 수집 검증에 설명되어 있다. [소스 수집 검증](#verify-gradle-inputs-before-source-collection-207) · [카탈로그 조회 계약](../../../docs/contracts/SERVICE-REPOSITORY-CATALOG.md)

독립 검증에서는 설치된 Gradle 8.7과 Java 개발 도구(JDK) 21로 합성 프로젝트를 평가한다. `python3 -m experiments.evaluated_catalog_review.prepare --gradle <실행 파일> --java-home <JDK 홈> --output <새 디렉터리>`로 오프라인 내보내기 네 건을 준비한다. 출력 디렉터리를 `JJAMTONG_EVALUATED_CATALOG_QA_DIR`로 지정한 뒤 아래 시험을 실행하면 실제 내보내기를 검토하고 기존 카탈로그 CLI로 다시 읽는다. 재배치 대조군은 저장소·리비전·모듈과 승인 범위를 유지한 채 선택 소스를 범위 밖으로 옮긴다. 중첩 빌드는 동일한 내보내기에 두 승인 선언을 적용해, 빌드 루트 위치를 반영한 범위에서만 검토본이 만들어지는지 확인한다.

```sh
python3 -m unittest discover -s tests -p 'test_evaluated_catalog_review.py' -v
```
