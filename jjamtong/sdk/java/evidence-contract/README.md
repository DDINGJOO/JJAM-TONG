# 버전 근거 계약 Java 실험 라이브러리

분석한 빌드와 실행 측에서 제공한 빌드 정보가 같은지 비교한다. **메서드 분석기나 자동 계측 agent는 아니다.** 외부 의존성 없이 Java 17 이상에서 사용하는 초기 API이며, 공개 호환성을 보장하는 제품 규격은 아직 없다.

## 빌드와 검증

Python 3와 JDK 17 이상이 필요하다. `JDK_HOME`은 사용할 JDK의 설치 경로로 지정한다. 저장소 루트에서 실행한다.

```sh
python3 jjamtong/sdk/java/evidence-contract/build.py --java-home "$JDK_HOME"
```

저장소 기준으로 `jjamtong/sdk/java/evidence-contract/build/evidence-contract.jar`와 같은 디렉터리의 `verification.json`이 생긴다. 컴파일은 `--release 17 -Xlint:all -Werror`를 사용한다. 테스트도 생성한 JAR에 의존해 별도로 컴파일하고 실행한다. Maven·Gradle이나 외부 패키지를 설치하지 않는다. JAR 생성 시각 때문에 반복 빌드의 바이트가 같다는 보장은 없다.

## 제공하는 계약

| API | 책임 |
| --- | --- |
| `BuildIdentity` | 저장소·revision·빌드·모듈·최종 산출물 SHA-256 식별 정보를 보관 |
| `BuildIdentity.fromArtifact` | 완성된 산출물 파일의 SHA-256을 계산해 호출자가 제공한 나머지 필드와 함께 빌드 식별 정보를 생성 |
| `AnalysisIdentity` | 대상 빌드와 분석 실행·분석기 이름/버전·스키마 버전·설정/인덱스 해시를 보관 |
| `EvidenceLinker.compare` | 호출자가 명시적으로 선택한 분석과 실행 측 빌드 정보의 일치 여부를 비교 |
| `EvidenceLinker.startup` | 명시적으로 허용한 앱 JAR과 진입 클래스의 코드 출처를 대조하고 승인 지문이 일치할 때 실행 빌드 정보를 반환 |
| `ArtifactDigests.sha256` | 완성된 파일의 SHA-256 해시를 계산 |

SHA-256은 파일 내용에서 계산하는 해시다. 해시만으로 저장소 출처나 실제 실행 사실을 인증하지 않는다. revision 등 문자열은 공백만 있는 값을 거부하며, 해시의 대소문자를 제외하면 입력을 그대로 비교한다. GitHub·CI 제품별 식별자를 필수 형식으로 요구하지 않는다.

```java
import io.jjamtong.evidence.*;
import java.nio.file.Path;
import java.util.Optional;

// repository/revision/build/module은 빌드 파이프라인이 확인해 전달할 값이다.
var build = new BuildIdentity(repository, revision, buildId, module,
        ArtifactDigests.sha256(Path.of(finalArtifactPath)));

// 아직 대응하는 분석 결과를 수집하지 않았다면 분석을 만들어 넣지 않는다.
var result = EvidenceLinker.compare(Optional.empty(), Optional.of(build));
// result.status() == UNRESOLVED, result.fields() == Set.of("analysis")
```

필수 정보를 모르면 완전한 식별자를 만들지 않고 `Optional.empty()`로 전달한다. `unknown`, `latest`, 추측한 커밋 등을 대체 값으로 채우지 않는다. 원본의 진위와 완전성은 연동 도구가 확인할 책임이며, 이 API가 문자열의 출처까지 확인하지는 않는다.

| 결과 | 의미 |
| --- | --- |
| `MATCH` | 제공한 두 빌드의 다섯 필드가 모두 같음. 실제 실행·출처 인증·분석 스키마 지원을 뜻하지 않음 |
| `MISMATCH` | 빌드 필드가 다름. `fields`에 다른 필드 이름을 반환 |
| `UNRESOLVED` | 분석 또는 실행 측 식별 정보가 없음. `fields`에 없는 쪽을 반환 |

같은 빌드를 다른 설정으로 분석하면 분석 식별자는 별개다. 비교 결과는 호출자가 선택한 분석을 그대로 보존한다. 최신 분석 자동 선택, 스키마 호환성 판단, 저장·조회·권한·보존 정책은 이 라이브러리에서 구현하지 않는다.

## 승인된 SDK로 Java 실행 이미지 만들기

Java 모듈 선언의 이름은 `evidence.contract`다. 앱의 `module-info.java`에서 `requires evidence.contract;`를 선언한다. SDK 호출을 별도 앱 모듈이 맡는 경우에는 그 모듈이 SDK를 요구하고, 진입 모듈은 호출 모듈을 요구한다. 두 앱 모듈의 JAR을 따로 만든다. 일반 클래스 경로에서는 같은 SDK JAR을 기존 방식으로 사용할 수 있다.

준비 장비에는 Python 3.9 이상과 JDK 21이 필요하다. JDK에는 `javac`, `jar`, `jlink`, `jmod`와 `jmods` 디렉터리가 있어야 한다. 네트워크와 플랫폼 체크아웃 없이 준비하려면 아래 두 스크립트를 같은 상대 경로로 작업 디렉터리에 복사한다. 미리 확보한 SDK JAR, 앱 소스, 별도로 받은 승인 릴리스 ID와 SHA-256을 이 작업 디렉터리에서 사용한다. `modules/evidence-contract.jar`는 사용자만 쓸 수 있는 작업 공간에 둔 SDK 사본이다. 대조 뒤 컴파일이 끝날 때까지 이 파일을 변경하지 않는다.

- `experiments/sdk_module_image/prepare.py`
- `jjamtong/tools/build_inventory/sdk_artifact_receipt.py`

예를 들어 `demo.app` 모듈의 `demo.app.Main`이 진입점이라면 준비 디렉터리에서 다음을 실행한다. Python의 환경 설정과 설치 패키지 경로가 복사한 스크립트를 가리지 않도록 `-E -S`를 붙인다.

```sh
python3 -E -S -B -m experiments.sdk_module_image.prepare --check-sdk \
  --sdk-jar modules/evidence-contract.jar --release-id "$SDK_RELEASE_ID" \
  --approved-release-id "$APPROVED_SDK_RELEASE_ID" --approved-sha256 "$APPROVED_SDK_SHA256" &&
"$JDK21_HOME/bin/javac" --module-path modules/evidence-contract.jar \
  -d classes src/module-info.java src/demo/app/Main.java &&
"$JDK21_HOME/bin/jar" --create --file app.jar --main-class demo.app.Main -C classes . &&
python3 -E -S -B -m experiments.sdk_module_image.prepare --java-home "$JDK21_HOME" \
  --sdk-jar modules/evidence-contract.jar --release-id "$SDK_RELEASE_ID" \
  --approved-release-id "$APPROVED_SDK_RELEASE_ID" --approved-sha256 "$APPROVED_SDK_SHA256" \
  --app-jar app.jar --main-module demo.app --output runtime
```

소비 모듈을 분리했다면 먼저 SDK를 모듈 경로에 넣고 소비 모듈을 컴파일한다. 진입 모듈을 컴파일할 때 모듈 경로에 소비 모듈 JAR과 SDK JAR을 둔다. 이미지 준비 명령에서는 진입 모듈 JAR을 `--app-jar`로 지정하고, 나머지 앱 모듈 JAR은 파일마다 `--dependency-jar`를 한 번씩 지정한다. 이 명령은 기존 부모 디렉터리에 새 출력 이름을 사용한다. 심볼릭 링크를 통해 부모를 지정하면 링크가 가리키는 실제 디렉터리에서 이미지를 준비한다. 게시 전에 요청 경로가 같은 부모를 가리키고, 새 출력 이름으로 준비한 디렉터리를 읽을 수 있는지 확인한다.

`--check-sdk`의 `VERIFIED`는 릴리스 ID와 JAR 바이트를 승인값과 대조했다는 뜻이다. 준비 명령은 JDK 모듈 파일(JMOD)과 앱·SDK JAR 사본을 하나의 모듈 경로에서 연결한다. 생성된 `java`로 SDK, 진입 모듈, 명시한 의존 모듈이 모두 들어 있는지 확인한다. 각 모듈의 이름과 `jlink`가 보고한 출처를 작업 디렉터리의 JAR 사본과 대조한다. 경로의 대소문자가 달라도 파일시스템에서 같은 파일을 가리키면 출처가 일치한다. `PREPARED`에는 SDK와 진입 모듈 JAR의 지문 및 그 출처, 승인 릴리스 ID의 지문이 포함된다. 앱 실행은 실행 장비에서 별도로 확인한다.

`--dependency-jar`에는 명시적 모듈을 담은 JAR을 지정한다. 진입 모듈을 시작점으로 `jlink`가 이 모듈을 이미지에 포함해야 한다. 명시적 모듈 이름을 확인하지 못하면 `UNSUPPORTED`와 `reason=dependency-module-unconfirmed`를 표시한다. 서비스 제공 모듈은 `uses`와 `provides` 선언만으로 이미지에서 빠질 수 있다. 이 경우처럼 지정한 모듈이 이미지에 없으면 `UNSUPPORTED`와 `reason=dependency-module-not-linked`를 표시한다. 이 명령은 `jlink --bind-services`를 사용하지 않는다.

Linux에서 한글 경로를 쓰려면 준비 장비와 실행 장비 모두 UTF-8 로캘이 필요하다. 준비 도구는 자식 프로세스에만 `LC_ALL=C.UTF-8`을 지정한다. 실행 장비에서도 UTF-8 로캘을 선택해야 한다. 예를 들어 `LC_ALL=C.UTF-8 runtime/bin/java -m demo.app`으로 실행한다.

실행 장비에는 같은 운영체제와 아키텍처에 맞춰 만든 `runtime` 디렉터리만 옮긴다. `runtime/bin/java -m demo.app`으로 앱을 시작한다. 앱이 지문을 출력하려면 이미지와 함께 보관한 진입 모듈의 원본 JAR을 읽는다.

```java
import io.jjamtong.evidence.BuildIdentity;
import java.io.IOException;
import java.nio.file.Path;

// main 안에서 호출한다. 저장소, 리비전, 빌드 ID는 앱 소유자가 제공한다.
try {
    var jar = Path.of(System.getProperty("java.home"), "evidence", "app.jar");
    var identity = BuildIdentity.fromArtifact(repository, revision, buildId, "demo.app", jar);
    System.out.println(identity.artifactSha256());
} catch (IOException deniedOrMissing) {
    System.err.println("status=UNKNOWN reason=app-artifact-unreadable");
    System.exit(1);
}
```

이 지문은 진입 모듈 JAR의 바이트를 나타낸다. 이미지나 로드된 클래스의 진위를 확인하려면 별도 근거가 필요하다. 앱 JAR과 이미지가 바뀌지 않도록 관리하는 책임은 앱 소유자에게 있다. 시스템 JDK나 저장소의 경로는 실행에 필요하지 않다.

앱 JAR이 없거나 읽을 권한이 없으면 이 예제는 표준 오류에 `status=UNKNOWN reason=app-artifact-unreadable`을 한 줄 출력하고 코드 1로 종료한다. 표준 출력은 비어 있다.

명령은 결과 한 줄을 JSON(구조화된 텍스트)으로 출력한다. 승인이나 SDK JAR이 없으면 `UNKNOWN`, 값이 다르면 `MISMATCH`를 표시한다. 파일 읽기나 출력 쓰기가 거부되면 `RESTRICTED`를 표시한다. 선택한 JDK의 `jmods` 디렉터리 목록이나 JMOD 파일을 읽을 권한이 없으면 `reason=jdk-denied`를 표시한다. 준비 도구는 `jlink`를 실행하기 전에 모듈 경로에 넣을 각 JMOD를 읽기 모드로 연다. 기존 출력은 빈 디렉터리라도 덮어쓰지 않는다.

임시 이미지와 최종 경로에서 각각 `evidence/app.jar`를 열어 전체 바이트의 SHA-256을 진입 모듈 JAR의 지문과 대조한다. 읽기가 거부되면 `RESTRICTED`와 `reason=image-app-jar-denied`를 표시한다. 지문이 달라졌으면 `PARTIAL`과 `reason=image-app-jar-sha256-mismatch`를 표시한다. 두 경우 모두 게시를 확정하지 않고 기존 이미지를 보존한다.

게시 전에는 작업 디렉터리에서 이미지의 `bin/java --list-modules`를 실행한다. 앱과 연결된 모듈이 든 `lib/modules`를 작업 디렉터리에 둔 채 이미지 디렉터리의 탐색 권한을 제거하고 새 이름으로 옮긴다. 새 경로에서 같은 디렉터리를 열 수 있을 때 탐색 권한을 돌려준다. macOS에서 이미지 디렉터리에 확장 접근 제어 목록(ACL)이 있으면 상속된 항목도 `RESTRICTED`와 `reason=output-acl`로 처리한다. 접근 차단을 확인할 수 없는 파일시스템은 `UNSUPPORTED`와 `reason=output-seal-unavailable`로 처리한다.

최종 경로에서는 `lib/modules`를 작업 디렉터리에 둔 상태에서 `bin/java`의 읽기·실행 권한을 확인한다. 앱 JAR의 지문을 대조하고 `conf`와 `lib`의 파일도 읽기 모드로 연다. 실행기를 작업 디렉터리에 잠시 옮겨 실행 권한을 제거한다. 이미지 디렉터리의 탐색을 다시 차단한 상태에서 `bin/java`를 돌려놓은 뒤 `bin`의 탐색을 차단한다. `bin`을 차단한 상태에서 이미지 디렉터리의 탐색 권한을 복원하고 `lib/modules`를 최종 경로에 둔다.

요청 경로와 실제 부모 디렉터리를 거친 경로에서 같은 모듈 저장소를 읽는다. 하위 파일의 경로가 파일시스템의 한도를 넘는 등 런타임 파일을 확인할 수 없으면 `PARTIAL`과 `reason=published-runtime-unconfirmed`를 표시한다. 요청 경로의 부모나 이미지가 바뀌면 `PARTIAL`과 `reason=published-path-unconfirmed`를 표시한다. 모듈 저장소를 읽거나 요청 경로를 다시 여는 작업이 거부되면 `RESTRICTED`와 `reason=output-denied`를 표시한다.

실행 권한을 복원하기 전에 요청 경로에서 앱 JAR의 지문을 다시 대조하고, 모듈 저장소와 앞서 확인한 `conf` 및 `lib`의 런타임 파일을 다시 연다. 읽기가 거부되거나 앞서 확인한 파일이 사라지면 게시를 되돌리는 절차로 넘어간다. 앱 JAR의 읽기가 거부됐으면 `reason=image-app-jar-denied`, 런타임 파일의 읽기가 거부됐으면 `reason=output-denied`를 기록한다. 런타임 파일이 사라졌으면 `PARTIAL`과 `reason=published-runtime-unconfirmed`를 표시한다.

요청 경로에서 같은 `bin` 디렉터리를 열고 탐색이 차단됐는지 확인한다. 디렉터리 목록에 있는 `java`의 파일 번호를 열어 둔 실행기와 대조한다. 디렉터리나 실행기가 바뀌었으면 `PARTIAL`과 `reason=published-launcher-unconfirmed`를 표시한다. macOS에서는 `bin`과 실행기의 파일 디스크립터에서 확장 ACL을 조회한다. 확장 ACL이 있으면 `RESTRICTED`와 `reason=output-acl`을 표시한다. ACL 조회가 거부되면 `RESTRICTED`와 `reason=output-denied`를, 그 밖의 이유로 ACL 유무를 확인할 수 없으면 `UNSUPPORTED`와 `reason=output-seal-unavailable`을 표시한다. 확인을 통과하면 열어 둔 실행기의 실행 권한을 복원한다. 마지막으로 열어 둔 `bin`의 탐색 권한을 복원할 때 `publication=CONFIRMED`를 기록한다. 경로와 권한은 각 검증 시점의 상태를 보여 준다. 준비 작업이 끝나면 `PREPARED`를 표시한다. 앱의 진입점은 실행 장비에서 호출한다.

게시를 확정하기 전에 실패하면 이미지 디렉터리의 탐색을 차단하고 작업 디렉터리로 되돌리려 한다. 되돌린 디렉터리가 준비한 후보와 같으면 `publication=NOT_PUBLISHED`를 표시한다. 되돌렸는지 확인할 수 없으면 `publication=UNKNOWN`을 표시한다. 이미지 디렉터리의 탐색을 다시 차단했는지 확인할 수 없으면 `seal=UNKNOWN`을 함께 표시한다. 준비 도구는 최종 검증 동안 `bin`의 탐색을 차단한다. 준비 중 다른 프로세스가 디렉터리나 권한을 변경할 수 있는 환경에서는 실패한 출력의 접근 상태를 별도로 확인해야 한다.

되돌리는 과정에서 옮긴 디렉터리가 준비한 후보인지 확인할 수 없으면 작업 디렉터리를 보존하고 `cleanup=UNKNOWN`을 표시한다. 되돌린 이미지의 `bin`이나 실행기를 처음 확인한 항목과 대조할 수 없는 경우에도 같은 상태를 표시한다. 정리하기 전에는 열어 둔 디렉터리를 기준으로 `lib`와 모듈 저장소가 제자리에 있는지 확인한다. 모듈 저장소를 작업 디렉터리에 옮겨 둔 상태라면 그 위치에서 확인한다. 심볼릭 링크를 따라가지 않고 항목의 장치 번호와 파일 번호를 대조한다.

최종 검증에서 연 모듈 저장소가 준비한 파일과 다르면 `PARTIAL`과 `reason=published-runtime-unconfirmed`를 표시한다. 읽기가 거부되어 파일을 열 수 없더라도 정리 전에 항목의 정보를 대조한다. 교체된 항목이나 확인할 수 없는 항목이 있으면 작업 디렉터리를 보존하고 `cleanup=UNKNOWN`을 표시하며 처음 실패한 사유를 유지한다. 준비한 이미지가 작업 디렉터리로 돌아왔음을 확인했다면 `publication=NOT_PUBLISHED`를 함께 표시한다. 출력이나 정리가 미확인이면 남은 후보를 실행하지 않는다. 작업 중인 프로세스가 종료된 뒤 출력 경로와 작업 디렉터리에서 각 이미지의 소유자와 기존 빌드 근거를 확인한다. 소유자가 이전 이미지를 복구한 뒤 준비 작업이 남긴 파일로 확인된 항목만 정리한다.

명령에서 JDK 경로를 지정하면 해당 경로만 검사한다. 경로를 생략하면 `JDK21_HOME`, `JAVA_HOME` 순서로 확인한다. JDK의 `jmods/java.base.jmod`는 일반 파일이어야 한다. 이름 있는 파이프(FIFO)라면 자동 탐색에서 대기 없이 다음 후보를 확인한다. 해당 경로를 직접 지정하면 `UNSUPPORTED`와 `reason=jdk-21-unavailable`을 표시한다. JDK와 모듈을 확인하는 각 명령의 제한 시간은 10초다. `jlink`로 실행 이미지를 만들 때는 최대 120초를 기다린다. 확인 도구의 응답 시간이 초과되면 도구가 종료된 뒤 다음 JDK 후보를 검사한다. 시간 초과 이후 사용할 JDK를 찾지 못했거나 도구의 종료를 확인할 수 없으면 `PARTIAL`과 `reason=tool-timeout`을 표시한다. 이 경우 이미지 작업을 시작하기 전이므로 `publication=NOT_PUBLISHED`, `cleanup=NOT_NEEDED`를 표시하고 기존 이미지를 보존한다.

운영체제가 도구에 종료 신호를 보내지 못하게 하면 출력 파이프를 닫고 최대 2초 동안 도구가 종료되는지 확인한다. 자동 탐색 중 이 시간 안에 종료가 확인되면 다음 JDK 후보를 검사한다. 시간이 지나도 종료를 확인할 수 없으면 `reason=tool-timeout`을 유지한다. 이미지 준비 단계에서 호출한 프로세스의 종료를 확인하지 못하면 준비 명령은 `publication=NOT_PUBLISHED`와 `cleanup=UNKNOWN`을 표시하고 임시 작업 디렉터리를 남긴 채 종료한다. 사용자는 해당 프로세스가 종료된 것을 확인한 뒤 남은 디렉터리를 정리한다.

별도로 승인한 구형 SDK 자동 모듈 JAR은 `jlink`에서 거부되어 `UNSUPPORTED`가 된다. 선언 이름이 중복되는 모듈도 `UNSUPPORTED`로 처리한다. 이미지 생성이 중단되거나 링커가 고른 JAR의 출처를 확인하지 못하면 `PARTIAL`을 표시한다. 준비 명령이 `SIGINT` 또는 `SIGTERM`을 받거나 의존 모듈 확인 등 준비에 호출한 Java 도구가 신호로 종료되면 `reason`은 `interrupted`다. `publication`과 `cleanup`은 게시와 임시 작업 디렉터리 정리의 확인 상태를 각각 나타낸다. 게시를 확인하거나 되돌리는 동안 도착한 중단 신호는 그 결과를 반영한 뒤 처리한다. `bin`의 탐색 권한을 복원해 게시를 확정했다면 중단 결과에도 `publication=CONFIRMED`를 표시한다. 게시와 정리를 확인한 뒤 디렉터리의 파일 디스크립터를 닫는 중에 중단되어도 `publication=CONFIRMED`, `cleanup=REMOVED`를 표시한다.

준비 스크립트의 `output_descriptor`가 관리하는 파일 디스크립터를 닫지 못하면 `descriptorClose=UNKNOWN`을 표시한다. 출력 부모와 작업 디렉터리에서 열어 둔 디스크립터가 여기에 해당한다. 앞서 실패한 작업이 있으면 기존 `reason`을 유지한다. 닫기만 실패했다면 `reason=descriptor-close-unconfirmed`를 표시한다. 정리 도중 연 하위 디렉터리를 닫지 못하면 `cleanup=UNKNOWN`을 표시한다. 잘못된 명령줄은 표준 오류에 고정된 사용법과 오류 문구를 표시하고 코드 2로 종료한다. 결과와 사용법 오류에는 원본 경로, 릴리스 ID 원문 및 도구의 원본 오류 출력을 싣지 않는다.

이미지를 최종 경로로 옮기기 전에 요청 경로가 다른 부모 디렉터리를 가리키면 `PARTIAL`과 `reason=output-location-changed`를 표시한다. 임시 작업 디렉터리의 내용은 처음 열어 둔 디렉터리를 기준으로 정리한다. 작업 경로가 바뀌거나 정리를 확인할 수 없으면 `cleanup=UNKNOWN`을 표시한다. 이미 게시를 확인한 경우에는 `PARTIAL`, `publication=CONFIRMED`를 함께 표시할 수 있다. 마지막에 빈 디렉터리를 지울 때는 이름을 사용한다. 다른 프로세스가 작업 항목을 바꾸지 않는 개인 작업 공간에서 실행하고, 준비가 끝날 때까지 출력 경로와 임시 디렉터리의 이름 및 접근 권한을 유지한다.

실험 도구는 신뢰할 수 있는 설치본의 JDK 21, 기존의 개인 작업 디렉터리, 16 MiB 이하 SDK JAR, 변경되지 않는 로컬 앱 모듈 JAR을 입력으로 받는다. 준비하는 동안 JDK 파일과 접근 권한을 고정해 둔다. JDK의 `jmods`에는 JAR이나 디렉터리로 풀어 놓은 모듈을 함께 둘 수 없다. 준비한 이미지에 실제 `lib` 디렉터리와 일반 파일인 `lib/modules`가 있어야 한다. 이 구조를 확인할 수 없으면 `UNSUPPORTED`와 `reason=image-layout-unconfirmed`를 표시한다. macOS의 `renameatx_np`와 Linux의 `renameat2`를 사용해 기존 이름을 덮어쓰지 않는다. 운영체제 또는 파일시스템이 이 동작을 지원하지 않으면 `UNSUPPORTED`와 `reason=exclusive-publication-unavailable`을 표시한다. 실행기가 사용하는 경로 목록 구분자(`:`)가 출력의 절대 경로나 심볼릭 링크를 따라간 부모 경로에 있으면 `UNSUPPORTED`와 `reason=output-path-separator`를 표시한다. 실행 장비로 옮길 때도 `:`가 없는 경로를 사용한다. 이번 로컬 시험은 macOS에서 수행했다. Linux의 실제 게시 동작과 Windows는 이번에 확인하지 못했다. 릴리스 오프라인 설치와 클래스 경로 연결은 [#331](https://github.com/DDINGJOO/JJAM-TONG/issues/331)·[#364](https://github.com/DDINGJOO/JJAM-TONG/issues/364), 배치 계측과 첫 요청 연결은 [#340](https://github.com/DDINGJOO/JJAM-TONG/issues/340)·[#338](https://github.com/DDINGJOO/JJAM-TONG/issues/338)에서 다룬다.

`JDK17_HOME`과 `JDK21_HOME`에 각 JDK를 지정하고 `TMPDIR`에는 쓸 수 있는 임시 디렉터리를 지정한다. 파일 권한 거부를 확인할 수 있도록 일반 계정에서 `python3 -E -S -B -m unittest tests.test_sdk_module_image`로 로컬 회귀 시험을 실행한다. 이 시험에서는 현재 소스에서 모듈 선언을 포함한 경우와 뺀 경우를 비교한다. 최종 경로에서 앱 JAR이나 모듈 저장소의 읽기를 거부하면 명령이 실패하고 이전 이미지가 같은 지문을 출력하는지 확인한다. 실행기를 돌려놓을 때 최종 경로의 읽기를 거부하거나, 별도의 실행 가능한 파일로 실행기를 바꾸는 경우를 시험한다. 모듈 저장소를 최종 경로에 놓은 뒤 앱 JAR, `lib/modules`, `lib/jvm.cfg`의 읽기를 각각 거부하고, `lib/jvm.cfg`가 사라지는 경우도 확인한다. 모듈 저장소 파일이나 상위 `lib` 디렉터리가 바뀐 뒤 모듈 저장소를 읽을 수 없으면, 교체한 항목이 되돌린 이미지에 남아 있는지 확인한다. 이미지 디렉터리의 탐색을 다시 차단하지 못하고 후보를 되돌리지 못해도, 최종 검증 동안 `bin`을 통해 실행기를 시작할 수 없는지 확인한다. 되돌리는 도중 같은 이름으로 들어온 이전 이미지도 정리하지 않고 보존하는지 확인한다. 또한 파일시스템의 경로 한도 때문에 최종 경로의 런타임 파일을 열 수 없는 후보는 게시하지 않고 같은 부모 디렉터리의 이전 이미지가 계속 실행되는지 확인한다. macOS에서는 탐색 권한을 부여하는 실제 상속 ACL을 적용한 경우에도 새 이름으로 실행기를 시작할 수 없는지 확인한다. 최종 경로의 실행기에 실제 실행 거부 ACL을 적용하거나 실행기의 ACL 조회가 실패하면 게시를 확정하지 않고 이전 이미지가 같은 지문을 출력하는지 확인한다.

이전 릴리스를 검증할 때는 고정 커밋 `ecf8ab5`의 객체가 있는 로컬 Git 저장소에서 `python3 -E -S -B -m unittest tests.test_sdk_module_image.SdkModuleImageTest.historical_automatic_jar`도 실행한다. 이 명령은 해당 커밋의 빌드 스크립트와 소스로 구형 JAR을 다시 만든다. 구형 JAR의 별도 승인과 클래스 경로 실행을 확인한 뒤 생성한 JAR의 지문을 출력한다.

다음 명령은 macOS의 `sandbox-exec`로 단일 앱 모듈과 분리된 앱 모듈을 각각 검증한다. 준비할 때는 체크아웃·의존성 캐시·네트워크를 차단하고, 이미지를 옮겨 실행할 때는 준비에 쓴 JDK도 차단한다. 격리 정책을 적용할 수 있는 macOS 환경에서 저장소 루트로 이동해 실행한다.

```sh
shasum -a 256 experiments/sdk_module_image/prepare.py tests/test_sdk_module_image.py &&
python3 -E -S -B -m unittest -v \
  tests.test_sdk_module_image.SdkModuleImageTest.isolated_single_module \
  tests.test_sdk_module_image.SdkModuleImageTest.isolated_split_modules
```

두 시험이 모두 통과하고 각 시험이 출력한 준비 스크립트와 시험 파일의 SHA-256이 실행 직전 값과 일치하면 해당 변경본의 격리를 확인한 것이다. 두 파일의 지문과 각 앱 JAR의 지문, 앱이 출력한 빌드 식별 정보를 같은 터미널 기록에 남긴다. macOS가 격리 정책 적용을 거부하면 그 실행의 격리 결과는 미확인이다.

## 검증 근거와 적용 경계

JDK 17·21에서 각각 23개 계약 검증을 통과했다. JDK 17로 만든 JAR을 별도 소비자 코드에서 JDK 21로 컴파일·실행한 검증도 통과했다. [실행 기록](../../../../docs/experiments/library-contract-results.json)과 [ADR 0002](../../../../docs/decisions/0002-experimental-build-identity.md)에 조건을 남긴다. 이는 기존 47개 Draft BDD의 실행 완료를 뜻하지 않는다.

최종 앱 JAR을 만든 뒤 외부 파일에 식별 정보를 남기는 방식을 적용한다. 이 외부 파일을 sidecar manifest라 부른다. 앱 내부에 최종 앱 JAR 전체의 해시를 넣으면 파일 자체가 바뀌므로, 전체 해시를 그 파일 안에 다시 넣지 않는다. 앱 소유자는 [기동 시 빌드 확인](../../../../docs/contracts/LOCAL-JAVA-STARTUP-BUILD.md)을 호출하고 승인 명세와 현재 읽기 결정을 제공한다. 해시를 계산하는 동안 파일이 바뀌지 않아야 한다.

별도 MSA 대상에 JAR을 적용한 [로컬 검증 결과](../../../../docs/experiments/LOCAL-MSA-TARGET.md)를 남겼다. 후속 [자동 메서드 분석·OTel 실행 연결](../../../../docs/experiments/METHOD-OBSERVABILITY-RESULTS.md)은 별도 도구에서 비교하며 [T25 #44](https://github.com/DDINGJOO/JJAM-TONG/issues/44)로 관리한다. 이 계약 JAR 자체에는 분석기·계측 agent를 포함하지 않는다.
