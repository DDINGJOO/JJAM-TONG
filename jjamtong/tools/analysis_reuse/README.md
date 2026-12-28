# 정확 입력 Java 분석 재사용

기존 [JavaParser·WALA 분석기](../../analyzers/java/README.md)의 **전체 결과**를 입력이 같은 경우에 재사용하는 로컬 CLI다. 소스나 JAR이 달라지면 전체 분석을 실행한다. 변경된 메서드만 분석하는 기능은 제공하지 않는다.

```sh
python3 -m jjamtong.tools.analysis_reuse \
  --tenant local-example --cache /path/to/cache \
  --java-home /path/to/jdk21 \
  --source-root /path/to/src/main/java --artifact /path/to/application.jar \
  --metadata /path/to/build-manifest.json --module application \
  --include-package example.application --entrypoint example.application.Main \
  --output /path/to/new-analysis.json
```

기존 분석기 JAR과 의존성, JDK 17 또는 21이 필요하다. 현재 파일 잠금은 POSIX의 `flock`을 사용하므로 macOS·Linux의 로컬 파일시스템을 대상으로 한다. Windows와 공유 네트워크 파일시스템은 지원 검증 대상이다. Spring Boot 입력은 기존 분석기와 같이 JDK 21에서 `--artifact-format spring-boot --entrypoint-policy all-included-methods`를 명시한다. Boot 모드는 이번 재사용 통합 실험에서 실행하지 않았다.

메타데이터는 [기존 빌드 명세](../method_evidence/README.md)와 같은 `repository`, `revision`, `build`, `module`, `artifactSha256`, `sourceState: clean`, 전체 `sourceFiles` 목록을 가진다. 각 파일에는 상대 경로 `path`와 `sha256`이 필요하다. 이것은 호출자가 제공한 명세와 현재 바이트의 대조이며, 서명된 빌드 출처 증명이나 소스와 JAR의 컴파일 일치 증명은 아니다.

표준 출력은 JSON 실행 결과만 반환한다. 분석기 메시지는 표준 오류로 보낸다. `status`는 새 분석인 `analyzed` 또는 검증한 재사용인 `reused`다. 결과에는 `cacheKey`, 입력 확인·분석·발행 시간, 출력 바이트 수가 담긴다. 재사용해도 입력과 도구를 다시 읽으므로 비용이 발생한다.

키에는 조직 라벨·저장소·모듈, 전체 Java 소스와 원본 JAR 해시, 포함·제외 패키지와 시작점 정책, Python·재사용 코드·분석기·의존 JAR·JDK 파일의 해시가 들어간다. 실행 파일 경로도 포함하므로 다른 설치 경로의 동일 도구 사이에는 재사용되지 않을 수 있다. 빌드·커밋은 키에서 제외하고 현재 요청의 검증된 명세를 결과에 다시 붙인다. 기존 분석기가 이 명세를 그래프 계산에 사용하지 않는다는 계약을 전제로 한다.

손상된 캐시, 불완전한 분석 결과, 실행 중 입력 변경, 이미 존재하는 출력은 실패한다. 같은 키의 동시 요청은 파일 잠금 뒤 캐시를 다시 확인하며, 잠금 대기 상한은 75초다. JVM의 기존 1 GiB 힙·60초 제한과 결과 10 MiB 제한은 유지한다. JSON 명세·캐시·결과 읽기도 10 MiB로 제한한다. 출력은 새로운 경로에 원자적으로 생성하고, 실패한 요청은 성공 결과를 발행하지 않는다.

캐시 경로는 신뢰할 수 있는 로컬 작업 공간에 둔다. 해시는 손상을 탐지하지만 공격자가 바꾼 결과의 진위를 인증하지 않는다. 조직 라벨은 인증·인가 경계가 아니다. 원격 캐시·다중 조직 운영·보존과 삭제·배포는 별도 구현 대상이다. 기존 GitHub 수집기, Boot 발행 도구, DB와 화면은 이 CLI를 아직 호출하지 않는다.

## 승인한 분석본에서 정적 호출 경로 조회

두 메서드 사이의 경로를 확인하려면 발행된 `jjamtong.methods.v1` JSON 파일 한 개를 지정한다. `--approval`에는 읽기 권한이 있는 빌드와 분석본을 선택할 때 별도로 확인한 JSON 값을 전달한다. 출발점과 도착점에는 각각 모듈, 클래스의 바이너리 이름, 메서드 이름, JVM(Java 가상 머신) 서술자를 지정한다. 서술자는 인수와 반환값의 타입을 포함한다.

```sh
python3 -B -m jjamtong.tools.analysis_reuse call-paths \
  --analysis published-methods.json --approval "$APPROVED_ANALYSIS" \
  --from app example.inventory.Launch start '(I)I' \
  --to app example.inventory.Stock reserve '(I)I'
```

| 승인 필드 | 대조 대상 |
| --- | --- |
| `analysisSha256` | 발행 파일의 원본 바이트 지문 |
| `buildIdentity` | `repository`, `revision`, `build`, `module`, `artifactSha256` |
| `scope` | 발행본의 `includePackage`, `excludedPackages` |
| `sourceTreeSha256` | 발행본 `input`의 소스 트리 지문 |
| `configSha256` | 아래 규칙에 따른 분석 설정 지문 |

`configSha256`은 `schema`, `scope`, `provenance`, `tools`를 가진 객체를 해시한 값이다. `provenance`에는 어댑터 버전, Java 버전과 공급자, 바이트코드 상한, 의존성 모드를 담는다. `tools.javaparser`에서는 `kind`, `version`, `languageLevel`을 사용한다. `tools.wala`에서는 `kind`, `version`, `algorithm`, `entrypoints`, `reflectionPolicy`, `applicationOnly`, `reachability`를 사용한다. Python의 `json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` 결과를 UTF-8로 인코딩해 SHA-256을 계산한다. 목록 순서는 발행본과 동일하게 유지한다.

터미널의 JSON에서 각 분석기가 반환한 `methods`가 호출 순서를 나타낸다. `edges[i]`는 `methods[i]`에서 `methods[i+1]`로 향하는 관계다. `commonEvidence`가 있는 간선은 양쪽 분석기가 같은 방향으로 기록했다. `observation`은 `NOT_COLLECTED`다. 경로는 짧은 순서대로 표시하며 분석기마다 최대 깊이 12, 경로 20개, 간선 확인 10,000회를 적용한다. `--max-depth`와 `--max-paths`로 상한을 낮출 수 있다.

JavaParser가 호출을 해결해 발행하면 소스 선언 목록에 없는 메서드도 도착점으로 표시할 수 있다. 기본 생성자와 Java 레코드의 자동 생성 접근자가 여기에 해당한다. 이 도착점에서 탐색을 이어가려면 발행본에 해당 메서드의 고유한 선언과 그 메서드에서 출발하는 호출 기록이 함께 있어야 한다.

일반 JAR에서 WALA의 `main` 진입점은 조회 승인 패키지 밖에 있을 수 있다. 진입점은 설정 지문으로 대조하며 반환 경로에는 승인 범위에 속하는 메서드만 포함한다. WALA 호출 간선은 호출자와 호출 대상 모두 발행본에서 `reachable: true`로 확인될 때 경로와 공통 근거에 사용한다. 확인할 수 없는 끝점이 있는 간선은 제외하고 WALA의 출처와 이유를 담은 `PARTIAL`을 반환한다. 조회 출발점의 도달 여부를 확인할 수 없거나 WALA가 출발점에 도달하지 못한 경우에도 `PARTIAL`을 반환한다. `NO_PATH`는 조회한 정적 근거에서 경로를 찾지 못했다는 뜻이다.

파일, 승인, 분석 출처 또는 끝점을 확인할 수 없으면 `UNKNOWN`으로 표시한다. 어느 분석기든 메서드 목록이나 호출 목록이 비어 있거나 누락되면 `UNKNOWN`을 반환한다. 지원 범위를 벗어난 발행 형식은 `UNSUPPORTED`, 승인값과의 불일치는 `MISMATCH`로 표시한다. 분석기가 보고한 해석 공백은 발행본의 해당 분석기 전체에 적용한다. 해석 공백과 탐색 상한은 출처와 이유를 담은 `PARTIAL`로 표시한다. 한 분석기만 양쪽 끝점을 확인할 수 있을 때에도 전체 결과는 `PARTIAL`이다. 명령은 전체 상태가 `FOUND`, `NO_PATH`, `PARTIAL`이면 종료 코드 0을, `UNKNOWN`, `UNSUPPORTED`, `MISMATCH`이면 종료 코드 2를 반환한다.

조회는 macOS·Linux에서 차단 없이 열 수 있는 로컬 일반 파일을 대상으로 한다. 파일 하나를 기존 상한인 10 MiB까지 읽고, `-B` 옵션으로 Python 바이트코드 캐시 쓰기를 끈다.

## 두 승인 빌드의 정적 호출 경로 비교

릴리스 조사자는 같은 저장소와 모듈의 `jjamtong.methods.v1` 발행본 두 개를 지정한다. 파일을 읽을 로컬 권한과 소유자가 빌드별로 별도 전달한 [경로 조회 승인 JSON](#승인한-분석본에서-정적-호출-경로-조회)이 필요하다. `--from`과 `--to`의 메서드 식별자 네 항목은 양쪽 빌드에 공통으로 적용한다.

```sh
python3 -B -m jjamtong.tools.analysis_reuse.call_path_delta \
  --before-analysis before-methods.json --before-approval "$BEFORE_APPROVAL" \
  --after-analysis after-methods.json --after-approval "$AFTER_APPROVAL" \
  --from 'services+test/stock room' example.inventory.Launch start '(Ljava/lang/String;)I' \
  --to 'services+test/stock room' example.inventory.Stock reserve '(Ljava/lang/String;)I'
```

모듈명이 `-relay`처럼 하이픈으로 시작하면 위 명령의 끝점 옵션을 다음과 같이 바꾼다. 모듈명은 `=` 뒤에 붙이고, `--from`과 `--to`에는 클래스·메서드·JVM 서술자 세 항목을 전달한다.

```sh
  --from-module=-relay --from example.inventory.Launch start '(Ljava/lang/String;)I' \
  --to-module=-relay --to example.inventory.Stock reserve '(Ljava/lang/String;)I'
```

터미널의 JSON에서 `analyzers.javaparser`와 `analyzers.wala`의 `added`, `removed`, `retained` 및 항목별 `counts`를 확인한다. 비교 기준은 경로에 포함된 메서드의 전체 순서와 각 메서드의 모듈·클래스·이름·JVM 서술자다. 첫 호출 대상이 같아도 더 뒤의 메서드가 달라지면 이전 경로는 `removed`, 이후 경로는 `added`에 표시된다. `retained`에는 양쪽 빌드의 경로와 간선 근거를 각각 담는다. 소스 파일 위치와 두 분석기의 공통 간선 표시가 바뀌어도 메서드 순서가 같으면 유지로 판정한다.

`provenance.before`와 `provenance.after`에서 발행본·빌드 식별자·JAR·클래스 입력·소스 트리·분석 설정의 지문을 확인한다. 각 분석기의 `before.source`와 `after.source`에는 분석기 버전이 표시된다. 실제 실행의 수집 상태는 `observation`에 `NOT_COLLECTED`로 표시한다.

끝점과 빌드별 승인값에는 발행본의 원래 모듈 ID를 사용한다. `services/dispatch (legacy)` 같은 상대 경로형과 `:services:stock` 같은 Gradle 경로형 모듈 ID를 전달할 수 있다. 비교 명령의 응답에서 `methods[].module`은 `module:sha256:<64자리 16진수>` 형식의 표시용 참조다. 원래 모듈 ID를 UTF-8로 인코딩하고 앞에 `jjamtong.call-path-delta.module.v1`과 NUL 바이트를 붙여 SHA-256 지문을 계산한다. 같은 ID에는 빌드와 소스 위치에 관계없이 같은 참조를 표시한다. 비교 명령을 다시 실행할 때에는 끝점에 원래 ID를 전달한다.

응답과 출처 정보에는 원래 모듈 ID, 소스 본문, 로컬 절대 경로를 싣지 않는다. 클래스와 메서드 이름에는 `normal€`처럼 출력 가능한 Java 식별자를 쓸 수 있다. 클래스 이름을 잇는 마침표와 생성자·클래스 초기화 이름도 지원한다. JVM 서술자에는 기본형, `Ljava/lang/String;` 같은 참조형과 배열을 쓸 수 있다. 반환할 경로의 클래스·메서드 이름이나 서술자가 표시 범위를 벗어나면 경로와 건수를 생략하고 `UNSUPPORTED`와 `UNSAFE_METHOD_DISPLAY` 이유를 표시한다.

- 두 조회가 모두 완전하면 `CHANGED` 또는 `UNCHANGED`를 반환한다. `UNCHANGED`의 추가·제거 건수는 0이다.
- 해석 공백, 분석기별 끝점 미확인, 탐색 상한이 있으면 `PARTIAL`을 반환하고 원인이 있는 쪽의 `reasons`를 표시한다. WALA 메서드 목록에서 도달 여부가 누락되거나 참·거짓 값으로 기록되지 않아도 부분 결과가 된다. 영향을 받은 분석기의 추가·제거 목록과 건수는 `null`로 보류한다. 양쪽에서 확인한 유지 경로는 표시한다.
- 두 발행본을 각 승인값과 대조하고, 저장소·모듈·패키지 범위·분석 설정이 일치한 뒤 끝점을 찾는다. 설정 지문에는 WALA 진입점 목록이 포함된다. 승인값이나 비교 조건이 어긋나면 `MISMATCH`, 승인이나 끝점을 확인할 수 없으면 `UNKNOWN`, 지원 범위를 벗어난 발행본은 `UNSUPPORTED`다. 어느 분석기든 메서드 목록이나 호출 목록이 비어 있거나 누락되면 `UNKNOWN`과 `GRAPH_EVIDENCE_UNAVAILABLE`을 반환한다. 이 세 상태에서는 경로나 건수를 반환하지 않는다. 한쪽에서 발생한 오류는 `side`로 확인할 수 있다.

종료 코드는 `CHANGED`, `UNCHANGED`, `PARTIAL`이면 0, 그 외에는 2다. 파일 읽기 상한은 파일당 10 MiB다. 파일과 분석기마다 깊이 12, 경로 20개, 간선 확인 10,000회의 상한을 적용한다. 깊이와 경로 상한은 `--max-depth`, `--max-paths`로 함께 낮출 수 있다.

일반 JAR의 재현 시험은 JDK 21의 컴파일러로 Java 17 바이트코드를 만든다. `JDK21_HOME`과 `JJAMTONG_ANALYZER_DEPENDENCIES`에 기존 JDK와 승인된 의존 JAR 디렉터리를 지정한다. `TMPDIR`에는 실제 위치가 체크아웃 밖에 있고 쓰기 가능한 디렉터리를 지정한다. 시험용 소스·JAR·발행본은 모두 그 아래에 생성하며, 체크아웃은 읽기 전용이어도 된다. 이 조건을 충족하지 않으면 시험은 실패한다.

```sh
python3 -B -m unittest discover -s tests -p 'test_call_path_delta.py' -v
```

## 회귀 검사

```sh
python3 -m unittest jjamtong.tools.analysis_reuse.test_reuse -v
python3 -m unittest discover -s tests -p 'test_static_call_paths.py' -v
python3 -m experiments.analysis_reuse.run \
  --java-home /path/to/jdk21 --output /path/to/new-owned-directory --modular
```

경로 조회 회귀 검사는 JDK 21과 승인된 분석기 의존 JAR이 있으면 서로 다른 두 소스 배치를 컴파일하고 현재 분석기의 발행 결과를 CLI로 확인한다. 같은 명령에서 기존 분석 재사용 회귀 검사도 실행한다. 기본 모드에서는 필수 도구가 없으면 발행 통합 시험을 건너뛴다. 이전 근거 파일을 `FLOW_PROOF_INPUT`으로 지정한 검증에서는 두 발행본의 CLI 조회가 필수다. 필수 도구가 없으면 시험을 실패 처리하고 발행 증거를 `NOT_COLLECTED`로 기록한다.

기존 설치 위치를 쓰거나 `JDK21_HOME`과 `JJAMTONG_ANALYZER_DEPENDENCIES`를 지정한다. 분석기가 간접적으로 사용하는 JAR까지 포함해 클래스패스 전체의 파일명과 SHA-256 지문을 대조한다. 별도로 승인한 JSON 목록(`JJAMTONG_ANALYZER_DEPENDENCY_MANIFEST`), 기본 설치의 빌드 목록, 저장소에 기록된 재현 시험 목록 순으로 사용한다.

별도의 JAR 디렉터리나 승인 목록을 지정하지 않은 연결 작업 트리에서 기본 설치가 없거나 일부 JAR만 있으면, Git 기본 작업 트리의 기존 설치를 현재 작업 트리의 재현 시험 목록과 대조한다. 한 설치 디렉터리에서 승인 목록 전체를 확인해야 컴파일을 시작한다. 승인 목록과 다른 파일이나 지문을 발견하면 컴파일 전에 실패한다.

마지막 명령은 재사용 비교 실험이며 새 출력 디렉터리가 필요하다. [클래스패스 지문 기록](../../../docs/experiments/java-compact-integration-results.json), [설계 결정](../../../docs/decisions/0008-exact-input-analysis-reuse.md), [복잡 구조 요구](../../../docs/requirements/CODE-ANALYSIS-SCALE.md), [실측 결과](../../../docs/experiments/ANALYSIS-REUSE-RESULTS.md)를 함께 읽는다.

### 승인된 Java 호출 경로를 브라우저에서 확인하기 ([#377](https://github.com/DDINGJOO/JJAM-TONG/issues/377))

호스트는 신뢰하는 별도 경로로 확인한 위 `call-paths`의 승인 JSON 객체를 64 KiB 이하의 일반 파일에 둔다. 발행본 자체에서 승인값을 만들지 않는다. 호스트 계정이 소유한 전용 디렉터리(권한 0700)에 같은 계정이 소유한 승인 파일을 둔다. 다른 사용자의 쓰기 권한과 링크를 허용하지 않는다. macOS에서는 승인 파일과 계정 파일, 각각의 전용 디렉터리에 확장 접근 제어 목록(ACL)이 없어야 한다. 이 화면은 macOS와 Linux에서 사용한다. 계정 파일은 프로젝트 밖의 비공개 디렉터리에 두고 로컬 주소에 유효한 HTTPS 인증서를 준비한다.

```sh
python3 -B -m jjamtong.apps.call_path_view --tenant "$TENANT" --reader "$READER" \
  --accounts "$ACCOUNTS" --tls-cert "$CERT" --tls-key "$KEY" \
  --approval "$APPROVAL" --analysis "$ANALYSIS" --port 0
```

출력된 루프백 주소에서 지정된 계정으로 로그인한다. 메서드는 한 번에 60개씩 표시한다. 검색어는 256자까지 입력할 수 있다. 화면은 발행본 지문과 해당 발행본에서의 순번으로 선택한 메서드를 다시 찾는다. 출발과 도착을 각각 검색하고 모듈·클래스·이름·JVM 서술자(매개변수와 반환 형식)를 확인한 뒤 경로를 조회한다. JavaParser의 선언 경로와 WALA의 가능 경로를 따로 펼친다. 같은 방향의 직접 호출을 두 분석기가 모두 보고한 경우에만 공통 근거로 표시한다. 실행 관측은 수집하지 않는다.

조회할 때마다 계정과 시작 시 고정한 승인을 다시 확인한다. 승인을 철회하려면 승인 파일을 내린다. 다른 발행본을 열려면 서버를 다시 시작한다. 이미 열린 화면은 다음 조회에서 거부 응답을 받으면 선택과 결과를 지운다. 이 화면은 로컬 조회용이며, 주소 길이는 8192자, 응답은 4 MiB로 제한된다. 출처와 사유를 위한 64 KiB를 제외하고 두 분석기에 같은 분량을 배정한다. 표시 한도를 넘으면 완전한 경로까지만 보여 주고 부분 결과에 `DISPLAY_BYTE_LIMIT`를 남긴다.

### 정적 경로에서 호출문 찾기

[#380](https://github.com/DDINGJOO/JJAM-TONG/issues/380)의 `call-sites`는 기존 `call-paths` 결과에서 인접한 메서드 두 개를 선택한다. 로컬 운영자가 현재 읽기를 허용한 발행본과 별도로 확인한 승인값이 필요하다. 기존 승인 객체에 소스 루트 아래 모든 자바 파일의 상대 경로와 바이트 지문을 `sourceFiles` 배열로 추가한다. 각 항목은 `path`와 `sha256`을 가진다. 표시를 허용한 목록 전체가 승인된 소스 트리 지문과 일치해야 한다. 보고서에서 승인값을 만들지 않는다.

```sh
python3 -B -m jjamtong.tools.analysis_reuse call-sites \
  --analysis "$PUBLICATION" --approval "$APPROVAL_WITH_SOURCES" --report "$PATH_REPORT" \
  --analyzer javaparser --path-index 0 --edge-index 0
```

두 번호는 0부터 센다. 명령은 기존 탐색 한도 안에서 보고서를 다시 계산한 뒤 선택한 방향과 자바 가상 머신의 메서드 서명을 대조한다. JavaParser가 기록한 서로 다른 위치를 최대 100개까지 보여 준다. 일부분만 확인했거나 더 많은 위치가 있으면 `PARTIAL`이다. WALA에만 있는 후보는 위치가 미확인인 `UNKNOWN`이다. 이때 후보의 분석기와 발행본 지문을 남긴다. 실행 관측은 수집하지 않는다.

승인 인수는 128 KiB, 발행본과 보고서는 각각 10 MiB까지다. 원본 소스 파일은 열지 않는다. 상대 경로는 512자까지이며 각 구성 요소는 문자·숫자·밑줄·달러 기호로 시작하고 뒤에는 공백·점·하이픈도 허용한다. 공백이 있는 이름에 자바 키워드가 들어 있거나 식별자가 연달아 나와 선언처럼 보이면 숨긴다. 이 범위 밖의 이름은 승인 목록에 있어도 위치를 표시하지 않는다.

로컬 일반 파일과 단일 작성자의 표준 출력에서 사용한다. 다른 프로세스가 출력 모드를 바꾸지 않아야 한다. 대기 후와 짧은 쓰기 후를 포함해 각 쓰기 직전에 원본 경로와 권한을 다시 검사한다. 검사와 쓰기를 하나의 연산으로 보장할 수 없고 이미 보낸 바이트는 회수할 수 없다. 출력 도중 중단되면 불완전한 응답을 폐기한다. JDK 21과 승인된 분석기 의존 파일을 준비한 뒤 저장소 루트에서 `python3 -B -m experiments.path_call_sites.prepare`로 두 합성 앱의 터미널 출력을 확인한다.

소스 트리 지문과 호출 위치에는 파일 시스템의 실제 디렉터리 구분자만 슬래시로 바꿔 기록한다. 역슬래시가 파일명에 들어갈 수 있는 환경에서 이전 발행기가 이를 구분자로 바꿔 버렸다면 기존 지문만으로 원래 이름을 복원할 수 없다. 이런 트리는 수정된 분석기로 다시 발행해야 한다. 조회기는 현재 체크아웃을 열지 않는다.

선택한 호출자에 미해결 호출이 있거나 실패한 호출자를 식별할 수 없으면 확인된 위치를 유지하고 결과를 `PARTIAL`로 표시한다. 다른 호출자의 해석 실패만으로 선택한 호출문의 위치를 불완전하다고 판정하지 않는다.
