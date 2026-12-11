# 빌드 발견과 기준선 비교 도구

Maven·Gradle의 모듈 후보를 읽고, 소유자가 제공한 공통 명세의 파일을 검사하며, 정확히 선택한 두 기록을 비교한다. 파이썬 표준 라이브러리를 사용한다. 발견 과정에서 빌드 스크립트를 실행하지 않는다.

명세와 제한은 [빌드 명세 계약](../../docs/requirements/BUILD-INVENTORY.md), 선택 이유는 [ADR 0013](../../docs/decisions/0013-build-inventory-baselines.md)에 있다. 실제 입력을 생산할 Maven·Gradle 플러그인, 분석 작업 자동 예약, 웹 화면 연결은 별도 구현 대상이다.

소유자가 이미 실행한 Gradle 빌드·CI의 평가 출력은 `jjamtong.gradle-evaluated-model.v1`으로 내보낸다. `tools.build_inventory.evaluated_gradle.to_build_manifest()`는 이를 기존 명세와 출처 정보를 담은 보조 파일(sidecar)로 변환하며 Gradle을 실행하지 않는다. `projectDir`·`buildFileName`, 프로젝트 경로, 소스 집합(source set), Gradle/Wrapper 버전을 보존한다. 평가 출력의 산출물 경로와 해시는 소유자가 선언한 값이다. 변환만으로 실제 산출물 바이트를 검증하지 않으며, 기존 명세 검증 단계에서 해당 파일을 읽어 SHA-256을 확인한다. 부분·미해결 모델은 관례적인 기본 소스 경로로 보완하지 않는다. Maven 혼합과 composite `includeBuild`는 이 형식의 지원 범위가 아니다.

```sh
python3 -m tools.build_inventory --help
python3 -m tools.build_inventory discover --root /absolute/authorized/repo --adapter gradle
python3 -m tools.build_inventory capture --root /absolute/authorized/repo \
  --manifest build-manifest.json --tenant local-example --output /absolute/output/baseline.json
python3 -m tools.build_inventory inspect --snapshot /absolute/output/baseline.json
```

`--root`는 심볼릭 링크를 거치지 않는 명시적인 절대 루트다. `--manifest`는 그 루트에 대한 상대 경로이며, 파일 입력도 같은 루트 아래에 있어야 한다. 출력 디렉터리는 먼저 준비하고 기존 기록과 다른 파일명을 지정한다. 후보 발견 결과와 검증용 명세는 서로 다른 형식이다.

```sh
python3 -m tools.build_inventory compare \
  --baseline /absolute/output/baseline.json --current /absolute/output/current.json \
  --baseline-sha256 '<baseline manifestSha256>' \
  --current-sha256 '<current manifestSha256>' --limit 100
```

비교는 명세 해시 두 개를 필수로 받으며 최신 기록으로 대체하지 않는다. 검사 기록의 별도 해시와 두 시각도 출력한다. `DECLARED` 모드의 경로는 모듈 의존 선언의 영향 후보다. 실제 요청 Trace나 모든 메서드의 호출 흐름을 의미하지 않는다. 미수집 입력과 표시·탐색 상한은 부분 결과로 설명한다.

```sh
python3 -m tools.build_inventory link \
  --snapshot /absolute/output/baseline.json --index /absolute/input/index.json \
  --module board-api --artifact .local/artifacts/build-1/board-api.jar \
  --index-sha256 '<indexSha256>' --config-sha256 '<configSha256>'
```

연결은 기존 분석의 메타데이터만 확인한다. 모듈·산출물과 다섯 빌드 필드, 색인·설정 해시가 모두 일치해야 한다. CLI의 JSON 입력·출력 상한은 10 MiB다. 큰 분석본의 운영용 로딩·조회 경로를 이 명령으로 대체하지 않는다.

시험과 로컬 실험:

```sh
python3 -m unittest tools.build_inventory.test_inventory \
  tools.build_inventory.test_discovery tools.build_inventory.test_baseline \
  experiments.build_inventory_lab.test_run -v
python3 -m experiments.build_inventory_lab.run --output /absolute/output/build-inventory-run.json
```

실험은 합성 바이트 파일과 명시적인 의존 관계를 사용한다. 이미 보존된 공개 대상의 산출물과 분석본을 추가로 읽는 방법은 [실험실](../../experiments/build_inventory_lab/README.md)에 있다. 대상 업무 코드를 이 저장소에 복사하지 않는다.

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
existing `jjamtong.source-layout.v1` payload for `tools.service_analysis.collect`.
A missing, ambiguous, or non-complete selected set raises `ValueError`.
Malformed paths, symlinks, `.git` metadata roots, and duplicate or overlapping
directories also raise `ValueError`, even when unselected. Directory checks use
filesystem identity, including aliases on case-insensitive filesystems. Sets
marked `unknown`, `unresolved`, or `partial` require an empty directory list.

Preserve the declaration and its checkout/build version separately. The output
contains only module IDs and paths. The existing evaluated-model v1 converter
preserves the declared file list and hashes.

`python3 -m unittest tools.build_inventory.test_source_layout -v` exercises
custom and generated layouts using the real source-only collector. The bridge
converts an owner-supplied declaration locally without running Gradle.
