# 서비스 작업공간 v2 발행 계약

[#154](https://github.com/DDINGJOO/JJAM-TONG/issues/154)와 [#159](https://github.com/DDINGJOO/JJAM-TONG/issues/159)는 로컬 서비스 분석 화면이 소스·기준선·런타임 설정·선택한 추가 근거 입력을 **하나의 세대**로 교체하는 계약을 다룬다. 이 문서는 자동 수집기, 원격 발행, 운영 인가, 내구 이력 저장소를 정의하지 않는다.

## 포인터와 입력 manifest

v2 포인터는 정확히 아래 키를 가진 JSON이다. `evidenceInputs`는 `null`이거나 설정과 의존 입력 manifest다.

```json
{
  "schema": "jjamtong.service-workspace.v2",
  "generation": "analysis-20261119-01",
  "current": {"path": "current.json", "sha256": "<SHA-256>"},
  "baseline": null,
  "runtime": null,
  "evidenceInputs": null
}
```

`current`는 필수다. `baseline`과 `runtime`은 `null`일 수 있다. 추가 근거를 쓸 때 `evidenceInputs`는 정확히 `config`와 `dependencies`를 가지며, 각 항목은 `{ "path", "sha256" }`이다. `config`에 선언된 입력 이름은 config 파일의 부모 기준 상대 경로로 해석하고, `dependencies`는 그 정확한 집합이어야 한다. 같은 원시 입력을 여러 binding이 참조할 수 있지만 dependency 목록에 같은 경로를 반복할 수 없다.

모든 이름은 운영체제 인터페이스 표준인 POSIX의 상대 경로 형식을 따른다. 앞뒤 공백, 역슬래시, 빈 경로 요소, `.`이나 `..`는 허용하지 않는다. 포인터의 모든 파일은 발행 디렉터리 안의 일반 파일이어야 하며, 경로에 사용자가 만든 심볼릭 링크가 있으면 거부한다. macOS가 제공하는 `/tmp`, `/var` 호환 별칭만 기존 로컬 입력 규칙과 같이 예외로 둔다.

| 입력 | 상한 |
| --- | ---: |
| 포인터 | 64 KiB |
| current·baseline 소스 | 각각 64 MiB |
| 런타임 설정 | 1 MiB |
| 추가 근거 설정 | 1 MiB |
| current·baseline binding | 합계 2개 |
| 고유 추가 입력 | 최대 4개, 각각 10 MiB, 합계 40 MiB |

## 발행과 읽기

발행자는 `publish_workspace()`를 사용한다. 함수가 파일을 한 번 읽어 SHA-256과 manifest를 만들고 전체 후보를 검증한 다음 포인터를 원자적으로 교체한다. 따라서 운영자가 포인터의 해시나 dependency 목록을 수작업으로 만들지 않는다.

아래는 이미 수집한 소스 스냅샷과 선택한 설정·입력을 같은 발행 디렉터리에 단계화하는 예다. 경로는 예시이므로 실제 생성한 파일을 지정해야 한다. 이 명령은 대상 애플리케이션을 실행하지 않는다.

```sh
mkdir -p .local/service-publication/generation-a
cp .local/service-page/current.json .local/service-publication/generation-a/current.json
cp .local/service-page/baseline.json .local/service-publication/generation-a/baseline.json
cp .local/service-page/runtime-bindings.json .local/service-publication/generation-a/runtime.json
cp .local/service-page/evidence-inputs.json .local/service-publication/generation-a/evidence-inputs.json
cp .local/service-page/logs.json .local/service-publication/generation-a/logs.json
cp .local/service-page/sbom.normalized.json .local/service-publication/generation-a/sbom.normalized.json
python3 - <<'PY'
from pathlib import Path
from jjamtong.tools.service_analysis.live import SCHEMA_V2, publish_workspace

base = Path(".local/service-publication")
inputs = base / "generation-a"
publish_workspace(
    base / "workspace.json",
    schema=SCHEMA_V2,
    generation="generation-a",
    current=inputs / "current.json",
    baseline=inputs / "baseline.json",
    runtime=inputs / "runtime.json",
    evidence_inputs=inputs / "evidence-inputs.json",
)
PY
```

이 예에서 `evidence-inputs.json` 안의 `logs.json`, `sbom.normalized.json` 참조는 그 파일 기준 상대 경로여야 한다. source-only v2는 `runtime`과 `evidence_inputs`를 생략해 발행할 수 있다. v1은 기존 기본값으로 남지만 `evidence_inputs`를 함께 발행하면 명시적으로 실패한다. v1의 `--evidence-inputs-config` 입력은 서버 시작 시 읽은 바이트로 고정된다. v2에서는 포인터가 추가 근거를 소유하므로 외부 `--evidence-inputs-config`를 함께 주면 거부한다.

서버는 다음처럼 포인터만 받는다.

```sh
.local/storage-lab/venv/bin/python -m jjamtong.tools.service_analysis \
  --workspace-pointer .local/service-publication/workspace.json \
  --port 28756
```

저장된 Trace 조회에는 기존 로컬 저장소의 `JJAMTONG_EVIDENCE_DSN` 설정도 필요하다. 포인터 발행만으로 DB나 Trace 수집기가 생성되지는 않는다.

v2는 포인터 바이트가 바뀌지 않아도 매 조회 때 선언한 고유 입력을 상한 안에서 다시 읽고 해시한다. 이 비용은 입력 수와 크기에 따라 선형으로 증가한다. `generation`은 최대 128자이며, 한 프로세스는 서로 다른 내용으로 재사용하지 못하게 최근 128개 generation 식별자만 메모리에 기억한다. 이 기억은 영속 이력이나 무기한 재사용 방지가 아니다.

## 실패와 일관성

새 후보는 current·baseline·runtime 설정·추가 근거 설정·원시 입력을 모두 캡처한 바이트로 만들고 검증한다. 하나라도 잘못되면 처음 기동은 실패한다. 이미 수락한 세대가 있으면 마지막 수락 bundle을 유지하고 응답의 `workspaceStatus`를 `STALE`, 사유를 `WORKSPACE_UPDATE_REJECTED`로 반환한다. 일부만 새 세대로 섞지 않는다. 사람 화면은 긴 로그·SBOM·Trace 조사 위치에도 이전 분석 유지 경고를 표시하고, 에이전트는 `workspaceStatus`와 내부 근거 상태를 함께 읽어야 한다. 내부 `MATCHED`는 마지막 수락 바이트의 결과이며 거부된 입력의 성공이 아니다.

클라이언트는 선택 당시 받은 `workspaceGeneration`을 다음 요청의 `workspace_generation`으로 보낸다. 그 사이 세대가 바뀌면 서버는 HTTP 409으로 이전 선택을 거부한다.

캡처 대상은 포인터에 발행한 소스·설정·원시 입력 바이트다. 런타임 binding이 가리키는 외부 프로젝트, artifact, manifest, index는 런타임 조회 때 계속 다시 검증한다. 그러므로 발행 세대가 수락되었어도 외부 파일·프로젝트가 달라지면 런타임 또는 추가 근거 조회는 `UNRESOLVED`나 `MISMATCH`일 수 있다.

## 서버를 재시작할 수 없을 때 정적 근거 복구

활성 포인터가 손상되어 새 서버가 시작되지 않으면 운영자는 정상 게시 때 보관한 소스 전용 v2 포인터와 별도로 승인받은 SHA-256 지문을 지정한다. 복구 명령은 보관본의 바이트를 승인 지문과 대조한 뒤, 포인터에 선언된 현재 소스와 기준선에 v2의 입력 검증과 상한을 적용한다. 보관본이 하위 디렉터리에 있어도 입력 경로는 발행 디렉터리를 기준으로 해석한다. [#333](https://github.com/DDINGJOO/JJAM-TONG/issues/333)

`--publication-dir`에는 운영자가 소유하고 쓰기 접근을 통제하는 비공개 발행 디렉터리를 지정한다. `--approved-pointer`에는 그 디렉터리를 기준으로 한 상대 경로를, `--destination`에는 그 디렉터리 바로 아래에 둘 새 파일 이름을 넣는다. 복구 포인터가 참조할 소스와 기준선은 원래 위치에 보관한다.

슬래시 두 개(`//`)로 시작하는 경로는 운영체제마다 해석이 달라 거부한다. 복구 명령은 발행 디렉터리를 기준으로 소스와 기준선을 열고, 조회 서버가 사용할 절대 경로가 같은 파일을 가리키는지 확인한다. 서로 다르거나 확인할 수 없으면 `DECLARED_INPUT_REJECTED`를 반환한다.

목적지의 절대 경로도 확인한다. 파일이 아직 없으면 게시를 진행한다. 경로가 너무 길어 운영체제가 조회를 거부하면 `PUBLICATION_FAILED`가 반환된다. 이 경우 같은 디렉터리에서 더 짧은 이름을 사용할 수 있다.

복구 명령은 임시 파일에 포인터를 쓴 뒤 읽기 전용으로 다시 열어 준비한 바이트와 정확히 일치하는지 확인한다. 새 파일의 읽기 권한이 `umask`(파일을 만들 때 제외할 권한)나 접근 제어 목록(ACL) 때문에 거부되거나 바이트가 달라졌으면 `PUBLICATION_FAILED`를 반환한다. 이때 파일 권한을 바꾸거나 목적지 이름을 만들지 않는다. 조회 서버는 복구 포인터와 입력을 읽을 권한이 있는 계정으로 실행한다.

| 응답 상태 | 의미 |
| --- | --- |
| `RESTORED` | `sourceGeneration`, `recoveryGeneration`, `approvedPointerSha256`, `inputSha256`을 반환한다. 기준선을 선언하지 않았으면 기준선 지문은 `null`이다. |
| `UNKNOWN` | 운영자가 복구에 필요한 디렉터리, 보관본, 승인 지문, 목적지 중 하나를 지정하지 않았다. |
| `FAILED` | 승인 지문이 다르거나 포인터·선언 입력을 검증할 수 없다. 범위 밖 경로, 읽기·쓰기 권한 거절, 다른 내용이 있는 목적지도 거부한다. 게시 준비, 링크 생성, 목적지 재검사 중 파일 연산이 실패하면 `PUBLICATION_FAILED`를 반환할 수 있다. |
| `UNSUPPORTED` | v1 포인터이거나 런타임 설정 또는 추가 근거를 선언했다. 열어 둔 디렉터리를 기준으로 파일을 여는 등 복구에 필요한 POSIX 기능이 없는 환경도 여기에 해당한다. |

로컬 파일시스템의 하드 링크는 같은 파일을 가리키는 또 하나의 이름이다. 복구 명령은 쓰기가 끝난 임시 포인터에 하드 링크로 목적지 이름을 붙인다. 새 이름은 이때 한 번에 생긴다.

작업용 이름 `.workspace-restore-*`의 삭제를 시도한 뒤, 명령은 운영자가 지정한 원래 절대 경로를 구성 요소마다 심볼릭 링크를 따라가지 않고 다시 연다. 처음 열어 둔 발행 디렉터리와 같은 파일시스템의 같은 디렉터리인지 확인한다. 이어서 조회 서버가 사용할 절대 경로가 다시 연 디렉터리의 목적지 파일을 가리키는지 확인하고, 포인터를 읽어 준비한 바이트와 정확히 대조한다. 이 검사를 통과하면 작업용 이름이 남아 있어도 `RESTORED`를 반환한다.

원래 경로가 다른 디렉터리를 가리키거나 목적지를 다시 읽어 같은 바이트를 확인할 수 없으면 `PUBLICATION_FAILED`로 응답한다. 이미 게시한 파일은 그대로 둔다. 게시 응답을 잃었으면 같은 승인값과 목적지로 다시 호출한다. 명령은 입력을 다시 검증하고 기존 목적지의 바이트가 정확히 일치하면 같은 경로 검사를 거쳐 같은 복구 세대를 돌려준다. 기존 목적지를 처음 읽었을 때 바이트가 다르면 `DESTINATION_CONFLICT`를 반환한다.

성공 응답의 범위는 마지막 검사에서 확인한 경로와 포인터 상태까지다. 소스와 기준선의 바이트는 게시 전에 검증한다. 각 검사 도중이나 검사 후에도 다른 프로세스가 경로, 파일 내용, 권한을 바꿀 수 있다. 운영자는 복구를 시작할 때부터 새 서버가 포인터와 입력을 열 때까지 이 상태를 유지한다.

명령은 복구에 성공하고 결과를 표준 출력에 쓰면 종료 코드 `0`을 반환한다. `Ctrl+C`로 중단하면 종료 코드 `130`을 반환한다. 복구 실패 응답에는 상태와 사유 코드만 담는다. 복구 응답에는 원본 본문과 로컬 경로를 포함하지 않는다.

### 합성 입력으로 재현

저장소 루트에서 실행한다. 합성 입력은 임시 경로 아래에 만들며, 예제는 정상 게시 때 기록한 지문을 승인값으로 사용한다. 실제 장애에서는 운영자가 별도로 확보한 승인값을 사용한다.

```sh
trial=$(mktemp -d)
pub="$trial/experiments/workspace_cold_restore/harbor"
python3 -B -m experiments.workspace_cold_restore.prepare_snapshots \
  --layout harbor --publication-dir "$pub" > "$trial/approval.json"
approved_name=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["approvedPointer"])' < "$trial/approval.json")
approved_sha=$(python3 -c 'import json, sys; print(json.load(sys.stdin)["approvedSha256"])' < "$trial/approval.json")
printf 'damaged\n' > "$pub/workspace.json"
python3 -B -m jjamtong.tools.service_analysis.workspace_restore \
  --publication-dir "$pub" --approved-pointer "$approved_name" \
  --approved-sha256 "$approved_sha" --destination recovery.json > "$trial/recovery.json"
cat "$trial/recovery.json"
(unset JJAMTONG_EVIDENCE_DSN
 python3 -B -m jjamtong.tools.service_analysis --workspace-pointer "$pub/recovery.json" --port 28756)
```

새 서버가 시작되면 다른 터미널에서 다음 조회를 실행한다. `pipeline-status`에서 복구 세대를 확인하고 같은 세대로 현재 버전과 기준선의 정적 호출을 읽는다. 기존 세대 `published-harbor`로 고정한 조회는 HTTP 409를 반환한다. `PARTIAL`과 `UNRESOLVED`는 복구한 소스가 원래 갖고 있던 상태다.

```sh
python3 - <<'PY'
from http.client import HTTPConnection
from json import loads
from urllib.parse import urlencode

connection = HTTPConnection("127.0.0.1", 28756, timeout=5)

def read(route, **params):
    connection.request("GET", "/api/service/" + route + "?" + urlencode(params),
                       headers={"X-JJAM-TONG-Query-Contract": "jjamtong.service-query.v2"})
    with connection.getresponse() as response:
        return response.status, loads(response.read())

status, pipeline = read("pipeline-status")
assert status == 200 and pipeline["status"] == "CURRENT"
for version, handler, target, graph_status in (
    ("current", "arrive", "record", "PARTIAL"),
    ("baseline", "dock", "reserve", "STATIC_CANDIDATES"),
):
    selection = dict(version=version, workspace_generation=pipeline["generation"])
    status, endpoints = read("endpoints", **selection)
    assert status == 200 and endpoints["items"][0]["handlerId"] == handler
    status, graph = read("graph", method_id=handler, **selection)
    assert status == 200 and graph["status"] == graph_status
    assert {(edge["source"], edge["target"]) for edge in graph["edges"]} == {(handler, target)}
    assert [item["resolution"] for item in graph["boundaries"]] == (["UNRESOLVED"] if version == "current" else [])
    print(version, graph_status, handler, target)
assert read("graph", method_id="arrive", workspace_generation="published-harbor")[0] == 409
connection.close()
PY
```

시험은 두 배치의 HTTP 처리기에서 현재 버전과 기준선의 호출 후보, 이전 세대 요청의 HTTP 409를 확인한다. 일반 사용자로 실행하면 `umask 0400`에서 포인터 읽기가 거부되어 게시하지 않는지도 확인한다. macOS에서는 파일이 상속한 읽기 거부 ACL도 시험한다. 링크를 만들기 직전에 임시 포인터의 세대 값이나 읽기 권한을 바꾸면 실패를 반환하고 목적지 파일을 보존하는지 확인한다. 두 배치에서 링크 생성 시 발행 디렉터리를 옮기고 원래 위치에 다른 디렉터리를 놓는다. 교체한 디렉터리에 똑같은 포인터가 있어도 실패하고, 원래 디렉터리를 되돌려 재시도하면 이미 게시한 세대를 반환해야 한다. 기존 목적지를 확인한 재시도에서도 원래 경로가 심볼릭 링크로 바뀌면 실패하는지 검사한다. 작업용 이름을 지울 권한만 거부되거나 출력 파이프가 닫혀 응답을 잃었을 때도 재시도로 이미 게시한 세대를 확인한다. [시험 코드](../../tests/test_workspace_cold_restore.py)

목적지 재검사를 추가하기 전의 macOS 호스트 실행 기록에서는 복구 시험 16개가 통과했다. 두 합성 배치에서 실제 루프백 HTTP 응답 200이 16건(기존 서버 4건, 새 서버 12건), 409가 4건(새 서버 4건)이었다. 이 수치는 수정 전 실행에 해당한다. [#333](https://github.com/DDINGJOO/JJAM-TONG/issues/333)

실제 루프백 HTTP 시험은 리스너를 열 수 있는 호스트에서 일반 사용자로 실행한다. 두 배치에서 각각 이전 서버를 종료하고 새 프로세스를 시작한 뒤 정적 근거를 조회한다. 깊은 디렉터리에 둔 배치에서는 긴 목적지 이름을 거부하는지, 짧은 이름으로 게시한 포인터로 서버를 시작할 수 있는지 확인한다.

```sh
JJAMTONG_REQUIRE_WORKSPACE_RESTORE_HTTP=1 PYTHONDONTWRITEBYTECODE=1 \
  python3 -m unittest discover -s tests -p test_workspace_cold_restore.py -v
```

## 지원 경계

이 계약은 로컬 파일 발행과 읽기 전용 조회만 다룬다. 인증·권한, provenance 서명, Git 자동 발행, collector, 내구 DB, 전체 이력 UI, 운영 SLO 또는 기업 수용량은 제공하거나 검증하지 않는다.
