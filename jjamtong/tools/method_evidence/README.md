# 버전별 메서드 근거 연결 도구

정적 분석 결과와 실제 OTel span을 **지정한 빌드·분석 실행에만 연결하는 로컬 실험 CLI**다. Python 표준 라이브러리만 사용한다. [Java 빌드 계약](../../sdk/java/evidence-contract/README.md)의 다섯 식별 필드를 따르며, 제품 API·인증·보존 서버는 구현하지 않는다.

`span`은 한 작업의 추적 기록이다. 정적 호출 후보와 span의 부모 관계를 따로 보관한다. 부모 관계는 전달된 실행 문맥이며 동기 메서드 호출의 증명으로 바꾸지 않는다.

## 색인 생성과 정확한 이력 조회

저장소 루트에서 실행한다. 경로는 별도 대상 프로젝트에서 만든 실제 입력으로 지정한다.

```sh
python3 -m jjamtong.tools.method_evidence index \
  --analysis "$ANALYSIS_JSON" --manifest "$MANIFEST_JSON" \
  --artifact "$APP_JAR" --sources "$EFFECTIVE_SOURCES" \
  --store .local/method-indexes --run-id analysis-A

python3 -m jjamtong.tools.method_evidence query \
  --store .local/method-indexes --run-id analysis-A \
  --log "$OTLP_LOG" --trace-id "$TRACE_ID" \
  --telemetry-config "$TELEMETRY_CONFIG_SHA256"

python3 -m unittest jjamtong.tools.method_evidence.test_evidence -v
```

색인을 만들 때 실제 JAR·소스 파일 해시와 clean 상태의 빌드 manifest를 대조한다. manifest는 빌드 정보를 담은 외부 파일이다. 다섯 필드는 `repository`, `revision`, `build`, `module`, `artifactSha256`이다. 분석 실행 ID, 분석 도구·스키마·설정, 색인 해시도 함께 보관한다. 동일 ID에는 덮어쓰지 않고 완성된 파일을 원자적으로 공개한다. `latest`를 자동 선택하지 않으며, 없는 이력은 `HISTORY_NOT_COLLECTED`로 반환한다.

이 대조는 **호출자가 제공한 manifest와 로컬 파일의 일치**를 확인한다. 빌드 출처를 인증하거나 원격 프로세스가 그 JAR을 실행한다는 사실까지 입증하지 않는다.

## 승인한 색인에서 직접 호출과 선언 찾기

데이터베이스 없이 [`#6`의 빌드·분석 출처](https://github.com/DDINGJOO/JJAM-TONG/issues/6)를 확인할 때는 읽기 승인된 `jjamtong.method-index.v1` 색인 한 개를 표준 입력으로 넘긴다. `--method`에는 모듈, 클래스의 JVM(Java 가상 머신) 바이너리 이름, 메서드 이름, 서술자를 순서대로 적는다. 서술자는 인수와 반환 타입을 구별한다. 예를 들어 `'(I)V'`는 정수 인수 하나를 받고 값을 반환하지 않는 메서드다.

체크아웃의 루트에서 아래 스크립트를 실행한다. 스크립트가 Python을 `-B`로 시작하므로 `PYTHONPYCACHEPREFIX`가 쓰기 가능한 디렉터리를 가리켜도 바이트코드 캐시를 만들지 않는다.

```sh
sh jjamtong/tools/method_evidence/run_static_call_map.sh \
  --approval "$APPROVAL_JSON" \
  --method "$MODULE" "$CLASS" "$METHOD" "$DESCRIPTOR" \
  < "$APPROVED_INDEX"
```

Python 모듈을 직접 실행할 때는 같은 인수와 표준 입력을 `python3 -B -m jjamtong.tools.method_evidence.static_call_map` 또는 `PYTHONDONTWRITEBYTECODE=1 python3 -m jjamtong.tools.method_evidence.static_call_map`에 전달한다. 두 시작 설정을 모두 생략하면 Python이 조회 승인 검사 전에 캐시를 기록할 수 있다.

`--approval`에는 조회할 색인과 별도로 승인한 `buildIdentity`, `analysisRunId`, `indexSha256`을 JSON 객체로 전달한다. 아래는 승인 형식의 합성 예시다.

```json
{
  "buildIdentity": {
    "repository": "example/prices",
    "revision": "a123b45",
    "build": "release-1",
    "module": ":",
    "artifactSha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
  },
  "analysisRunId": "analysis-17",
  "indexSha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
}
```

`artifactSha256`은 빌드한 JAR의 지문이다. `indexSha256`은 기록된 위치와, 발행했다면 공개 승인 경로와 파일 목록까지 포함하는 논리 색인의 지문이다. 명령은 논리 색인의 지문을 다시 계산하므로 JSON의 공백과 객체 필드 순서는 달라질 수 있다. 색인 교체를 판별하려면 조회 입력과 별도로 보관한 승인값을 쓴다.

기본 형식으로 발행한 버전 1 색인을 조회하려면 승인 담당자가 `approve_source_display(index, sources, approved_source_paths)`로 실제 소스와 대조한 결과를 별도 승인 JSON의 `sourceDisplay`에 넣는다. 이 결과에는 대상 색인의 지문이 들어 있다. 색인 파일에 공개 목록을 함께 담으려면 발행 시 `approved_source_paths`를 지정한다. 이 목록 밖의 JavaParser 위치는 발행본에서 가린다. 발행자가 공개 목록을 담은 경우에도 별도 승인 JSON에 `sourceDisplay`를 추가할 수 있다. `--approval`에 `"displaySourcePaths": ["generated/new-layout/Relay.java"]`처럼 배열을 전달해 범위를 더 좁힐 수도 있다. 명령은 제출된 모든 범위에서 승인한 경로와 행만 표시한다. `sourceDisplay`를 별도로 전달했는데 색인이나 표시용 출처의 지문을 확인할 수 없으면 `UNKNOWN`과 `SOURCE_LABEL_DISPLAY_UNAVAILABLE`을 반환한다. 호출 지점과 대상 선언이 서로 다른 파일에 있으면 표시할 경로를 각각 승인한다.

기본 발행본에 표시용 승인을 추가할 때는 이미 확인한 색인·빌드 승인 JSON을 사용한다.

```sh
APPROVAL_JSON=$(python3 -B - "$APPROVED_INDEX" "$EFFECTIVE_SOURCES" "$DISPLAY_PATHS_JSON" "$APPROVAL_JSON" <<'PY'
import json
from pathlib import Path
import sys

from jjamtong.tools.method_evidence.evidence import approve_source_display

index_path, sources, paths_path, approval_json = sys.argv[1:]
index = json.loads(Path(index_path).read_bytes())
approval = json.loads(approval_json)
if any(approval[field] != index[field] for field in ("buildIdentity", "analysisRunId", "indexSha256")):
    raise SystemExit("Approval does not match the selected index")
approval["sourceDisplay"] = approve_source_display(index, sources, json.loads(Path(paths_path).read_bytes()))
print(json.dumps(approval))
PY
)
```

발행 담당자는 `create_index`에 분석 결과, 빌드 명세, JAR, 소스 루트와 실행 ID를 전달한다. 아래의 `$DISPLAY_PATHS_JSON`은 담당자가 공개할 수 있는지 확인한 소스 루트 상대 경로를 담은 JSON 파일이다. 예를 들어 `["generated/new-layout/Relay.java"]`처럼 정확한 경로를 배열로 작성한다. 발행 함수는 실제 파일의 경로와 지문을 빌드 명세 및 분석 결과와 대조한다. 경로, 빌드, 모듈을 비롯한 표시용 문자열은 각각의 문자 규칙을 충족해야 한다. 문자열 전체, 경로·모듈 등의 이름 요소, 확장자를 뺀 파일 이름을 UTF-8 소스의 행과 JDK 파서가 찾은 Java 문장, 문장 안의 호출과 같은 복합 표현식, `package`·`import` 선언에 대조한다. 공개용 발행과 기본 발행본의 별도 표시 승인에 같은 검사를 적용한다. 공개용 발행에서는 승인 경로 밖에 있는 JavaParser 위치의 경로와 행·열을 생략한다. 공개할 경로가 없으면 빈 배열을 전달한다.

검사에는 분석기가 기록한 Java 언어 수준을 지원하는 로컬 JDK가 필요하다. `JDK21_HOME`을 지정하거나 `JAVA_HOME`, Java 17 분석용 `JDK17_HOME`, `PATH`에 있는 `java`를 사용한다. 발행 단계에서만 지문을 확인한 소스 사본을 임시 디렉터리에서 파싱하며 앱 코드를 실행하지 않는다. 터미널 조회는 Python만 사용한다.

Java 레코드의 간결 생성자에서 파서가 만든 암시적 매개변수는 레코드 헤더에서 한 번만 검사한다. `ACTIVE`나 `INACTIVE()`처럼 인수와 본문이 없는 열거형 상수는 상수 선언의 소스 범위로 검사한다. 이 범위를 확인한 뒤에는 컴파일러가 만든 생성 노드에 종료 위치가 없어도 발행할 수 있다. 상수에 작성한 인수 표현식과 본문도 검사하며, 소스에 작성한 문장이나 표현식의 검사 범위를 확인할 수 없으면 표시 승인을 발급하지 않는다.

```sh
python3 -B - "$ANALYSIS_JSON" "$MANIFEST_JSON" "$APP_JAR" "$EFFECTIVE_SOURCES" "$RUN_ID" \
  "$DISPLAY_PATHS_JSON" <<'PY' > "$INDEX_JSON"
import json
from pathlib import Path
import sys

from jjamtong.tools.method_evidence.evidence import create_index

analysis, manifest, jar, sources, run_id, display_paths = sys.argv[1:]
index = create_index(json.loads(Path(analysis).read_bytes()), json.loads(Path(manifest).read_bytes()),
                     jar, sources, run_id, approved_source_paths=json.loads(Path(display_paths).read_bytes()))
print(json.dumps(index, ensure_ascii=False, separators=(",", ":")))
PY
```

파일별 대조 근거도 전달하려면 발행할 때 `include_source_files=True`를 지정한다. 소스 트리의 모든 경로가 공개 승인과 발행 검사를 통과하면 `input.sourceFiles`에 경로와 파일 지문을 담는다. 호출과 무관한 파일도 이 조건을 충족해야 한다. 조건을 충족하지 못하면 경로를 담지 않은 `ValueError`를 반환한다. 데이터베이스 적재에는 선택 인수 없이 기본 발행 형식을 사용한다. 기본 형식은 내부 조회용 분석 근거를 보존하므로 색인 파일 자체를 공개하기 전에 공개용 발행을 사용한다.

터미널 조회와 공개 경로를 포함한 색인 발행에는 같은 빌드 이름 규칙을 적용한다. `release candidate 1`처럼 유니코드 영숫자나 밑줄로 시작하고 내부에 일반 공백, 결합 문자, 밑줄, 마침표, 붙임표, 더하기 기호를 포함할 수 있다. `release/2026.01`처럼 슬래시로 구분할 때는 각 요소를 영문자, 숫자 또는 밑줄로 시작하고 이후에는 마침표, 붙임표, 더하기 기호도 쓸 수 있다. 이 규칙은 괄호, 세미콜론, 따옴표 같은 소스 구문 문자를 허용하지 않는다.

승인값과 대조할 때는 빌드 이름의 철자와 공백을 그대로 비교한다. 터미널에 표시하는 리비전과 버전에는 슬래시로 구분한 빌드 이름의 요소와 같은 문자 규칙을 적용한다. 저장소에는 `example/prices` 같은 이름, `local:prices` 같은 별칭, 또는 저장소 경로를 담은 `https://code.example.org:8443/team/prices` 같은 HTTPS 주소를 쓸 수 있다. HTTPS 주소에는 사용자 정보, 쿼리, 프래그먼트를 허용하지 않으며 포트를 명시한 주소는 그 포트를 포함한 문자열 그대로 승인 값과 비교한다. 표시할 저장소·리비전·빌드·버전이 규칙을 벗어나거나 분석기 또는 어댑터 버전이 `unknown`, `unspecified`처럼 미기록 값이면 `UNKNOWN`을 반환한다. 제외할 패키지가 없으면 `excludedPackages`에 빈 배열이 있어야 한다. 필드 자체가 없으면 `UNKNOWN`을 반환한다.

빌드·모듈 등의 출처 문자열이 검사 대상 소스 범위와 일치하면 공개용 발행과 별도 표시 승인이 거부된다. 조건문과 `switch` 분기에 포함된 문장과 `return` 내부의 호출 표현식도 검사한다. 소스 범위 안의 주석을 공백으로 바꾼 형태와 끝의 세미콜론을 뺀 형태도 대조한다. 줄바꿈을 포함한 연속 공백은 하나로 간주한다. 경로 요소나 파일 이름이 호출 표현식과 일치하면 해당 경로와 행을 가리고 확인된 다른 위치는 표시한다. 이때 조회 결과는 `PARTIAL`이다. 검사는 지정한 소스 범위 전체와의 일치를 확인한다. 임의의 코드 조각이나 민감정보가 섞였는지는 승인 담당자가 확인한다. JDK를 실행하거나 검사 대상의 소스 범위를 확인할 수 없으면 발행 단계에서 표시 승인을 발급하지 않는다. 표시용 출처 지문을 확인할 수 없거나 이전 버전의 표시 승인만 있으면 조회 명령과 공개 표시를 요청한 공유 선언 조회는 `UNKNOWN`과 `SOURCE_LABEL_DISPLAY_UNAVAILABLE`을 반환한다.

[Gradle 빌드 인벤토리](../../../docs/requirements/BUILD-INVENTORY.md)의 루트 모듈은 `:`다. `:회계:Order Processing`처럼 콜론으로 시작하는 모듈은 먼저 Gradle 프로젝트 경로 규칙을 충족해야 한다. 빈 요소, 요소 앞뒤 공백, 슬래시와 역슬래시는 허용하지 않는다. 터미널에 표시할 Gradle 모듈의 각 요소에는 유니코드 영숫자, 결합 문자, 일반 공백과 `_`, `.`, `+`, `-`, `@`, `~`만 쓸 수 있다. `.`과 `..` 요소는 허용하지 않는다. `root/project`처럼 콜론으로 시작하지 않는 모듈은 이름 요소를 슬래시 또는 콜론으로 구분한다. 각 요소는 유니코드 영숫자나 밑줄로 시작하고, 이후에는 일반 공백, 결합 문자와 `_`, `.`, `+`, `-`도 쓸 수 있다. 터미널에 표시하는 모듈은 4096자 이하여야 한다. 경로 공개 승인을 포함한 발행과 조회에 같은 표시 규칙을 적용한다. 철자, 공백, 유니코드 표기는 승인값과 그대로 대조한다. 규칙을 벗어난 모듈을 `--method`에 지정하면 `UNSUPPORTED`와 `INVALID_METHOD_KEY`를 반환한다.

출력은 터미널에서 읽을 수 있는 JSON이다. `calls`의 각 항목에 직접 호출 대상과 `callSite`(호출 지점), `declaration`(대상 선언)을 담는다. 행은 1부터 센다. 대상 식별자가 Java의 클래스·메서드 이름과 JVM 서술자 형식을 충족하지 않으면 사유만 기록한다. 같은 파일의 같은 행에서 대상과 호출 종류가 일치하는 기록은 한 항목으로 묶는다. 파일이나 행을 확인할 수 없는 기록은 개별 항목으로 남긴다. 호출 지점은 경로와 행으로 표시하며, 미해결 호출의 열은 아래의 `declaration` 명령에서 확인한다. `provenance`에는 빌드, 분석기·어댑터 버전, 분석 실행 ID, 색인·설정·소스 트리 지문이 담긴다. 실행 관측 상태는 `NOT_COLLECTED`다.

JavaParser는 `--source-root` 기준의 상대 경로를 `/`로 구분해 발행한다. 표시하는 경로는 `.java`로 끝나고 4096자 이하여야 한다. 각 요소에는 유니코드 영숫자와 결합 문자, 일반 공백, `_`, `.`, `$`, `+`, `-`, `@`, `~`, 소괄호와 대괄호를 쓸 수 있다. 괄호는 같은 요소 안에서 열고 닫아야 하며 `()`와 `[]`는 허용하지 않는다. 빈 요소, 공백만 있는 요소, `.`과 `..`도 허용하지 않는다. 공백 뒤의 `/`는 라벨에 절대 경로가 이어지는 경우와 구분할 수 없어 경로와 행을 표시하지 않는다. 경로의 철자·공백·유니코드 표기는 발행된 그대로 비교한다. CLI와 공개 승인을 요구하는 공유 선언 조회는 발행 검사를 거쳐 공개 승인된 경로와 행만 표시한다. `input.displaySourcePaths`가 배열 이외의 자료형이면 명령은 `UNSUPPORTED`와 `INVALID_SOURCE_PATH_DISPLAY_APPROVAL`을 반환한다. `--approval`의 경로 목록이 잘못되면 `UNSUPPORTED`와 `INVALID_INDEX_APPROVAL`을 반환한다. 조회 중에는 소스 파일을 열지 않는다.

현재 표시 승인 정책은 `verified-source-labels-v3`다. `verified-source-labels-v1`과 `verified-source-labels-v2`로 공개용 색인을 발행했다면 다시 발행하고 새 색인의 지문을 별도로 승인한다. 기본 형식의 기존 색인은 같은 소스 트리를 확보해 `approve_source_display`로 새 표시 승인을 발급할 수 있다. 승인 경로 목록이 있는데 `input.sourcePathPolicy`가 빠졌거나 이전 버전이고 출처 표시는 확인됐다면 경로와 행을 생략하고 `PARTIAL`을 반환한다. 정책이 문자열 이외의 자료형이면 `INVALID_SOURCE_PATH_POLICY`, 알 수 없는 버전이면 `UNSUPPORTED_SOURCE_PATH_POLICY`다. 두 경우 모두 상태는 `UNSUPPORTED`이며 그래프 전체를 생략한다. `sourceDisplay.policy`에도 같은 자료형과 버전 규칙을 적용한다.

`input.sourceFiles`가 있으면 조회 명령과 공유 선언 조회 함수는 목록을 `sourceTreeSha256`과 대조하고 각 위치의 경로가 목록에 있는지 확인한다. 목록과 지문이 일치하지 않으면 명령은 경로와 행을 생략하고 `PARTIAL`과 `SOURCE_PATH_PROVENANCE_UNAVAILABLE`을 반환한다. 필드가 객체나 `null`처럼 배열 이외의 자료형이면 `UNSUPPORTED`와 `INVALID_SOURCE_FILE_INVENTORY`를 반환하고 그래프를 생략한다.

호출을 귀속하려면 JavaParser 선언에 `hasBody: true`, `abstract: false`, `native: false`가 모두 있어야 한다. 본문을 확인할 수 없는 메서드에 호출이 귀속되면 `PARTIAL`과 `CALLER_BODY_UNAVAILABLE`을 표시한다. 선택한 메서드의 본문 근거가 불충분하면 `ENTRY_BODY_UNAVAILABLE`과 함께 `PARTIAL`을 반환한다. 추상 메서드도 정적 호출의 대상 선언으로 표시할 수 있다. 터미널에 위치를 표시하기 전에 호출과 미해결·제외 호출 진단을 색인에 기록된 호출자 선언과 대조한다. 확인된 경로가 다르면 `CALL_SITE_SOURCE_MISMATCH`, 호출자 선언보다 앞선 행이면 `CALL_SITE_BEFORE_DECLARATION`을 기록한다. 같은 파일에서 다음 최상위 선언이나 같은 JVM 바이너리 클래스의 다음 선언이 시작하는 행을 넘으면 `CALL_SITE_AFTER_LATER_DECLARATION`을 기록한다. 귀속이 모순된 호출은 경로의 공개 승인 여부와 관계없이 `PARTIAL`로 처리하고 `calls`에서 제외한다. 위치만 확인할 수 없거나 경로 공개 승인이 없으면 `CALL_SITE_LOCATION_UNAVAILABLE`을 기록하고 호출 대상은 표시하되 호출 지점의 경로와 행을 생략한다.

버전 1 색인은 선언이 끝나는 행과 열을 제공하지 않는다. 호출 지점이 다음 선언의 시작 행과 같거나 여러 메서드가 같은 행에서 시작하면 행 정보만으로 호출의 귀속을 확정할 수 없다. 선택한 호출자에 해당 호출이 귀속된 경우 공개 승인된 경로와 행을 `callSite`에 `MATCHED`로 표시한다. 전체 결과는 `PARTIAL`이며 `CALLER_LOCATION_AMBIGUOUS`로 귀속의 불확실성을 알린다. 다른 메서드에 귀속된 기록이 선택한 메서드에서도 발생했을 가능성이 있으면 선택한 메서드의 결과도 `PARTIAL`이다. 호출이 선언 경계와 한 행을 공유하거나 중첩 클래스의 메서드 범위가 겹치는 경우가 이에 해당한다. 호출 진단의 귀속이 모호하면 `DIAGNOSTIC_OWNER_UNVERIFIED`를 기록한다.

경로와 행을 생략한 파일은 같은 발행본 안에서만 통하는 번호로 구분한다. 이 번호로 호출이나 진단과 호출자 선언이 같은 파일에 있고 선택한 메서드와는 다른 파일에 있음을 확인하면, 해당 위치 누락은 선택한 메서드의 결과에 영향을 주지 않는다. 파일 귀속을 확인할 수 없거나 선택한 메서드의 위치가 빠지면 `PARTIAL`을 유지한다.

발행 시 위치를 가린 직접 호출에는 같은 파일의 같은 행인지 비교할 수 있는 발행본 내부 식별자를 붙인다. 호출 지도는 이를 사용해 대상과 호출 종류가 같은 항목을 상한 적용 전에 묶는다. 표준 출력에는 이 식별자를 내보내지 않으며, 경로와 행·열을 가린 채 `CALL_SITE_LOCATION_UNAVAILABLE`을 반환한다. 이전 발행본에 식별자가 없으면 위치를 확인할 수 없는 호출은 개별 항목으로 남는다.

실행 환경은 분석기가 기록한 Java 버전과 공급자, 바이트코드 상한, 의존성 모드, JavaParser 언어 수준을 대조한다. 일반 JAR은 JDK 17 또는 21에서 분석하고 Java 17 바이트코드와 `JAVA_17` 파서 설정을 사용한다. Spring Boot 모드는 JDK 21, Java 21 바이트코드 상한, `JAVA_21` 파서 설정으로 기록된다. 출처가 빠졌거나 지원하는 언어 수준이 입력 모드와 맞지 않으면 `UNKNOWN`과 사유를 반환한다. 필수 필드가 배열 대신 객체처럼 지원 범위 밖의 자료형으로 발행됐거나 스키마 또는 언어 수준이 지원 범위 밖이면 `UNSUPPORTED`를 반환한다. 지문이 문자열이어도 64자리 16진수 형식이 잘못됐거나 계산값과 다르면 `UNKNOWN`을 반환한다.

포함 패키지 이름과 제외 목록은 분석기가 발행하는 형식을 따른다. 마침표로 구분한 이름에는 분석기가 허용하는 Java 식별자 문자만 쓸 수 있다. 이름 하나는 유니코드 코드 포인트 256개, 제외 목록은 규칙 256개까지 허용한다. 이름 문법이나 상한을 위반한 범위는 `UNKNOWN`으로 처리한다. 같은 범위 규칙을 소스 파일 목록을 포함하는 색인 발행과 선언 조회에 적용한다.

| 상태 | 판정 |
| --- | --- |
| `FOUND` | 선택한 메서드의 직접 호출 기록을 찾았다. |
| `EMPTY` | 분석기 목록과 통합 목록이 일치한다. 선택한 메서드의 본문을 확인했고 발행된 직접 호출 기록이 비어 있다. 색인의 위치와 귀속 검사에서 해당 메서드에 영향을 줄 미해결·제외 진단이나 모호한 호출 기록이 발견되지 않았다. |
| `PARTIAL` | 미해결 호출, 선택한 메서드의 제외 호출, 목록 불일치, 귀속을 확인하지 못한 호출·진단, 확인하지 못한 위치, 표시 상한을 `reasons`에 남긴다. 이 상태의 빈 목록은 호출이 없다는 판정으로 사용할 수 없다. |
| `UNKNOWN` | 승인·출처·진입 메서드를 확인하지 못했거나 JavaParser 호출 근거가 누락됐다. JavaParser는 전체 호출 목록이 비면 발행에 실패하므로 전체 목록이 빈 입력도 `JAVAPARSER_CALL_EVIDENCE_UNAVAILABLE`로 표시한다. 색인 자체의 지문을 검사한 뒤 실행 환경, 클래스 입력·메타데이터 지문 등 필수 출처가 빠졌으면 승인 값과 대조하기 전에 사유를 반환한다. |
| `UNSUPPORTED` | 색인·분석 스키마 또는 필드의 자료형이 지원 범위를 벗어난다. `methods`가 객체이거나 `config`가 배열인 경우도 포함한다. `staticEvidence`와 `javaparser` 컨테이너에서 `null`은 근거 누락으로 처리한다. |
| `MISMATCH` | 별도 승인 정보와 빌드, 메서드 모듈, 실행 ID 또는 색인 지문이 다르다. |

미해결 진단 목록 `unresolved` 또는 제외 진단 목록 `excluded` 필드가 없으면 `PARTIAL`과 `CALL_DIAGNOSTICS_UNAVAILABLE`을 반환한다. 필드가 객체, `null` 등 배열 이외의 자료형이면 `UNSUPPORTED`와 `INVALID_JAVAPARSER_CALL_DIAGNOSTICS`를 반환하고 그래프를 생략한다. 포함·제외 설정에 따라 목록에서 빠진 선언은 해당 설정과 선언 진단이 일치할 때 `FOUND`와 `EMPTY` 판정에 영향을 주지 않는다. 미해결 호출에는 `caller`가 있어야 하고, 제외된 호출은 `caller`와 `target`이 둘 다 필요하다. 사유에 맞는 귀속 필드가 없거나 모순되면 조회한 메서드의 목록이 비어 있어도 `PARTIAL`을 반환한다. 제외된 대상으로 향하는 호출이 선택한 메서드에 있으면 `PARTIAL`과 `EXCLUDED_CALL`을 표시한다.

색인은 10 MiB까지 처리하며, 상한 초과를 판별하기 위해 다음 바이트 하나를 검사한다. 중복을 묶은 호출 항목은 각 항목의 첫 기록이 색인에 나타난 순서로 최대 20개 표시한다. 항목이 20개를 넘으면 `CALL_LIMIT_REACHED`를 기록한다. 성공·빈 결과·부분 결과에서는 종료 코드 0을 반환한다. 거부 시 종료 코드 2로 상태, 사유, 관측 상태만 출력한다. 위 방식으로 실행하면 표준 입력의 색인만 처리하며 소스 본문을 읽거나 파일에 쓰거나 네트워크에 연결하지 않는다. `EMPTY`는 JavaParser가 발행한 기록을 기준으로 판정한다. 현재 분석기는 `this(...)`와 `super(...)`로 다른 생성자에 위임하는 명시적 호출을 발행하지 않는다. 암시적 호출, 리플렉션 대상, 실행 시점의 구현 선택도 확인 범위 밖이다.

JDK 21과 `JJAMTONG_ANALYZER_DEPENDENCIES`의 로컬 의존 파일로 두 소스 배치의 일반 JAR을 빌드하고 병합 분석기와 `create_index`를 실행한다. 일반 JAR의 바이트코드는 분석기가 지원하는 Java 17 대상으로 컴파일한다. 첫 배치는 루트 모듈 `:`로 발행해 오버로드와 호출·선언 행을 대조한다. `café generated v2/Relay.java`의 분해형 악센트와 이름에 포함된 공백도 확인한다. 두 번째 배치는 공백이 있는 중첩 모듈 `:회계:Order Processing`으로 발행해 서로 다른 파일의 호출과 대상 선언을 대조한다. 두 배치 모두 소스를 새 경로로 옮겨 다시 발행한다. 공개를 승인한 `generated/new-layout/Relay.java`의 호출 지점과 선언 행이 출력되는지 확인한다. Java 문장과 같은 디렉터리 이름이나 절대 경로가 끼어든 파일 경로를 승인 목록에 넣어 발행하고 색인과 터미널에서 해당 위치가 생략되는지 확인한다. 같은 분석을 다른 공개 범위로 두 번 발행해 관련 없는 파일의 경로를 가려도 빈 호출 목록이 `EMPTY`로 유지되는지 대조한다. 선언 경계를 넘도록 귀속을 바꾼 호출은 목록에서 빠지는지 확인한다. 다음 선언과 한 행을 공유하는 호출의 귀속을 앞 메서드로 바꾼 뒤에는 두 메서드 모두 `PARTIAL`로 표시되는지 확인한다.

다음 선언과 같은 행에 호출을 배치한 두 일반 JAR에서 호출자 조회는 발행된 위치를 표시하고, 다음 메서드 조회는 빈 목록과 함께 `PARTIAL`을 반환하는지 확인한다. 호출과 무관한 `package-info.java`의 경로에 공개 승인이 없으면 파일 목록을 포함한 발행이 거부되는지 확인한다. 파일 목록을 생략한 색인에서는 공개를 승인한 호출·선언과 출처를 조회한다. 두 소스 배치에서 `:ledger@nightly`와 `:shipping:Rates ~ daily`로도 발행해 모듈 이름이 정확히 일치하는 승인으로만 조회되는지 확인한다. 합성 Java 문장이 들어간 Gradle 프로젝트 경로는 공개용 색인 발행과 기존 형식 색인 조회에서 각각 거부되는지 확인한다. 실험 패키지가 없는 읽기 전용 제품 사본에는 쓰기 가능한 빈 캐시 디렉터리를 연결한다. 실행 스크립트로 조회에 성공한 경우와 다른 빌드나 승인 누락으로 조회가 거부된 경우 모두 제품 사본과 캐시에 파일이 생기지 않는지 확인한다. 쓰기 가능한 제품 사본에서는 스크립트와 두 가지 직접 실행 방식도 시험한다.

두 소스 배치에서 기본 발행본의 호출·선언 위치를 조회하고 별도 경로 승인으로 표시 범위를 좁힐 수 있는지 확인한다. 발행본이 두 경로를 모두 공개해도 별도 `sourceDisplay`가 호출 지점만 승인하면 대상 선언의 경로와 행을 생략하는지 확인한다. 세미콜론을 다음 행에 쓰거나 같은 행에 주석을 붙인 Java 문장을 빌드 이름이나 모듈 요소로 바꾼 경우에도 공개용 발행과 별도 표시 승인이 거부되는지 확인한다. 해당 기본 발행본의 터미널 조회에는 그래프와 출처가 표시되지 않는다. 알려지지 않은 정책 버전과 배열로 바꾼 정책은 그래프를 생략한다. 같은 행에서 시작하는 두 오버로드는 어느 쪽을 선택해도 `PARTIAL`인지 확인한다. 호출 지점을 소스 파일 목록의 다른 파일로 바꾼 색인은 그 경로의 공개 승인 여부와 관계없이 해당 호출을 생략하는지 확인한다.

```sh
python3 -B -m unittest tests.test_static_call_map -v
```

## 승인한 빌드에서 상류 호출 경로 조회

릴리스 조사자는 [호출 대상 비교 #357](https://github.com/DDINGJOO/JJAM-TONG/issues/357)에서 확인한 호출자에 어떤 메서드가 이어지는지 [상류 조회 #383](https://github.com/DDINGJOO/JJAM-TONG/issues/383)으로 확인할 수 있다. `--comparison`에는 `compare_call_targets_from_indexes`가 반환한 객체를 JSON 파일로 저장해 전달한다. `--side`로 `before` 또는 `after`를 고르고 `--index`에는 해당 쪽에서 고객이 승인한 `jjamtong.method-index.v1` 파일 하나를 지정한다.

```sh
python3 -B -m jjamtong.tools.method_evidence.upstream_impact \
  --comparison "$COMPARISON_JSON" --side before \
  --index "$APPROVED_INDEX" --approval "$APPROVAL_JSON"
```

`--approval`은 고객이 별도로 확인한 JSON 객체다. 승인을 확인한 때의 값을 전달하며 조회할 파일에서 승인값을 다시 만들면 파일 교체를 판별할 수 없다.

| 필드 | 승인할 값 |
| --- | --- |
| `buildIdentity` | `repository`, `revision`, `build`, `module`, `artifactSha256` 다섯 필드 |
| `publicationSha256` | 공백과 개행을 포함한 색인 파일 원본 바이트의 SHA-256 지문 |
| `indexRef` | 승인한 `analysisRunId`와 `indexSha256` |
| `configSha256` | 해당 색인의 설정 지문. 비교 응답에서는 `indexConfigSha256` 아래 선택한 쪽의 값 |
| `scope` | `includePackage`와 `excludedPackages`. 승인 모듈은 `buildIdentity.module`에서 가져온다. 제외 패키지가 없으면 빈 배열을 명시한다. |

CLI는 선택한 쪽의 빌드·참조·설정 지문을 승인과 대조한 뒤 운영체제가 읽기를 허용한 색인을 연다. 같은 파일에서 읽은 바이트로 지문을 확인하고 빌드·참조·설정·범위를 다시 확인한다. 비교 결과의 후보 목록은 탐색에 사용하지 않는다. 조회 중에 재분석이나 저장, 네트워크 요청은 발생하지 않는다.

결과의 `paths`는 직접·간접 호출자마다 선택한 메서드까지의 최단 경로를 하나씩 담는다. `methods`는 호출자에서 피호출자 방향으로 나열하고 각 `edges` 항목은 `staticEvidence.wala.calls`의 0부터 시작하는 `recordIndex`와 호출 지점의 `bytecodeIndex`를 가리킨다. 같은 길이의 경로가 있으면 JVM 식별자의 정렬 순서를 따라 먼저 찾은 경로를 선택한다. 모듈·클래스·이름·서술자가 모두 일치하고 승인 범위 안에서 유일하며 도달 가능하다고 기록된 선언만 경로에 넣는다. 조회는 WALA의 클래스 계층 분석(CHA)이 발행한 애플리케이션 내부 호출 후보를 사용한다. 리플렉션과 외부 라이브러리 경유 관계에는 해석 공백이 있을 수 있다. 관측 상태는 `NOT_COLLECTED`다.

| 상태 | 판정 |
| --- | --- |
| `FOUND`, `NO_PATH` | 조회한 정적 그래프에서 경로를 찾았거나 찾지 못했다. |
| `PARTIAL` | 선언 중복, 해석 공백, 제외 기록 또는 탐색 상한을 `reasons`에 표시한다. 각 사유의 근거는 `reasonEvidence`에서 색인 내부의 위치 또는 적용한 탐색 상한으로 확인한다. 검증된 경로는 함께 반환한다. |
| `UNKNOWN`, `UNSUPPORTED` | 승인 또는 필수 근거가 없거나 지원하는 입력 형식과 다르다. |
| `MISMATCH`, `ACCESS_RESTRICTED` | 승인 정보와 근거가 서로 다르거나 운영체제가 읽기를 거부했다. |

상류 조회에서는 승인한 모듈과 패키지 안에서 진입점을 확인해야 한다. 범위 밖의 진입점만으로는 경로를 제공하지 않는다. Boot 분석에서 생성한 진입점 집합이 일치해도 선언이 중복된 메서드는 경로에서 제외한다. 나머지 경로는 `PARTIAL`로 표시한다.

성공과 부분 결과는 종료 코드 0을 반환한다. 조회를 거부하면 종료 코드 2로 상태·사유·관측 상태만 출력한다. 비교 JSON과 색인은 각각 10 MiB까지 읽으며, 경로는 최대 12개 간선과 호출자 100명으로 제한한다. `--max-depth`와 `--max-callers`로 상한을 낮출 수 있다.

JDK 21 로컬 시험에서 루트에 배치한 일반 JAR과 중첩 모듈의 Boot JAR에 대해 이전·이후 빌드를 각각 만들었다. 병합 분석기로 생성한 결과를 색인으로 발행한 뒤, 색인 두 개를 비교한 결과를 저장해 실제 CLI에 입력했다. 다단계 경로와 각 간선의 원본 위치, 오버로드의 분리, 같은 릴리스 이름의 다른 JAR 거부, 파일 읽기 권한을 회수한 뒤의 재조회 거부를 확인했다. `JDK21_HOME`과 로컬 분석기 의존성 경로인 `JJAMTONG_ANALYZER_DEPENDENCIES`를 지정하고 아래 명령으로 재현할 수 있다. 운영체제 권한 회수 시험은 일반 사용자로 실행한다.

```sh
JJAMTONG_REQUIRE_UPSTREAM_JDK21=1 python3 -B -m unittest tests.test_static_upstream_impact -v
```

## 소스와 바이트코드의 선언 대조

[생성 메서드와 저장소 호출 검증 #85](https://github.com/DDINGJOO/JJAM-TONG/issues/85)에서는 한 분석 실행의 모듈·클래스·메서드 이름·JVM 메서드 서술자(인수와 반환 타입)를 모두 지정한다. 색인을 만들 때 빌드 명세에서 같은 소스 경로가 두 번 나오면 해시가 같아도 거부한다. 파일별 해시와 소스 전체 해시는 같은 파일 목록에서 계산한다.

```sh
python3 -m jjamtong.tools.method_evidence declaration \
  --store .local/method-indexes --run-id analysis-A \
  --module "$MODULE" --class-name "$CLASS" --name "$METHOD" --descriptor "$DESCRIPTOR"
```

JavaParser는 소스를, WALA는 빌드한 바이트코드를 분석한다. 두 분석기가 같은 키에서 본문이 있는 선언(`WITH_BODY`), 추상 선언(`ABSTRACT`), 네이티브 선언(`NATIVE`) 중 같은 종류를 확인하면 `MATCHED`를 반환한다. 한쪽에서만 종류를 확인했거나 두 결과가 다르면 `PARTIAL`, 양쪽 모두 판정할 수 없으면 `UNRESOLVED`, 다른 모듈을 지정하면 `MISMATCH`다. 분석기별로 목록에 없음(`NOT_INDEXED`), 목록 미수집(`NOT_COLLECTED`), 선언 중복(`AMBIGUOUS`), 속성 미확인(`UNKNOWN`)을 구분한다.

선언이 일치해도 그 메서드 안의 호출은 미해결일 수 있다. `callDiagnostics`는 분석기별로 해당 메서드가 호출자인 기록을 네 목록으로 보여 준다.

| 목록 | 확인할 근거 |
| --- | --- |
| `unresolved` | 분석기가 해석하지 못한 호출의 위치와 이유. 대상이 없으면 다른 분석기에서 추정해 채우지 않는다. |
| `excluded` | 분석 범위 밖으로 분류한 호출. 대상이 확인된 경우 그 선언의 식별자를 함께 보여 준다. |
| `danglingCalls` | 분석기가 기록한 호출 중 같은 분석기의 메서드 목록에서 호출자나 대상을 찾을 수 없는 항목. 각각 `CALLER_NOT_INDEXED`, `TARGET_NOT_INDEXED`, 양쪽 모두 없으면 `CALLER_AND_TARGET_NOT_INDEXED`로 표시한다. |
| `ambiguousCalls` | 같은 분석기에서 호출자나 대상의 전체 키에 해당하는 선언이 둘 이상인 호출이다. `callerCount`와 `targetCount`는 각 키와 일치한 선언 수다. |

한쪽 선언이 없고 다른 쪽 선언이 중복되면 같은 호출이 두 목록에 모두 나온다. 두 목록의 건수를 더하면 이런 호출을 두 번 세게 된다. 선언 자체의 일치 여부는 호출 대상의 중복과 별도로 판정한다.

각 목록은 총수(`count`)와 입력 순서대로 최대 20건의 상세 기록(`sites`)을 반환한다. JavaParser가 소스 위치를 확보한 메서드 호출은 메서드 이름의 시작 행(`line`)과 열(`column`)을 기록한다. 두 값은 1부터 세며, 같은 행의 서로 다른 두 호출은 열로 구분한다. 예전 버전 1 색인도 조회할 수 있다. 열이 없는 기록은 `column`을 생략하며, 이미 하나로 합쳐진 기록을 복원할 수 없다. 행이나 바이트코드 위치에 `-1`이 있으면 미상이다.

`truncated`는 현재 페이지에 전체 기록이 담기지 않았다는 뜻이다. 다음 페이지가 있으면 같은 명령에 `--diagnostic-offset`과 원하는 목록의 `nextOffset` 값을 추가한다. 이 위치는 모든 목록에 공통으로 적용된다. 다음 페이지가 없으면 `nextOffset`은 `null`이다. 목록을 수집하지 않았거나 식별자나 위치가 잘못돼 집계할 수 없으면 목록 자체를 `null`로 남긴다.

<a id="합성-앱에서-선언과-데이터베이스-조회-비교"></a>

### 소스와 빌드의 선언 근거, 실행에서 완료한 조회

JDK 21에서 같은 빌드의 소스와 자바 아카이브(JAR)를 대조했다. 두 분석기에서 직접 작성한 접근자와 비공개 메서드를 찾았다. Spring Data 저장소 인터페이스에 직접 작성한 조회 메서드는 추상 선언으로 나타났다. Lombok 1.18.48이 만든 접근자는 WALA에서만 보였으며, Lombok 처리를 끈 별도 컴파일에서는 사라졌다. 상속한 `findById`의 외부 선언은 JavaParser가 식별했다. WALA에서는 실행될 구현이 미해결로 남았다.

실행 시험에서는 Spring Data JPA 3.4.5가 만든 프록시(저장소 호출을 대신 처리하는 객체)를 사용한다. Hibernate 6.6.13.Final의 2차 캐시를 끈 상태에서 같은 세션을 유지하거나 새 세션을 열어 비교한다. Hibernate가 SQL 문을 준비한 횟수와 인메모리 H2 2.2.224의 `executeQuery`가 정상 반환한 횟수를 따로 센다. 두 변형에서 각 횟수는 다음과 같았다.

| 실행 조건 | 단계별 SQL 문 준비 횟수와 완료한 JDBC 조회 횟수 |
| --- | --- |
| 같은 키로 `findById` 최초 호출과 같은 트랜잭션에서 재호출 | 차례로 1회, 0회 |
| 접근자 호출, 비공개 메서드 호출, 같은 세션의 새 트랜잭션에서 `findById` 재호출 | 각각 0회 |
| 직접 선언한 조건 조회 | 1회 |
| 영속성 문맥을 비운 뒤 `findById` 재호출 | 1회 |
| 새 세션에서 `findById`를 두 번 호출 | 차례로 1회, 0회 |

영속성 문맥은 Hibernate가 이미 읽은 객체를 관리하는 범위다. 합성 앱에서 같은 키의 객체가 이 범위에 남아 있으면 `findById`를 다시 호출해도 새 조회가 없었다. 위 아홉 단계는 조회할 행이 있는 경우를 다루며, 완료한 조회는 변형마다 4회였다.

저장소 루트에서 아래 명령으로 터미널 소비자를 재현한다. `JDK21_HOME`에 로컬 JDK 21 설치 경로를 지정한다. `LOMBOK_JAR`에는 검증된 Lombok JAR 파일의 경로를, `JJAMTONG_ANALYZER_DEPENDENCIES`에는 승인된 분석기 의존성 JAR을 담은 디렉터리의 경로를 지정한다. 고정된 Spring·Hibernate·H2 JAR이 로컬 Gradle 캐시에 있어야 한다. 두 번째 명령에는 Node와 Chrome 또는 Chromium, 루프백 접속이 가능한 호스트가 필요하다. Chrome 경로를 직접 지정하려면 `JJAMTONG_TEST_CHROME`을 설정한다. [전체 실행 조건과 의존성 지문](../../../experiments/jpa_context/replay/README.md#consumer-acceptance)

```sh
python3 -B -m unittest tests.test_generated_method_consumer -v
JJAMTONG_REQUIRE_GENERATED_BROWSER=1 \
  JJAMTONG_TEST_CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  python3 -B -m unittest tests.test_generated_method_consumer -v
```

첫 명령에서는 `Generated method terminal evidence`로 시작하는 출력이 있어야 한다. 전제 조건이 빠지면 통합 시험을 건너뛰고도 `OK`가 표시될 수 있다. 두 번째 명령은 브라우저 시험을 필수로 실행한다. 예시 경로를 호스트에 설치된 Chrome 또는 Chromium 실행 파일의 경로로 바꾸고, `Generated method browser evidence` 출력에서 390px과 1280px 결과를 확인한다.

터미널 시험은 같은 행에 있는 두 접근자 호출과 두 반환값을 인수로 받는 바깥 호출을 열 번호로 구분한다. 생성된 접근자를 해석하지 못한 빌드에서는 JavaParser가 세 위치 모두 미해결로 기록했다. 브라우저 시험은 두 화면 너비에서 키보드로 버전을 전환하고, ‘연결됨’에서 메서드를 열어 그래프를 확인한다. 이어 ‘전체’ 목록에서 접근자를 찾고 호출 위치와 비공개 메서드 표시를 확인한다. 화면에서 보는 호출 관계의 근거는 소스다.

## 수집·심벌 판정

OTel Java agent 2.33.1의 `logging-otlp` 출력에서 단일 `ResourceSpans` JSON을 읽는다. 저장 허용 항목은 빌드·계측 설정 식별, trace/span/parent ID, 메서드 이름, 시각, 오류 여부와 span link의 ID다. 인수·반환 본문·SQL·URL·예외 본문은 저장하지 않는다. 독립된 실제 기능 결과와 [원문 근거](../../../docs/experiments/METHOD-OBSERVABILITY-RESULTS.md)를 함께 확인한다.

| 상황 | 반환 의미 |
| --- | --- |
| 빌드 다섯 필드 일치, 지정한 계측 설정 일치 | 수집된 실행 근거를 반환 |
| 빌드가 다름 | `MISMATCH`; 다른 빌드의 메서드로 연결하지 않음 |
| 식별·계측 설정 누락 또는 올바르지 않은 설정 해시 | `UNRESOLVED` |
| 같은 클래스·이름에 선언 후보 하나 | `unique-name-resolved`; descriptor는 이 색인의 유일한 후보에서 유도했음을 표기 |
| 같은 이름의 overload가 여러 개 | `UNRESOLVED_CODE_SYMBOL`; 후보를 남기고 선택하지 않음 |
| 부모 미수집·범위 밖, 저장 상한 초과 | `PARTIAL`; 알려진 이유를 보존 |

OTel은 JVM descriptor, 즉 인수·반환 타입 식별을 이 메서드 span에 넣지 않는다. 관측 상태 `OBSERVED`도 모든 span의 정확한 선언을 알아냈거나 수집이 완전하다는 뜻이 아니다. `symbolStatus`와 독립 기대 호출 수를 함께 확인해야 한다.

메서드에서 Trace 후보를 찾을 때는 선택한 분석기의 선언 목록과 통합 색인을 각각 확인한다. 각 목록에서 클래스와 이름이 일치하는 선언이 하나이고 그 선언의 모듈과 인수·반환 타입까지 요청과 같아야 한다. 한 목록 안에서 같은 선언이 반복되거나 같은 이름에 여러 타입이 있으면 `AMBIGUOUS_CODE_SYMBOL`로 남긴다. 정확한 키를 찾지 못하거나 목록이 없거나 불완전하면 `METHOD_NOT_INDEXED`로 남긴다. 두 경우 모두 후보 조회 상태는 `UNRESOLVED`이며 Trace 식별자를 반환하지 않는다. 두 분석기가 같은 선언을 한 번씩 보고한 경우는 중복으로 세지 않는다.

파일 입력은 10MiB, 조회에 남길 기록은 trace당 기본 100개로 제한한다. 이는 **저장 단계의 제한**이며 앱의 span 생성량·SDK 큐·프로세스 상주 메모리(RSS)를 제한하지 않는다. 기록이 없다는 사실만으로 미실행·sampling·전송 유실의 원인을 판별하지 않는다.
