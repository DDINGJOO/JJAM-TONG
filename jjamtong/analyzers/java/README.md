# Java call-analysis comparison adapters

Experimental local CLI for **two separate kinds of static evidence**. This is not a product dependency decision or a guarantee of all Java calls.

| Adapter | Pinned version | Meaning |
| --- | --- | --- |
| JavaParser + SymbolSolver | 3.28.2 | The declaration selected by source-level method resolution. An interface declaration is not an implementation call. |
| WALA core/util/shrike | 1.9.0 | CHA (class hierarchy analysis) possible callees reachable from a configured `main`, or explicit synthetic roots in Boot mode. Candidates are not observed execution. |

The tool emits JVM method descriptors, including return types, and module/class/name/descriptor keys. Source declarations, bytecode-generated methods and constructors can differ. No trace data is created here.

## Build and verify

The build uses `maven:3.9.9-eclipse-temurin-21` pinned by its multi-platform SHA-256 digest and an isolated `.local/method-analysis-m2` cache. Docker pulls that exact image when it is not cached, including on a fresh CI runner. It reads published Maven Central binaries and compiles this adapter with `--release 17`.

```sh
python3 jjamtong/analyzers/java/build.py
python3 jjamtong/analyzers/java/verify.py --java-home /path/to/jdk17
python3 jjamtong/analyzers/java/verify.py --java-home /path/to/jdk21
```

`build.py` compiles the oracles; `verify.py` executes call, Boot archive-boundary, source-location and bounded-publication oracles. Maven's package success alone does not mean the oracle ran. The test compiles a tiny synthetic source/JAR pair, checks private/self calls, distinct overload descriptors, nested reference arrays and bounded generic erasure, both interface implementation candidates in WALA, reflection and native gaps, byte-for-byte deterministic output, actual scope exclusion, and failure on empty results. Temporary oracle inputs are deleted after execution.

Build products are `target/java-call-analysis-0.1.0.jar`, `target/dependency/*.jar` and `target/dependency-sha256.json`. The CLI is a plain JAR plus classpath, not a fat JAR or agent. WALA **source builds** have different toolchain requirements; no JDK 27 is needed to run the published WALA 1.9.0 binaries used here. Default plain-JAR mode accepts target classfile major versions at most 61 (Java 17). Experimental Boot mode requires JDK 21 and accepts non-preview application classfiles through major 65; see [actual local Boot evidence](../../../docs/experiments/BOOT-METHOD-EVIDENCE.md).

## Analyze controlled local inputs

```sh
python3 jjamtong/analyzers/java/analyze.py \
  --java-home /path/to/jdk17 \
  --source-root /path/to/target/src/main/java \
  --artifact /path/to/target/plain.jar \
  --module method-fixture \
  --metadata /path/to/build-identity.json \
  --output /path/to/methods.json
```

The metadata input is a caller-controlled JSON object, copied under `metadata`. The integration layer owns validation of its repository/revision/build/module/artifact identity. Input source/JAR digests are computed before and after both analyses to reject concurrent input changes. They do not prove that the JAR was compiled from that source; the caller must check its build manifest.

Actual filter options (aliases in parentheses):

- `--include-package fixture.board` (`--include-prefix fixture.board.`): include that package and descendants; an exact class also matches. Default `fixture.board`.
- `--exclude-package fixture.board.excluded` (`--exclude-prefix`): repeatable package or exact-class exclusion. Default `fixture.board.excluded` if none is supplied. Supplying an exclusion replaces that default list.
- `--entrypoint fixture.board.Main` (`--entry-class`): an application class with exactly one public static `main(String[])` entrypoint. Default `fixture.board.Main`.

Exclusion filters the reported method inventory and edges in both adapters. WALA still builds the class hierarchy from the full JAR, so excluded classes can affect resolution. The `excluded` array records declarations and resolved call targets that fall outside reporting scope. Configuration is included in `scope`, `entrypoints` and the WALA policy fields. For example, excluding `fixture.board.CachedRepository` removes its methods and edges from the included graph.

The runner gives the JVM `-Xmx1g` and a 60-second deadline. Output has a 10 MiB limit and is atomically published only after both adapters succeed. A failure preserves any previous output file; callers must check the process exit status and must not treat that old output as a new result. An empty included method or call result is a failure. Default input must be a plain JAR. Explicit Boot mode is described below. No arbitrary target application code is executed by the analysis CLI.

Adapter `0.2.1` separates direct source parsing from cached type lookup. Direct parsing retains tokens and exact source positions; lookup parsing disables token/comment storage and passes a 32-entry limit to `JavaParserTypeSolver`. Both use the same language level, classpath solver and symbol resolver. The count limit applies to lookup-cache entries, **not total AST size, JVM heap, RSS or whole-process memory**. It does not limit WALA memory. Smaller caches may repeat parsing; 32 is a measured local policy, not a universal optimum. The policy change increments the adapter version and changes the producer JAR fingerprint used by exact-input reuse.

[Measured results and reproduction](../../../docs/experiments/JAVA-PARSER-MEMORY.md) cover source locations, renamed layouts, JDK 17/21 and synthetic scale inputs. [ADR 0009](../../../docs/decisions/0009-java-parser-retention.md) records rejected settings and the decision boundary. In adapter `0.2.1`, the output limit was checked after serialization and did not pre-bound serialization memory.

Adapter `0.2.2` streams the existing v1 JSON through a UTF-8 byte-limited output to a sibling temporary file. The 10 MiB budget includes the terminal newline and is checked during serialization; the encoder must close successfully before atomic replacement. It avoids an additional whole-output JSON String and UTF-8 byte array, but still retains the analysis Map and does not bound heap/RSS. The adapter version and producer JAR fingerprint change. [Real synthetic verification and remaining migration work](../../../docs/experiments/JAVA-RESULT-PUBLICATION.md) distinguish this v1 fix from the bundle/consumer/DB/UI work in #68.

Adapter `0.2.3` introduced compact v1 JSON through a publication-only Gson instance. `Model.JSON` retains its existing pretty configuration because it also orders analysis records. The terminal newline, streaming 10 MiB cap, atomic replacement and input checks remain. Existing pretty files remain readable; actual file hashes are recomputed, and the changed provenance version distinguishes new logical indices. [Actual 401,023-line old/new integration](../../../docs/experiments/JAVA-COMPACT-INTEGRATION.md) verifies full JSON/source-position parity with a commit-pinned historical producer, index persistence, PostgreSQL and real browser flows. Its saved OTLP inputs are explicitly synthetic QA records. The result does not establish enterprise capacity, live trace ingestion or large-module GitHub Actions support.

## 제한망에서 승인된 분석기 실행

제한망에서 빌드 서버나 플랫폼 체크아웃 없이 어떤 Java 메서드가 선언됐고 어디서 호출될 수 있는지 어떻게 확인할까? 승인받은 배포본으로 고객 소스와 JAR을 분석하고, 결과에 남은 입력 지문과 해석 공백을 확인한다. 결과는 기존 도구가 읽을 수 있는 버전 1(v1) JSON 형식으로 저장한다. [작업 #336](https://github.com/DDINGJOO/JJAM-TONG/issues/336)

macOS나 Linux에서 Python 3.9 이상과 Java 개발 도구 모음(JDK) 17 또는 21을 사용한다. 실행기는 파일을 열고 경로를 확인할 때 운영체제 인터페이스 표준인 POSIX의 파일 접근 기능을 사용한다. 배포본에는 실행기 `analyze.py`, 분석기 JAR과 실행에 필요한 의존 JAR, 각 파일의 SHA-256 지문을 담은 승인 목록 `approval.json`이 들어 있다. 승인 담당자는 배포 이름과 파일별 지문을 검토한 뒤 **승인 목록 자체의 지문을 별도 경로로** 전달한다. [실행 환경과 승인 목록 검사](analyze.py)

### 공급자가 승인 목록과 검토용 지문 만들기

의존 디렉터리에는 이번 배포에 넣을 JAR만 둔다. 다음 명령은 로컬 JDK로 분석기를 컴파일하고 새 디렉터리에 배포 후보를 묶은 뒤 승인 목록의 지문을 출력한다.

```sh
python3 -B -m jjamtong.analyzers.java.build --offline \
  --java-home "$JDK17_HOME" --dependencies "$JJAMTONG_ANALYZER_DEPENDENCIES" \
  --output /path/to/new-bundle --release 0.2.4-offline.2-customer
```

오프라인 분석기 버전은 `0.2.4-offline.2`다. 같은 버전의 분석기 JAR을 이미 빌드했다면 [offline_bundle.py](offline_bundle.py)에 의존 JAR과 함께 지정해 배포 후보를 만들 수 있다. 배포본을 교체할 때는 실행기와 분석기 JAR을 함께 묶어 새로 승인받는다.

### 승인 지문을 대조하고 고객 소스와 JAR 분석하기

승인받은 파일은 다른 사용자가 수정할 수 없는 위치에 둔다. `APPROVED_SHA256`에 별도로 받은 지문을 소문자 16진수 64자리로 설정하고, 실행 전에 신뢰하는 Python으로 승인 목록과 실행기의 지문을 대조한다.

```sh
bundle=/path/to/approved-bundle
python3 -I -S -B - "$bundle" "$APPROVED_SHA256" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

bundle = Path(sys.argv[1])
manifest = (bundle / "approval.json").read_bytes()
if hashlib.sha256(manifest).hexdigest() != sys.argv[2]:
    raise SystemExit("approval manifest fingerprint mismatch")
launcher = (bundle / "analyze.py").read_bytes()
if hashlib.sha256(launcher).hexdigest() != json.loads(manifest)["launcherSha256"]:
    raise SystemExit("launcher fingerprint mismatch")
PY
```

지문이 일치하면 `--input-root`를 기준으로 세 경로를 지정한다. `--source-root`에는 소스 디렉터리를, `--artifact`와 `--metadata`에는 각각 일반 JAR과 빌드 메타데이터 파일을 넘긴다. 메타데이터는 UTF-8 JSON 객체여야 한다. JSON에서 허용하지 않는 `NaN`과 유한한 부동소수점 범위를 넘는 `1e400` 같은 소수점·지수 표기는 `unsupported`로 처리한다. 이 파일로 v1 결과의 색인까지 만들려면 다음 항목을 넣는다. [v1 색인에서 검사하는 항목](../../tools/method_evidence/README.md)

- `repository`, `revision`, `build`, `module`에는 저장소, 소스 리비전, 빌드, 모듈을 식별하는 문자열을 넣는다. `module`은 실행 인수의 `--module`과 일치해야 한다.
- `artifactSha256`에 실제 JAR의 SHA-256 지문을 기록한다. `sourceState`는 빌드 소스가 깨끗한 상태임을 확인한 뒤 `clean`으로 기록한다.
- `sourceFiles`에는 지정한 소스 루트 아래의 모든 `.java` 파일을 나열한다. 각 항목의 `path`는 소스 루트 기준 상대 경로, `sha256`은 해당 파일의 지문이다.

`--output-dir`로 지정할 디렉터리는 미리 만들고 입력·배포본·JDK 경로와 분리한다. 아래 예는 `code`를 소스 루트로 쓰고 `dispatch.entry.Terminal`의 `main`을 진입점으로 선택한다. `--exclude-package`로 제외 범위를 반복 지정할 수 있다. 생략하면 Java 플랫폼 패키지인 `java`를 제외한다.

```sh
python3 -I -S -B "$bundle/analyze.py" --offline \
  --approval-sha256 "$APPROVED_SHA256" --java-home "$JDK17_HOME" \
  --input-root /path/to/customer-project --source-root code \
  --artifact artifacts/dispatch.jar --metadata metadata.json \
  --module parcel --include-package dispatch --entrypoint dispatch.entry.Terminal \
  --output-dir /path/to/results --output methods.json
```

실행기는 승인 목록에 적힌 JAR을 결과 디렉터리 아래 임시 작업 공간에 복사하고 지문을 대조한다. Java는 이 JAR만 클래스 검색 경로에 올리고 고객 JAR은 정적 분석 입력으로 읽는다. `--input-root` 자체가 심볼릭 링크이면 실제 디렉터리로 해석한다. 그 아래에서 지정한 입력 경로와 소스 트리의 심볼릭 링크는 허용하지 않는다.

실행기는 결과 디렉터리와 보호할 디렉터리의 실제 식별자를 상위 경로까지 비교한다. 대소문자 표기가 다르더라도 두 경로가 같은 디렉터리를 가리키거나 한쪽이 다른 쪽의 하위에 있으면 `rejected`를 반환한다. 기존 결과 경로가 심볼릭 링크나 하드 링크여도 마찬가지다. 운영자는 실행 중 경로를 바꿀 수 있는 사용자를 제한하고 고객 환경에서 파일과 네트워크를 격리해야 한다. [경로와 결과 파일 검사](analyze.py)

두 분석기를 실행하기 전에 JAR의 모든 클래스 파일을 바이트로 읽는다. 진입점에서 도달할 수 없거나 패키지 범위에서 제외한 클래스도 검사한다. 내부 이름과 JAR 항목 경로, `Code` 속성 길이, 명령어와 피연산자의 형식, 분기 대상과 예외 처리 범위의 경계를 확인한다. 이 검사는 클래스 정의나 실행 없이 이루어지며 스택 타입의 흐름, 참조 타입의 존재, 런타임 연결 가능성은 검사 범위 밖이다. [클래스 파일 검사](src/main/java/io/jjamtong/analysis/OfflineInputCheck.java)

### 종료 코드로 새 결과의 저장 여부 판단하기

실행기는 상태를 표준 출력에 JSON 한 줄로 남긴다. 종료 코드가 0일 때만 새 결과가 저장되며, 오류로 종료하면 이전 결과가 유지된다.

| 상태 | 종료 코드 | 의미 |
| --- | --- | --- |
| `partial` | 0 | 메서드 목록과 해석 공백을 v1으로 저장했다. 호출 후보가 0건이어도 공백을 읽을 수 있다. |
| `complete-with-limitations` | 0 | 두 분석기가 메서드와 호출 후보를 저장했다. 정적 분석의 한계는 v1의 `limitations`에 남는다. |
| `unknown` | 3 | 승인 정보나 필수 경로가 빠졌거나 지문이 일치하는 승인 목록을 JSON으로 해석할 수 없다. |
| `unsupported` | 4 | JDK 버전이나 입력 형식이 지원 범위 밖이다. 소스 루트 자리에 일반 파일을 지정하거나 JAR·메타데이터 자리에 디렉터리를 지정하면 이 상태로 종료한다. |
| `rejected` | 5 | 승인 지문이 일치하지 않거나 경로가 겹친다. 허용하지 않는 결과 경로나 소스 트리 안에서 발견한 심볼릭 링크도 여기에 해당한다. |
| `failed` | 1 또는 124 | 읽기·쓰기 거절, Java 분석 실패, 결과 JSON 검사 실패, 출력 상한 초과는 1이다. Java 프로세스가 60초를 넘기면 124로 종료한다. |

분석기는 Java 17 소스와 미리보기 기능을 쓰지 않은 Java 17 이하 클래스 파일(주 버전 45~61)을 지원한다. 일반 JAR은 단일 릴리스만 지원한다. JAR 항목은 암호화하지 않아야 하며, 무압축 저장과 DEFLATE 압축을 허용한다. ZIP 플래그 값에 관계없이 중앙 디렉터리의 항목 이름과 주석은 UTF-8로 읽을 수 있어야 한다. 항목 이름이 중복되거나 클래스 압축 데이터, 내부 이름, 파일 구조 또는 명령어 검사에 실패하면 `unsupported`를 반환한다.

승인 목록의 크기 상한은 1 MiB다. 고객 JAR은 256 MiB와 항목 20,000개까지 받으며, 압축을 푼 클래스 데이터는 파일당 4 MiB와 합계 32 MiB로 제한한다. Java 프로세스의 힙 상한은 1 GiB이며 최종 JSON은 마지막 줄바꿈까지 포함해 10 MiB 이하여야 한다. [실행기 설정](analyze.py)

`methods.json`의 `input`에 고객 JAR, 소스 트리, 메타데이터, 설정의 지문이 남는다. `provenance.offlineApproval`의 배포 이름과 지문을 승인 파일과 대조할 수 있다. `provenance.dependencyMode`의 `offline-supplied-runtime-jars`는 공급 측이 준비한 JAR을 실행에 사용했다는 뜻이다. 승인 파일의 `dependencies`에서 각 JAR의 이름과 지문을 확인한다. 배포 파일의 입수 경로는 공급 측 기록에서 확인한다.

결과의 `metadata`에는 중첩 객체와 배열의 숫자도 입력에 적힌 자릿수와 지수 그대로 기록한다. 예를 들어 `1e-400`은 `0`으로 바뀌지 않으며, 자릿수가 긴 정수와 소수도 JSON 숫자로 남는다. [기존 v1 실행 결과와 대조하는 시험](../../../tests/test_analyzer_offline_run.py)

`provenance.offlineConfig`는 설정 지문을 계산한 원본이다. `tools.javaparser`에서 소스 선언과 소스에서 확인한 호출을, `tools.wala`에서 진입점으로부터 도달할 수 있는 정적 호출 후보를 읽는다. 두 분석기 모두 `unresolved` 배열에 해석 공백을 남긴다.

### 합성 프로젝트의 v1 결과에서 메서드 선언 조회하기

저장소 루트에서 기존 JDK와 런타임 의존 JAR 디렉터리를 사용한다. 아래 준비 명령은 구조와 진입점이 다른 두 프로젝트를 컴파일하고, 실행 예제와 같은 `bundle`, `parcel`, `signals`, `result` 디렉터리를 만든다.

```sh
mkdir -p experiments/results
trial=$(mktemp -d experiments/results/analyzer-offline.XXXXXX)
APPROVED_SHA256=$(python3 -B -m experiments.analyzer_offline.prepare_inputs \
  --java-home "$JDK17_HOME" --dependencies "$JJAMTONG_ANALYZER_DEPENDENCIES" \
  --output "$trial/release")
```

재현 예에서는 생성한 후보의 지문을 그대로 사용한다. 고객 배포에서는 승인 담당자가 별도로 전달한 지문을 쓴다. 위의 대조 예제에 `bundle="$trial/release/bundle"`을 지정한 뒤 다음 명령을 실행한다.

```sh
bundle="$trial/release/bundle"
project="$trial/release/parcel"
result="$trial/release/result"
python3 -I -S -B "$bundle/analyze.py" --offline \
  --approval-sha256 "$APPROVED_SHA256" --java-home "$JDK17_HOME" \
  --input-root "$project" --source-root code --artifact artifacts/dispatch.jar \
  --metadata metadata.json --module parcel --include-package dispatch \
  --entrypoint dispatch.entry.Terminal --output-dir "$result" --output methods.json
```

JDK 17로 이 합성 프로젝트를 분석하면 `{"status": "partial", "output": "methods.json"}`이 나온다. 두 분석기는 `dispatch.ops.Rate.compute`를 호출 후보로 남기고, 실행 시 문자열로 지정할 클래스는 `reflection-target-not-inferred`로 기록한다. 기존 v1 소비자로 색인을 만들고 대상 메서드의 선언을 조회한다. 합성 예의 `metadata.json`에는 소비자가 검사할 소스 목록과 지문이 포함되어 있다.

```sh
mkdir "$result/index"
python3 -B -m jjamtong.tools.method_evidence index \
  --analysis "$result/methods.json" --manifest "$project/metadata.json" \
  --artifact "$project/artifacts/dispatch.jar" --sources "$project/code" \
  --store "$result/index" --run-id restricted-parcel
python3 -B -m jjamtong.tools.method_evidence declaration \
  --store "$result/index" --run-id restricted-parcel --module parcel \
  --class-name dispatch.ops.Rate --name compute --descriptor '(I)I'
```

조회 응답에는 `status`에 `MATCHED`가, `javaparser`와 `wala`에 각각 `WITH_BODY`가 표시된다. 분석 후 소스 내용을 바꾸면 조회 도구는 `Analysis source bytes mismatch`를 반환하고 새 색인 생성을 거부한다.

### 승인한 색인에서 직접 호출 조회하기

직접 호출 조회에는 별도로 승인한 빌드 식별자, 분석 실행 ID, 색인 지문과 표시할 소스 경로가 필요하다. 아래 합성 예에서는 방금 만든 색인에서 빌드와 색인 승인값을 가져오고 호출 지점과 대상 선언의 경로만 표시하도록 승인한다. 실제 운용에서는 조회 전에 승인 담당자에게 이 값과 표시 범위를 받는다. [색인과 소스 표시 승인 방법](../../tools/method_evidence/README.md#승인한-색인에서-직접-호출과-선언-찾기)

```sh
index_file="$result/index/restricted-parcel.json"
INDEX_APPROVAL=$(python3 -B - "$index_file" "$project/code" <<'PY'
import json
from pathlib import Path
import sys

from jjamtong.tools.method_evidence.evidence import approve_source_display

index = json.loads(Path(sys.argv[1]).read_bytes())
approval = {key: index[key] for key in ("buildIdentity", "analysisRunId", "indexSha256")}
paths = ["dispatch/entry/Terminal.java", "dispatch/ops/Rate.java"]
approval["sourceDisplay"] = approve_source_display(index, sys.argv[2], paths)
print(json.dumps(approval))
PY
)
python3 -B -m jjamtong.tools.method_evidence.static_call_map \
  --approval "$INDEX_APPROVAL" --method parcel dispatch.entry.Terminal main '([Ljava/lang/String;)V' \
  < "$index_file"
```

응답은 `PARTIAL`이며 `calls`에 `Rate.compute`와 승인한 두 파일의 호출·선언 위치가 나온다. 문자열로 정하는 클래스의 해석 공백은 `UNRESOLVED_CALL_OR_DECLARATION`으로 남는다. 해석 공백만 있고 호출 후보가 없는 색인은 직접 호출 조회에서 `UNKNOWN`과 `JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE`을 반환한다. 공백 자체는 메서드 선언 조회에서 확인할 수 있다.

직접 호출 조회는 오프라인 분석기 버전과 실행 환경, 승인 지문의 형식, 분석 설정과 입력 지문의 일관성을 확인한다. 필수 출처가 빠지거나 값이 모순되면 `INVALID_INDEX_PROVENANCE`와 종료 코드 2를 반환하며 호출 목록을 생략한다. 승인 목록과 배포 파일의 원본 대조는 분석 실행 단계에서 수행한다. 호출 순환 조회와 서로 다른 WALA 정책 간 비교에는 별도 호환성 검증이 필요하다. [직접 호출 조회의 출처 검사](../../tools/method_evidence/static_call_map.py)

### 회귀 시험에서 입력 오류와 결과 보존 확인하기

읽기 전용 체크아웃에서도 시험을 실행할 수 있다. `JDK17_HOME`, `JDK21_HOME`, `JJAMTONG_ANALYZER_DEPENDENCIES`를 설정하면 임시 디렉터리에서 두 프로젝트를 빌드한 뒤 실제 색인에서 선언과 직접 호출을 조회한다. `-k offline_call_provenance`는 출처가 빠지거나 모순된 색인의 조회가 거부되는지 확인한다. 손상된 클래스는 ZIP의 순환 중복 검사값(CRC)과 JAR 지문이 유효해도 `unsupported`로 끝나며, 이전 결과가 남는지 시험한다. 대소문자 별칭을 확인하려면 대소문자를 구분하지 않는 볼륨에서 `-k alias`를 붙인다. [회귀 시험](../../../tests/test_analyzer_offline_run.py)

```sh
python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v
python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v -k v1_consumer -k offline_call_provenance
python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v -k input_path_types -k read_and_write_denial
python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v -k zip_headers -k non_finite
python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v -k metadata_number_precision
python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v \
  -k entry_name_encoding -k entry_comment_encoding -k dependency_provenance
JJAMTONG_TEST_OFFLINE_TIMEOUT=1 python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v
```

격리 정책을 적용할 수 있는 macOS 호스트에서는 같은 명령에 격리 검증을 켠다. 빌드와 분석을 각각 격리한 뒤, 두 작업에서 체크아웃과 캐시를 읽을 수 없는지, 네트워크 정책이 적용됐는지 확인한다.

```sh
JJAMTONG_TEST_OFFLINE_ISOLATION=1 JJAMTONG_TEST_OFFLINE_TIMEOUT=1 \
  python3 -B -m unittest discover -s tests -p test_analyzer_offline_run.py -v
```

## Experimental Spring Boot input

Add both `--artifact-format spring-boot --entrypoint-policy all-included-methods` on JDK 21, with an explicit `--include-package`. The default remains `plain`/`main`; mixed policies are rejected. The adapter extracts only `BOOT-INF/classes` as Application and uses nested `BOOT-INF/lib/*.jar` as JavaParser type solvers and WALA Extension libraries. Calls to resolved library methods are recorded under `excluded`, even when the library shares the application's include prefix. This does not model Spring route registration, bean selection, proxies or library callbacks. All included non-native/non-abstract methods, including constructors, class initializers and generated/bridge methods, become **hypothetical CHA roots**, not observed entrypoints.

The extraction boundary limits the original JAR to 256 MiB, outer entries to 20,000, each application class to 4 MiB, total application classes to 32 MiB, nested JARs to 256 with 64 MiB each and 256 MiB total. These nested-JAR byte limits do not cap their internal decompressed content; the JVM heap and deadline remain the outer analysis budgets. Preview classes, duplicate/unsafe entries and unsupported application bytecode fail. The Python parent owns the scratch directory and removes it even after a JVM timeout. No application code is executed during static analysis.

For a separately built clean Playground module, use `python3 -m jjamtong.tools.boot_evidence --help`. It validates checkout/build sidecar/source hashes and creates an immutable method index. [Local reproduction and results](../../../docs/experiments/BOOT-METHOD-EVIDENCE.md) show actual HTTP/OTel/DB verification. This path does not change the existing GitHub fixture bundle v1 contract.

## Output contract

```json
{
  "schema": "jjamtong.methods.v1",
  "status": "complete-with-limitations",
  "module": "method-fixture",
  "metadata": {},
  "input": {
    "artifactSha256": "...",
    "classInputSha256": "...",
    "sourceTreeSha256": "...",
    "metadataInputSha256": "..."
  },
  "scope": {"includePackage": "fixture.board", "excludedPackages": ["fixture.board.excluded"]},
  "provenance": {},
  "tools": {
    "javaparser": {
      "version": "3.28.2",
      "kind": "declaration-resolution",
      "methods": [{"module": "method-fixture", "class": "fixture.board.Service", "name": "handle", "descriptor": "(Ljava/lang/String;)Ljava/lang/String;", "native": false, "abstract": false, "hasBody": true, "source": "fixture/board/Service.java", "line": 10}],
      "calls": [{"caller": {"module": "method-fixture", "class": "fixture.board.Service", "name": "handle", "descriptor": "(Ljava/lang/String;)Ljava/lang/String;"}, "target": {"module": "method-fixture", "class": "fixture.board.Service", "name": "hidden", "descriptor": "(Ljava/lang/String;)Ljava/lang/String;"}, "kind": "declared-call", "source": "fixture/board/Service.java", "line": 11}],
      "unresolved": [],
      "excluded": []
    },
    "wala": {
      "version": "1.9.0",
      "algorithm": "CHA",
      "reflectionPolicy": "not-inferred",
      "entrypoints": [],
      "methods": [],
      "calls": [],
      "unresolved": [],
      "excluded": []
    }
  },
  "limitations": []
}
```

This is an illustrative shape, not a successful empty result. WALA methods use the same four key fields plus `native`, `abstract`, `hasBody` and `reachable`; its calls use `kind: possible-call` and `bytecodeIndex`. JavaParser constructor edges use `declared-constructor-call`. In plain mode, `classInputSha256` identifies the supplied JAR, identical to `artifactSha256`. Boot mode records a deterministic derived application-classes JAR digest and an optional `input.dependencyArtifacts` list of exact `BOOT-INF/lib` entry names and SHA-256 values. The original deployment JAR remains `artifactSha256`. `sourceTreeSha256` hashes sorted relative `.java` paths plus each file SHA-256. Same inputs/configuration/JVM yield sorted deterministic JSON without timestamps or absolute source paths.

Adapter `0.2.4` distinguishes ordinary bodyless declarations, missing evidence and resolved targets outside the reported graph. [Producer diagnosis #229](https://github.com/DDINGJOO/JJAM-TONG/issues/229)

| Evidence | Where to read it |
| --- | --- |
| Resolved abstract class or interface method | `methods` with `abstract: true` and `hasBody: false`. JavaParser can still report a declared call to it. |
| Known call target outside reporting scope | `excluded` with the caller, resolved target and source or bytecode location. Reasons are `excluded-package-call`, `outside-include-package-call`, or `non-application-call` when the package matches but the declaring type belongs outside the analyzed source or application bytecode. If WALA has no application candidates, this may identify the resolved declaration only. |
| Call resolution or candidate gap | `unresolved` retains JavaParser's failure type and source location or WALA's `no-included-CHA-target`. For that WALA reason, `target` is the symbolic bytecode reference. The declaration may be missing or there may be no concrete CHA candidate. |

JavaParser checks the resolved declaring type against the selected source files. An explicit call to a source type's implicit constructor can appear in `calls` even when the constructor lacks a source declaration in `methods`. Reflection targets and native bodies remain in `unresolved`. JavaParser also records lambda and method-reference gaps. Initializers, constructor chaining, generated methods and bridge methods can differ between source and bytecode. WALA inventories unreachable application methods and reports CHA edges reachable from the configured roots. A missing edge leaves runtime behavior undetermined. Per-site diagnostics count toward the same 10 MiB output limit.

## Upstream evidence and licenses

`dependency-provenance.json` records the exact direct binary hashes, upstream commits, official POM hashes and original license hashes. `build.py` checks the direct binary hashes and generates the full resolved dependency hash manifest. The JavaParser Apache-2.0 option is selected from its dual-license declaration; WALA is EPL-2.0. Gson 2.14.0 is WALA's existing runtime dependency, promoted to compile scope for JSON I/O.

API implementations were checked against the pinned originals: [JavaParser method descriptors](https://github.com/javaparser/javaparser/blob/e72889831e5e06532f2185ec9ae16531237f9f69/javaparser-core/src/main/java/com/github/javaparser/resolution/declarations/ResolvedMethodDeclaration.java), [WALA CHA constructors, initialization and reachability](https://github.com/wala/WALA/blob/ab3bd3b2b9291e047b203cddd248cbbcfcff6f1e/core/src/main/java/com/ibm/wala/ipa/callgraph/cha/CHACallGraph.java), and [WALA binary scope loading](https://github.com/wala/WALA/blob/ab3bd3b2b9291e047b203cddd248cbbcfcff6f1e/core/src/main/java/com/ibm/wala/core/util/config/AnalysisScopeReader.java). The license originals are [JavaParser Apache-2.0](https://github.com/javaparser/javaparser/blob/e72889831e5e06532f2185ec9ae16531237f9f69/LICENSE.APACHE) and [WALA EPL-2.0](https://github.com/wala/WALA/blob/ab3bd3b2b9291e047b203cddd248cbbcfcff6f1e/LICENSE).

Nested descriptors use binary class names (`Outer$Inner`) rather than the upstream reference descriptor’s qualified-name substitution; arrays and erased generic bounds are checked against compiled WALA descriptors. See pinned [ResolvedReferenceType](https://github.com/javaparser/javaparser/blob/e72889831e5e06532f2185ec9ae16531237f9f69/javaparser-core/src/main/java/com/github/javaparser/resolution/types/ResolvedReferenceType.java) and [ResolvedTypeVariable](https://github.com/javaparser/javaparser/blob/e72889831e5e06532f2185ec9ae16531237f9f69/javaparser-core/src/main/java/com/github/javaparser/resolution/types/ResolvedTypeVariable.java).
